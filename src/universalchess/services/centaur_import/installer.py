# Copyright (C) 2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Orchestrate decompress -> loop-mount -> extract -> install of a Centaur image.

The privileged loop-mount/umount (root) and gzip decompression are injected so
the flow is testable without root; the default wiring uses the pinned sudo helper
``scripts/centaur-import-mount`` and a streaming gunzip.
"""

import gzip
import os
import shutil
import subprocess  # nosec B404 - only the pinned, path-validated mount/runtime helpers are invoked
import tarfile
import time
import zlib
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from universalchess.paths import CENTAUR_HOME, SCRIPTS_DIR, TMP_DIR
from universalchess.services.centaur_import.detection import (
    detect_app_dir,
    ignore_cruft,
    validate_app_dir,
)
from universalchess.services.centaur_import.events import (
    log_command_failure,
    log_import_event,
    log_step_failure,
)
from universalchess.services.centaur_import.import_state import ImportStage

# Pinned root helper that loop-mounts/unmounts the image read-only at a fixed
# mountpoint (see scripts/centaur-import-mount and the postinst sudoers grant).
MOUNT_HELPER = os.path.join(SCRIPTS_DIR, "centaur-import-mount")

# Pinned root helper that provisions armhf support for the imported (armhf)
# Centaur binary on a 64-bit host: the armhf runtime (so it can execute) and the
# armhf cross toolchain (so the display shim can be built for its ABI). See
# scripts/centaur-armhf-setup and the postinst sudoers grant.
ARMHF_SETUP_HELPER = os.path.join(SCRIPTS_DIR, "centaur-armhf-setup")

# Surfaced to the client when the helper cannot run or exits non-zero. Apt
# failures on a fresh Armbian image are often stale or missing indexes, which
# Settings > System -> Check for OS updates refreshes; a generic "check the
# network" line left no in-app next step. Author-written and path-free so it
# is safe to return over HTTP (CWE-209).
ARMHF_SUPPORT_FAILED_MSG = (
    "Could not install the 32-bit armhf support Centaur needs to run on "
    "this system. In Settings > System, use Check for OS updates, then try "
    "the import again."
)

# Fixed read-only mountpoint the helper uses; kept under TMP_DIR so it shares the
# service-owned, writable tree and matches the helper's own path allow-list.
DEFAULT_MOUNT_ROOT = os.path.join(TMP_DIR, "centaur-mnt")

# Wall-clock budgets for the two privileged helpers. The mount/stage/umount
# operations are local filesystem work; the armhf helper runs apt, which is
# network-bound and legitimately slow on a board with stale indexes. Both are
# bounded so a wedged helper fails the import instead of pinning the worker
# thread forever, and both limits are named so a timeout can say what it was.
_HELPER_TIMEOUT_SECONDS = 120
_FILESYSTEM_DAMAGE_MARKERS = ("Bad message", "Structure needs cleaning")
_ARMHF_TIMEOUT_SECONDS = 600

# Step-level messages surfaced to the client. Author-written and path-free
# (CWE-209); the exception behind each one is recorded to the event log instead.
# Each names the next action for its step: before these existed, every failure
# outside the helpers arrived as the web worker's bare "Import failed".
DECOMPRESS_FAILED_MSG = (
    "The uploaded image could not be decompressed. It is most likely incomplete "
    "or corrupted, or the board is out of disk space. Check free space in "
    "Settings > System, then create and upload the image again."
)
COPY_FAILED_MSG = (
    "Could not write the Centaur software to the board. Check free disk space "
    "in Settings > System, then try the import again."
)
DAMAGED_FILESYSTEM_MSG = (
    "The uploaded image has a damaged filesystem, so the Centaur software in it "
    "cannot be read. Create the image again from the original SD card, if "
    "possible with a different card reader. If the new image fails the same "
    "way, the SD card itself is damaged."
)
EXEC_BITS_FAILED_MSG = "Could not make the imported Centaur program executable."
ENGINE_HOOK_FAILED_MSG = "Could not install the engine proxy into the imported Centaur."
FINALIZE_FAILED_MSG = "Could not finalize the imported Centaur install."

# UC artifacts in CENTAUR_HOME that are not part of the SD app and must survive a
# re-import (the install wipes the destination before copying the fresh app).
# The shim's source-hash stamp is preserved alongside the shim itself so a
# re-import does not orphan the stamp and force a needless rebuild on next launch.
_PRESERVE_ON_REINSTALL = ("spishim.so", "spishim.so.srchash")

# Relative path of the marker Centaur writes when its one-time factory hardware-
# test + field-calibration sequence completes (see ``ensure_factory_marker``).
_FACTORY_MARKER_RELPATH = ("settings", "factory.info")

# Member names inside a gzip-of-tar capture (root + data partitions). A bare
# gzip-of-ext4 upload (the previous capture format) has no tar members.
_BUNDLE_ROOT_MEMBER = "centaur-root.img.gz"
_BUNDLE_DATA_MEMBER = "centaur-data.img.gz"
# A tar header is 512 bytes with its format magic at offset 257: "ustar\0" for
# POSIX ustar/pax, "ustar " for GNU tar.
_TAR_HEADER_BYTES = 512
_TAR_MAGIC_OFFSET = 257
_TAR_MAGIC = b"ustar"

# Files that identify original DGT's persistent settings volume. factory.info
# alone is not enough: the importer seeds that marker itself, and the app
# partition can carry an empty settings/ mountpoint with the same name.
_SETTINGS_MARKERS = ("epaper.info", "epaper_vcom.info")
_EPAPER_INFO_RELPATH = ("settings", "epaper.info")
# DGT builds differ: the one in a September launch report opens
# settings/epaper.info from dgt_epaper.createEPaper; the one on the test board
# names only epaper_vcom.info and compiles its panel definition in. The frozen
# binary keeps its module strings uncompressed, so the name in it tells them
# apart. epaper_vcom.info does not contain this substring.
_EPAPER_INFO_REFERENCE = b"epaper.info"
_BINARY_SCAN_CHUNK_BYTES = 1024 * 1024

# Substring original dgt_epaper.createEPaper writes to centaur.log (and raises
# as SystemError) when settings/epaper.info is missing or unreadable.
INVALID_EPAPER_DEFINITION = "Invalid epaper definition file"

# Event Log copy when an import finished without the data-partition settings
# file. Presence alone must not say "cannot start": Translate Mode (and some
# Direct Mode boards) can still run; createEPaper only fails some launches.
# Names the file, the risk, the recapture, and why re-importing an older
# app-only image cannot fix it.
EPAPER_SETTINGS_INCOMPLETE_EVENT = (
    "Original Centaur is missing settings/epaper.info from the DGT SD data "
    "partition. Some launches can fail with Invalid epaper definition file; "
    "recapture the original SD with the current image script and import that "
    "new image. Re-importing an older app-only image cannot create the file."
)

# Event Log copy when a bundle's data partition could not be decompressed,
# mounted or read. The app partition is what makes the install; the settings
# only supply epaper.info, whose absence is warned about on its own.
SETTINGS_PARTITION_UNREADABLE_EVENT = (
    "The DGT SD data partition in the uploaded image could not be read, so "
    "its settings were not imported. The Centaur software was imported "
    "without them."
)

# Event Log copy when the import succeeded but the DGT Stockfish it carries
# could not be added to the engine list. Centaur still runs; only the engine
# choice is missing, and installing it by hand is the remedy.
ORIGINAL_ENGINE_NOT_ADDED_EVENT = (
    "Original Centaur was imported, but its DGT Stockfish could not be added "
    "to the engine list. Install Original DGT Stockfish from Settings > Chess Engines."
)

# Event Log copy when a handoff actually exited with Invalid epaper definition
# file (classify_centaur_exit). That launch did fail; same recapture remedy.
EPAPER_RECAPTURE_EVENT = (
    "Original Centaur exited with Invalid epaper definition file "
    "(settings/epaper.info is missing). Recapture the original SD with the "
    "current image script and import that new image. Re-importing an older "
    "app-only image cannot create the file."
)


class CentaurImportError(Exception):
    """Raised when an uploaded image cannot be turned into a usable install.

    Message text is surfaced to the user (e.g. "missing required files"), so it
    is written to be actionable and free of internal paths.
    """


@dataclass(frozen=True)
class InstallResult:
    """Successful-install summary returned to the caller / web response."""

    app_dir: str
    installed_path: str
    file_count: int


def _gunzip_to(src, dst) -> None:
    """Stream-decompress a .gz image to ``dst`` without buffering it in memory."""
    with gzip.open(src, "rb") as fin, open(dst, "wb") as fout:
        shutil.copyfileobj(fin, fout, length=4 * 1024 * 1024)


@contextmanager
def _step(step: str, user_message: str, *, errors=(OSError,), free_space_dir=None):
    """Run one import step, turning any failure into a logged, actionable error.

    Every step outside the privileged helpers used to collapse into the web
    worker's generic "Import failed", with the real exception written only to
    the boot-truncated ``~/debug.log``. Wrapping each step records what failed
    and why in the persistent event log and gives the user the step-specific
    next action instead of a dead end.

    ``errors`` is the exception set that step can legitimately raise; anything
    outside it is a bug and is left to propagate to the caller's catch-all
    rather than being relabelled as a user-fixable import problem.
    """
    try:
        yield
    except errors as exc:
        log_step_failure(step, exc, free_space_dir=free_space_dir)
        raise CentaurImportError(user_message) from exc


def _run_helper(runner: Callable, verb: str, *helper_args) -> None:
    """Invoke the pinned mount helper with ``sudo -n`` and raise on failure.

    ``sudo -n`` fails fast if the grant is missing rather than blocking on a
    password prompt. A non-zero result means the mount/umount did not happen, so
    it is escalated as a CentaurImportError instead of silently continuing.

    The helper's captured argv, exit code and output go to the event log before
    the error is raised. They used to be discarded, which left "Failed to mount
    the uploaded image." as the entire record of a failed import -- identical
    whether the sudoers grant was missing, the SD app directory was unreadable,
    or the mountpoint was busy.
    """
    cmd = ["sudo", "-n", MOUNT_HELPER, verb, *helper_args]
    step = f"Image {verb}"
    try:
        result = runner(cmd, capture_output=True, timeout=_HELPER_TIMEOUT_SECONDS)
    except subprocess.TimeoutExpired as exc:
        log_command_failure(
            step,
            cmd,
            reason=f"timed out after {_HELPER_TIMEOUT_SECONDS}s",
            stdout=exc.stdout,
            stderr=exc.stderr,
        )
        raise CentaurImportError(f"Failed to {verb} the uploaded image.") from exc
    except OSError as exc:
        log_command_failure(step, cmd, reason=f"could not be started ({type(exc).__name__}: {exc})")
        raise CentaurImportError(f"Failed to {verb} the uploaded image.") from exc

    returncode = getattr(result, "returncode", 0)
    if returncode != 0:
        stdout = getattr(result, "stdout", None)
        stderr = getattr(result, "stderr", None)
        log_command_failure(step, cmd, returncode=returncode, stdout=stdout, stderr=stderr)
        if _reports_filesystem_damage(stdout, stderr):
            raise CentaurImportError(DAMAGED_FILESYSTEM_MSG)
        raise CentaurImportError(f"Failed to {verb} the uploaded image.")


def _reports_filesystem_damage(*streams) -> bool:
    """True when helper output carries ext4's corruption errors.

    ext4 returns EBADMSG for a metadata checksum mismatch and EUCLEAN
    (EFSCORRUPTED) for inconsistent metadata; cp prints their C-locale
    strerror text, which the helper forces with LC_ALL=C. Either means the
    image's filesystem is damaged, not that the board or the importer failed.
    """
    text = " ".join(
        s.decode("utf-8", "replace") if isinstance(s, bytes) else (s or "") for s in streams
    )
    return any(marker in text for marker in _FILESYSTEM_DAMAGE_MARKERS)


def _apply_exec_bits(dest: Path) -> None:
    """Restore execute bits on the launchable files after the copy.

    copytree preserves source mode, but the read-only mount can present engine
    files without an exec bit; the launcher and Centaur both exec these, so set
    0o755 explicitly on the binary and every engine file.
    """
    binary = dest / "centaur"
    if binary.is_file():
        binary.chmod(0o755)  # executable must carry the exec bit; 0o755 is least-permissive
    engines = dest / "engines"
    if engines.is_dir():
        for path in engines.rglob("*"):
            if path.is_file():
                path.chmod(0o755)  # engines are executed; 0o755 is least-permissive


def ensure_factory_marker(app_dir=CENTAUR_HOME) -> bool:
    """Ensure ``settings/factory.info`` exists so Centaur boots to play, not test.

    Centaur writes this 0-byte marker only when its factory hardware-test + field-
    calibration sequence completes; on a normal boot it is never written. A real
    (factory-calibrated) board carries the marker from its one-time factory setup,
    so it boots straight to play. A root-only import has no data-partition
    settings files, so the marker is absent on a fresh install -- and without it
    Centaur re-enters the factory "Test Screen" on every launch. Worse, that
    calibration never completes in this integration, so the marker is never
    written and the board is trapped in the loop permanently.

    Creating the empty marker restores the board's true state (it was already
    factory-calibrated): this writes a presence flag, not calibration data, so it
    does not fabricate measurements -- the working reference card confirms the
    file is empty. ``settings/`` is created if missing. Idempotent.

    Returns True if the marker was created, False if it already existed.
    """
    marker = Path(app_dir).joinpath(*_FACTORY_MARKER_RELPATH)
    if marker.exists():
        return False
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.touch()
    # Match the reference card's owner-only mode; content is irrelevant (presence
    # is the signal), so an empty 0o700 file is the minimal correct marker.
    marker.chmod(0o700)  # owner-only is least-permissive for this flag
    return True


@lru_cache(maxsize=4)
def _binary_references(binary: Path, _size: int, _mtime_ns: int, needle: bytes) -> bool:
    """True when ``needle`` occurs in ``binary``, read in bounded chunks.

    ``_size`` and ``_mtime_ns`` are part of the cache key only, so a re-import
    is scanned afresh while Settings requests for the same file are not. Each
    read keeps the last ``len(needle) - 1`` bytes of the previous one, so a
    name split by a chunk boundary is still found.
    """
    overlap = len(needle) - 1
    tail = b""
    with open(binary, "rb") as fh:
        while chunk := fh.read(_BINARY_SCAN_CHUNK_BYTES):
            if needle in tail + chunk:
                return True
            tail = chunk[-overlap:]
    return False


def needs_epaper_settings_recapture(app_dir=CENTAUR_HOME) -> bool:
    """True when the installed Centaur build reads ``settings/epaper.info`` and it is absent.

    The build in a September launch report has ``dgt_epaper.createEPaper``
    open that file relative to cwd and raise ``SystemError: Invalid epaper
    definition file`` when it is missing; some launches still succeed (notably
    Translate Mode on a UC-driven panel). The import warns in the Event Log;
    the Original Centaur tab uses this flag for a non-fatal recapture notice,
    not a hard "cannot start". An incomplete tree (no executable/engines/fonts)
    is the not-installed importer, not a recapture.

    A build whose binary never names the file (the test board's, which names
    only ``epaper_vcom.info``) is not missing anything, so presence alone must
    not decide: that told owners to recapture a card whose settings had all
    been imported.

    ``app_dir`` is injected in tests; production uses ``CENTAUR_HOME``.
    """
    app_dir = Path(app_dir)
    if not validate_app_dir(app_dir).ok:
        return False
    if app_dir.joinpath(*_EPAPER_INFO_RELPATH).is_file():
        return False
    binary = app_dir / "centaur"
    stat = binary.stat()
    return _binary_references(binary, stat.st_size, stat.st_mtime_ns, _EPAPER_INFO_REFERENCE)


def find_settings_dir(root) -> Path | None:
    """Return the original DGT settings directory on a mounted volume, or None.

    Official DGT mounts the smaller ext4 data partition at ``~/centaur/settings``,
    so ``epaper.info`` (what ``dgt_epaper.createEPaper`` opens) sits at the
    volume root. A Linux rootfs must not match: it may have an empty
    ``settings/`` mountpoint or only the ``factory.info`` marker this importer
    seeds. Matching requires a panel definition file, not the factory flag.

    ``root`` is injected in tests as a fixture tree; production passes the
    loop-mount directory.
    """
    root = Path(root)

    def has_markers(directory: Path) -> bool:
        return directory.is_dir() and any(
            (directory / name).is_file() for name in _SETTINGS_MARKERS
        )

    if has_markers(root):
        return root
    nested = root / "settings"
    if has_markers(nested):
        return nested
    nested_home = root / "home" / "pi" / "centaur" / "settings"
    if has_markers(nested_home):
        return nested_home
    return None


def _snapshot_dir(path: Path) -> dict[str, bytes]:
    """Read a settings tree into memory, skipping ext4 ``lost+found``."""
    snapshot: dict[str, bytes] = {}
    if not path.is_dir():
        return snapshot
    for file_path in path.rglob("*"):
        if not file_path.is_file():
            continue
        rel = file_path.relative_to(path).as_posix()
        if rel == "lost+found" or rel.startswith("lost+found/"):
            continue
        snapshot[rel] = file_path.read_bytes()
    return snapshot


def _restore_snapshot(dest: Path, snapshot: dict[str, bytes], *, overwrite: bool) -> None:
    """Write ``snapshot`` under ``dest``. Existing files win unless ``overwrite``."""
    if not snapshot:
        return
    dest.mkdir(parents=True, exist_ok=True)
    for rel, data in snapshot.items():
        target = dest / rel
        if not overwrite and target.exists():
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)


def _is_capture_bundle(raw_image: Path) -> bool:
    """True when the decompressed upload is a tar bundle, not a bare ext4.

    Checks the first header's ``ustar`` magic, which both capture scripts
    write (``tar --format=ustar``). ``tarfile.is_tarfile`` cannot be used:
    ext4 begins with 1 KiB of zeros, which it reads as the end-of-archive
    block of an empty tar, so every one-partition image was taken for a
    bundle with no members and refused.
    """
    with open(raw_image, "rb") as fh:
        header = fh.read(_TAR_HEADER_BYTES)
    return header[_TAR_MAGIC_OFFSET : _TAR_MAGIC_OFFSET + len(_TAR_MAGIC)] == _TAR_MAGIC


def _split_uploaded_image(raw_image: Path, tmp_dir: Path) -> tuple[Path, Path | None]:
    """Return ``(root_ext4, data_member_gz)`` for a capture file.

    Older captures are a gzip of a single ext4 (already decompressed into
    ``raw_image``) and have no data member. Current captures are a gzip of a
    tar holding ``centaur-root.img.gz`` (app) and ``centaur-data.img.gz``
    (settings). Unknown tar members are refused so the unpack cannot write
    arbitrary paths. The data member is returned still compressed: it is
    optional, so its decompression belongs to ``_read_settings_partition``,
    where a failure is a warning instead of a failed import.
    """
    if not _is_capture_bundle(raw_image):
        return raw_image, None
    extract_dir = tmp_dir / "centaur-bundle"
    extract_dir.mkdir(parents=True, exist_ok=True)
    allowed = {_BUNDLE_ROOT_MEMBER, _BUNDLE_DATA_MEMBER}
    with tarfile.open(raw_image, "r:") as tar:
        for member in tar.getmembers():
            name = Path(member.name).name
            if name not in allowed:
                raise CentaurImportError("The uploaded image has an unexpected layout.")
            if not member.isfile():
                continue
            member.name = name
            tar.extract(member, path=extract_dir, filter="data")
    root_gz = extract_dir / _BUNDLE_ROOT_MEMBER
    if not root_gz.is_file():
        raise CentaurImportError("The uploaded image is missing the Centaur application partition.")
    root_img = tmp_dir / "centaur-root.img"
    _gunzip_to(root_gz, root_img)
    data_gz = extract_dir / _BUNDLE_DATA_MEMBER
    return root_img, data_gz if data_gz.is_file() else None


def _skip_settings_partition() -> dict[str, bytes]:
    log_import_event(SETTINGS_PARTITION_UNREADABLE_EVENT, level="warning")
    return {}


def _read_settings_partition(
    runner: Callable, data_gz: Path, data_img: Path, mount_root: Path, staging: Path
) -> dict[str, bytes]:
    """Return the settings files on a bundle's data partition, or ``{}``.

    The data partition only supplies ``epaper.info`` and its siblings; an
    install without them is accepted with EPAPER_SETTINGS_INCOMPLETE_EVENT, as
    a one-partition capture always has been. So a member that cannot be
    decompressed, mounted or staged is skipped with
    SETTINGS_PARTITION_UNREADABLE_EVENT instead of failing an import whose app
    partition was read in full. The failure itself is still recorded by
    ``_run_helper`` or ``log_step_failure``.

    A failed ``umount`` still raises: the helper has one fixed mountpoint, and
    leaving it mounted makes the next import's mount fail.
    """
    try:
        _gunzip_to(data_gz, data_img)
    except (OSError, EOFError, zlib.error) as exc:
        log_step_failure("Decompress settings partition", exc, free_space_dir=data_img.parent)
        return _skip_settings_partition()
    try:
        _run_helper(runner, "mount", str(data_img))
    except CentaurImportError:
        return _skip_settings_partition()
    try:
        settings_src = find_settings_dir(mount_root)
        if settings_src is None:
            return {}
        try:
            _run_helper(runner, "stage", str(settings_src), str(staging))
        except CentaurImportError:
            return _skip_settings_partition()
        try:
            return _snapshot_dir(staging)
        except OSError as exc:
            log_step_failure("Read settings partition", exc)
            return _skip_settings_partition()
    finally:
        _run_helper(runner, "umount")


def ensure_armhf_support(runner: Callable = subprocess.run) -> None:
    """Provision the armhf runtime + shim toolchain the imported Centaur needs.

    The Centaur program is a 32-bit armhf ELF. On a 64-bit (arm64) host it cannot
    execute until the armhf foreign architecture is enabled and ``libc6:armhf`` is
    installed, and its display "translate" shim cannot be built until the armhf
    cross toolchain (``gcc-arm-linux-gnueabihf`` + ``libc6-dev-armhf-cross``) is
    present -- the native aarch64 ``gcc`` physically cannot emit centaur's armhf
    ABI.     Kernels without ``CONFIG_COMPAT=y`` also need ``qemu-user-static`` and a
    registered ``qemu-arm`` binfmt handler or the ELF fails with Exec format
    error. The helper installs that package and registers the handler only
    after running an AArch32 binary and seeing ``ENOEXEC``; Raspberry Pi OS
    64-bit executes AArch32 natively, so it never gets qemu-arm. This
    invokes the pinned ``centaur-armhf-setup`` helper via ``sudo -n``; the helper
    is arch-guarded and installs only what is missing, so it is a fast no-op
    (exit 0) on a native armhf host or an already-provisioned board.

    This is a required step, not best-effort: Centaur will neither run nor build
    its shim without these, so a failure raises CentaurImportError to fail the
    whole import. Reporting success on a half-provisioned system would hand back
    an install that cannot launch; failing loudly makes the user retry (a
    re-import wipes and redoes the tree). The message is ARMHF_SUPPORT_FAILED_MSG.

    That message is one fixed sentence for every cause, so the helper's own apt
    output is recorded to the event log before it is raised: no network, a stale
    index, and an interrupted dpkg are three different fixes and are otherwise
    indistinguishable. A timeout is reported as such rather than as a failed
    install, because a ten-minute apt block has its own cause.
    """
    cmd = ["sudo", "-n", ARMHF_SETUP_HELPER]
    step = "32-bit armhf support install"
    try:
        result = runner(cmd, capture_output=True, timeout=_ARMHF_TIMEOUT_SECONDS)
    except subprocess.TimeoutExpired as exc:
        log_command_failure(
            step,
            cmd,
            reason=f"timed out after {_ARMHF_TIMEOUT_SECONDS}s",
            stdout=exc.stdout,
            stderr=exc.stderr,
        )
        raise CentaurImportError(ARMHF_SUPPORT_FAILED_MSG) from exc
    except OSError as exc:
        log_command_failure(step, cmd, reason=f"could not be started ({type(exc).__name__}: {exc})")
        raise CentaurImportError(ARMHF_SUPPORT_FAILED_MSG) from exc

    returncode = getattr(result, "returncode", 0)
    if returncode != 0:
        log_command_failure(
            step,
            cmd,
            returncode=returncode,
            stdout=getattr(result, "stdout", None),
            stderr=getattr(result, "stderr", None),
        )
        raise CentaurImportError(ARMHF_SUPPORT_FAILED_MSG)


def install_from_image(
    image_path,
    dest=CENTAUR_HOME,
    *,
    tmp_dir=TMP_DIR,
    mount_root=DEFAULT_MOUNT_ROOT,
    runner: Callable = subprocess.run,
    decompress: Callable = _gunzip_to,
    copytree: Callable = shutil.copytree,
    install_hook: Callable | None = None,
    ensure_runtime: Callable = ensure_armhf_support,
    stage_callback: Callable | None = None,
    install_original_engine: Callable[[], bool] | None = None,
) -> InstallResult:
    """Install the Centaur app from a gzip ext4 image into ``dest``.

    Steps: decompress to a temp image, loop-mount it read-only, detect+validate
    the app, copy it to ``dest`` (debug cruft stripped, UC shim preserved), set
    exec bits, install the UC engine-proxy hook over ``engines/stockfish_pi``,
    then always unmount and delete the temp image. Raises CentaurImportError with
    an actionable message if the app is absent or the file set is incomplete.

    ``install_hook`` is the engine-proxy hook installer (injected for tests);
    defaults to the real one. Routing Centaur's engine through the proxy is part
    of producing a ready-to-use install, so it happens here.

    ``ensure_runtime`` provisions the 32-bit armhf runtime + shim toolchain the
    imported binary needs on a 64-bit host (injected for tests). It runs after the
    binary is in place and raises CentaurImportError on failure -- Centaur cannot
    run or build its shim without it, so a failure fails the whole import. See
    ``ensure_armhf_support``.

    ``stage_callback`` (optional) is called ``callback(ImportStage, message)`` at
    the start of each phase so a caller running this on a background thread can
    surface live progress to the web UI. It is null-safe: ``None`` (the default)
    means no reporting, so callers that do not track progress are unaffected. The
    long, otherwise-silent phase on a 64-bit host is INSTALLING_ARMHF (the apt run
    inside ``ensure_runtime``); it is reported before that call.

    ``install_original_engine`` adds the image's own DGT Stockfish to the UC
    engine list (injected for tests; defaults to installing the catalog's
    ``dgt-stockfish``, which links to the binary under ``CENTAUR_HOME``). It
    runs only when the image carries ``engines/stockfish`` and returns whether
    the engine was added. A False is logged as a warning and does not fail
    the import: Centaur runs without it, and the engine can be installed by
    hand.

    Every stage and every failure is also written to the persistent event log
    (Settings > System). Live progress disappears with the page and with the
    process, so after the fact there was no way to place a stalled or killed
    import at a stage; the logged timeline is what identifies the step that hung.
    """
    started_at = time.monotonic()

    def report(stage, message):
        # The stage goes to the persistent log as well as to the caller: the
        # polled progress a caller renders is gone the moment the page closes or
        # the service restarts, which is exactly when a stalled import is
        # investigated.
        log_import_event(message)
        # Progress reporting is additive: a caller that passes no callback (every
        # non-web caller and the existing tests) must be unaffected.
        if stage_callback is not None:
            stage_callback(stage, message)

    if install_hook is None:
        from universalchess.services.centaur_engine_proxy.hook import install_engine_hook

        install_hook = install_engine_hook
    if install_original_engine is None:
        install_original_engine = _install_dgt_stockfish
    image_path = Path(image_path)
    dest = Path(dest)
    tmp_dir = Path(tmp_dir)
    mount_root = Path(mount_root)

    tmp_dir.mkdir(parents=True, exist_ok=True)
    raw_image = tmp_dir / "centaur-sd.img"
    # Root-owned, world-readable copy of the app made by the helper while the
    # image is mounted. The unprivileged copy below reads from here, not from the
    # mount: the SD app's engines/fonts/books dirs are commonly mode 0700 or owned
    # by another uid, so the service user cannot recurse into them off the
    # read-only mount and copytree fails with EPERM. Staging as root sidesteps
    # that without giving the copy step any privilege.
    staging = tmp_dir / "centaur-stage"
    report(ImportStage.DECOMPRESSING, "Decompressing image...")
    # An interrupted browser upload is the most likely reason an import fails at
    # all, and it lands here as a gzip error. zlib.error covers a corrupt deflate
    # stream, EOFError a truncated one, and OSError both BadGzipFile and a full
    # disk -- all the same step to the user, all distinct in the log.
    with _step(
        "Decompress uploaded image",
        DECOMPRESS_FAILED_MSG,
        errors=(OSError, EOFError, zlib.error),
        free_space_dir=tmp_dir,
    ):
        decompress(image_path, raw_image)

    data_image = tmp_dir / "centaur-data.img"
    settings_staging = tmp_dir / "centaur-settings-stage"
    data_settings: dict[str, bytes] = {}
    try:
        # Older uploads are a bare ext4; current captures are a tar of root+data
        # gzip members. Split before the first mount so the helper always sees
        # one ext4 image.
        with _step(
            "Unpack uploaded image",
            DECOMPRESS_FAILED_MSG,
            errors=(OSError, EOFError, zlib.error, tarfile.TarError),
            free_space_dir=tmp_dir,
        ):
            root_image, data_member = _split_uploaded_image(raw_image, tmp_dir)
        # The helper pins its own read-only mountpoint (its security boundary),
        # so it takes only the image: `mount <image>`. ``mount_root`` here must
        # equal the helper's fixed MNT (both default to TMP_DIR/centaur-mnt); it
        # is where this process reads the mounted tree from, not an argument to
        # the helper. Passing it to the helper pushes its token count past the
        # `$# -eq 2` check and the mount silently fails.
        report(ImportStage.MOUNTING, "Mounting SD image...")
        _run_helper(runner, "mount", str(root_image))
        try:
            # Detection/validation only need to *see* the centaur file and stat
            # engines/fonts (search on the parent), which the service user can do
            # off the mount; reading *into* the restricted dirs is what needs root.
            report(ImportStage.VALIDATING, "Validating Centaur files...")
            app_dir = detect_app_dir(mount_root)
            if app_dir is None:
                # Records that the image really was searched and really was
                # empty, which is what separates a wrongly-imaged SD card (the
                # boot partition captured instead of the root one) from a bug in
                # detection. The user-facing message below stays path-free.
                log_import_event(
                    f"No Centaur program found anywhere under {mount_root}",
                    level="error",
                )
                raise CentaurImportError(
                    "Could not find the Centaur software in the uploaded image "
                    "(no 'centaur' program next to 'engines' and 'fonts')."
                )
            validation = validate_app_dir(app_dir)
            if not validation.ok:
                log_import_event(
                    f"Centaur app at {app_dir} is missing: " + ", ".join(validation.missing),
                    level="error",
                )
                raise CentaurImportError(
                    "The uploaded image is missing required Centaur files: "
                    + ", ".join(validation.missing)
                )
            report(ImportStage.STAGING, "Reading image contents...")
            _run_helper(runner, "stage", str(app_dir), str(staging))
        finally:
            # umount takes no argument -- the helper unmounts its fixed MNT.
            _run_helper(runner, "umount")

        # Official DGT stores settings/epaper.info on the smaller data partition.
        # The helper has one mountpoint, so this is a second mount after the app
        # tree has been staged. A root-only (legacy) upload has no data member.
        if data_member is not None:
            data_settings = _read_settings_partition(
                runner, data_member, data_image, mount_root, settings_staging
            )

        # The mount is released; the staged copy is service-readable. Apply the
        # cruft-stripping / shim-preserving copy from staging into the install dir.
        report(ImportStage.INSTALLING_FILES, "Installing Centaur software...")
        # This writes a full copy of the app after a ~2 GB decompression, so a
        # small card runs out of room here; shutil.Error carries copytree's
        # per-file failures, which a bare OSError clause would miss.
        with _step(
            "Install Centaur files",
            COPY_FAILED_MSG,
            errors=(OSError, shutil.Error),
            free_space_dir=dest.parent,
        ):
            _install_app_dir(staging, dest, copytree)
            # Fill gaps only: a live dest/settings from a previous install wins
            # over the data-partition copy of the same name.
            _restore_snapshot(dest / "settings", data_settings, overwrite=False)
    finally:
        if raw_image.exists():
            raw_image.unlink()
        root_extracted = tmp_dir / "centaur-root.img"
        if root_extracted.exists() and root_extracted != raw_image:
            root_extracted.unlink()
        if data_image.exists():
            data_image.unlink()
        bundle_dir = tmp_dir / "centaur-bundle"
        if bundle_dir.exists():
            shutil.rmtree(bundle_dir, ignore_errors=True)
        if settings_staging.exists():
            shutil.rmtree(settings_staging, ignore_errors=True)
        if staging.exists():
            shutil.rmtree(staging, ignore_errors=True)

    with _step("Set executable permissions", EXEC_BITS_FAILED_MSG):
        _apply_exec_bits(dest)
    # The imported binary is a 32-bit armhf ELF; on a 64-bit host it cannot exec,
    # and its display shim cannot be built, until the armhf runtime and cross
    # toolchain are installed. Do it now, having just confirmed and made the binary
    # executable. Required, not optional: this raises and fails the import if the
    # support cannot be installed (Centaur would not run or would launch un-shimmed).
    # This is the long, otherwise-silent phase on a 64-bit host (apt), so it is
    # reported before the call; on a native armhf host it is a fast no-op.
    report(ImportStage.INSTALLING_ARMHF, "Installing 32-bit support...")
    ensure_runtime(runner)
    # Route Centaur's engine through the UC proxy (any UC engine + game recording).
    report(ImportStage.CONFIGURING, "Configuring engine proxy...")
    with _step("Install engine proxy hook", ENGINE_HOOK_FAILED_MSG):
        install_hook(dest / "engines")
    # Offer the image's own Stockfish as a UC engine. After the hook, which
    # replaces only engines/stockfish_pi, so engines/stockfish is the DGT binary.
    if (dest / "engines" / "stockfish").is_file() and not install_original_engine():
        log_import_event(ORIGINAL_ENGINE_NOT_ADDED_EVENT, level="warning")
    # A freshly imported tree has no settings/factory.info, so Centaur would boot
    # into the factory Test Screen. Seed the marker so the import yields a board
    # that boots straight to play (see ensure_factory_marker for the full why).
    report(ImportStage.FINALIZING, "Finalizing...")
    with _step("Create factory marker", FINALIZE_FAILED_MSG):
        ensure_factory_marker(dest)
    if needs_epaper_settings_recapture(dest):
        # Warn as incomplete settings -- not "cannot start" -- because some
        # launches still succeed without the file.
        log_import_event(EPAPER_SETTINGS_INCOMPLETE_EVENT, level="warning")
    file_count = sum(1 for p in dest.rglob("*") if p.is_file())
    # The completion record is the baseline a slow import is measured against and
    # the confirmation that the tree really was written; a failed import has no
    # such line, which is how the log distinguishes "never finished" from
    # "finished and something later broke".
    log_import_event(
        f"Original Centaur imported: {file_count} files installed in {dest}",
        duration_ms=int((time.monotonic() - started_at) * 1000),
    )
    return InstallResult(app_dir=str(app_dir), installed_path=str(dest), file_count=file_count)


def _install_dgt_stockfish() -> bool:
    """Add Original DGT Stockfish to the engine list; True once it is installed.

    A manager of its own, as the web install endpoint uses: install state
    lives on the instance, so sharing one would reset the progress, error and
    stop flag of an engine install the user has running.

    Imported here, not at module level: the engine manager pulls in the whole
    engine install stack, which the rest of the import does not need.
    """
    from universalchess.managers.engine_manager import EngineManager
    from universalchess.services.dgt_stockfish import DGT_STOCKFISH_ENGINE_NAME

    return EngineManager().install_engine(DGT_STOCKFISH_ENGINE_NAME)


def _install_app_dir(app_dir: Path, dest: Path, copytree: Callable) -> None:
    """Replace ``dest`` with a clean copy of ``app_dir``, preserving UC artifacts.

    The destination is wiped first so a re-import cannot leave stale files, but
    UC-built artifacts that are not on the SD (the display shim) and the live
    ``settings/`` tree (original DGT's ``epaper.info`` and calibration files)
    are carried across the wipe. Official DGT stores those settings on the
    data partition, which the app copy does not include; deleting them here
    would make Original Centaur raise SystemError Invalid epaper definition
    file on the next launch.
    """
    preserved = {}
    for name in _PRESERVE_ON_REINSTALL:
        existing = dest / name
        if existing.is_file():
            preserved[name] = existing.read_bytes()
    preserved_settings = _snapshot_dir(dest / "settings")

    if dest.exists():
        shutil.rmtree(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    copytree(app_dir, dest, ignore=ignore_cruft)

    for name, data in preserved.items():
        (dest / name).write_bytes(data)
    # Live settings win over whatever the new app tree carried (usually nothing).
    _restore_snapshot(dest / "settings", preserved_settings, overwrite=True)
