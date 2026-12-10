# Copyright (C) 2025-2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Engine Manager - Install and manage UCI chess engines.

Provides functionality to:
- List available engines with installation status
- Install engines from source (compile on device)
- Uninstall engines
- Check if engines are installed

Supported engines (15 total):

Top Tier (~3300+ ELO):
- stockfish: World's strongest, installed from system package
- berserk: Top-3 ranked, NNUE-based
- koivisto: Top-10, fast and aggressive
- ethereal: Top-15, clean codebase
- reckless: Rust NNUE engine, top CCC/TCEC finisher (AGPL-3.0)

Strong Tier (~2900-3200 ELO):
- fire: Optimized for modern CPUs
- laser: Fast tactical search
- demolito: Simple and efficient
- weiss: Clean, educational
- arasan: Veteran engine since 1994
- smallbrain: Compact NNUE engine

Specialty Engines:
- rodentIV: 50+ playing personalities
- ct800: Classic chess computer style
- maia: Human-like play (makes mistakes)
- zahak: Go-based, fast development
"""

import json
import os
import platform
import re
import shutil
import signal
import struct
import subprocess  # nosec B404  # subprocess use is intentional; individual calls are justified/suppressed below
import tarfile
import threading
import time
from collections import deque
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from queue import Empty, Queue

try:
    import requests

    HAS_REQUESTS = True
except ImportError:
    HAS_REQUESTS = False

try:
    from universalchess.board.logging import log
except ImportError:
    import logging

    log = logging.getLogger(__name__)

from universalchess.services import apt_recovery
from universalchess.services.apt_progress import AptPhase, AptProgressReader
from universalchess.services.apt_recovery import RecoveryOutcome
from universalchess.services.build_memory import build_memory
from universalchess.services.build_progress import (
    BuildCeiling,
    BuildProgress,
    BuildProgressTracker,
    BuildReportReader,
    ProcessInfo,
    ReportedBuildProgress,
    read_process_table,
)
from universalchess.services.dgt_stockfish import DGT_STOCKFISH_BINARY, DGT_STOCKFISH_ENGINE_NAME
from universalchess.services.download_progress import (
    DownloadProgress,
    DownloadProgressReader,
)
from universalchess.services.engine_install_record import (
    DEFAULT_REF,
    EngineInstallRecordStore,
)
from universalchess.services.engine_install_record import (
    STORE as INSTALL_RECORD_STORE,
)
from universalchess.services.engine_install_state import (
    STORE as INSTALL_STATE_STORE,
)
from universalchess.services.engine_install_state import (
    InstallStage,
)
from universalchess.services.event_log import log_event
from universalchess.services.github_tag_cache import (
    STORE as TAG_CACHE_STORE,
)
from universalchess.services.github_tag_cache import (
    GitHubTagCacheStore,
)
from universalchess.services.profile_labels import ProfileLabel
from universalchess.utils.holders import Lazy
from universalchess.utils.observers import notify_observers
from universalchess.utils.safe_path import safe_under_base
from universalchess.utils.signed_manifest import (
    CHECKSUMS_ASSET_NAME,
    CHECKSUMS_SIGNATURE_ASSET_NAME,
    SignatureVerifier,
    file_matches_signed_manifest,
    sqv_verifies,
)

# Engine installation directory
ENGINES_DIR = "/opt/universalchess/engines"
BUILD_TMP = "/opt/universalchess/tmp/engine_build"

# Trailing build-output lines retained for the failure message (stdout+stderr are
# merged, so the real error is in the tail regardless of which stream it used).
_BUILD_TAIL_LINES = 40


class InstallCancelled(Exception):
    """Raised when a running install is stopped at the user's request.

    Deliberately not a ``TimeoutExpired`` or a plain failure. A stop and a timeout
    both end a build early, but they mean opposite things to every layer above: a
    timeout is a failure whose partial tree is reclaimed and reported as an error,
    while a stop is a pause whose tree is preserved so the work can be resumed.
    Sharing an exception type would make them indistinguishable, and a stopped
    install would be reported to the user as a stalled build.
    """


# Minimum seconds between build-progress message updates. Throttled because each
# update persists install state to the SD-card-backed store and build output can
# be chatty on a slow board.
_BUILD_PROGRESS_THROTTLE_SECONDS = 2.0

# Environment variable that overrides compile parallelism (see _build_parallelism).
_BUILD_PARALLELISM_ENV = "UC_BUILD_PARALLELISM"

# Heuristic RAM budget (MB) per parallel compile job. A memory-heavy C/C++ source
# build (embedded NNUE nets, whole-program LTO) commonly wants ~0.5-1GB resident
# per job; sizing the divisor at 1GB keeps the peak working set within RAM on
# small boards so the compile stays CPU/IO-bound instead of thrashing swap. Kept
# in step with scripts/bluez-selfheal's BUILD_JOB_MB so both source-build paths
# bound parallelism the same way.
_BUILD_JOB_MB = 1024

# How long a build may go with no sign of life before it is killed. A build is
# stopped for lack of progress, not for taking time: hand-written per-engine
# budgets killed a healthy Rodent IV compile on a Pi Zero W (831s of work against a
# 600s budget), and no fixed figure can serve a catalog whose estimates were
# measured 0.46x to 1.73x off on that one board.
#
# Liveness is any of: a translation unit starting or finishing, a line of output,
# consumed CPU time, or bytes read/written (see services.build_progress). Measured
# across 21 minutes of compiling on that board, the longest stretch with no signal
# at all was 7.0s -- CT800's four-minute single unit keeps CPU climbing throughout,
# and Rodent IV's 13m31s near-silent build peaked at 3.1s. This window is a wide
# multiple of that, and it also covers a download: wget's dot progress emits a line
# per 50KB and prints "Retrying" while backing off.
BUILD_STALL_SECONDS = 120

# Absolute backstop, applied on top of stall detection. Needed for the one failure
# mode progress cannot distinguish from work: a compiler spinning in an infinite
# loop refreshes every liveness signal forever. Derived from the catalog estimate
# so it scales with the build (Maia's hour-long lc0 compile against Claudia's 83
# seconds) rather than being another hand-set number per engine.
BUILD_CEILING_HEADROOM = 4
MIN_BUILD_CEILING_SECONDS = 1800

# Dependency installs get their own limits, for the same reason builds stopped
# using a fixed budget: a Maia toolchain (clang, build-essential, libopenblas and
# the rest) is hundreds of megabytes to fetch and unpack on one slow ARMv6 core,
# and the old flat 300s killed that healthy work with "Command timed out".
#
# The stall window is wider than a build's because apt legitimately goes quiet in
# ways a compiler does not: the helper waits up to 120s for a held dpkg lock
# before it starts, and a slow mirror can leave a fetch idle between packages.
DEPS_STALL_SECONDS = 300
# Backstop only; stall detection is what ends a wedged install. Sized so a large
# toolchain over a slow link finishes well inside it.
DEPS_CEILING_SECONDS = 5400

_BYTES_PER_MB = 1024 * 1024

# Verb that opens a live install message, per stage the message can belong to. Both
# byte-driven stages read as "Downloading" to the user; they differ only in which
# band they drive, which is not something a message should expose.
_STAGE_VERBS = {
    InstallStage.BUILDING: "Building",
    InstallStage.DOWNLOADING: "Downloading",
    InstallStage.FETCHING_NETS: "Downloading",
}


def _best_outlook(
    observed: BuildProgress,
    reported: ReportedBuildProgress | None,
) -> tuple[float | None, int | None]:
    """Pick the reading to judge the build's remaining work by.

    A build reporting its own unit counts is preferred over process observation
    because it is exact where observation is inferential -- and for a toolchain
    that cannot be watched per unit (Maia's ninja+clang) it is the only reading
    there is. Falls back to observation, which is all most engines offer.
    """
    if reported is not None and reported.fraction is not None:
        return reported.fraction, reported.eta_seconds
    return observed.fraction, observed.eta_seconds


def build_ceiling_seconds(engine: "EngineDefinition") -> int:
    """Absolute wall-clock limit for one engine's build, as a runaway backstop.

    Deliberately generous: it must never be the thing that ends a build which is
    still making progress, because that is the bug this replaces. The floor keeps a
    missing or understated estimate from producing a budget too small to finish in,
    so an inaccurate catalog entry costs extra patience rather than a failed install.
    """
    estimate_seconds = max(0, engine.estimated_install_minutes) * 60
    return max(MIN_BUILD_CEILING_SECONDS, estimate_seconds * BUILD_CEILING_HEADROOM)


def _mem_total_mb() -> int | None:
    """Total system RAM in MB, or None where it cannot be read.

    Reads ``/proc/meminfo`` (Linux-only). Returns None on platforms without it
    (e.g. the macOS dev box), where callers skip the RAM bound and fall back to
    the CPU count -- so local runs and CI behave exactly as before while real
    boards get the memory-aware bound.
    """
    try:
        with open("/proc/meminfo", encoding="utf-8") as fh:
            for line in fh:
                if line.startswith("MemTotal:"):
                    return int(line.split()[1]) // 1024
    except (OSError, ValueError, IndexError):
        return None
    return None


def _build_parallelism() -> int:
    """Number of parallel compile jobs for source builds.

    Parallelism is centralized here instead of being hard-coded per engine: the
    value is injected into every build command's environment (see _build_env), so
    each catalog entry no longer carries its own ``-jN``. This is the single knob
    for trading build speed against memory pressure. It is overridable via the
    :data:`_BUILD_PARALLELISM_ENV` environment variable so the optimum can be
    measured on a board without a code change.

    The default is bounded by BOTH the CPU count and available RAM
    (``min(cpu_count, RAM_MB / _BUILD_JOB_MB)``). Defaulting to the raw CPU count
    on a ~415MB, 4-core Pi Zero 2 W meant ``-j4`` compiles that overshoot RAM and
    thrash swap for tens of minutes; the temporary build-memory swap lets such a
    build *complete* but does not make it efficient. Flooring the job count to
    what RAM can hold keeps the build CPU/IO-bound. Where RAM is unreadable
    (non-Linux dev/CI) the bound is skipped and the default is the CPU count,
    preserving prior behaviour there.
    """
    override = os.environ.get(_BUILD_PARALLELISM_ENV)
    if override:
        try:
            n = int(override)
        except ValueError:
            log.warning("Ignoring invalid %s=%r", _BUILD_PARALLELISM_ENV, override)
        else:
            if n >= 1:
                return n
            log.warning("Ignoring %s=%r (must be >= 1)", _BUILD_PARALLELISM_ENV, override)
    cores = os.cpu_count() or 1
    mem_mb = _mem_total_mb()
    if mem_mb is None:
        return cores
    by_mem = max(1, mem_mb // _BUILD_JOB_MB)
    return min(cores, by_mem)


def _build_env(parallelism: int | None = None) -> dict:
    """Environment for a build subprocess with centralized compile parallelism.

    Sets ``MAKEFLAGS=-jN`` (make reads -j from the environment) and
    ``GOFLAGS=-p=N`` (go applies -p=N to its compile concurrency) so make- and
    go-based builds share one parallelism value. Because an explicit ``-j`` on a
    command line overrides ``MAKEFLAGS``, the per-engine ``-jN`` flags are removed
    from the catalog -- the env is now the single source of truth.
    """
    n = parallelism if parallelism is not None else _build_parallelism()
    env = dict(os.environ)
    env["MAKEFLAGS"] = f"-j{n}"
    env["GOFLAGS"] = f"-p={n}"
    # Cargo ignores MAKEFLAGS, so a make recipe that shells out to cargo (Reckless)
    # would otherwise let cargo default to one codegen job per core -- on a 512MB
    # armhf board that OOMs the fat-LTO build. CARGO_BUILD_JOBS ties cargo to the
    # same single parallelism knob as make and go.
    env["CARGO_BUILD_JOBS"] = str(n)
    return env


# Directory of the installed universalchess package, and its bundled scripts.
# engine_manager.py lives at <pkg>/managers/engine_manager.py, so two parents
# reach <pkg>: /opt/universalchess on a board (the .deb and deploy-to-pi.sh both
# flatten src/universalchess into it) and src/universalchess in a dev checkout.
# Runtime build helpers ship under <pkg>/scripts/, so referencing them this way
# resolves in both layouts. A repo-root path (four parents) does NOT exist on a
# board -- it overshoots to "/", which is what produced the
# "sudo //scripts/engines/build-maia.sh: command not found" install failure.
SCRIPTS_DIR = Path(__file__).resolve().parent.parent / "scripts"

# Pinned root helper that installs an engine's apt dependencies. The postinst
# grants passwordless sudo to this one path; apt itself is deliberately NOT
# granted, because `apt-get install` accepts any package and so is equivalent to
# unrestricted root. The helper enforces an allow-list of the packages this
# catalog declares.
ENGINE_DEPS_HELPER = SCRIPTS_DIR / "uc-engine-deps"

# GitHub release URL for pre-built engine binaries.
GITHUB_REPO = "adrian-dybwad/Universal-Chess"
# List endpoint (newest-first), NOT /releases/latest: the latter ignores
# prereleases and 404s when only nightly prereleases exist, which is the current
# state of this repo. Scanning the list lets prebuilt binaries attached to ANY
# release (nightly prerelease or full) be found.
GITHUB_RELEASES_URL = f"https://api.github.com/repos/{GITHUB_REPO}/releases"
PREBUILT_ARCHIVE_NAME_TEMPLATE = "engines-{arch}.tar.gz"  # arm64 or armhf
# Each prebuilt engine's license texts and the address of the source it was
# built from, under <arch>/ in the archive and under the engines directory on the
# board. Conveying a binary requires its notices to go with it, and the GPL's
# section 6(d) directions to its source, so a prebuilt without them is refused.
ENGINE_NOTICES_DIRNAME = "licenses"
# The notices file naming that source, as JSON with a "source_url" string.
PREBUILT_SOURCE_MANIFEST = "source.json"


def read_source_url(notices_dir: Path) -> str | None:
    """Return the https address of the source ``notices_dir``'s engine was built from.

    None when the directory, its manifest, or an https ``source_url`` in it is
    missing. Only https is accepted: the address is shown as a link, and a
    manifest naming another scheme is not a source a browser should be sent to.
    """
    try:
        manifest = json.loads((notices_dir / PREBUILT_SOURCE_MANIFEST).read_text())
    except (OSError, json.JSONDecodeError):
        return None
    source_url = manifest.get("source_url") if isinstance(manifest, dict) else None
    if isinstance(source_url, str) and source_url.startswith("https://"):
        return source_url
    return None


# What each dependency phase is doing, for the gap between a phase starting and
# apt's first measurement of it.
_DEPS_PHASE_TEXT = {
    AptPhase.UPDATING_INDEX: "refreshing package lists",
    AptPhase.INSTALLING: "installing packages",
}


def _describe_remaining(eta_seconds: int | None) -> str:
    """Trailing " - about Xm left", or nothing before there is a rate to project.

    Says nothing rather than guessing: an install has no remaining time until the
    build has finished enough units to measure a pace, and a fabricated number is
    what the catalog estimate already was.
    """
    if eta_seconds is None:
        return ""
    return f" - about {_format_duration(eta_seconds)} left"


def _format_duration(seconds: float | None) -> str:
    """Render an elapsed time compactly, or say it is not known."""
    if seconds is None:
        return "just started"
    if seconds < 60:
        return f"{int(seconds)}s"
    return f"{int(seconds) // 60}m{int(seconds) % 60:02d}s"


def _describe_download(display_name: str, progress: "DownloadProgress") -> str:
    """Render a download reading as a line that says what is happening right now.

    Says which file of how many, what it is called, and how far the whole transfer
    has got in both percent and megabytes. A bare percentage is not enough for a
    multi-file fetch: Maia pulls ten nets, so without the file position the bar
    appears to restart on each one with nothing to show progress is being made.
    """
    where = f"Downloading {display_name}"
    if progress.file_index and progress.file_total:
        where = f"{where}: file {progress.file_index} of {progress.file_total}"
        if progress.file_name:
            where = f"{where} ({progress.file_name})"
    else:
        where = f"{where}:"

    # No current byte counters means the file either has not announced its size yet
    # or has just finished and been banked. Those look identical here but must not
    # read alike: calling a completed download "starting" contradicts what happened.
    if not progress.file_bytes_total:
        finished = progress.file_index and progress.files_completed >= progress.file_index
        return f"{where} - {'done' if finished else 'starting'}"

    # The percentage describes THIS file, matching the megabytes beside it. The
    # overall figure drives the bar instead; putting it here would contradict the
    # file it is attached to from the second file onwards.
    done_mb = progress.file_bytes_done / _BYTES_PER_MB
    total_mb = progress.file_bytes_total / _BYTES_PER_MB
    percent = (progress.file_fraction or 0.0) * 100
    return f"{where} {percent:.0f}% - {done_mb:.1f} of {total_mb:.1f} MB"


def engine_deps_command(packages: list[str]) -> list[str]:
    """argv that installs ``packages`` through the pinned root helper.

    ``-n`` is required, not cosmetic: the web service has no controlling
    terminal, so an interactive sudo cannot read a password and fails with
    "sudo: a terminal is required to read the password" instead of a usable
    error. With ``-n`` a missing grant fails immediately and is reported as
    such. Matches the convention used for every other privileged call in this
    codebase (see ``connectivity.bluetooth`` and ``services.update_service``).
    """
    return ["sudo", "-n", str(ENGINE_DEPS_HELPER), *packages]


def cpu_has_neon(machine: str, features: str) -> bool:
    """Whether this CPU offers ARM NEON, or has no need of it.

    A capability the architecture token cannot carry. 'armhf' is a Debian port
    name covering every 32-bit hard-float ARM, so a Pi Zero W (ARMv6, VFP only)
    and a Pi 2 (ARMv7, NEON) are the same token -- which is how a NEON-dependent
    engine came to be offered on a board whose CPU has no NEON unit at all.

    ``features`` is the ``Features`` line of /proc/cpuinfo. AArch64 spells the
    same unit 'asimd'. Non-ARM hosts return True: they are not short of anything,
    because an engine reaching this check compiles its x86 SIMD path there.
    """
    if not machine.startswith(("arm", "aarch")):
        return True
    if machine in ("aarch64", "arm64"):
        # Advanced SIMD is part of every ARMv8-A profile this project runs on.
        return True
    tokens = features.split()
    return "neon" in tokens or "asimd" in tokens


def _cpuinfo_features() -> str:
    """The CPU's ``Features`` line from /proc/cpuinfo, or empty where unreadable.

    Empty is only ever read on a non-ARM host (where :func:`cpu_has_neon` ignores
    it) or a kernel that does not publish the line, so it cannot silently turn a
    NEON-capable board into one that looks incapable.
    """
    try:
        with open("/proc/cpuinfo", encoding="utf-8") as fh:
            for line in fh:
                if line.startswith("Features"):
                    return line.split(":", 1)[1].strip()
    except (OSError, IndexError):
        return ""
    return ""


def host_has_neon() -> bool:
    """Whether the running host offers ARM NEON (see :func:`cpu_has_neon`)."""
    return cpu_has_neon(platform.machine().lower(), _cpuinfo_features())


# Pointer width of a 64-bit userland, in bits.
USERLAND_64_BITS = 64


def arch_for_host(machine: str, userland_bits: int) -> str:
    """Architecture token, 'arm64' or 'armhf', for the binaries this host runs.

    ``machine`` is the kernel's ``uname -m``; ``userland_bits`` is the pointer
    width of the running userland. The token names the binaries that can run,
    which is the userland's: Raspberry Pi OS 32-bit on a Pi 4 boots a 64-bit
    kernel by default, so the machine reads 'aarch64' while every library is
    armhf, and an arm64 binary cannot load there.

    Deliberately coarse: it names the binary target, which is what a prebuilt
    archive is published under. A CPU capability that varies inside one token
    (NEON, absent on ARMv6 and present on ARMv7) is reported by
    :func:`host_has_neon` instead of by splitting this vocabulary.
    """
    machine = machine.lower()
    if machine in ("aarch64", "arm64"):
        return "arm64" if userland_bits == USERLAND_64_BITS else "armhf"
    if machine in ("armv7l", "armv6l", "arm"):
        return "armhf"
    # Fallback - infer width from the machine string.
    return "arm64" if "64" in machine else "armhf"


def get_current_arch() -> str:
    """Architecture token for the running host: 'arm64' or 'armhf'.

    Centralizes the mapping so prebuilt selection, the install-time support
    check, and the catalog API all classify the device the same way. The
    userland width is this interpreter's pointer size, which is the width of
    the OS the engines run under (see :func:`arch_for_host`).
    """
    return arch_for_host(platform.machine(), struct.calcsize("P") * 8)


# CPUs, by ``uname -m``, that run the published prebuilts. The armhf archive is
# built for a Cortex-A7 (ARMv7 with NEON) and the arm64 one for a Cortex-A53, the
# oldest cores in the Pis this project supports. armv8l is an ARMv8 CPU under a
# 32-bit kernel. ARMv6 (the Pi Zero W and Pi 1) is left out: it shares the armhf
# token but cannot execute ARMv7 instructions.
PREBUILT_CPUS = frozenset({"aarch64", "arm64", "armv7l", "armv8l"})


def prebuilt_runs_on_cpu(machine: str) -> bool:
    """Whether a CPU reporting ``machine`` can run the published prebuilts."""
    return machine.lower() in PREBUILT_CPUS


@dataclass(frozen=True)
class PrebuiltRelease:
    """Download URLs of an engine archive and of the signed manifest published beside it."""

    archive_url: str
    checksums_url: str
    signature_url: str


def find_prebuilt_release(releases: list, archive_name: str) -> PrebuiltRelease | None:
    """Return the newest release that carries ``archive_name`` with a signed manifest.

    Takes the parsed GitHub ``/releases`` list (already newest-first) so the
    selection logic is pure and unit-testable without network access. A
    release carrying the archive without SHA256SUMS.txt and its signature is
    passed over: nothing could vouch for its binaries, and an older signed
    release can. The three URLs always come from the same release, since only
    that release's manifest lists its archive's digest.

    Args:
        releases: Parsed JSON list from the GitHub releases endpoint.
        archive_name: Exact asset name to match (e.g. 'engines-arm64.tar.gz').

    """
    wanted = (archive_name, CHECKSUMS_ASSET_NAME, CHECKSUMS_SIGNATURE_ASSET_NAME)
    for release in releases:
        urls = {
            asset.get("name"): asset.get("browser_download_url")
            for asset in release.get("assets", [])
        }
        if all(urls.get(name) for name in wanted):
            return PrebuiltRelease(*(urls[name] for name in wanted))
    return None


@dataclass(frozen=True)
class RequiredNet:
    """A companion neural-net file an engine needs before it can actually play.

    Some engines install only an executable from the catalog and are useless
    until a weights file sits beside it -- Maia's lc0 refuses to search with no
    network loaded. This captures, in ONE place, everything the app needs to know
    about that requirement:

    - ``option_name``: the UCI option that selects the net (e.g. ``WeightsFile``).
      Drives the profile editor's net picker (see :mod:`services.uci_schema`).
    - ``subdir``: where nets live, relative to the engines root
      (``engines_dir``), e.g. ``maia/maia_weights``.
    - ``glob``: the net filename pattern, e.g. ``*.pb.gz``.
    - ``expected_files``: the full set of net filenames the engine ships with,
      e.g. every Maia ELO net. Empty means "unknown/unbounded" -- then only
      "at least one net" usability is checked. When populated it is the basis for
      the OPTIONAL top-up: the difference between "usable (>=1 net present)" and
      "complete (every expected net present)". A best-effort download that skips
      one flaky net leaves a usable-but-incomplete install; ``expected_files``
      is what lets the app name and re-fetch just the stragglers.

    Consumed by :meth:`EngineManager.has_required_nets` / ``needs_repair`` (is a
    usable net present on disk?), :meth:`EngineManager.missing_nets` (which
    expected nets are absent), AND by :mod:`services.uci_schema` (build the
    picker), so they can never disagree about where an engine's nets live or what
    the full set is -- the drift that made a weightless Maia look installed yet
    offer no nets.
    """

    option_name: str
    subdir: str
    glob: str
    expected_files: frozenset[str] = frozenset()


# Rating floors for the groups the engine list is presented in. The web publishes
# these numbers in its group headings ("Top Tier Engines (3300+ ELO)", "Strong
# Engines (2900-3200 ELO)"), so they are the user-facing definition of a tier, not
# an internal convenience.
#
# The grouping used to be a pair of hardcoded engine-name arrays in the web app.
# Anything absent from them fell through to Specialty, which is how Reckless --
# the strongest engine here -- came to be listed among the novelty engines. Tier
# is derived from these floors instead so that adding an engine cannot misfile it.
TOP_TIER_MIN_ELO = 3300
STRONG_TIER_MIN_ELO = 2900


@dataclass
class EngineDefinition:
    """Definition of a chess engine that can be installed."""

    name: str  # Engine name (used as executable name)
    display_name: str  # Human-readable name for UI
    summary: str  # Short summary for list display (~20 chars)
    description: str  # Full description for detail view
    repo_url: str | None  # Git repository URL (None for system package or bundled)
    build_commands: list[str]  # Commands to build after cloning
    binary_path: str  # Path to binary after build (relative to repo)
    is_system_package: bool  # True if installed via apt
    package_name: str | None  # apt package name (if system package)
    extra_files: list[str]  # Additional files/dirs to copy (relative to repo)
    dependencies: list[str]  # apt packages needed to build
    can_uninstall: bool = True  # Whether engine can be uninstalled
    # Bundled engine: not compiled and not an apt package. It ships with the
    # application as a Python UCI wrapper (see services.derived_engines) that
    # drives an already-installed engine; "installing" it just writes its
    # executable launcher shim into the engines dir (instant, offline, all
    # architectures). Mutually exclusive with is_system_package and with having
    # a repo_url (there is nothing to fetch or build).
    is_bundled: bool = False
    # Absolute path of a binary another install provides (Original DGT
    # Stockfish, from the Original Centaur import). Installing links
    # engines/<name> to it; nothing is fetched, built or copied, and uninstall
    # removes only the link. None for every engine that installs its own binary.
    imported_binary_path: str | None = None
    # The binary is 32-bit ARM, so on a 64-bit board installing first runs the
    # Centaur import's armhf runtime helper (a no-op where it is not needed).
    needs_armhf_runtime: bool = False
    clone_with_submodules: bool = False  # Use --recurse-submodules when cloning
    # Git tag/branch/commit to build. None tracks the repo's default branch (master).
    # Pin a specific release tag when the default branch is a moving target whose
    # build can regress between installs -- e.g. Arasan is pinned to a tagged release
    # because its master NEON path has regressed, so an unpinned clone would
    # intermittently fail to compile depending on when the user happens to install.
    git_ref: str | None = None
    # Drives the install-time shown in the UI, and (via build_ceiling_seconds) the
    # runaway backstop. It is NOT a budget the build must finish inside: a build is
    # killed only when it stops making progress. Per-engine build timeouts used to
    # live here and were removed -- thirteen independently guessed numbers are what
    # killed a working Rodent IV compile on a Pi Zero W at 95%.
    estimated_install_minutes: int = 5  # Estimated install time in minutes for UI
    has_prebuilt: bool = False  # True if pre-built binary available from releases
    # Architectures (as returned by `_get_arch`: 'arm64' / 'armhf') this engine can
    # be installed on. None means "no architecture restriction" (the common case).
    # A non-empty set restricts to those arches -- e.g. Berserk requires `__int128`
    # and AArch64-only NEON intrinsics, so it is 64-bit-only ({'arm64'}) and listing
    # it on 32-bit ARM produces a confusing build failure. An empty set means the
    # engine builds on no architecture this project targets (e.g. Koivisto is
    # x86-SIMD only with a broken upstream ARM NEON path).
    supported_archs: frozenset[str] | None = None
    # Set when the engine has no buildable configuration without ARM NEON. This
    # cannot be expressed through supported_archs, because the 'armhf' token
    # covers both NEON-less ARMv6 (Pi Zero W) and NEON-capable ARMv7 (Pi 2/3,
    # Zero 2 W) -- and gating the whole token would drop hardware that works.
    # Checked against the CPU itself (see host_has_neon).
    requires_neon: bool = False
    # Companion net this engine needs before it can play (see RequiredNet). None
    # for ordinary single-binary engines (nothing to require). When set (Maia),
    # the binary being present is NOT sufficient -- at least one matching net must
    # exist on disk for the engine to be usable/available; otherwise it is
    # "installed but needs repair". Kept as catalog metadata so has_required_nets
    # and the uci_schema net picker share one definition of the net location.
    required_net: RequiredNet | None = None
    # Commands to fetch/restore a net-backed engine's missing companion files in
    # place, WITHOUT a full rebuild (for Maia, build-maia.sh --weights-only).
    # Empty for engines that cannot be repaired in place (the fresh-install path
    # is used instead). Runs through the same command runner and progress
    # plumbing as a source build (see EngineManager.repair_engine).
    repair_commands: list[str] = field(default_factory=list)
    # Page describing the engine for the "learn more" link on its card, for engines
    # whose project page is not their repository. Leave None to use ``repo_url``
    # (the usual case -- see documentation_url); set it for an engine installed
    # without a git clone (a system package, a downloaded net-backed engine).
    info_url: str | None = None
    # Approximate playing strength, the same figure the engine's ``summary``
    # quotes to the user. None for an engine chosen for how it plays rather than
    # how well -- the human-like and novelty engines -- where a rating would mean
    # nothing. Drives ``tier``.
    elo: int | None = None
    # Which of the engine's options compose a profile's display label (see
    # ProfileLabel). None derives the label from the axes the probe exposes, which
    # is right for every engine whose file-backed option is its strength selector.
    # Declare it only where the probe cannot tell: an engine that selects strength
    # through a combo (Rodent's playing styles) exposes no axis the derived keys
    # recognise, and an engine advertising several file-backed options gives no way
    # to know which of them is the strength axis, so the picker would label
    # profiles by the opening book they use. One declaration, read by the label
    # projection and by seeding, so those cannot disagree.
    profile_label: ProfileLabel | None = None
    # SPDX identifier of the license the engine is under, as its upstream
    # repository states it (Claudia's in its source headers); the bundled
    # engines are this project's own, GPL-3.0. Shown on the engine card.
    license_id: str = ""

    @property
    def tier(self) -> str:
        """Which group the engine list presents this engine in.

        Derived from ``elo`` and the published rating floors rather than assigned
        per engine, so an engine cannot be listed under a heading its own rating
        contradicts, and a newly added engine cannot land in a group by default.

        An unrated engine is "specialty": that group is the one defined by
        character rather than strength, so it is where an engine with no
        meaningful rating belongs.
        """
        if self.elo is None:
            return "specialty"
        if self.elo >= TOP_TIER_MIN_ELO:
            return "top"
        if self.elo >= STRONG_TIER_MIN_ELO:
            return "strong"
        return "specialty"


def catalog_engines_by_strength() -> list[tuple[str, "EngineDefinition"]]:
    """Return ``(name, definition)`` pairs in the order the engine list shows them.

    Strongest first, with the unrated engines last and ties broken by name so the
    order is stable across calls.

    The order is part of what the list tells the reader -- it is read to answer
    "which engine should I install?" -- so it is decided here rather than left to
    the order the definitions happen to occupy in this file. That order groups by
    build cost and provenance as much as by strength, which put Reckless, rated
    above every other engine, below four weaker ones in its own group.

    Because tiers are rating bands, sorting the whole catalog by rating also
    orders each tier correctly; a caller that groups afterwards keeps this order
    within every group.
    """
    return sorted(
        ENGINES.items(),
        key=lambda item: (
            item[1].elo is None,  # unrated last
            -(item[1].elo or 0),  # then strongest first
            item[1].display_name,  # stable tie-break
        ),
    )


# Clone-URL suffix that must come off before a repository URL can be opened as a
# page: GitHub serves ".../project.git" as a git endpoint, not a project page.
_GIT_URL_SUFFIX = ".git"


def documentation_url(engine: "EngineDefinition") -> str | None:
    """Return the page describing ``engine``, or None when it has none.

    Backs the "learn more" link on the web engine card. The repository is the
    engine's documentation for the source-built catalog entries, so the link is
    derived from ``repo_url`` (with the ``.git`` clone suffix removed) instead of
    duplicating a URL per engine -- a new catalog engine is then linked by the same
    field the installer already clones from, and the two cannot drift apart. An
    engine whose page is elsewhere pins ``info_url``, which wins.

    Only https URLs qualify: the result becomes an anchor href, and a repository
    reached over ssh or a local path is not a page a browser can open.
    """
    if engine.info_url:
        return engine.info_url
    repo_url = engine.repo_url or ""
    if not repo_url.startswith("https://"):
        return None
    if repo_url.endswith(_GIT_URL_SUFFIX):
        return repo_url[: -len(_GIT_URL_SUFFIX)]
    return repo_url


def engine_supports_arch(engine: "EngineDefinition", arch: str) -> bool:
    """Whether ``engine`` can be installed on the given architecture.

    ``supported_archs is None`` means unrestricted (supported everywhere).

    Args:
        engine: The engine definition to check.
        arch: Architecture token as produced by ``EngineManager._get_arch``
            ('arm64' or 'armhf').

    """
    return engine.supported_archs is None or arch in engine.supported_archs


# Install errors for an imported engine. Both name a remedy reachable from the
# engine list; the import's own armhf message says to retry the import.
ARMHF_RUNTIME_FAILED_MSG = (
    "Could not install the 32-bit support Original DGT Stockfish needs on this "
    "board. In Settings > System, use Check for OS updates, then install it again."
)
IMPORTED_ENGINE_DOES_NOT_START_MSG = (
    "{display_name} does not start on this board ({reason}). Re-import Original "
    "Centaur, then install it again."
)


def _provision_armhf_runtime() -> bool:
    """Run the Centaur import's armhf runtime helper; True once the runtime is in place.

    The helper's failure is already written to the event log, with apt's
    output, before it raises; the caller only needs the outcome. Imported here
    because the import package depends on this module.
    """
    from universalchess.services.centaur_import.installer import (
        CentaurImportError,
        ensure_armhf_support,
    )

    try:
        ensure_armhf_support()
    except CentaurImportError:
        return False
    return True


def _probe_engine(engine_path: str) -> list[object]:
    """Launch the engine at ``engine_path`` and return its UCI options.

    Imported here because ``uci_schema`` depends on this module.
    """
    from universalchess.services import uci_schema

    return uci_schema.probe_options(engine_path)


def arch_unsupported_reason(
    engine: "EngineDefinition",
    arch: str,
    *,
    has_neon: bool = True,
) -> str | None:
    """Human-readable reason an engine cannot be installed here, else None.

    Returned when the engine declares ``supported_archs`` and ``arch`` is not in
    it. Surfaced to the UI and used as the install failure message so the user
    sees an honest "not supported on this device" notice instead of a downstream
    compiler error (e.g. clang/`__int128`).

    ``has_neon`` reports whether the CPU offers ARM NEON, which the architecture
    token cannot express: 'armhf' covers both a Pi Zero W without it and a Pi 2
    with it. It defaults to "present" so a caller that has no way to probe the
    CPU keeps the architecture-only behaviour; the callers that gate real
    installs pass :func:`host_has_neon`.
    """
    if engine.requires_neon and not has_neon:
        # Naming the architecture here would mislead: other boards reporting this
        # same token do run the engine. The missing hardware is the actual reason.
        return (
            f"{engine.display_name} needs ARM NEON, which this device's CPU "
            f"does not have; it cannot be installed on this device."
        )
    if engine_supports_arch(engine, arch):
        return None
    # Empty set: the engine builds on no architecture this project targets
    # (e.g. Koivisto's NNUE is x86-SIMD only; its upstream ARM NEON path is
    # incomplete and fails to compile on both armv7l and aarch64). Listing the
    # supported arches would render "Supported: ." here, so use a dedicated
    # message instead of the architecture-mismatch wording.
    if not engine.supported_archs:
        return (
            f"{engine.display_name} has no working ARM build (it requires "
            f"x86 SIMD); it cannot be installed on this device."
        )
    supported = ", ".join(sorted(engine.supported_archs))
    return (
        f"{engine.display_name} is not supported on this device's "
        f"architecture ({arch}). Supported: {supported}."
    )


# ---------------------------------------------------------------------------
# Ref selection helpers (pure)
#
# Source-built engines may be installed from a user-chosen git ref (tag/branch)
# so a newer-than-pinned release can be tried from the UI. These small pure
# functions decide which ref to build/record and whether the prebuilt archive
# (built only from the canonical ref) may satisfy a request. Kept free of I/O so
# the install flow's branching is unit-testable without compiling or networking.
# ---------------------------------------------------------------------------


def canonical_ref(engine: "EngineDefinition") -> str:
    """The ref the prebuilt archive represents and an unspecified install builds.

    For a pinned engine that is its catalog ``git_ref``; for an unpinned engine it
    is the default-branch sentinel :data:`DEFAULT_REF` (an unpinned clone, which is
    exactly what CI builds the prebuilt from).
    """
    return engine.git_ref or DEFAULT_REF


def resolve_requested_ref(engine: "EngineDefinition", requested: str | None) -> str:
    """Resolve a requested ref to the concrete label to build and record.

    ``None`` (no selection / legacy client) resolves to the canonical ref so
    behavior is unchanged; an explicit ref (a tag, a branch, or
    :data:`DEFAULT_REF`) is used verbatim.
    """
    if requested is None:
        return canonical_ref(engine)
    return requested


def prebuilt_allowed_for_ref(engine: "EngineDefinition", requested: str | None) -> bool:
    """Whether the prebuilt archive may satisfy ``requested``.

    The prebuilt is built solely from the canonical ref, so it may only serve an
    unspecified request or one that resolves to the canonical ref. Any other ref
    must build from source, or the install would ship the canonical binary while
    claiming a different version.
    """
    return requested is None or requested == canonical_ref(engine)


def git_ref_for_label(label: str) -> str | None:
    """Map a recorded/selected ref label to a value for ``git clone --branch``.

    :data:`DEFAULT_REF` maps to ``None`` (omit ``--branch`` -> clone the default
    branch); any other label is a real tag/branch passed through unchanged.
    """
    return None if label == DEFAULT_REF else label


def parse_github_repo(repo_url: str | None) -> tuple | None:
    """Return ``(owner, repo)`` for a GitHub HTTPS URL, else None.

    Only github.com HTTPS URLs are supported (the only host whose tag API the refs
    endpoint queries). A non-GitHub host, a None/empty URL, or a malformed path
    yields None so callers degrade gracefully instead of crashing.
    """
    if not repo_url:
        return None
    prefix = "https://github.com/"
    if not repo_url.startswith(prefix):
        return None
    path = repo_url[len(prefix) :]
    path = path.removesuffix(".git")
    parts = path.strip("/").split("/")
    if len(parts) != 2 or not parts[0] or not parts[1]:
        return None
    return parts[0], parts[1]


def merge_ref_list(
    recommended: str,
    installed_ref: str | None,
    pin: str | None,
    working_refs: list[str],
    tags: list[str],
    default_branch: str | None,
) -> list[dict]:
    """Build the de-duplicated, flagged ref list the tag picker renders.

    The result lists each selectable ref once, recommended ref first, then the
    GitHub tags (newest-first as given), then any working-history refs not already
    present, and always includes the catalog pin, the installed ref, and a
    default-branch entry. Each entry carries display and state flags:

    * ``ref``: the value to send back to the install endpoint. The default branch
      uses the :data:`DEFAULT_REF` sentinel (an unpinned clone); tags use their
      own name.
    * ``label``: human-readable text (the branch name for the default entry,
      otherwise the ref itself).
    * ``kind``: ``"branch"`` for the default entry, else ``"tag"``.
    * ``known_working``: the catalog pin or any ref that built successfully here.
    * ``is_pin``: this is the catalog's verified pin.
    * ``installed``: this is the ref currently installed.

    Args:
        recommended: The canonical ref to surface first (pin or DEFAULT_REF).
        installed_ref: The currently-installed ref label, or None.
        pin: The catalog pin tag, or None for unpinned engines.
        working_refs: Refs that have ever built successfully on this device.
        tags: GitHub tag names, newest-first (may be empty if discovery failed).
        default_branch: The repo's default branch name for display, or None.

    """
    working_set = set(working_refs)

    # Ordered, de-duplicated ref values. DEFAULT_REF (default branch) is always
    # offered so the latest code can be tried even when no tags are discoverable.
    ordered: list[str] = []
    seen = set()

    def add(ref: str | None) -> None:
        if ref is None or ref in seen:
            return
        seen.add(ref)
        ordered.append(ref)

    add(recommended)
    for tag in tags:
        add(tag)
    for ref in working_refs:
        add(ref)
    add(pin)
    add(installed_ref)
    add(DEFAULT_REF)

    entries: list[dict] = []
    for ref in ordered:
        is_default = ref == DEFAULT_REF
        entries.append(
            {
                "ref": ref,
                "label": (default_branch or "default branch") if is_default else ref,
                "kind": "branch" if is_default else "tag",
                "known_working": ref == pin or ref in working_set,
                "is_pin": pin is not None and ref == pin,
                "installed": installed_ref is not None and ref == installed_ref,
            }
        )
    return entries


# A selectable ref must start with an alphanumeric (so it can never be parsed as a
# ``git`` option like ``--upload-pack``) and may contain only the characters git
# refs use. ``..`` is rejected outright to bar path traversal and git revision
# ranges. The ref is passed to ``git clone --branch`` as a list argument (no shell),
# so this is defense-in-depth against malformed/abusive input, not the sole barrier.
_REF_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,99}$")


def is_valid_ref(ref) -> bool:
    """Whether ``ref`` is an acceptable git ref to install.

    Accepts the :data:`DEFAULT_REF` sentinel and ordinary tag/branch names; rejects
    non-strings, empty values, anything containing ``..``, and names that do not
    match :data:`_REF_RE` (e.g. a leading ``-`` that could be read as a git option).
    """
    if not isinstance(ref, str) or not ref:
        return False
    if ".." in ref:
        return False
    return bool(_REF_RE.fullmatch(ref))


def expand_extra_files(base_dir: Path, patterns: list[str]) -> list[Path]:
    """Resolve ``extra_files`` entries against ``base_dir``.

    An entry containing a glob metacharacter (``*``, ``?`` or ``[``) is expanded
    with :meth:`Path.glob` so version-specific files can be matched without
    hardcoding a name (e.g. Arasan's ``*.nnue`` network, whose filename changes
    per release). A literal entry resolves to ``base_dir/entry`` when it exists.
    Missing literals are skipped (the caller logs them); only existing paths are
    returned.

    Args:
        base_dir: Directory the entries are relative to (a repo checkout, an
            extracted prebuilt archive's arch dir, or the engines dir).
        patterns: ``extra_files`` entries (literal names or glob patterns).

    Returns:
        Existing matched paths, glob matches sorted for determinism.

    """
    results: list[Path] = []
    for pattern in patterns:
        if any(ch in pattern for ch in "*?["):
            results.extend(sorted(base_dir.glob(pattern)))
        else:
            candidate = base_dir / pattern
            if candidate.exists():
                results.append(candidate)
    return results


def missing_extra_files(base_dir: Path, patterns: list[str]) -> list[str]:
    """Return the ``extra_files`` entries that resolve to nothing under ``base_dir``.

    A literal entry is missing when ``base_dir/entry`` does not exist, a glob
    when it matches nothing: Arasan's ``*.nnue`` names the network it cannot
    run without, so an empty match is as missing as an absent literal.
    """
    return [pattern for pattern in patterns if not expand_extra_files(base_dir, [pattern])]


class InstallStatus(Enum):
    """Status of an engine in the install queue."""

    QUEUED = "queued"
    INSTALLING = "installing"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


@dataclass
class QueuedEngine:
    """An engine in the install queue."""

    name: str
    status: InstallStatus = InstallStatus.QUEUED
    progress: str = ""
    error: str | None = None
    started_at: float | None = None
    completed_at: float | None = None


# Engine definitions.
#
# The order and the section headings below are editorial: they group the file for
# a reader by strength, build cost or provenance, which are different axes and
# overlap. They do NOT decide which group an engine appears in on screen -- that
# is `EngineDefinition.tier`, derived from `elo`. A heading and a tier can
# therefore differ (Reckless compiles like the lightweight engines and outrates
# every other engine here), and neither is wrong.
ENGINES = {
    # === World class engines ===
    "stockfish": EngineDefinition(
        name="stockfish",
        display_name="Stockfish",
        summary="~3500 ELO, #1 engine",
        elo=3500,
        description="World's strongest open-source chess engine. Uses NNUE neural network evaluation. The gold standard for computer chess analysis and play. Installed from system package - always available.",
        license_id="GPL-3.0",
        repo_url=None,
        build_commands=[],
        binary_path="",
        is_system_package=True,
        package_name="stockfish",
        extra_files=[],
        dependencies=[],
        can_uninstall=False,
        estimated_install_minutes=0,  # Pre-installed
        # Installed from apt, so there is no repo_url to derive the link from.
        info_url="https://stockfishchess.org",
    ),
    "berserk": EngineDefinition(
        name="berserk",
        display_name="Berserk",
        summary="~3400 ELO, top-3",
        elo=3400,
        description="Top-3 ranked open-source engine. Uses NNUE neural network for evaluation. Known for very strong tactical play and aggressive style. Excellent alternative to Stockfish.",
        license_id="GPL-3.0",
        repo_url="https://github.com/jhonnold/berserk.git",
        build_commands=[
            # Berserk's makefile default goal is `openbench`, which forces
            # ARCH=avx2 (x86 -m64 -mavx2 ...) and CC=clang -- neither valid on
            # ARM. Use the `build` target with ARCH=native so it compiles for the
            # host (-march=native, which enables AArch64 NEON on arm64), and
            # CC=gcc so no clang dependency is needed. `build` also pulls in the
            # download-network prerequisite, which fetches and embeds the NNUE
            # file. Berserk is 64-bit-only (see supported_archs), so this path is
            # only reached on arm64.
            "cd src && make build ARCH=native CC=gcc EXE=berserk",
        ],
        binary_path="src/berserk",
        is_system_package=False,
        package_name=None,
        extra_files=[],
        dependencies=["build-essential", "git"],
        estimated_install_minutes=15,  # NNUE engine with limited parallelism
        # Its build embeds a network from jhonnold/berserk-networks, which
        # states no license, so the release cannot convey a binary of it.
        has_prebuilt=False,
        # 64-bit ARM only. Berserk uses `__int128` (unsupported on 32-bit targets)
        # and its NEON path uses AArch64-only intrinsics (vmull_high_s8, vaddvq_*,
        # vpaddq_*), so it cannot build on armv7l/armhf.
        supported_archs=frozenset({"arm64"}),
    ),
    "koivisto": EngineDefinition(
        name="koivisto",
        display_name="Koivisto",
        summary="~3350 ELO, fast",
        elo=3350,
        description="Top-10 ranked engine with NNUE support. Known for fast search speed and aggressive playing style. Good for blitz and bullet games where speed matters.",
        license_id="GPL-3.0",
        repo_url="https://github.com/Luecx/Koivisto.git",
        build_commands=[
            # Koivisto's upstream ARM NEON path does not build as shipped, for both
            # 64-bit (arm64) and 32-bit (armhf) ARM. patch-koivisto-neon.sh
            # rewrites it in place to one portable NEON path that serves both
            # (every replacement bit-identical: bench 3661572 nodes on x86, arm64
            # and a real armv7l board), and marks each file it changed. The CI
            # prebuilt runs the same script, so both compile the same source.
            #
            # PGO link: make's default `openbench` goal builds with
            # -fprofile-generate, which under -pthread selects atomic
            # value-profiler gcov symbols (__gcov_*_profiler_atomic) that
            # Raspbian's armv7 libgcov does not provide, so the link fails.
            # -fprofile-update=single selects the non-atomic counters and links on
            # both arches, so PGO_PRE_FLAGS is overridden (PGO -- the reason this
            # engine is worth the effort is its speed -- is kept).
            #
            # The net is embedded via INCBIN at build time (the makefile fetches
            # the networks submodule), so the binary is self-contained and needs
            # no extra_files.
            #
            # Parallelism comes from MAKEFLAGS (see _build_env); the temporary
            # build-memory swap covers the NNUE compile's memory use.
            f"{SCRIPTS_DIR}/patch-koivisto-neon.sh . && cd src_files && make EXE=koivisto "
            "PGO_PRE_FLAGS='-fprofile-generate -fprofile-update=single -lgcov'",
        ],
        binary_path="src_files/koivisto",
        is_system_package=False,
        package_name=None,
        extra_files=[],
        dependencies=["build-essential", "git"],
        estimated_install_minutes=15,  # NNUE engine with limited parallelism
        has_prebuilt=True,
        # Both 64-bit (arm64) and 32-bit (armhf) ARM. Upstream's NEON path is
        # AArch64-only as shipped, but the build_commands above rewrite every
        # AArch64-only construct to a portable NEON path that compiles on ARMv7 too;
        # both builds produce a bit-identical bench (3661572), validated on an arm64
        # host and a real armv7l board. Unlike Berserk/Weiss, Koivisto has no
        # __int128 dependency, and its x86-only _pext_u64 is guarded behind USE_PEXT
        # with a magic-bitboard fallback that the makefile selects off ARM.
        supported_archs=frozenset({"arm64", "armhf"}),
        # ...but only where the CPU has NEON. nn/defs.h includes <arm_neon.h>
        # only under __ARM_NEON and falls back to the x86 <immintrin.h>, and the
        # NNUE has AVX512/AVX2/AVX/SSE2/NEON paths with no scalar fallback. On a
        # Pi Zero W (ARMv6, no NEON) the patched build still failed with
        # "#include <immintrin.h> ... compilation terminated", after the clone and
        # dependency install had already run.
        requires_neon=True,
    ),
    "ethereal": EngineDefinition(
        name="ethereal",
        display_name="Ethereal",
        summary="~3300 ELO, clean",
        elo=3300,
        description="Top-15 engine with NNUE. Known for clean, well-documented codebase. Great for those interested in chess programming. Solid positional play.",
        license_id="GPL-3.0",
        repo_url="https://github.com/AndyGrant/Ethereal.git",
        build_commands=[
            # Ethereal's Makefile declares `CC = clang` and its first (default)
            # target is `pgo`, so a bare `make` shells out to clang. clang is not
            # in this engine's dependencies (build-essential provides gcc, not
            # clang), so the build aborts with "clang: not found". Pin CC=gcc --
            # the same fix used for Berserk, which shares this Makefile family --
            # so the source build uses the compiler the dependencies actually
            # install and no heavyweight clang package is pulled onto the device.
            # On ARM the Makefile's x86 feature detection (POPCNT/AVX/PEXT) simply
            # finds none of those macros and adds no x86 flags, so gcc -march=native
            # produces a valid native binary.
            # Parallelism comes from MAKEFLAGS (see _build_env); the temporary
            # build-memory swap covers the NNUE compile's memory use.
            "cd src && make CC=gcc EXE=ethereal",
        ],
        binary_path="src/ethereal",
        is_system_package=False,
        package_name=None,
        extra_files=[],
        dependencies=["build-essential", "git"],
        estimated_install_minutes=15,  # NNUE engine with limited parallelism
        has_prebuilt=True,
    ),
    # === Tournament-level engines ===
    # NOTE: Fire engine removed - uses Windows-specific <intrin.h> header, doesn't compile on ARM/Linux
    # NOTE: Laser engine removed - uses x86-specific flags (-msse3, -mpopcnt), doesn't compile on ARM
    "demolito": EngineDefinition(
        name="demolito",
        display_name="Demolito",
        summary="~2900 ELO, simple",
        elo=2900,
        description="Simple, efficient engine with clean C code. Fast to compile and run. Good for lower-powered devices. Solid but straightforward play.",
        license_id="GPL-3.0",
        repo_url="https://github.com/lucasart/Demolito.git",
        build_commands=[
            # Demolito's makefile declares `CC = clang` (its `default` target runs
            # `$(CC) -march=native ...`). Pin CC=gcc -- the same approach used for
            # Berserk and Ethereal -- so the build uses the compiler build-essential
            # provides instead of pulling the heavyweight LLVM toolchain onto the
            # device. The makefile's clang-only warning flags are gated behind
            # `ifeq ($(CC),clang)`, so gcc skips them; the source is portable C and
            # builds on both arm64 and armhf with gcc -march=native. Installing
            # clang on a 32-bit Pi Zero pulls hundreds of MB of LLVM-19 and was
            # timing out/failing, which then surfaced as a cryptic "clang: not
            # found" because a failed dependency install is non-fatal.
            "cd src && make CC=gcc",
        ],
        binary_path="src/demolito",
        is_system_package=False,
        package_name=None,
        extra_files=[],
        dependencies=["build-essential", "git"],
        estimated_install_minutes=3,  # Simple C engine
        has_prebuilt=True,
    ),
    "weiss": EngineDefinition(
        name="weiss",
        display_name="Weiss",
        summary="~2900 ELO, educational",
        elo=2900,
        description="Clean, educational engine great for learning chess programming. Well-commented source code. Solid playing strength despite simplicity.",
        license_id="GPL-3.0",
        repo_url="https://github.com/TerjeKir/weiss.git",
        build_commands=[
            # Weiss builds from src directory
            "cd src && make EXE=weiss",
        ],
        binary_path="src/weiss",
        is_system_package=False,
        package_name=None,
        extra_files=[],
        dependencies=["build-essential", "git"],
        estimated_install_minutes=5,  # Clean C engine
        has_prebuilt=True,
        # 64-bit ARM only. Weiss's TTIndex (transposition.h) uses the Lemire
        # fast-reduction trick `((unsigned __int128)key * count) >> 64`, and
        # `__int128` does not exist on 32-bit targets, so the build fails on
        # armv7l/armhf with an "unsupported integer type" error in transposition.h.
        # arm64 builds and runs fine (verified). Same constraint as Berserk.
        supported_archs=frozenset({"arm64"}),
    ),
    "arasan": EngineDefinition(
        name="arasan",
        display_name="Arasan",
        summary="~2900 ELO, veteran",
        elo=2900,
        description="Veteran engine in development since 1994. Very stable and reliable. NNUE support added recently. Great for consistent, predictable play.",
        license_id="MIT",
        repo_url="https://github.com/jdart1/arasan-chess.git",
        # Pin to a tagged release. Arasan's master NEON path has regressed (the
        # nnue/simd.h calcNnzData rewrite fails to compile), so an unpinned clone
        # builds or fails depending on the day. v25.4 (2026-04-14) is the latest
        # release verified to build and run on aarch64 with the recipe below. The
        # NNUE network is handled by a glob (build_commands/extra_files use *.nnue),
        # so bumping this tag -- or trying a newer tag from the UI picker -- needs no
        # filename change here.
        git_ref="v25.4",
        # The NNUE network and the Syzygy probing code (syzygy/src/tbprobe.h) are git
        # submodules, not part of the main tree. Without this the build dies at
        # "syzygy/src/tbprobe.h: No such file or directory".
        clone_with_submodules=True,
        build_commands=[
            # Arasan on 64-bit ARM (this engine is arm64-only; see supported_archs):
            #
            # * CC=clang++ -- the Makefile defaults to g++, but Arasan's NEON
            #   intrinsics (nnue/simddefs.h) rely on implicit conversions between NEON
            #   vector types (int16x8_t/int32x4_t/uint8x16_t) that clang accepts and
            #   g++ rejects ("cannot convert ..."). doc/BUILD.md states clang is the
            #   required/recommended compiler. g++ cannot build this engine.
            # * BUILD_TYPE=neon -- mandatory, not an optimization: the NNUE
            #   SparseLinear layer has `static_assert(0, "requires SIMD")`, so a
            #   non-SIMD build does not compile at all. neon is the only ARM SIMD
            #   path the Makefile defines.
            # * LDFLAGS overrides the Makefile's hardcoded `-fuse-ld=gold`; the gold
            #   linker was removed from binutils 2.44 (Raspberry Pi OS Trixie), so the
            #   default bfd linker must be used. A command-line LDFLAGS assignment wins
            #   over the Makefile's `:=` appends, dropping the gold flag. Objects are
            #   compiled without -flto, so using bfd costs nothing.
            # * EXE=arasan -- the Makefile otherwise emits ../bin/arasanx-64; EXE fixes
            #   the output name to ../bin/arasan matching binary_path.
            # Parallelism is no longer pinned here (-j1 was for OOM avoidance);
            # MAKEFLAGS (see _build_env) sets it, and the temporary build-memory
            # swap covers the memory the parallel NNUE compile uses.
            'cd src && make CC=clang++ EXE=arasan BUILD_TYPE=neon LDFLAGS="-O3 -fno-rtti -DNDEBUG"',
            # Stage the embedded NNUE network next to where the binary is installed.
            # Arasan loads the network from the executable's own directory and embeds
            # its filename, which is version-specific (changes per release). A glob
            # copies whichever network the checked-out ref ships -- without this the
            # tag picker could not build any ref other than the one whose exact
            # filename was hardcoded. Each release's network/ holds exactly the one
            # network its binary expects, so the glob installs the correct file.
            "cp -f network/*.nnue ./",
        ],
        binary_path="bin/arasan",
        is_system_package=False,
        package_name=None,
        # Installed alongside the binary in engines_dir; Arasan refuses to evaluate
        # ("failed to open network file") without it. Glob (not a fixed name) so any
        # release's network installs -- see the build cp step above.
        extra_files=["*.nnue"],
        # clang is required (see build_commands). bc/gawk are NOT needed: the Makefile
        # only invokes them in its g++ branch to compute the gcc version.
        dependencies=["build-essential", "git", "clang"],
        estimated_install_minutes=25,  # NNUE engine, single-threaded build
        has_prebuilt=True,
        # arm64-only. 32-bit ARM (armhf) has no SIMD path in Arasan -- the Makefile
        # defines NEON flags solely for the arm64/aarch64 arch tokens, and the
        # non-SIMD build is blocked by the SparseLinear static_assert -- so it cannot
        # be built on armhf at all (mirrors the gating used for Berserk/Weiss).
        supported_archs=frozenset({"arm64"}),
    ),
    # === SPECIALTY ENGINES ===
    "rodentIV": EngineDefinition(
        name="rodentIV",
        display_name="Rodent IV",
        summary="~2800 ELO, 50+ styles",
        elo=2800,
        description="Personality engine with 50+ playing styles from beginner to GM level. Can emulate famous players or specific playing styles. Great for practice and entertainment.",
        license_id="GPL-3.0",
        repo_url="https://github.com/nescitus/rodent-iv.git",
        build_commands=[
            # Makefile is in sources/ directory; override EXENAME to output to repo root.
            #
            # 32-bit ARM link fix (-latomic): Rodent IV uses 64-bit std::atomic.
            # On armhf/armel the compiler lowers 8-byte atomics to libatomic calls
            # (__atomic_load_8/__atomic_store_8/...), so the link fails with
            # "undefined reference to __atomic_store_8" unless libatomic is linked.
            # The Makefile recipe places $(LDFLAGS) *before* the source objects, and
            # the toolchain links --as-needed by default, which drops a -latomic that
            # appears before any reference to it -- so it must be forced in with
            # -Wl,--no-as-needed. The override also preserves the Makefile's original
            # LDFLAGS (-s -lm). 64-bit targets inline these atomics and need no
            # libatomic, so the flag is added only for 32-bit ARM to avoid forcing an
            # unused libatomic dependency there.
            "cd sources && LDFLAGS='-s -lm'; "
            'case "$(uname -m)" in arm|armv*) '
            'LDFLAGS="$LDFLAGS -Wl,--no-as-needed -latomic";; esac; '
            'make EXENAME=../rodentIV LDFLAGS="$LDFLAGS"',
        ],
        binary_path="rodentIV",
        is_system_package=False,
        package_name=None,
        extra_files=["personalities", "books"],
        dependencies=["build-essential", "git"],
        estimated_install_minutes=8,  # Medium complexity with extra files
        has_prebuilt=True,
        # Rodent picks its playing style through a combo, not a file option, so
        # the derived label keys (file-backed selectors and UCI_Elo) miss it and
        # two profiles differing only in style would read alike in the picker.
        # Verified by handshake against a built binary with personalities/ beside
        # it, the layout the installer produces: it reads
        # personalities/basic.ini relative to its own executable, and that file
        # turns the aliases into a `Personality` combo (hiding the
        # `PersonalityFile` string offered when the aliases are missing) and
        # suppresses the book options, because books come from the personality.
        # An install without those files advertises no `Personality`, and the key
        # is then dropped in favour of the Elo ladder.
        profile_label=ProfileLabel(keys=("Personality", "UCI_Elo")),
    ),
    "ct800": EngineDefinition(
        name="ct800",
        display_name="CT800",
        summary="~2300 ELO, retro",
        elo=2300,
        description="Emulates a dedicated chess computer. Classic playing style reminiscent of 1980s chess computers. Good for casual play with a nostalgic feel.",
        license_id="GPL-3.0",
        repo_url="https://github.com/bcm314/CT800.git",
        build_commands=[
            # Use the raspi build script, then rename output to fixed name
            "cd source/application-uci && mkdir -p output && bash make_ct800_raspi.sh && mv output/CT800_* output/ct800",
        ],
        # Binary renamed to fixed name ct800
        binary_path="source/application-uci/output/ct800",
        is_system_package=False,
        package_name=None,
        extra_files=[],
        dependencies=["build-essential", "git"],
        estimated_install_minutes=3,  # Simple C engine
        has_prebuilt=True,
    ),
    # === NEURAL NETWORK - HUMAN-LIKE ===
    # Maia uses a custom build script because:
    # 1. lc0 compilation is very memory-intensive (needs swap on Pi)
    # 2. Requires -j1 to avoid OOM kills during abseil compilation
    # 3. Complex meson options needed for ARM with BLAS-only backend
    # The build script handles all of this automatically.
    "maia": EngineDefinition(
        name="maia",
        display_name="Maia",
        summary="Human-like play",
        description="Neural network engine with two weight options: Maia (human-like play at ELO 1100-1900) and Leela (maximum strength). Uses lc0 backend. Build takes 45-60 minutes on Pi.",
        license_id="GPL-3.0",
        repo_url=None,  # Using custom build script instead of git clone
        build_commands=[
            # Use the standalone build script that handles:
            # - Single-threaded (-j1) build to keep peak memory low
            # - Correct meson options for ARM (BLAS-only, no GPU/x86 paths)
            # - Weight downloads (Maia + a small Leela net)
            # Swap headroom is provided by the build_memory() wrapper around this
            # install (uc-build-memory), not by the script. The script builds on
            # disk under /opt/universalchess/tmp, never the small /tmp tmpfs.
            f"{SCRIPTS_DIR}/build-maia.sh {ENGINES_DIR}/maia",
        ],
        binary_path="lc0",  # Script installs to ENGINES_DIR/maia/lc0
        is_system_package=False,
        package_name=None,
        # No extra_files: Maia installs as a whole directory (engines/maia/ with
        # lc0 + maia_weights/ + leela_weights/), copied and removed wholesale via
        # the directory branches of _try_install_prebuilt / uninstall_engine. The
        # per-file extra_files mechanism (single-file engines like Arasan) is
        # never reached for Maia, so declaring it here would be dead + inaccurate
        # (it also omits leela_weights).
        extra_files=[],
        # The packages build-maia.sh needs. Declared here rather than apt-installed
        # by the script: the script runs unprivileged, so these are provisioned
        # through the pinned uc-engine-deps helper before it is invoked. Kept in
        # step with REQUIRED_PACKAGES in build-maia.sh (a test pins the two together).
        dependencies=[
            "build-essential",
            "git",
            "clang",
            "meson",
            "ninja-build",
            "pkg-config",
            "libopenblas-dev",
            "zlib1g-dev",
            "wget",
        ],
        clone_with_submodules=False,  # Build script handles cloning
        estimated_install_minutes=60,
        # The archive carries lc0 alone; install_engine fetches the nets with
        # repair_commands, so none of them is conveyed by this project.
        has_prebuilt=True,
        # Maia is unusable without at least one net: lc0 has nothing to load and
        # the ELO picker/profile editor have nothing to offer. Nets install to
        # engines/maia/maia_weights (subdir is relative to the engines root, so it
        # includes the "maia/" component). This is the single source of truth for
        # the net location, shared with the uci_schema WeightsFile picker.
        required_net=RequiredNet(
            option_name="WeightsFile",
            subdir="maia/maia_weights",
            glob="*.pb.gz",
            # The nine human-like ELO nets build-maia.sh fetches (1100..1900).
            # Kept in lockstep with MAIA_WEIGHTS in build-maia.sh: this set is
            # what "complete" means, so missing_nets can name the exact ELO a
            # flaky download skipped and the top-up can re-fetch just it.
            expected_files=frozenset(f"maia-{elo}.pb.gz" for elo in range(1100, 2000, 100)),
        ),
        # In-place repair: re-download just the nets (no 45-60 min lc0 rebuild)
        # into the existing install. This heals the broken state an install left
        # when its weight download silently failed (the historical raw/main 404):
        # lc0 present but the weight dir empty. build-maia.sh --weights-only skips
        # the build entirely and fetches nets only, and aborts if zero nets
        # download so a still-broken repair is reported as a failure.
        repair_commands=[
            f"{SCRIPTS_DIR}/build-maia.sh --weights-only {ENGINES_DIR}/maia",
        ],
        # Installed by build script rather than a clone, so there is no repo_url to
        # derive the link from. Points at the Maia project whose nets the script
        # fetches (MAIA_WEIGHTS_URL in build-lc0.sh), which is what the card offers:
        # human-like play. The lc0 binary it runs on is the backend, not the engine
        # the user is choosing.
        info_url="https://github.com/CSSLab/maia-chess",
    ),
    # === LIGHTWEIGHT/FAST COMPILE ===
    "zahak": EngineDefinition(
        name="zahak",
        display_name="Zahak",
        summary="~2700 ELO, Go-based",
        elo=2700,
        description="Written in Go programming language. Clean, modern codebase under active development. Good strength with fast compilation. Interesting alternative architecture.",
        license_id="MIT",
        repo_url="https://github.com/amanjpro/zahak.git",
        # Zahak is a Go module whose `main` package lives in the zahak/ subdir, so
        # a bare `go build` in the repo root fails with "no Go files in ...". The
        # build must also run the Makefile's `netgen` step first, which generates
        # engine/nn.go from default.nn (it is not committed) -- without it the
        # engine package does not compile. `make` (default goal `build`) does both
        # and emits bin/zahak. FLAGS overrides the Makefile's `CC=cc CGO_ENABLED=1`
        # default with CGO_ENABLED=0: CGO would pull in fathom's Syzygy C code and
        # require a C compiler not in our dependencies; disabling it selects
        # fathom_stub.go (no tablebase probing, irrelevant on-device) and keeps the
        # build to just golang+git.
        # Compile parallelism is NOT pinned here -- it comes from GOFLAGS=-p=N in
        # the build environment (see _build_env), the same single knob the
        # make-based engines use. The engine package embeds the ~1.5MB NNUE net as
        # generated source, so on a 512MB board parallel compiles of it would OOM
        # ("compile: signal: killed"); the temporary build-memory swap
        # (services.build_memory), acquired around the build, is what lets a
        # parallel build complete there instead of being killed.
        # `make` honors `git tag` for version stamping, so the shallow clone is fine.
        build_commands=[
            "make FLAGS='CGO_ENABLED=0'",
        ],
        binary_path="bin/zahak",
        is_system_package=False,
        package_name=None,
        extra_files=[],
        # golang package name varies: 'golang' on older Debian, 'golang-go' on newer
        dependencies=["golang", "git"],
        # Compiling the NNUE-embedding package on a RAM-constrained board (even in
        # parallel, much of it spilling through swap) runs well past Go's usual
        # speed; the estimate paces the progress creep (which caps, so it never
        # shows "done" early).
        estimated_install_minutes=10,
        has_prebuilt=True,
    ),
    "smallbrain": EngineDefinition(
        name="smallbrain",
        display_name="Smallbrain",
        summary="~3000 ELO, compact",
        elo=3000,
        description="Compact NNUE engine with small binary size. Efficient code optimized for resource-constrained devices. Surprisingly strong for its size.",
        license_id="GPL-3.0",
        repo_url="https://github.com/Disservin/Smallbrain.git",
        build_commands=[
            # Parallelism comes from MAKEFLAGS (see _build_env); the temporary
            # build-memory swap covers the NNUE compile's memory use.
            "cd src && make EXE=smallbrain",
        ],
        binary_path="src/smallbrain",
        is_system_package=False,
        package_name=None,
        extra_files=[],
        dependencies=["build-essential", "git"],
        estimated_install_minutes=12,  # Compact NNUE, faster than full NNUE engines
        has_prebuilt=True,
    ),
    "claudia": EngineDefinition(
        name="claudia",
        display_name="Claudia",
        summary="~1900 ELO, classic C",
        elo=1900,
        description="Lightweight UCI engine written from scratch in C (0x88 board, classical hand-tuned evaluation, built-in opening book). A gentle, club-level opponent that compiles in under a minute. BSD-licensed.",
        license_id="BSD-3-Clause",
        repo_url="https://github.com/antoniogarro/Claudia.git",
        build_commands=[
            # Sources and the Makefile live in the repo root (no src/ subdir); the
            # default `make` target builds a `claudia` binary there. Portable C99
            # with no x86 intrinsics (0x88 board + pawn bitboards) and the Makefile
            # pins CC=gcc with no -march, so it builds unchanged on both arm64 and
            # armhf. Parallelism comes from MAKEFLAGS (see _build_env).
            "make",
        ],
        binary_path="claudia",
        is_system_package=False,
        package_name=None,
        extra_files=[],
        dependencies=["build-essential", "git"],
        estimated_install_minutes=3,  # Small C engine, sub-minute compile
        has_prebuilt=True,
    ),
    "reckless": EngineDefinition(
        name="reckless",
        display_name="Reckless",
        summary="~3600 ELO, Rust",
        elo=3600,
        description="Top-tier open-source engine written in Rust with an embedded NNUE evaluation. Consistently ranks among the strongest engines in CCC and TCEC. AGPL-3.0 licensed.",
        license_id="AGPL-3.0",
        repo_url="https://github.com/codedeliveryservice/Reckless.git",
        # Pin a released tag: master is a moving target (currently 0.10.0-dev) whose
        # build can regress between installs, and AGPL "corresponding source" is
        # unambiguous when the shipped binary maps to a specific tag.
        git_ref="v0.9.0",
        build_commands=[
            # Reckless is a Rust engine (edition 2024) requiring Rust >= 1.88, but
            # Debian Trixie's apt rustc is 1.85, so the toolchain cannot come from
            # `dependencies`. Bootstrap a pinned rustup toolchain instead.
            #
            # The bootstrap, the cargo-env source, and the build MUST share one
            # shell: each build_commands entry runs in its own subprocess (see
            # _run_monitored_command), so a PATH exported by a separate entry would not
            # reach cargo, which would then be "command not found". Sourcing
            # $HOME/.cargo/env in the same command puts the rustup cargo on PATH.
            #
            # Invoke cargo directly rather than the repo Makefile: the Makefile
            # differs between tags (the pinned v0.9.0 has no `no-syzygy` target and
            # would build WITH syzygy), so a `make <target>` couples us to whatever
            # the checked-out tag happens to name. `--no-default-features` disables
            # the `syzygy` default feature, which is what skips build.rs's Fathom
            # binding -- the only step that shells out to clang -- keeping the build
            # to build-essential (Rust still links its binary through cc) with no
            # clang dep, matching the rest of the catalog. Only endgame-tablebase
            # probing is lost, which needs multi-GB external files this project
            # never ships. `--emit link=reckless` writes the linked binary to the
            # repo root as `reckless` (not target/release/). On-device RUSTFLAGS is
            # target-cpu=native (the board's own CPU, optimal and safe when building
            # on the target); the CI cross-build overrides it (see
            # ci-build-engines.sh) because native under QEMU can emit instructions a
            # real Pi lacks. Cargo compile parallelism comes from CARGO_BUILD_JOBS
            # (see _build_env), the same central knob make/go use -- no -j here.
            "curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs | "
            "sh -s -- -y --profile minimal --default-toolchain 1.88.0 && "
            '. "$HOME/.cargo/env" && '
            'RUSTFLAGS="-C target-cpu=native" '
            "cargo rustc --release --no-default-features -- --emit link=reckless",
        ],
        # `--emit link=reckless` writes the linked binary to the repo root as
        # `reckless`, not to target/release/.
        binary_path="reckless",
        is_system_package=False,
        package_name=None,
        extra_files=[],
        # No rustc/cargo here: apt's 1.63 is too old (bootstrapped via rustup in
        # build_commands). build-essential provides the cc/linker Rust needs even
        # without clang; curl bootstraps rustup and is also used by build.rs to
        # download the NNUE network at build time (the net is embedded, so nothing
        # extra ships); ca-certificates lets those HTTPS fetches verify.
        dependencies=["build-essential", "git", "curl", "ca-certificates"],
        # A fat-LTO, single-codegen-unit Rust build plus the rustup toolchain
        # download runs far longer than any C engine here, especially on armhf.
        estimated_install_minutes=60,
        # Its build embeds a network from codedeliveryservice/RecklessNetworks,
        # which states no license, so the release cannot convey a binary of it.
        has_prebuilt=False,
    ),
    # === BUNDLED (Stockfish-derived novelty engines) ===
    # These are not compiled: each is a Python UCI wrapper (services.
    # derived_engines) that drives the installed Stockfish and applies a
    # move-selection policy. "Install" just writes the launcher shim, so they
    # need no repo, no dependencies, and work on every architecture. The engine
    # name equals the policy argument the shim passes to the wrapper.
    "worstfish": EngineDefinition(
        name="worstfish",
        display_name="Worstfish",
        summary="Plays the worst move",
        description="A novelty engine that uses Stockfish to evaluate every legal move and then plays the one rated worst for itself. It tries its hardest to lose - the challenge is to checkmate it before it blunders into a draw. Configurable: Randomness varies how often it strays from the single worst move (0 = always the worst). Requires Stockfish (always installed).",
        license_id="GPL-3.0",
        repo_url=None,
        build_commands=[],
        # Empty: the executable IS the top-level engines/worstfish launcher shim,
        # not a file inside an engines/worstfish/ subdirectory (that subdir
        # layout, keyed by a non-empty binary_path with repo_url=None, is Maia's).
        binary_path="",
        is_system_package=False,
        package_name=None,
        extra_files=[],
        dependencies=[],
        is_bundled=True,
        estimated_install_minutes=0,  # Writing a shim is instant
        has_prebuilt=False,
    ),
    "drawfish": EngineDefinition(
        name="drawfish",
        display_name="Drawfish",
        summary="Refuses to win",
        description="A novelty engine inspired by the behaviour of the chess.com 'Zach' bot, but backed by Stockfish so it actively holds equality rather than playing weakly. It never willingly delivers checkmate and steers toward a level position rather than pressing an advantage -- so it is hard to lose to and hard to beat. Configurable: Randomness controls how unpredictably it shuffles among near-equal moves, AvoidCaptures (off by default) makes it shun captures for a more passive, Zach-like shuffle. Requires Stockfish (always installed).",
        license_id="GPL-3.0",
        repo_url=None,
        build_commands=[],
        binary_path="",
        is_system_package=False,
        package_name=None,
        extra_files=[],
        dependencies=[],
        is_bundled=True,
        estimated_install_minutes=0,
        has_prebuilt=False,
    ),
    # === IMPORTED (provided by the Original Centaur install) ===
    # The 2018 Stockfish build the DGT software shipped with. Installing links
    # to the imported binary, so it is offered only after Original Centaur has
    # been imported (see install_blocked_reason). It is a 32-bit ARM binary:
    # on a 64-bit board it runs through the armhf runtime the import provisions.
    DGT_STOCKFISH_ENGINE_NAME: EngineDefinition(
        name=DGT_STOCKFISH_ENGINE_NAME,
        display_name="Original DGT Stockfish",
        summary="Centaur's own engine",
        description="The Stockfish build DGT shipped with the original Centaur software in 2018, taken from the imported Original Centaur install. Choosing it for Original Centaur gives the original play and the original three-move hint; it can also play in Universal Chess games and Hand+Brain. Available once Original Centaur has been imported.",
        license_id="GPL-3.0",
        repo_url=None,
        info_url="https://stockfishchess.org",
        build_commands=[],
        binary_path="",
        is_system_package=False,
        package_name=None,
        extra_files=[],
        dependencies=[],
        imported_binary_path=DGT_STOCKFISH_BINARY,
        needs_armhf_runtime=True,
        supported_archs=frozenset({"arm64", "armhf"}),
        estimated_install_minutes=0,
        has_prebuilt=False,
    ),
}


def engine_binary_subpath(engine_name: str) -> str | None:
    """Return the executable path relative to ``engines_dir/<name>``, or None.

    Single source of truth for the one layout distinction that matters when
    locating an installed binary: a custom-script engine (``repo_url is None``
    with a ``binary_path``) installs into a subdirectory named after the engine
    and places its executable *inside* it (e.g. Maia -> ``engines/maia/lc0``),
    whereas every other engine's executable IS the top-level ``engines/<name>``
    entry.

    Returns the relative binary path (e.g. ``"lc0"``) for the former, and None
    for the latter (no descent needed) and for unknown names. Both
    :meth:`EngineManager.is_installed` and :func:`paths.get_engine_path` consult
    this so the two resolvers can never disagree about where Maia's binary lives
    -- the drift that made the profile editor report an installed Maia as "not
    installed" while the management list showed it installed.
    """
    engine = ENGINES.get(engine_name)
    if engine is None:
        return None
    if engine.repo_url is None and engine.binary_path:
        return engine.binary_path
    return None


def playable_engines() -> list[str]:
    """Return the engines that can be selected to play on this device.

    Discovery does not depend on shipped ``.uci`` files -- there are none. The
    catalog plus the operator-added custom store are the source of truth for
    which engines exist: a catalog engine is playable when
    :meth:`EngineManager.is_available` (a system package, or an installed
    binary), and a custom engine when its binary is present, which is what
    makes one selectable given it is not in the catalog at all. Strength
    sections are generated lazily per engine at first use rather than
    enumerated from files on disk.

    Read afresh on every call, at the cost of a few file checks per catalog
    engine and no subprocess. Every install and uninstall runs in the web
    process, so a copy cached here went stale: the board's picker kept listing
    the engines it saw first until the board restarted.

    Returns:
        Playable engine ids, sorted.

    """
    from universalchess import paths
    from universalchess.services.custom_engine_registry import CUSTOM_ENGINE_STORE

    manager = get_engine_manager()
    names = {name for name in ENGINES if manager.is_available(name)}
    for custom in CUSTOM_ENGINE_STORE.list():
        if paths.get_engine_path(custom.id):
            names.add(custom.id)

    playable = sorted(names)
    log.debug("[Engines] Playable engines (%d): %s", len(playable), playable)
    return playable


def engine_display_name(engine_id: str) -> str:
    """Return the human-readable name for an engine id.

    Engine ids are filesystem-safe tokens (``ct800``, ``stockfish``) because
    they name a binary; the name to show is carried separately, by the catalog
    entry or by the operator-added engine's registry record.

    An id with neither -- a custom engine that was removed, or a stale setting
    -- returns the id itself. Deriving a prettier name from the token would
    invent one (``ct800`` capitalises to ``Ct800``, which is no engine's name)
    and would hide which id is actually configured.
    """
    engine = ENGINES.get(engine_id)
    if engine is not None:
        return engine.display_name

    from universalchess.services.custom_engine_registry import CUSTOM_ENGINE_STORE

    for custom in CUSTOM_ENGINE_STORE.list():
        if custom.id == engine_id:
            return custom.display_name
    return engine_id


class EngineManager:
    """Manages installation and removal of chess engines.

    Supports queueing multiple engines for sequential installation.
    """

    def __init__(
        self,
        engines_dir: str = ENGINES_DIR,
        record_store: EngineInstallRecordStore | None = None,
        tag_cache: GitHubTagCacheStore | None = None,
        signature_verifier: SignatureVerifier = sqv_verifies,
        provision_armhf_runtime: Callable[[], bool] = _provision_armhf_runtime,
        probe_engine: Callable[[str], list[object]] = _probe_engine,
    ):
        """Initialize the engine manager.

        Args:
            engines_dir: Directory where engines are installed
            record_store: Store for the durable installed-ref / working-ref
                history. Defaults to the module-level singleton; injectable so
                tests run against a temp file.
            tag_cache: Cache of GitHub tag lists for the release picker, used as a
                fallback when a fresh fetch fails. Defaults to the module-level
                singleton; injectable so tests run against a temp file.
            signature_verifier: Checks a prebuilt release's manifest signature
                against the shipped keyring. Defaults to sqv; injectable because
                sqv and the keyring exist only on a board.
            provision_armhf_runtime: Installs the 32-bit runtime an engine with
                ``needs_armhf_runtime`` requires; returns whether it is in
                place. Injectable because the real one runs apt through sudo.
            probe_engine: Launches an engine by path and returns its options,
                raising ``uci_schema.EngineProbeError`` when it does not start.
                Used to confirm an imported engine runs before its install
                succeeds; injectable because a test binary cannot run.

        """
        self.engines_dir = Path(engines_dir)
        self._provision_armhf_runtime = provision_armhf_runtime
        self._probe_engine = probe_engine
        self.build_tmp = Path(BUILD_TMP)
        self._record_store = record_store if record_store is not None else INSTALL_RECORD_STORE
        self._tag_cache = tag_cache if tag_cache is not None else TAG_CACHE_STORE
        self._signature_verifier = signature_verifier
        self._install_thread: threading.Thread | None = None
        self._install_progress: str = ""
        self._install_error: str | None = None
        self._installing_engine: str | None = None
        # Cooperative cancellation for the install in flight. An Event rather than
        # a bool because it is set from the web/menu thread and read from the build
        # loop. ``_was_stopped`` outlives the request so the caller can still tell,
        # after install_engine returns, that False meant "paused" and not "failed".
        self._stop_requested = threading.Event()
        self._was_stopped = False

        # Install queue
        self._queue: list[QueuedEngine] = []
        self._queue_lock = threading.Lock()
        self._queue_worker_thread: threading.Thread | None = None
        self._queue_running = False
        self._progress_callbacks: list[Callable[[str, str, str], None]] = []

        log.info(f"[EngineManager] Initialized with engines_dir={engines_dir}")
        log.debug(f"[EngineManager] Build temp directory: {BUILD_TMP}")
        log.debug(f"[EngineManager] Available engines: {list(ENGINES.keys())}")

    def request_stop(self) -> None:
        """Ask the install in flight to stop at its next check.

        Safe to call when nothing is running: the flag is cleared at the start of
        every install, so a request that misses its target cannot cancel the next
        one. Must be called on the manager instance actually running the build --
        a fresh instance's flag is one nothing is watching.
        """
        log.info("[EngineManager] Stop requested for the running install")
        self._stop_requested.set()

    def was_stopped(self) -> bool:
        """Whether the last install ended because a stop was requested.

        ``install_engine`` returns False for a stop and for a failure. The caller
        needs to tell them apart: one is a resumable pause with a preserved build
        tree, the other is an error to report.
        """
        return self._was_stopped

    def is_installed(self, engine_name: str) -> bool:
        """Check if an engine is installed.

        Args:
            engine_name: Name of the engine to check

        Returns:
            True if the engine executable exists

        """
        if engine_name not in ENGINES:
            log.warning(f"[EngineManager] is_installed: Unknown engine '{engine_name}'")
            return False

        engine = ENGINES[engine_name]

        if engine.is_system_package:
            # Check if system command exists
            system_path = shutil.which(engine_name)
            is_installed = system_path is not None
            log.debug(
                f"[EngineManager] is_installed: {engine_name} (system package) = {is_installed}, path={system_path}"
            )
            return is_installed
        if engine.imported_binary_path:
            return self._imported_link_is_live(engine)
        # Check if binary exists in engines directory. Most engines are a
        # single file at engines_dir/engine_name; custom-script engines
        # (repo_url=None, e.g. Maia) install into a subdirectory and their
        # executable lives at engines_dir/engine_name/<binary_path>. The one
        # layout rule is defined once in engine_binary_subpath so this check
        # and paths.get_engine_path stay in agreement.
        # engine_name reaches here from request data (the management API),
        # so the binary path is resolved through safe_under_base -- the
        # shared CWE-22 containment guard -- before any filesystem probe. A
        # name that would escape engines_dir yields None and reads as not
        # installed. The membership check above already limits names to known
        # engines; this keeps the path access itself provably contained.
        parts = [engine_name]
        subpath = engine_binary_subpath(engine_name)
        if subpath:
            parts.append(subpath)
        engine_path = safe_under_base(self.engines_dir, *parts)
        if engine_path is None:
            log.warning(
                f"[EngineManager] is_installed: rejected out-of-base path for '{engine_name}'"
            )
            return False
        exists = os.path.exists(engine_path)
        executable = os.access(engine_path, os.X_OK) if exists else False
        is_installed = exists and executable
        log.debug(
            f"[EngineManager] is_installed: {engine_name} = {is_installed} (exists={exists}, executable={executable}, path={engine_path})"
        )
        return is_installed

    def _imported_link_is_live(self, engine: EngineDefinition) -> bool:
        """Whether ``engines/<name>`` links to the engine's imported binary, and it runs.

        Not resolved through ``safe_under_base``: that guard follows the link
        and rejects it, because the target lies outside the engines dir by
        design. Nothing here is request-derived -- the link name and the
        target both come from the catalog entry -- so the link is compared
        with the catalog target directly.
        """
        link = self.engines_dir / engine.name
        target = engine.imported_binary_path
        live = (
            link.is_symlink()
            and os.path.realpath(link) == os.path.realpath(target)
            and Path(target).is_file()
            and os.access(target, os.X_OK)
        )
        log.debug(f"[EngineManager] is_installed: {engine.name} (imported) = {live}")
        return live

    def is_available(self, engine_name: str) -> bool:
        """Whether an engine can be selected to play.

        Single definition shared by the on-device engine picker and the web
        dropdowns/management list, so they never disagree on which engines are
        offered. An engine is available when it is a system package (e.g.
        Stockfish, provided via apt and resolved at launch regardless of the
        current PATH) or its binary is physically present (``is_installed``).

        This differs from ``is_installed``, which is strictly "the binary is
        present" and drives the management UI's install/uninstall state. System
        packages are always available even though their PATH-based
        ``is_installed`` check can fail under a service environment whose PATH
        omits ``/usr/games`` -- the reason the board previously dropped Stockfish
        from the picker.

        Args:
            engine_name: Name of the engine to check.

        Returns:
            True if the engine can be offered for selection.

        """
        if engine_name not in ENGINES:
            return False
        return ENGINES[engine_name].is_system_package or self.is_usable(engine_name)

    def has_required_nets(self, engine_name: str) -> bool:
        """Whether the engine's required companion nets are present on disk.

        True for any engine that declares no ``required_net`` (nothing to check).
        For a net-backed engine (Maia) it globs the declared net subdir under the
        engines directory and returns whether at least one net file exists.

        This is the "does it have weights" half of usability, kept separate from
        :meth:`is_installed` (binary present) so a binary-present-but-weightless
        Maia -- the state an install left when its weight download silently failed
        -- is detectable instead of masquerading as a healthy install.
        """
        engine = ENGINES.get(engine_name)
        if engine is None or engine.required_net is None:
            return True
        net = engine.required_net
        return any((self.engines_dir / net.subdir).glob(net.glob))

    def present_nets(self, engine_name: str) -> frozenset[str]:
        """Basenames of the engine's companion nets currently on disk.

        Empty for an engine that declares no ``required_net``. This is the raw
        on-disk fact that :meth:`has_required_nets` (any present) and
        :meth:`missing_nets` (expected minus present) are both derived from.
        """
        engine = ENGINES.get(engine_name)
        if engine is None or engine.required_net is None:
            return frozenset()
        net = engine.required_net
        return frozenset(path.name for path in (self.engines_dir / net.subdir).glob(net.glob))

    def missing_nets(self, engine_name: str) -> frozenset[str]:
        """Expected companion nets that are declared but absent on disk.

        The difference between "complete" and merely "usable": returns the
        entries of ``required_net.expected_files`` that are not present. Empty
        when the engine declares no required net, declares no expected set (the
        full set is unknown, so nothing specific can be named to fetch), or is
        already complete.

        This drives the OPTIONAL top-up -- fetching the specific nets a
        best-effort download skipped -- without treating a usable-but-incomplete
        engine as broken. "Broken" stays :meth:`needs_repair` (no usable net at
        all); an engine can have ``missing_nets`` yet not ``needs_repair``.
        """
        engine = ENGINES.get(engine_name)
        if engine is None or engine.required_net is None:
            return frozenset()
        expected = engine.required_net.expected_files
        if not expected:
            return frozenset()
        return frozenset(expected) - self.present_nets(engine_name)

    def is_usable(self, engine_name: str) -> bool:
        """Whether the engine can actually play: binary present AND nets present.

        :meth:`is_installed` only checks the binary. A net-backed engine
        additionally requires at least one net, so a weightless Maia is
        installed-but-not-usable. This is what gates offering an engine for play
        (see :meth:`is_available`); for engines with no required net it is exactly
        ``is_installed``.
        """
        if engine_name not in ENGINES:
            return False
        return self.is_installed(engine_name) and self.has_required_nets(engine_name)

    def needs_repair(self, engine_name: str) -> bool:
        """Installed (binary present) but missing required nets -> repairable.

        Distinguishes "not installed at all" (fresh-install case) from "installed
        but incomplete" (repair case): True only when the binary is present yet
        the required nets are absent. Drives the UI's Repair affordance and lets
        the management list flag the engine instead of silently offering an engine
        that will fail at move time. Always False for engines with no required
        net.
        """
        if engine_name not in ENGINES:
            return False
        return self.is_installed(engine_name) and not self.has_required_nets(engine_name)

    def can_repair(self, engine_name: str) -> bool:
        """Whether a net fetch (repair OR top-up) is both possible and worthwhile.

        True when the engine is installed, declares ``repair_commands``, and has
        something to fetch -- either it :meth:`needs_repair` (no usable net at
        all) OR it is usable but still :meth:`missing_nets` (some expected nets
        never arrived). One gate backs the API's repair endpoint so the SAME
        weights-only download serves both cases.

        The UI decides how loud to be from ``needs_repair`` + ``missing_nets``,
        not from this flag: a broken install shows an alarming "Repair", a usable
        install with stragglers shows a quiet "download N missing weights". A
        complete install has nothing missing, so this is False and neither action
        is offered.
        """
        if engine_name not in ENGINES:
            return False
        if not ENGINES[engine_name].repair_commands:
            return False
        if not self.is_installed(engine_name):
            return False
        return self.needs_repair(engine_name) or bool(self.missing_nets(engine_name))

    @staticmethod
    def _fetch_github_tags(repo_url: str | None, limit: int = 30) -> tuple:
        """Best-effort fetch of a GitHub repo's tags and default branch.

        Returns ``(tag_names, default_branch)``. On any failure -- no ``requests``,
        a non-GitHub URL, a network error, a rate-limit, or a non-200 -- returns
        ``([], None)`` so the refs endpoint degrades to locally-known refs (the pin,
        the working history, the default-branch option) instead of erroring. Tags
        are returned newest-first as GitHub orders them, capped at ``limit``.
        """
        parsed = parse_github_repo(repo_url)
        if parsed is None or not HAS_REQUESTS:
            return [], None
        owner, repo = parsed
        api = f"https://api.github.com/repos/{owner}/{repo}"
        tags: list[str] = []
        default_branch: str | None = None
        try:
            tags_resp = requests.get(f"{api}/tags", params={"per_page": limit}, timeout=15)
            if tags_resp.status_code == 200:
                tags = [t.get("name") for t in tags_resp.json() if t.get("name")]
            else:
                log.info(
                    f"[EngineManager] _fetch_github_tags: tags request returned {tags_resp.status_code} for {owner}/{repo}"
                )
            repo_resp = requests.get(api, timeout=15)
            if repo_resp.status_code == 200:
                default_branch = repo_resp.json().get("default_branch")
        except requests.RequestException as e:
            log.warning(
                f"[EngineManager] _fetch_github_tags: network error for {owner}/{repo}: {e}"
            )
            # Keep whatever was gathered before the failure (possibly nothing).
        return tags, default_branch

    def get_installed_ref(self, engine_name: str) -> str | None:
        """Return the ref the engine is currently recorded as installed from.

        None when not recorded (never installed via this path, or uninstalled).
        Thin accessor over the record store so the web layer needs no direct
        dependency on it.
        """
        return self._record_store.installed_ref(engine_name)

    def _tags_with_cache(self, repo_url: str | None) -> tuple:
        """Fetch GitHub tags, caching success and falling back to the cache on failure.

        A successful, non-empty fetch is cached (keyed by ``owner/repo``) and
        returned. When the fetch fails or yields nothing -- a rate-limit, an outage,
        or a fresh-boot network gap -- the last cached list is returned instead of
        degrading the picker to only locally-known refs. A genuinely tag-less repo
        (successful but empty) simply has nothing to cache or fall back to.

        Returns ``(tags, default_branch)``.
        """
        parsed = parse_github_repo(repo_url)
        repo_key = f"{parsed[0]}/{parsed[1]}" if parsed else None

        tags, default_branch = self._fetch_github_tags(repo_url)
        if tags:
            if repo_key:
                self._tag_cache.put(repo_key, tags, default_branch)
            return tags, default_branch

        if repo_key:
            cached = self._tag_cache.get(repo_key)
            if cached and cached.get("tags"):
                log.info(
                    f"[EngineManager] _tags_with_cache: fetch failed for {repo_key}; using cached tags"
                )
                # Prefer the freshly-fetched default branch if we got one, else the
                # cached value (a fetch can fail after the tags request succeeds).
                return cached["tags"], default_branch or cached.get("default_branch")
        return tags, default_branch

    def get_engine_refs(self, engine_name: str) -> dict:
        """Return the selectable git refs for an engine and their state flags.

        Combines live GitHub tags (best-effort) with the locally-known refs -- the
        catalog pin, the working-ref history, the installed ref -- so the tag picker
        can offer future releases while still marking which refs are known-working
        and which is installed. System packages and bundled engines (no repo_url)
        report ``source_installable=False`` and an empty ref list; the UI then omits
        the picker.

        Returns a JSON-serializable dict; see :func:`merge_ref_list` for the per-ref
        entry shape.
        """
        if engine_name not in ENGINES:
            return {"engine": engine_name, "source_installable": False, "refs": []}
        engine = ENGINES[engine_name]
        source_installable = not engine.is_system_package and engine.repo_url is not None
        if not source_installable:
            return {
                "engine": engine_name,
                "source_installable": False,
                "installed_ref": None,
                "recommended_ref": None,
                "default_branch": None,
                "refs": [],
            }

        installed_ref = self._record_store.installed_ref(engine_name)
        working = self._record_store.working_refs(engine_name)
        pin = engine.git_ref
        recommended = canonical_ref(engine)
        tags, default_branch = self._tags_with_cache(engine.repo_url)
        refs = merge_ref_list(
            recommended=recommended,
            installed_ref=installed_ref,
            pin=pin,
            working_refs=working,
            tags=tags,
            default_branch=default_branch,
        )
        return {
            "engine": engine_name,
            "source_installable": True,
            "installed_ref": installed_ref,
            "recommended_ref": recommended,
            "default_branch": default_branch,
            "refs": refs,
        }

    def install_engine(
        self,
        engine_name: str,
        progress_callback: Callable[[str], None] | None = None,
        stage_callback: Callable[[InstallStage, str, float | None], None] | None = None,
        ref: str | None = None,
        reuse_tree_at_ref: str | None = None,
    ) -> bool:
        """Install an engine.

        For system packages, uses apt-get.
        For source engines, clones repo and builds.

        Args:
            engine_name: Name of the engine to install
            progress_callback: Optional callback for free-text progress messages
                (legacy contract, retained for the queue path).
            stage_callback: Optional callback invoked with (stage, message,
                download_fraction) on each progress update. ``download_fraction``
                is 0..1 during a download (real byte progress) and None otherwise.
                Used by the web layer to drive the structured progress bar.
            ref: Optional git ref (tag/branch, or the :data:`DEFAULT_REF`
                sentinel for the default branch) to install for a source-built
                engine. None means the canonical ref (the catalog pin, or the
                default branch for unpinned engines) and preserves the prior
                behavior. A non-canonical ref forces a source build because the
                prebuilt archive only carries the canonical build. Ignored for
                system packages.
            reuse_tree_at_ref: The ref a preserved build tree is known to hold,
                when resuming a stopped install. The tree is reused only if this
                matches the ref being built; see ``_install_from_source``. None
                (the default) means an ordinary install, which always starts from
                a clean checkout.

        Returns:
            True if installation succeeded. False covers both a failure and a
            user-requested stop; call :meth:`was_stopped` to tell them apart.

        """
        log.info(f"[EngineManager] install_engine: Starting installation of '{engine_name}'")

        if engine_name not in ENGINES:
            log.error(
                f"[EngineManager] install_engine: Unknown engine '{engine_name}' - not in ENGINES dict"
            )
            self._install_error = f"Unknown engine: {engine_name}"
            return False

        engine = ENGINES[engine_name]

        self._installing_engine = engine_name
        self._install_error = None
        # Clear any stop left over from a previous install. Without this a stopped
        # install would poison the next one, which would die at its first monitored
        # command for no reason the user could see.
        self._stop_requested.clear()
        self._was_stopped = False

        log.info(
            f"[EngineManager] install_engine: Engine details - display_name='{engine.display_name}', "
            f"is_system_package={engine.is_system_package}, repo_url={engine.repo_url}"
        )

        # Reject unsupported architectures up front. Without this, an engine that
        # cannot build on this CPU (e.g. Berserk on 32-bit ARM) would fall through
        # to a source build and fail with a confusing downstream compiler error.
        arch = self._get_arch()
        unsupported = arch_unsupported_reason(
            engine, arch, has_neon=host_has_neon()
        ) or self.install_blocked_reason(engine_name)
        if unsupported is not None:
            self._install_error = unsupported
            log.warning(f"[EngineManager] install_engine: {unsupported}")
            self._installing_engine = None
            return False

        update_progress = self._make_progress_publisher(
            progress_callback, stage_callback, "Progress"
        )

        # Resolve which ref to build and record. ``ref`` is the user's selection
        # (or None for the canonical ref). The prebuilt archive carries only the
        # canonical build, so it can satisfy the request only when the request is
        # canonical; any other ref must build from source.
        resolved_ref = resolve_requested_ref(engine, ref)
        use_prebuilt = prebuilt_allowed_for_ref(engine, ref)
        log.info(
            f"[EngineManager] install_engine: requested ref={ref!r}, resolved={resolved_ref!r}, "
            f"prebuilt_allowed={use_prebuilt}"
        )

        # Time the whole attempt for the event log (the operator-facing "how long
        # did installing X take" record). `success` is initialized here so the
        # `finally` can report the outcome even if an exception skips its
        # assignment in the try body.
        install_started_at = time.monotonic()
        success = False
        installed_prebuilt = False

        try:
            if engine.is_system_package:
                log.info(
                    f"[EngineManager] install_engine: Using system package installation for '{engine_name}'"
                )
                success = self._install_system_package(engine, update_progress)
            elif engine.is_bundled:
                log.info(
                    f"[EngineManager] install_engine: Writing bundled launcher for '{engine_name}'"
                )
                success = self._install_bundled(engine, update_progress)
            elif engine.imported_binary_path:
                log.info(
                    f"[EngineManager] install_engine: Linking imported binary for '{engine_name}'"
                )
                success = self._install_imported(engine, update_progress)
            elif (
                engine.has_prebuilt
                and use_prebuilt
                and self._try_install_prebuilt(engine, update_progress)
            ):
                log.info(
                    f"[EngineManager] install_engine: Installed pre-built binary for '{engine_name}'"
                )
                installed_prebuilt = True
                # The archive carries no nets (the board fetches them from their
                # authors), so the binary is playable once they are down. A failed
                # download leaves lc0 in place for Repair: compiling would not fix
                # a network problem.
                success = not engine.repair_commands or self._download_nets(engine, update_progress)
            else:
                log.info(
                    f"[EngineManager] install_engine: Using source build installation for '{engine_name}'"
                )
                # A source build is the only install path that compiles, so it is
                # the only one that can OOM on a constrained board. Hold extra swap
                # (zram + temporary SD backstop) just for its duration; the apt and
                # prebuilt-download paths above need no extra memory and so do not
                # acquire it (avoiding pointless swap setup/teardown). This also
                # covers the prebuilt-fetch-failed fallback, which reaches here.
                #
                # The per-engine compile-memory guards (-j1/-j2) were removed in
                # favor of this swap, so a build now REQUIRES the extra memory. If
                # it cannot be reserved (helper missing, sudo grant absent, zram/
                # swapon failed), abort before compiling with a visible message
                # rather than running unguarded at full parallelism and OOM-ing --
                # failing loudly is preferable to a silent crash mid-build.
                with build_memory() as memory_ready:
                    if not memory_ready:
                        self._install_error = (
                            f"Could not reserve the extra memory needed to build "
                            f"{engine.display_name}. The install was stopped before "
                            f"compiling to avoid running out of memory. Update or "
                            f"reinstall Universal Chess so the build can reserve "
                            f"memory, then try again."
                        )
                        log.error(
                            "[EngineManager] install_engine: aborting source build for "
                            f"'{engine_name}': build memory could not be acquired"
                        )
                        success = False
                    else:
                        success = self._install_from_source(
                            engine,
                            update_progress,
                            ref_label=resolved_ref,
                            reuse_tree_at_ref=reuse_tree_at_ref,
                        )

            # Record the installed ref on success for source-built engines so the
            # UI can show what is installed and mark refs that have ever built
            # here as known-working. System packages have no ref concept.
            if success and not engine.is_system_package:
                self._record_store.record_install(engine_name, resolved_ref)
            # The notices describe a prebuilt; any other install replaced it.
            if success and not installed_prebuilt:
                self._remove_notices(engine_name)

            if success:
                log.info(
                    f"[EngineManager] install_engine: Successfully installed '{engine_name}' (ref={resolved_ref})"
                )
                # Probe-seed the writable .uci now so the Elo picker has a ladder
                # without waiting for first open (and without racing a client that
                # opened levels while the binary was still missing). Failure is
                # non-fatal -- the binary is installed and seeding stays
                # create-if-absent on first use -- but it is recorded and logged,
                # because an engine that installs and then will not start is
                # otherwise indistinguishable from a healthy one in the UI.
                from universalchess.services import engine_bootstrap, uci_schema

                # The binary was just replaced, so any cached UCI probe for it
                # describes the previous build. Dropping the cache here means a
                # reinstall that adds or removes options is reflected immediately
                # instead of relying on the binary's mtime having changed.
                uci_schema.clear_probe_cache()
                engine_bootstrap.initialize_profiles(
                    engine_name,
                    display_name=engine.display_name,
                )
            else:
                log.error(
                    f"[EngineManager] install_engine: Failed to install '{engine_name}' - error: {self._install_error}"
                )

            return success
        except InstallCancelled:
            # A deliberate stop, not an error. Caught ahead of the generic handlers
            # below so it cannot be reported as a subprocess or dependency failure,
            # which is what the user would otherwise be told for pressing Stop.
            self._was_stopped = True
            self._install_error = f"{engine.display_name} install stopped"
            log.info(
                f"[EngineManager] install_engine: '{engine_name}' stopped at the user's request"
            )
            return False
        except subprocess.TimeoutExpired as e:
            self._install_error = f"Command timed out: {e.cmd}"
            log.error(  # noqa: TRY400 - a command that outran its limit; the message names it
                f"[EngineManager] install_engine: Timeout during installation of '{engine_name}': {e}"
            )
            return False
        except subprocess.SubprocessError as e:
            self._install_error = f"Subprocess error: {e}"
            log.error(  # noqa: TRY400 - a command that failed; the message names it and its status
                f"[EngineManager] install_engine: Subprocess error during installation of '{engine_name}': {e}"
            )
            return False
        except OSError as e:
            # The traceback names the file operation that failed (a copy, a
            # chmod, a directory), which the message alone does not.
            self._install_error = f"OS error: {e}"
            log.exception(
                "[EngineManager] install_engine: OS error during installation of '%s'",
                engine_name,
            )
            return False
        except Exception as e:
            # Install boundary: a defect fails this install with its message, and
            # the finally below still cleans up and records the attempt.
            self._install_error = str(e)
            log.exception(
                "[EngineManager] install_engine: Unexpected exception during installation of '%s'",
                engine_name,
            )
            return False
        finally:
            self._installing_engine = None
            # Reclaim the source clone/build tree on every exit EXCEPT a stop.
            # Success has already copied the binary out, and a failure leaves a
            # partial tree that is useless and only wastes space -- both were the
            # reason for this cleanup (stale trees were found consuming hundreds of
            # MB on a constrained board). A stop is the one case where the tree is
            # the point: it holds the compile work that Resume exists to continue,
            # and its resume marker lives inside it, so reclaiming it here would
            # make Resume a synonym for Install.
            if not self._was_stopped:
                self._cleanup_build_dir(engine_name)
            # One persistent, timed record per install attempt (success or
            # failure), so the Settings event-log viewer can show what was
            # installed and how long it took. Ref is meaningful only for
            # source-built engines.
            elapsed_ms = int((time.monotonic() - install_started_at) * 1000)
            ref_suffix = (
                f" ({resolved_ref})" if (not engine.is_system_package and resolved_ref) else ""
            )
            if success:
                log_event(
                    "engine_install",
                    f"Installed {engine.display_name}{ref_suffix}",
                    level="info",
                    duration_ms=elapsed_ms,
                )
            else:
                detail = self._install_error or "unknown error"
                log_event(
                    "engine_install",
                    f"Install failed: {engine.display_name}{ref_suffix} - {detail}",
                    level="error",
                    duration_ms=elapsed_ms,
                )

    def _install_system_package(
        self, engine: EngineDefinition, update_progress: Callable[..., None]
    ) -> bool:
        """Install engine from system package.

        Args:
            engine: Engine definition
            update_progress: Callback for progress messages (msg, stage, fraction)

        Returns:
            True if installation succeeded

        """
        log.info(
            f"[EngineManager] _install_system_package: Installing '{engine.name}' via apt package '{engine.package_name}'"
        )
        update_progress(
            f"Installing {engine.display_name} from system package...", InstallStage.INSTALLING_DEPS
        )

        # Heal any interrupted dpkg transaction first; otherwise both the update
        # and install below abort on "dpkg was interrupted".
        if not self._recover_dpkg_or_abort(f"install {engine.display_name}"):
            return False

        # Install package through the pinned helper, which refreshes the index
        # and installs only allow-listed names. Going through it (rather than
        # sudo apt-get) is what makes this work on a board without blanket
        # passwordless sudo.
        update_progress(f"Installing {engine.package_name}...")
        log.info(
            f"[EngineManager] _install_system_package: Installing {engine.package_name} via {ENGINE_DEPS_HELPER.name}"
        )
        returncode, apt_output = self._install_packages(
            [engine.package_name], engine.display_name, update_progress
        )
        if returncode != 0:
            self._install_error = (
                apt_recovery.summarize_apt_error(apt_output, apt_output)
                or f"apt-get install failed with code {returncode}"
            )
            log.error(
                f"[EngineManager] _install_system_package: apt-get install failed with code {returncode}"
            )
            log.error(f"[EngineManager] _install_system_package: output: {apt_output.strip()}")
            return False

        log.info("[EngineManager] _install_system_package: apt-get install completed successfully")
        if apt_output.strip():
            log.debug(
                f"[EngineManager] _install_system_package: output: {apt_output.strip()[:200]}"
            )

        # Create symlink in engines directory
        system_path = shutil.which(engine.name)
        if system_path:
            log.info(
                f"[EngineManager] _install_system_package: Found system binary at {system_path}"
            )
            link_path = self.engines_dir / engine.name

            # Ensure engines directory exists
            if not self.engines_dir.exists():
                log.info(
                    f"[EngineManager] _install_system_package: Creating engines directory {self.engines_dir}"
                )
                self.engines_dir.mkdir(parents=True, exist_ok=True)

            if link_path.exists() or link_path.is_symlink():
                log.debug(
                    f"[EngineManager] _install_system_package: Removing existing file/symlink at {link_path}"
                )
                link_path.unlink(missing_ok=True)

            link_path.symlink_to(system_path)
            log.info(
                f"[EngineManager] _install_system_package: Created symlink {link_path} -> {system_path}"
            )
            update_progress(
                f"Created symlink: {link_path} -> {system_path}", InstallStage.INSTALLING_FILES
            )
        else:
            log.warning(
                f"[EngineManager] _install_system_package: Could not find '{engine.name}' in PATH after installation"
            )

        update_progress(
            f"{engine.display_name} installed successfully", InstallStage.INSTALLING_FILES
        )
        log.info(f"[EngineManager] _install_system_package: Successfully installed '{engine.name}'")
        return True

    def _install_bundled(
        self, engine: EngineDefinition, update_progress: Callable[..., None]
    ) -> bool:
        """Install a bundled engine by writing its launcher shim.

        A bundled engine ships with the application (a Python UCI wrapper in
        ``services.derived_engines`` that drives the installed Stockfish); there
        is nothing to download or compile. Installation just writes the
        executable launcher at ``engines/<name>`` that the board execs. The
        engine name doubles as the wrapper's policy argument, so one shared
        wrapper serves every bundled engine.

        Args:
            engine: Engine definition (``is_bundled`` is True).
            update_progress: Callback for progress messages (msg, stage, fraction).

        Returns:
            True once the launcher is written.

        """
        # Imported here (not at module top) to keep engine_manager's import graph
        # unchanged; the shim only needs paths, which is already a dependency.
        from universalchess.services.derived_engines.shim import install_shim

        log.info(f"[EngineManager] _install_bundled: Installing bundled engine '{engine.name}'")
        update_progress(f"Installing {engine.display_name}...", InstallStage.INSTALLING_FILES)

        self.engines_dir.mkdir(parents=True, exist_ok=True)
        launcher = install_shim(self.engines_dir, engine.name, engine.name)
        log.info(f"[EngineManager] _install_bundled: Wrote launcher {launcher}")

        update_progress(
            f"{engine.display_name} installed successfully", InstallStage.INSTALLING_FILES
        )
        return True

    def _install_imported(
        self, engine: EngineDefinition, update_progress: Callable[..., None]
    ) -> bool:
        """Install an engine another install provides, by linking ``engines/<name>`` to it.

        A link, not a copy: re-importing Original Centaur replaces the binary,
        and a copy would keep playing the old one. An existing entry at the
        link path is replaced.

        The engine is launched through the link before the install succeeds,
        and the link is removed again if it does not start. Without that, a
        board missing the 32-bit C++ runtime got an installed engine whose
        first game failed with ``libstdc++.so.6: cannot open shared object
        file`` and ended the Centaur session. The post-install profile seed is
        no substitute: it skips the launch when a profile config exists, and
        its failure does not fail the install.

        Args:
            engine: Engine definition with ``imported_binary_path`` set.
            update_progress: Callback for progress messages (msg, stage, fraction).

        Returns:
            True once the link is in place and the engine starts through it.

        """
        from universalchess.services.engine_registry import sanitize_reason_code
        from universalchess.services.uci_schema import EngineProbeError

        if engine.needs_armhf_runtime:
            # The long step on a 64-bit board (apt); the import names it the same way.
            update_progress("Installing 32-bit support...", InstallStage.INSTALLING_FILES)
            if not self._provision_armhf_runtime():
                self._install_error = ARMHF_RUNTIME_FAILED_MSG
                return False
        update_progress(f"Installing {engine.display_name}...", InstallStage.INSTALLING_FILES)
        log.info(
            f"[EngineManager] _install_imported: Linking '{engine.name}' to "
            f"{engine.imported_binary_path}"
        )
        self.engines_dir.mkdir(parents=True, exist_ok=True)
        link = self.engines_dir / engine.name
        if link.is_symlink() or link.exists():
            link.unlink()
        link.symlink_to(engine.imported_binary_path)
        try:
            self._probe_engine(str(link))
        except EngineProbeError as probe_error:
            link.unlink()
            # Warning: install_engine reports the failed install as the error.
            log.warning(
                f"[EngineManager] _install_imported: '{engine.name}' does not start: {probe_error}"
            )
            self._install_error = IMPORTED_ENGINE_DOES_NOT_START_MSG.format(
                display_name=engine.display_name,
                reason=sanitize_reason_code(probe_error.reason_code),
            )
            return False
        update_progress(
            f"{engine.display_name} installed successfully", InstallStage.INSTALLING_FILES
        )
        return True

    def install_blocked_reason(self, engine_name: str) -> str | None:
        """Why an engine cannot be installed on this board yet, or None.

        Separate from :func:`arch_unsupported_reason`: the architecture can run
        the engine, but something the user can provide is missing. Today that
        is only an imported engine whose provider has not been imported.
        """
        engine = ENGINES.get(engine_name)
        if engine is None or not engine.imported_binary_path:
            return None
        binary = engine.imported_binary_path
        if Path(binary).is_file() and os.access(binary, os.X_OK):
            return None
        return (
            f"{engine.display_name} comes from the Original Centaur software. "
            f"Import Original Centaur first, then install it."
        )

    def _notices_dir(self, engine_name: str) -> Path:
        """Where a prebuilt ``engine_name``'s license notices are kept on the board."""
        return self.engines_dir / ENGINE_NOTICES_DIRNAME / engine_name

    def installed_source_url(self, engine_name: str) -> str | None:
        """Return the source address of the installed prebuilt, or None if none is."""
        return read_source_url(self._notices_dir(engine_name))

    def _remove_notices(self, engine_name: str) -> None:
        """Remove the notices of a prebuilt that is no longer what is installed.

        A failure is logged and left: the engine itself is installed or removed
        as asked, and the stale notices only misdescribe it until the next try.
        """
        notices = self._notices_dir(engine_name)
        if not notices.exists():
            return
        try:
            shutil.rmtree(notices)
        except OSError as e:
            log.warning("[EngineManager] could not remove %s: %s", notices, e)

    def _get_arch(self) -> str:
        """Get the current architecture for pre-built binary selection.

        Thin instance wrapper over the module-level :func:`get_current_arch` so
        existing call sites keep working while the mapping lives in one place.

        Returns:
            'arm64' for 64-bit ARM, 'armhf' for 32-bit ARM

        """
        return get_current_arch()

    @staticmethod
    def _missing_packages(packages: list[str]) -> list[str]:
        """Return the subset of apt packages that are not currently installed.

        Uses ``dpkg-query`` (the local package database) rather than re-running apt,
        so it reports the actual installed state regardless of why an install failed.
        A package is considered present only when dpkg reports it ``install ok
        installed``; ``half-configured``/``unpacked``/absent all count as missing,
        because the build genuinely cannot rely on it.

        Args:
            packages: apt package names the build declared as dependencies.

        Returns:
            The names that are not fully installed, preserving input order.

        """
        missing: list[str] = []
        for pkg in packages:
            result = subprocess.run(  # noqa: S603  # nosec B603 B607
                ["dpkg-query", "-W", "-f=${Status}", pkg],  # noqa: S607
                capture_output=True,
                text=True,
                check=False,
            )
            if result.returncode != 0 or "install ok installed" not in result.stdout:
                missing.append(pkg)
        return missing

    def _recover_dpkg_or_abort(self, action: str) -> bool:
        """Finish any interrupted dpkg transaction before an apt step.

        A prior killed apt/dpkg run can leave the database half-configured, after
        which every apt operation aborts with "dpkg was interrupted, you must
        manually run 'dpkg --configure -a'" -- the failure that blocked the Zahak
        ``golang`` install. :func:`apt_recovery.recover_interrupted_dpkg` finishes
        that transaction in one shared place.

        Returns True if the caller may proceed with its apt command. Returns False
        only when recovery had to restart this service (our own package was
        half-configured, so configuring it re-runs our postinst). In that case the
        repair now runs out-of-process and will restart us, so the install cannot
        complete: a user-facing message is set and the caller must abort. A failed
        recovery still returns True so the subsequent apt step surfaces the genuine
        error instead of masking it.

        Args:
            action: what the user was doing, phrased to complete "You will need to
                <action> after the service restarts" (e.g. "install Arasan").

        """
        outcome = apt_recovery.recover_interrupted_dpkg()
        if outcome is RecoveryOutcome.DEFERRED_RESTART:
            self._install_error = (
                "Fixing incomplete install of Universal Chess. "
                f"You will need to {action} after the service restarts."
            )
            log.warning(
                f"[EngineManager] dpkg recovery deferred to a service restart; aborting '{action}'"
            )
            return False
        return True

    def _copy_extra_files(self, src_base: Path, patterns: list[str]) -> None:
        """Install an engine's ``extra_files`` from ``src_base`` into engines_dir.

        Each declared entry is resolved against ``src_base`` (a repo checkout or an
        extracted prebuilt archive's arch dir) via :func:`expand_extra_files`, which
        supports both literal names (personalities, books, weights) and glob
        patterns. Globs let version-specific files install without hardcoding a name
        -- Arasan's NNUE network filename changes per release, so a ``*.nnue`` glob
        installs whatever ref's network is present and lets non-pinned tags build.

        Matches are installed flat at ``engines_dir/<name>``, replacing any existing
        destination for directories. A literal entry that does not resolve is logged
        (likely a build that did not produce an expected file); a glob with no match
        is silently skipped (not necessarily an error).
        """
        for pattern in patterns:
            is_glob = any(ch in pattern for ch in "*?[")
            if not is_glob and not (src_base / pattern).exists():
                log.warning(
                    f"[EngineManager] _copy_extra_files: Declared extra not found: {src_base / pattern}"
                )
        for match in expand_extra_files(src_base, patterns):
            dst = self.engines_dir / match.name
            dst.parent.mkdir(parents=True, exist_ok=True)
            if match.is_dir():
                if dst.exists():
                    shutil.rmtree(dst)
                shutil.copytree(match, dst)
            else:
                shutil.copy2(match, dst)
            log.info(
                f"[EngineManager] _copy_extra_files: Installed extra '{match.name}' from {match}"
            )

    def _try_install_prebuilt(
        self, engine: EngineDefinition, update_progress: Callable[..., None]
    ) -> bool:
        """Try to install engine from pre-built binary.

        Downloads the engine binary from the latest GitHub release if available.
        Falls back to building from source if download fails.

        Args:
            engine: Engine definition
            update_progress: Callback for progress messages (msg, stage, fraction)

        Returns:
            True if pre-built binary was installed successfully

        """
        if not engine.has_prebuilt:
            log.debug(
                f"[EngineManager] _try_install_prebuilt: Engine '{engine.name}' has no pre-built binary"
            )
            return False

        if not HAS_REQUESTS:
            log.warning(
                "[EngineManager] _try_install_prebuilt: 'requests' module not available, cannot download pre-built"
            )
            return False

        machine = platform.machine()
        if not prebuilt_runs_on_cpu(machine):
            log.info(
                "[EngineManager] _try_install_prebuilt: prebuilts are not built for a %s CPU",
                machine,
            )
            return False

        arch = self._get_arch()
        archive_name = PREBUILT_ARCHIVE_NAME_TEMPLATE.format(arch=arch)

        log.info(
            f"[EngineManager] _try_install_prebuilt: Attempting to download pre-built '{engine.name}' for {arch}"
        )
        update_progress(
            f"Checking for pre-built {engine.display_name}...", InstallStage.CHECKING_PREBUILT
        )

        # Declared up front so the finally can reclaim them on every exit path
        # (including the early "binary not found" / network-error returns, which
        # previously leaked the downloaded archive and extract tree under
        # build_tmp).
        download_dir: Path | None = None
        extract_dir: Path | None = None
        try:
            # Scan the releases list (newest-first), not /releases/latest: the
            # latter 404s when only prereleases exist. Find the newest release
            # that actually carries this arch's engine archive.
            response = requests.get(GITHUB_RELEASES_URL, timeout=30)
            if response.status_code != 200:
                log.warning(
                    f"[EngineManager] _try_install_prebuilt: GitHub API returned {response.status_code}"
                )
                return False

            releases = response.json()
            release = find_prebuilt_release(releases, archive_name)

            if release is None:
                log.info(
                    "[EngineManager] _try_install_prebuilt: No signed release carries '%s'",
                    archive_name,
                )
                return False

            update_progress(f"Downloading {engine.display_name}...", InstallStage.DOWNLOADING, 0.0)
            log.info(
                f"[EngineManager] _try_install_prebuilt: Downloading from {release.archive_url}"
            )

            download_dir = Path(BUILD_TMP) / "prebuilt-download"
            download_dir.mkdir(parents=True, exist_ok=True)
            tmp_archive = download_dir / archive_name
            manifest_path = download_dir / CHECKSUMS_ASSET_NAME
            signature_path = download_dir / CHECKSUMS_SIGNATURE_ASSET_NAME

            def report_download(downloaded: int, total_size: int) -> None:
                update_progress(
                    f"Downloading {engine.display_name}... {(downloaded * 100) // total_size}%",
                    InstallStage.DOWNLOADING,
                    downloaded / total_size,
                )

            if not (
                self._download_release_file(release.archive_url, tmp_archive, report_download)
                and self._download_release_file(release.checksums_url, manifest_path)
                and self._download_release_file(release.signature_url, signature_path)
            ):
                return False

            # The archive's binaries run as the board's user, so nothing in it is
            # extracted until the release's signed manifest vouches for it.
            if not file_matches_signed_manifest(
                tmp_archive,
                archive_name,
                manifest_path,
                signature_path,
                signature_verifier=self._signature_verifier,
            ):
                log.warning(
                    "[EngineManager] _try_install_prebuilt: %s does not match its release's "
                    "signed %s; building from source",
                    archive_name,
                    CHECKSUMS_ASSET_NAME,
                )
                return False

            # Extract the archive
            update_progress(f"Extracting {engine.display_name}...", InstallStage.INSTALLING_FILES)
            log.info(f"[EngineManager] _try_install_prebuilt: Extracting {tmp_archive}")

            extract_dir = Path(BUILD_TMP) / "prebuilt"
            extract_dir.mkdir(parents=True, exist_ok=True)

            with tarfile.open(tmp_archive, "r:gz") as tar:
                tar.extractall(extract_dir, filter="data")

            archive_notices = extract_dir / arch / ENGINE_NOTICES_DIRNAME / engine.name
            if read_source_url(archive_notices) is None:
                log.warning(
                    "[EngineManager] _try_install_prebuilt: %s carries no license notices "
                    "and source address for %s; building from source",
                    archive_name,
                    engine.name,
                )
                return False

            # Find and copy the engine binary
            # For most engines: arch/engine_name (single binary)
            # For maia: arch/maia/ (directory with lc0 + maia_weights/)
            source_path = extract_dir / arch / engine.name

            if source_path.is_dir() and not (source_path / engine.binary_path).is_file():
                # An archive may carry an engine's files without its binary
                # (Maia's weights without lc0). Installing that would record
                # an engine with nothing to run.
                log.warning(
                    "[EngineManager] _try_install_prebuilt: %s has no %s; building from source",
                    source_path,
                    engine.binary_path,
                )
                return False
            if source_path.is_dir():
                # Engine is a directory (e.g., maia with lc0 + weights)
                dest_path = Path(self.engines_dir) / engine.name
                dest_path.parent.mkdir(parents=True, exist_ok=True)

                update_progress(
                    f"Installing {engine.display_name}...", InstallStage.INSTALLING_FILES
                )

                # Copy entire directory
                if dest_path.exists():
                    shutil.rmtree(dest_path)
                shutil.copytree(source_path, dest_path)

                # Make binaries executable
                for binary in dest_path.glob("*"):
                    if binary.is_file() and not binary.suffix:
                        os.chmod(binary, 0o755)  # noqa: S103  # nosec B103  # nosemgrep: python.lang.security.audit.insecure-file-permissions.insecure-file-permissions  # engine binary must be world-executable to run

                log.info(
                    f"[EngineManager] _try_install_prebuilt: Installed directory '{engine.name}'"
                )
            elif source_path.exists():
                missing = missing_extra_files(extract_dir / arch, engine.extra_files)
                if missing:
                    # The extras are part of what the engine runs on (Arasan's
                    # network, Rodent IV's personalities), so a binary without
                    # them is not an install.
                    log.warning(
                        "[EngineManager] _try_install_prebuilt: %s lacks %s for %s; "
                        "building from source",
                        archive_name,
                        ", ".join(missing),
                        engine.name,
                    )
                    return False
                dest_path = Path(self.engines_dir) / engine.name
                dest_path.parent.mkdir(parents=True, exist_ok=True)

                update_progress(
                    f"Installing {engine.display_name}...", InstallStage.INSTALLING_FILES
                )
                shutil.copy2(source_path, dest_path)
                os.chmod(dest_path, 0o755)  # noqa: S103  # nosec B103  # nosemgrep: python.lang.security.audit.insecure-file-permissions.insecure-file-permissions  # engine binary must be world-executable to run

                # Install any extra files shipped alongside the binary in the archive
                # (e.g. Arasan's NNUE network, Rodent IV's personalities/books). The
                # source build copies these from the repo; the prebuilt path copies the
                # equivalents staged at <arch>/<extra>, checked present above. The
                # same glob-aware helper is used as the source path so
                # version-specific names (e.g. *.nnue) resolve identically.
                self._copy_extra_files(extract_dir / arch, engine.extra_files)
            else:
                log.warning(
                    f"[EngineManager] _try_install_prebuilt: Binary not found at {source_path}"
                )
                return False

            notices_dest = self._notices_dir(engine.name)
            if notices_dest.exists():
                shutil.rmtree(notices_dest)
            shutil.copytree(archive_notices, notices_dest)

            log.info(
                f"[EngineManager] _try_install_prebuilt: Successfully installed pre-built '{engine.name}'"
            )
            update_progress(
                f"{engine.display_name} installed successfully (pre-built)",
                InstallStage.INSTALLING_FILES,
            )
            return True

        except requests.RequestException as e:
            log.warning(f"[EngineManager] _try_install_prebuilt: Network error: {e}")
            return False
        except (tarfile.TarError, OSError) as e:
            log.warning(f"[EngineManager] _try_install_prebuilt: Extract/install error: {e}")
            return False
        finally:
            # Reclaim the downloads and extract tree on every path. The
            # binary/extra files have already been copied into the engines dir by
            # the success path, so these are pure scratch. ignore_errors keeps
            # this from masking the real install outcome.
            for scratch in (extract_dir, download_dir):
                if scratch is not None:
                    shutil.rmtree(scratch, ignore_errors=True)

    @staticmethod
    def _download_release_file(
        url: str, dest: Path, on_progress: Callable[[int, int], None] | None = None
    ) -> bool:
        """Stream ``url`` into ``dest``; False when the server does not answer 200.

        ``on_progress(downloaded, total)`` is called after each chunk when the
        server states the size.
        """
        response = requests.get(url, stream=True, timeout=300)
        if response.status_code != 200:
            log.warning(
                "[EngineManager] _try_install_prebuilt: %s returned %s", url, response.status_code
            )
            return False
        total_size = int(response.headers.get("content-length", 0))
        downloaded = 0
        with open(dest, "wb") as f:
            for chunk in response.iter_content(chunk_size=8192):
                f.write(chunk)
                downloaded += len(chunk)
                if on_progress is not None and total_size > 0:
                    on_progress(downloaded, total_size)
        return True

    @staticmethod
    def _kill_process_group(proc: subprocess.Popen) -> None:
        """SIGKILL the process group led by ``proc`` and reap it.

        Build commands spawn children (``make`` -> compiler/linker). The build is
        launched with ``start_new_session=True`` so the whole tree shares a process
        group; killing the group on timeout avoids orphaning a compiler that would
        keep consuming a constrained board's CPU/RAM after the install gave up.
        """
        try:
            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            proc.kill()
        proc.wait()

    def _run_monitored_command(
        self,
        cmd: str | Sequence[str],
        cwd: Path,
        on_line: Callable[[str], None],
        *,
        stall_seconds: int = BUILD_STALL_SECONDS,
        ceiling_seconds: int = MIN_BUILD_CEILING_SECONDS,
        read_processes: Callable[[int], Mapping[int, ProcessInfo]] | None = None,
        on_progress: Callable[[BuildProgress], None] | None = None,
        read_reported_progress: Callable[[], ReportedBuildProgress] | None = None,
    ) -> tuple[int, str]:
        """Run one long command, streaming combined stdout+stderr line-by-line.

        Used for every step that can run for minutes: source builds and the apt
        dependency install. A string is run through a shell (build recipes need
        ``&&`` and redirects); a sequence is executed directly, which is what the
        dependency install uses so its package arguments never reach a shell.

        A build on a constrained board can run for many minutes producing no
        captured output until it finishes -- Rodent IV on a Pi Zero W emits one line
        across 13m31s -- so neither the UI nor a deadline can rely on output.
        Progress and liveness are therefore read from the command's own process
        tree each second (see :mod:`services.build_progress`) and reported through
        ``on_progress``.

        Two independent limits end a command:

        - ``stall_seconds``: no liveness signal (unit, output, CPU time, or bytes)
          for that long. This is what catches a genuinely wedged build, and it is
          the limit that matters -- the previous fixed wall-clock budget killed a
          healthy 831s compile at 600s and let a hung Maia install run for 2 hours.
        - ``ceiling_seconds``: a backstop for a command that spins forever while
          consuming CPU, which no progress signal can distinguish from work. It is
          a starting point, not a budget: every time the build finishes more work
          the deadline is pushed out past the projected finish (see
          :class:`BuildCeiling`), because a fixed ceiling is a guess about the
          hardware and killed a healthy Maia build at four hours. A build that
          stops finishing work stops earning time, so the backstop still bites.

        On either, the whole process group is killed and ``TimeoutExpired`` is
        raised carrying the output tail, so the failure message can say what the
        build was last doing rather than only how long it ran.

        Returns ``(returncode, tail)`` where ``tail`` is the last
        :data:`_BUILD_TAIL_LINES` lines of output (stdout and stderr are merged so
        the real error -- e.g. the OOM "compile: signal: killed" line -- is
        captured regardless of stream).
        """
        # A sequence runs without a shell; only the static build recipes, which
        # need shell operators, are passed as a string.
        use_shell = isinstance(cmd, str)
        proc = subprocess.Popen(  # noqa: S603  # cmd is from the static in-module engine registry (build_commands) or the pinned deps helper, never user input
            cmd,
            # A shell only for the static build recipes, which need &&/pipes/redirects.
            # Package installs pass an argv sequence and so never reach a shell.
            shell=use_shell,  # nosec B602  # nosemgrep: python.lang.security.audit.subprocess-shell-true.subprocess-shell-true
            cwd=str(cwd),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1,
            start_new_session=True,
            # Centralized compile parallelism (MAKEFLAGS/GOFLAGS); see _build_env.
            env=_build_env(),
        )
        tail: deque[str] = deque(maxlen=_BUILD_TAIL_LINES)
        line_q: Queue = Queue()

        def _reader() -> None:
            # proc.stdout is line-buffered text; iteration yields whole lines.
            for raw in proc.stdout:  # type: ignore[union-attr]
                line_q.put(raw.rstrip("\n"))
            line_q.put(None)  # EOF sentinel

        reader = threading.Thread(target=_reader, daemon=True)
        reader.start()

        sample_processes = read_processes or (lambda _root_pid: read_process_table())
        started_at = time.monotonic()
        tracker = BuildProgressTracker(root_pid=proc.pid, source_root=cwd, started_at=started_at)
        ceiling = BuildCeiling(started_at=started_at, base_seconds=ceiling_seconds)
        last_sampled_at = 0.0

        while True:
            now = time.monotonic()
            # Checked before the deadlines, and on every turn rather than only on
            # the once-a-second sample, so a stop takes effect within one poll
            # slice instead of waiting on a build that may be healthy enough to
            # refresh its liveness signal forever. Killing the group (not just the
            # shell) is what stops the compiler underneath it.
            if self._stop_requested.is_set():
                self._kill_process_group(proc)
                raise InstallCancelled
            if now >= ceiling.deadline():
                self._kill_process_group(proc)
                raise subprocess.TimeoutExpired(cmd, int(now - started_at), output="\n".join(tail))
            # Sampled about once a second: fine enough to catch short translation
            # units, cheap enough to be irrelevant beside a compile.
            if now - last_sampled_at >= 1.0:
                last_sampled_at = now
                tracker.record(sample_processes(proc.pid), now)
                observed = tracker.progress(now)
                if on_progress is not None:
                    on_progress(observed)
                fraction, eta_seconds = _best_outlook(
                    observed,
                    None if read_reported_progress is None else read_reported_progress(),
                )
                ceiling.note_progress(now, fraction, eta_seconds)
                if now - tracker.last_activity_at >= stall_seconds:
                    self._kill_process_group(proc)
                    raise subprocess.TimeoutExpired(cmd, stall_seconds, output="\n".join(tail))
            try:
                item = line_q.get(timeout=0.5)
            except Empty:  # noqa: S112  # expected hot path; logging each empty poll slice would flood logs during a multi-minute silent compile
                # No build output within this poll slice; re-sample and re-check.
                continue
            if item is None:
                break
            tail.append(item)
            tracker.note_output(time.monotonic())
            on_line(item)

        proc.wait()
        if proc.stdout:
            proc.stdout.close()
        return proc.returncode, "\n".join(tail)

    def _describe_build_timeout(self, timeout: subprocess.TimeoutExpired) -> str:
        """Turn a killed build into a message that says what it was doing.

        "Build timed out after 600s" was the entire failure report from the field,
        and it could not distinguish a build that was still compiling from one that
        was wedged -- the output tail was collected and then discarded. Naming the
        last thing the build printed is what makes the two tellable apart.
        """
        seconds = int(timeout.timeout)
        reason = (
            f"Build stalled: no progress for {seconds}s"
            if seconds <= BUILD_STALL_SECONDS
            else f"Build exceeded its {seconds}s limit"
        )
        tail = (timeout.output or "").strip()
        if not tail:
            return reason
        last_line = tail.splitlines()[-1].strip()
        return f"{reason} (last output: {last_line[:120]})"

    def _make_progress_publisher(
        self,
        progress_callback: Callable[[str], None] | None,
        stage_callback: Callable[..., None] | None,
        log_label: str,
    ) -> Callable[..., None]:
        """Return the ``update_progress`` every install and repair step publishes to.

        Remembers the last stage, so a step that only has a message to report keeps
        the stage it is in rather than clearing it.

        Measurements are forwarded by keyword without being named here. They were
        previously listed explicitly in two identical copies of this closure, which
        had to be edited in step with every producer and with the web layer's own
        callback: adding the dependency reading updated the producer but not these,
        so the first apt progress report raised ``TypeError: update_progress() got
        an unexpected keyword argument 'deps_fraction'`` and killed the install it
        was meant to display. The install-state store names the fields it accepts,
        so an unknown one still fails loudly -- at the one place that owns them.
        """
        current_stage = InstallStage.STARTING

        def update_progress(
            msg: str,
            stage: InstallStage | None = None,
            fraction: float | None = None,
            **measurements: float | None,
        ) -> None:
            nonlocal current_stage
            if stage is not None:
                current_stage = stage
            self._install_progress = msg
            log.info(f"[EngineManager] [{log_label}] {msg}")
            if progress_callback:
                progress_callback(msg)
            if stage_callback:
                stage_callback(current_stage, msg, fraction, **measurements)

        return update_progress

    def _make_deps_progress_updater(
        self,
        display_name: str,
        update_progress: Callable[..., None],
    ) -> Callable[[str], None]:
        """Return an ``on_line`` callback that publishes the dependency install.

        Every line the helper and apt produce reaches the banner: the ones apt
        marks as progress move the bar and are shown as what apt says it is doing,
        and the rest are shown as-is. Before this, the whole step ran with its
        output captured and discarded, so the longest silent part of an install
        displayed nothing and then failed with a bare timeout.
        """
        reader = AptProgressReader()
        last_update = {"at": 0.0}

        def on_line(line: str) -> None:
            carries_progress = reader.read_line(line)
            text = line.strip()
            if not text:
                return
            now = time.monotonic()
            if now - last_update["at"] < _BUILD_PROGRESS_THROTTLE_SECONDS:
                return
            last_update["at"] = now

            progress = reader.progress()
            if carries_progress:
                # Before apt's first measurement there is a known step but no
                # reading, so name the step rather than showing a placeholder.
                detail = progress.activity or _DEPS_PHASE_TEXT.get(progress.phase, "working")
                update_progress(
                    f"Installing {display_name} dependencies: {detail}",
                    InstallStage.INSTALLING_DEPS,
                    deps_fraction=progress.fraction,
                )
                return
            # The helper tags its own output; keeping that tag would double up with
            # the step name this message already carries.
            detail = text.removeprefix(f"{ENGINE_DEPS_HELPER.name}:").strip()
            update_progress(
                f"Installing {display_name} dependencies: {detail[:80]}",
                InstallStage.INSTALLING_DEPS,
            )

        return on_line

    def _install_packages(
        self,
        packages: list[str],
        display_name: str,
        update_progress: Callable[..., None],
    ) -> tuple[int, str]:
        """Install apt ``packages`` through the pinned helper, streaming progress.

        Returns ``(returncode, tail)``. A stall or the ceiling surfaces as a
        non-zero result carrying what apt was last doing, rather than as an
        exception: the caller already verifies the packages are actually present
        afterwards and has a repair path, and that check is the authority on
        whether the step succeeded.
        """
        try:
            return self._run_monitored_command(
                engine_deps_command(packages),
                SCRIPTS_DIR,
                self._make_deps_progress_updater(display_name, update_progress),
                stall_seconds=DEPS_STALL_SECONDS,
                ceiling_seconds=DEPS_CEILING_SECONDS,
            )
        except subprocess.TimeoutExpired as timeout:
            log.warning(
                "[EngineManager] _install_packages: package install gave up after %ds",
                int(timeout.timeout),
            )
            return 1, (timeout.output or "").strip()

    def _make_observed_progress_updater(
        self,
        display_name: str,
        update_progress: Callable[..., None],
    ) -> Callable[[BuildProgress], None]:
        """Return an ``on_progress`` callback that publishes observed build progress.

        Reports the real completed fraction and a remaining-time estimate projected
        from work already done, which is what replaces pacing the bar against a
        hand-written estimate. Readings from an unobservable toolchain are dropped so
        the caller keeps its time-based fallback rather than being pinned at zero.
        Throttled for the same reason as the line updater: each update persists state
        to the SD card.
        """
        last_update = {"at": 0.0}

        def on_progress(progress: BuildProgress) -> None:
            if not progress.observed or progress.fraction is None:
                return
            now = time.monotonic()
            if now - last_update["at"] < _BUILD_PROGRESS_THROTTLE_SECONDS:
                return
            last_update["at"] = now
            message = f"Building {display_name}"
            if progress.current_unit:
                unit = os.path.basename(progress.current_unit)
                # A total counted from the source directories seen so far grows
                # when the build reaches one it had not touched yet, so it is
                # marked as approximate. Without the mark that rise reads as the
                # "module 1 of 1, module 2 of 2" fault it replaced.
                total = (
                    (
                        f"{progress.units_total}"
                        if progress.total_is_exact
                        else f"~{progress.units_total}"
                    )
                    if progress.units_total
                    else "?"
                )
                # Elapsed on this module rather than a percentage of it: a compiler
                # exposes no progress within a translation unit, so any percentage
                # here would be modelled, not measured. A percent of the overall
                # count would only restate "N of M" in different digits.
                message = (
                    f"{message}: module {progress.units_finished + 1} of {total} "
                    f"- {unit} ({_format_duration(progress.current_unit_seconds)})"
                )
            update_progress(
                message,
                InstallStage.BUILDING,
                build_fraction=progress.fraction,
                build_eta_seconds=progress.eta_seconds,
            )

        return on_progress

    def _make_output_progress_updater(
        self,
        display_name: str,
        update_progress: Callable[..., None],
        *,
        download_stage: InstallStage,
        default_stage: InstallStage = InstallStage.BUILDING,
        build_reports: BuildReportReader | None = None,
    ) -> Callable[[str], None]:
        """Return an ``on_line`` callback that reports whatever a line carries.

        One build-output stream can carry three different kinds of information, and
        an engine script emits all three: byte counts from its downloader, its own
        report of how many compilation units it has finished, and ordinary log
        chatter. This reads all three, so the fresh-install path and the in-place
        repair path cannot drift apart in what they understand -- before it was
        shared, repair read download bytes and install did not, so the nine weight
        files a fresh Maia install fetches reported no byte progress at all.

        Each line is attributed to the stage its content belongs to, taken from the
        reader that recognised it rather than from whatever ran last:

        - download bytes go to ``download_stage``. Callers pass the band that is
          correct for *when* they download: a repair is nothing but a download, so it
          uses the wide DOWNLOADING band, while a fresh install fetches nets only
          after compiling and so must use a band above BUILDING's ceiling or the bar
          would retreat by sixty points.
        - a published unit count drives BUILDING, and is preferred over process
          observation because it is exact where observation is inferential -- and it
          is the only progress available at all for a toolchain that cannot be
          watched per unit (see :class:`BuildReportReader`).
        - anything else refreshes the message under ``default_stage`` without
          asserting a fraction, so a script's logging stays visible and the
          time-based fallback is left intact.

        Updates are throttled because each one persists install state to the SD card
        and build output is chatty.

        ``build_reports`` may be supplied by a caller that also needs the reader's
        readings -- the build path judges its ceiling by them -- so that both uses
        read one reader rather than two that would each see half the output.
        """
        downloads = DownloadProgressReader()
        if build_reports is None:
            build_reports = BuildReportReader()
        last_update = {"at": 0.0}
        # Set once the producer announces a file, so later unrecognised output is
        # attributed to the fetch rather than to a build that has already finished.
        fetching = {"started": False}

        def on_line(line: str) -> None:
            is_download = downloads.read_line(line)
            is_build_report = build_reports.read_line(line)
            text = line.strip()
            if not text:
                return
            progress = downloads.progress()
            if progress.file_index:
                fetching["started"] = True
            now = time.monotonic()
            if now - last_update["at"] < _BUILD_PROGRESS_THROTTLE_SECONDS:
                return
            last_update["at"] = now

            # Anything the download reader recognised is reported here and never
            # falls through, or the raw sentinel would be printed as build chatter.
            if is_download:
                update_progress(
                    _describe_download(display_name, progress),
                    download_stage,
                    progress.fraction,
                )
                return

            if is_build_report:
                reported = build_reports.progress(now)
                if reported.fraction is not None:
                    update_progress(
                        f"Building {display_name}: module "
                        f"{reported.units_finished} of {reported.units_total} "
                        f"({reported.fraction * 100:.0f}%)"
                        f"{_describe_remaining(reported.eta_seconds)}",
                        InstallStage.BUILDING,
                        build_fraction=reported.fraction,
                        build_eta_seconds=reported.eta_seconds,
                    )
                    return

            stage = download_stage if fetching["started"] else default_stage
            update_progress(
                f"{_STAGE_VERBS[stage]} {display_name}: {text[:80]}",
                stage,
            )

        return on_line

    def repair_engine(
        self,
        engine_name: str,
        progress_callback: Callable[[str], None] | None = None,
        stage_callback: Callable[[InstallStage, str, float | None], None] | None = None,
    ) -> bool:
        """Repair an installed-but-incomplete engine in place.

        The narrow case this exists for: a net-backed engine (Maia) whose binary
        is present but whose companion nets are missing -- the state an install
        left when its weight download silently failed (the historical raw/main
        404). Rather than force a 45-60 min full rebuild, this runs the engine's
        ``repair_commands`` (for Maia, ``build-maia.sh --weights-only``) to fetch
        just the nets into the existing install, then VERIFIES the nets are
        present so a repair that did not actually fetch nets is reported as a
        failure instead of a false success.

        Reuses the install progress plumbing (``stage_callback``) so the web
        progress bar/banner reflect a repair exactly like an install.

        Args:
            engine_name: Engine to repair.
            progress_callback: Optional free-text progress callback (legacy shape).
            stage_callback: Optional ``(stage, message, fraction)`` callback that
                drives the structured progress UI.

        Returns:
            True only when every repair command succeeds AND the required nets are
            present afterward.

        """
        log.info(f"[EngineManager] repair_engine: Starting repair of '{engine_name}'")

        if engine_name not in ENGINES:
            self._install_error = f"Unknown engine: {engine_name}"
            log.error(f"[EngineManager] repair_engine: Unknown engine '{engine_name}'")
            return False

        engine = ENGINES[engine_name]
        if not engine.repair_commands:
            self._install_error = f"{engine.display_name} does not support repair."
            log.warning(f"[EngineManager] repair_engine: '{engine_name}' has no repair_commands")
            return False

        self._installing_engine = engine_name
        self._install_error = None
        update_progress = self._make_progress_publisher(progress_callback, stage_callback, "Repair")

        try:
            update_progress(f"Repairing {engine.display_name}...", InstallStage.DOWNLOADING)
            if not self._download_nets(engine, update_progress):
                return False
            update_progress(
                f"{engine.display_name} repaired successfully", InstallStage.INSTALLING_FILES
            )
            log.info(f"[EngineManager] repair_engine: Successfully repaired '{engine_name}'")
            return True
        finally:
            self._installing_engine = None

    def _download_nets(
        self, engine: EngineDefinition, update_progress: Callable[..., None]
    ) -> bool:
        """Run the engine's ``repair_commands`` to fetch its nets into the install.

        Shared by :meth:`repair_engine` and the prebuilt install, whose archive
        carries Maia's lc0 and none of its nets. Sets ``_install_error`` on
        failure.

        Returns:
            True only when every command exits 0 AND the required nets are on
            disk afterward: a zero exit is not proof the nets arrived (a
            transient path, a partial fetch).

        """
        # The commands write into the install dir; the engines dir is a stable,
        # existing cwd for them.
        self.engines_dir.mkdir(parents=True, exist_ok=True)
        # The commands are downloads, so their progress is real bytes rather than
        # translation units. They share the stall detection: a transfer that has
        # stopped moving bytes is what should end it, not a wall-clock budget
        # (Maia's was 2 hours for what measures ~12MB over Wi-Fi).
        on_line = self._make_output_progress_updater(
            engine.display_name,
            update_progress,
            download_stage=InstallStage.DOWNLOADING,
            default_stage=InstallStage.DOWNLOADING,
        )
        ceiling_seconds = build_ceiling_seconds(engine)
        for i, cmd in enumerate(engine.repair_commands):
            log.info(
                f"[EngineManager] _download_nets: Running command "
                f"{i + 1}/{len(engine.repair_commands)}: {cmd}"
            )
            try:
                returncode, tail = self._run_monitored_command(
                    cmd,
                    self.engines_dir,
                    on_line,
                    stall_seconds=BUILD_STALL_SECONDS,
                    ceiling_seconds=ceiling_seconds,
                )
            except subprocess.TimeoutExpired as timeout:
                self._install_error = (
                    f"Downloading {engine.display_name}'s files stalled: "
                    f"no progress for {int(timeout.timeout)}s"
                )
                log.error(f"[EngineManager] _download_nets: {self._install_error}: {cmd}")  # noqa: TRY400 - a download that stalled; the message says for how long
                return False
            if returncode != 0:
                detail = tail.strip()[-160:] or f"exit code {returncode}"
                self._install_error = f"Downloading {engine.display_name}'s files failed: {detail}"
                log.error(f"[EngineManager] _download_nets: command failed ({returncode}): {cmd}")
                log.error(f"[EngineManager] _download_nets: output tail:\n{tail[-1000:]}")
                return False

        if not self.has_required_nets(engine.name):
            self._install_error = (
                f"{engine.display_name}'s download completed but its required "
                f"files are still missing."
            )
            log.error(f"[EngineManager] _download_nets: nets still missing for '{engine.name}'")
            return False
        return True

    def _install_from_source(
        self,
        engine: EngineDefinition,
        update_progress: Callable[..., None],
        ref_label: str | None = None,
        reuse_tree_at_ref: str | None = None,
    ) -> bool:
        """Install engine by building from source.

        Args:
            engine: Engine definition
            update_progress: Callback for progress messages (msg, stage, fraction)
            ref_label: Resolved ref label to build (a tag/branch, or the
                :data:`DEFAULT_REF` sentinel for the default branch). None falls
                back to the catalog ``git_ref`` (the legacy behavior). The
                :data:`DEFAULT_REF` sentinel maps to an unpinned clone even for a
                pinned engine, so the latest code can be tried from the UI.
            reuse_tree_at_ref: Ref that an existing, preserved build tree is known
                to hold. Only when it equals ``ref_label`` is that tree kept and
                built on; see the clean-clone rule below.

        Returns:
            True if installation succeeded

        """
        # The effective git ref drives the clone: a real tag/branch is passed to
        # ``--branch``; None clones the default branch. When the caller requests a
        # ref it overrides the catalog pin (that is the point of the tag picker).
        effective_git_ref = (
            git_ref_for_label(ref_label) if ref_label is not None else engine.git_ref
        )
        log.info(
            f"[EngineManager] _install_from_source: ref_label={ref_label!r} -> effective_git_ref={effective_git_ref!r}"
        )
        log.info(f"[EngineManager] _install_from_source: Starting source build for '{engine.name}'")
        log.info(f"[EngineManager] _install_from_source: Repo URL: {engine.repo_url}")
        log.info(f"[EngineManager] _install_from_source: Build commands: {engine.build_commands}")
        log.info(f"[EngineManager] _install_from_source: Binary path: {engine.binary_path}")

        # Ensure build directory exists
        log.debug(
            f"[EngineManager] _install_from_source: Creating build temp directory {self.build_tmp}"
        )
        self.build_tmp.mkdir(parents=True, exist_ok=True)
        repo_dir = self.build_tmp / engine.name
        log.debug(f"[EngineManager] _install_from_source: Repo directory: {repo_dir}")

        # Install build dependencies.
        #
        # A failed dependency install must abort the build. Previously this only
        # logged a warning and continued, so a missing build tool surfaced much later
        # as a cryptic compiler/Makefile error from the *build* step (e.g. Ethereal
        # and Demolito died with "clang: not found", Arasan with "No 'bc' found")
        # rather than an actionable "could not install <pkg>". The apt failure was
        # usually environmental -- e.g. a half-configured package wedging apt, or the
        # dpkg lock held -- which the cryptic build error completely hid. Verify the
        # packages are actually present after the install and stop with a clear
        # message naming what is missing if not.
        if engine.dependencies:
            update_progress("Installing build dependencies...", InstallStage.INSTALLING_DEPS)
            # Heal any interrupted dpkg transaction first; otherwise the apt-get
            # below aborts on "dpkg was interrupted" (the Zahak golang failure).
            if not self._recover_dpkg_or_abort(f"install {engine.display_name}"):
                return False
            deps = " ".join(engine.dependencies)

            def run_apt_install() -> tuple[int, str]:
                """Run the dependency install. Isolated so the fix-broken retry
                reuses the exact command instead of duplicating it.
                """
                return self._install_packages(
                    engine.dependencies, engine.display_name, update_progress
                )

            log.info(f"[EngineManager] _install_from_source: Installing dependencies: {deps}")
            returncode, apt_output = run_apt_install()
            if returncode != 0:
                log.warning(
                    f"[EngineManager] _install_from_source: Dependency install returned non-zero ({returncode})"
                )
                log.warning(
                    f"[EngineManager] _install_from_source: Dependency output: {apt_output.strip()}"
                )
            else:
                log.info(
                    "[EngineManager] _install_from_source: Dependencies installed successfully"
                )

            missing = self._missing_packages(engine.dependencies)
            if missing:
                # apt may have aborted because the system already held broken
                # dependencies ("E: Unmet dependencies. Try 'apt --fix-broken
                # install'..." -- the Zahak golang failure). Run apt's own
                # recommended remedy once and retry before giving up. attempt_fix_broken
                # never claims the specific package was resolved, so a genuinely
                # unsatisfiable environment still surfaces the real error below.
                fix_outcome = apt_recovery.attempt_fix_broken()
                if fix_outcome is RecoveryOutcome.DEFERRED_RESTART:
                    self._install_error = (
                        "Fixing incomplete install of Universal Chess. "
                        f"You will need to install {engine.display_name} after the service restarts."
                    )
                    log.warning(
                        "[EngineManager] _install_from_source: fix-broken deferred to a service "
                        f"restart; aborting install of {engine.display_name}"
                    )
                    return False
                if fix_outcome is RecoveryOutcome.PROCEEDED:
                    log.info(
                        "[EngineManager] _install_from_source: retrying dependency install after 'apt-get install -f'"
                    )
                    _returncode, apt_output = run_apt_install()
                    missing = self._missing_packages(engine.dependencies)

            if missing:
                # Surface the salient apt diagnostic lines (the offending package and
                # unmet relationship) so the real cause -- not just apt's generic
                # advice -- is visible in the install-error UI. Full output is in the
                # log above.
                # stderr is merged into the streamed output, so the tail is the
                # only place the diagnostic can be; pass it as both halves rather
                # than pretending the streams are still separate.
                apt_err = apt_recovery.summarize_apt_error(apt_output, apt_output)
                self._install_error = (
                    f"Could not install required build dependencies: {', '.join(missing)}. "
                    f"apt error: {apt_err}"
                    if apt_err
                    else f"Could not install required build dependencies: {', '.join(missing)}."
                )
                log.error(
                    f"[EngineManager] _install_from_source: Missing dependencies after install: {missing}"
                )
                return False
        else:
            log.debug("[EngineManager] _install_from_source: No dependencies to install")

        # A build tied to a specific ref must build from exactly that ref. Reusing a
        # leftover checkout from a previous install -- possibly a different ref, or a
        # tree with stale object files from another BUILD_TYPE -- would silently build
        # the wrong thing. Shallow tag clones also cannot be `git pull`-ed onto a new
        # tag cleanly. So start from a clean clone whenever a specific ref is targeted
        # (a catalog pin, or any ref the user picked -- including explicitly choosing
        # the default branch after a previous tagged install).
        #
        # Resuming a stopped install is the one exemption. Its tree was left behind
        # deliberately and its ref was recorded at the time, so when that recorded
        # ref is the ref now being built the tree is known to be the right one and
        # is kept -- which is the entire value of resuming, since the object files
        # and cargo target dir are what make the second attempt short. Every
        # catalog install resolves to some ref, so without this exemption a resume
        # would always re-clone and discard the work it exists to continue. The
        # match is required rather than assumed: building v25.5 on a preserved
        # v25.4 checkout would produce a binary of the wrong version while the UI
        # reported the requested one, a failure nothing downstream could detect.
        resuming_same_ref = reuse_tree_at_ref is not None and reuse_tree_at_ref == ref_label
        must_clean_clone = not resuming_same_ref and (
            ref_label is not None or effective_git_ref is not None
        )
        if resuming_same_ref:
            log.info(
                f"[EngineManager] _install_from_source: Resuming at {ref_label!r}; "
                f"reusing the preserved build tree {repo_dir}"
            )
        if must_clean_clone and engine.repo_url is not None and repo_dir.exists():
            log.info(
                f"[EngineManager] _install_from_source: Targeting ref {effective_git_ref or 'default branch'}; removing stale checkout {repo_dir}"
            )
            shutil.rmtree(repo_dir, ignore_errors=True)

        # Clone or update repository (skip if repo_url is None - engine uses custom build script)
        if engine.repo_url is None:
            log.info(
                "[EngineManager] _install_from_source: No repo_url - engine uses custom build script"
            )
            # Ensure repo_dir exists for build commands that might need a working directory
            repo_dir.mkdir(parents=True, exist_ok=True)
        elif repo_dir.exists():
            update_progress(f"Updating {engine.display_name} source...", InstallStage.CLONING)
            log.info(
                f"[EngineManager] _install_from_source: Repo exists, running git pull in {repo_dir}"
            )
            result = subprocess.run(  # nosec B603 B607
                ["git", "pull"],  # noqa: S607
                cwd=repo_dir,
                capture_output=True,
                text=True,
                timeout=120,
                check=False,
            )
            if result.returncode != 0:
                log.warning(
                    f"[EngineManager] _install_from_source: git pull failed ({result.returncode}): {result.stderr.strip()}"
                )
                # Try to continue anyway - maybe just network issue
            else:
                log.info("[EngineManager] _install_from_source: git pull successful")

            # Update submodules if needed
            if engine.clone_with_submodules:
                update_progress("Updating submodules...", InstallStage.CLONING)
                log.info("[EngineManager] _install_from_source: Updating submodules")
                result = subprocess.run(  # nosec B603 B607
                    ["git", "submodule", "update", "--init", "--recursive"],  # noqa: S607
                    cwd=repo_dir,
                    capture_output=True,
                    text=True,
                    timeout=300,
                    check=False,
                )
                if result.returncode != 0:
                    log.warning(
                        f"[EngineManager] _install_from_source: submodule update failed: {result.stderr.strip()}"
                    )
        else:
            update_progress(f"Cloning {engine.display_name} repository...", InstallStage.CLONING)
            log.info(
                f"[EngineManager] _install_from_source: Cloning {engine.repo_url} to {repo_dir}"
            )

            # Build clone command. Always shallow (--depth 1): we never need history,
            # only a buildable tree, and shallow keeps low-memory devices from cloning
            # large repos (Arasan's book PGNs are sizeable). --branch accepts a tag or
            # branch name, so a pinned git_ref clones exactly that release.
            clone_cmd = ["git", "clone", "--depth", "1"]
            if effective_git_ref:
                clone_cmd.extend(["--branch", effective_git_ref])
            if engine.clone_with_submodules:
                clone_cmd.extend(["--recurse-submodules", "--shallow-submodules"])
            clone_cmd.extend([engine.repo_url, str(repo_dir)])

            log.info(f"[EngineManager] _install_from_source: Clone command: {' '.join(clone_cmd)}")
            # Longer timeout (600s) accommodates submodule checkouts.
            result = subprocess.run(  # noqa: S603  # nosec B603
                clone_cmd, capture_output=True, text=True, timeout=600, check=False
            )
            if result.returncode != 0:
                self._install_error = f"Clone failed: {result.stderr.strip()}"
                log.error(
                    f"[EngineManager] _install_from_source: git clone failed ({result.returncode})"
                )
                log.error(
                    f"[EngineManager] _install_from_source: git clone stdout: {result.stdout.strip()}"
                )
                log.error(
                    f"[EngineManager] _install_from_source: git clone stderr: {result.stderr.strip()}"
                )
                return False
            log.info("[EngineManager] _install_from_source: git clone successful")

        # Build. Both the message and the percent come from the compiler's own
        # processes: a source build on a constrained board runs for minutes and may
        # print nothing at all, so elapsed time cannot place the bar and a static
        # message is indistinguishable from a hang.
        update_progress(f"Building {engine.display_name}...", InstallStage.BUILDING)
        # A source build's own output can also carry net downloads: build-maia.sh
        # compiles lc0 and then fetches its weights on the same stream. Those bytes
        # report in FETCHING_NETS, which sits above BUILDING, because they arrive
        # after the compile rather than before it.
        # Shared with the runner below: the same readings that move the bar are what
        # the ceiling grants time against, so the two cannot disagree about how far
        # along the build is.
        build_reports = BuildReportReader()
        on_build_line = self._make_output_progress_updater(
            engine.display_name,
            update_progress,
            download_stage=InstallStage.FETCHING_NETS,
            default_stage=InstallStage.BUILDING,
            build_reports=build_reports,
        )
        on_build_progress = self._make_observed_progress_updater(
            engine.display_name, update_progress
        )
        ceiling_seconds = build_ceiling_seconds(engine)
        for i, cmd in enumerate(engine.build_commands):
            log.info(
                f"[EngineManager] _install_from_source: Running build command {i + 1}/{len(engine.build_commands)}: {cmd}"
            )
            log.info(
                f"[EngineManager] _install_from_source: stall window {BUILD_STALL_SECONDS}s, ceiling {ceiling_seconds}s"
            )
            try:
                returncode, tail = self._run_monitored_command(
                    cmd,
                    repo_dir,
                    on_build_line,
                    stall_seconds=BUILD_STALL_SECONDS,
                    ceiling_seconds=ceiling_seconds,
                    on_progress=on_build_progress,
                    read_reported_progress=lambda: build_reports.progress(time.monotonic()),
                )
            except subprocess.TimeoutExpired as timeout:
                self._install_error = self._describe_build_timeout(timeout)
                log.error(f"[EngineManager] _install_from_source: {self._install_error}: {cmd}")  # noqa: TRY400 - a build that stalled; the message says for how long
                return False
            if returncode != 0:
                # The merged tail holds the real cause (e.g. the compiler's
                # "signal: killed" OOM line); surface its end in the UI message.
                detail = tail.strip()[-160:] or f"exit code {returncode}"
                self._install_error = f"Build failed: {detail}"
                log.error(
                    f"[EngineManager] _install_from_source: Build command failed ({returncode}): {cmd}"
                )
                log.error(
                    f"[EngineManager] _install_from_source: Build output (last {_BUILD_TAIL_LINES} lines):\n{tail[-1000:]}"
                )
                return False
            log.debug(
                f"[EngineManager] _install_from_source: Build command {i + 1} completed successfully"
            )

        log.info("[EngineManager] _install_from_source: All build commands completed successfully")

        # Ensure engines directory exists
        if not self.engines_dir.exists():
            log.info(
                f"[EngineManager] _install_from_source: Creating engines directory {self.engines_dir}"
            )
            self.engines_dir.mkdir(parents=True, exist_ok=True)

        # For engines with repo_url=None (custom build scripts), the script handles installation
        # Check if the binary already exists in the expected final location
        if engine.repo_url is None:
            # Custom build script installs directly to engines_dir/engine.name/
            dst_dir = self.engines_dir / engine.name
            dst_binary = dst_dir / engine.binary_path
            if dst_binary.exists() and os.access(dst_binary, os.X_OK):
                log.info(
                    f"[EngineManager] _install_from_source: Custom script installed binary to {dst_binary}"
                )
                update_progress(
                    f"Verifying {engine.display_name} installation...",
                    InstallStage.INSTALLING_FILES,
                )
                return True
            log.error(
                f"[EngineManager] _install_from_source: Custom script did not produce binary at {dst_binary}"
            )
            self._install_error = f"Binary not found after build: {dst_binary}"
            return False

        # Copy binary to engines directory
        update_progress(f"Installing {engine.display_name}...", InstallStage.INSTALLING_FILES)
        src_binary = repo_dir / engine.binary_path
        log.debug(f"[EngineManager] _install_from_source: Looking for binary at {src_binary}")

        if not src_binary.exists():
            # Try to find the binary
            log.warning(
                f"[EngineManager] _install_from_source: Binary not found at expected path {src_binary}"
            )
            log.info(
                f"[EngineManager] _install_from_source: Searching for binary named '{engine.name}' in repo"
            )
            possible_paths = list(repo_dir.glob(f"**/{engine.name}"))
            log.debug(
                f"[EngineManager] _install_from_source: Found {len(possible_paths)} potential matches: {possible_paths}"
            )

            if possible_paths:
                src_binary = possible_paths[0]
                log.info(
                    f"[EngineManager] _install_from_source: Using found binary at {src_binary}"
                )
            else:
                # List directory contents for debugging
                log.error("[EngineManager] _install_from_source: Binary not found anywhere in repo")
                try:
                    all_files = list(repo_dir.rglob("*"))
                    executables = [f for f in all_files if f.is_file() and os.access(f, os.X_OK)]
                    log.error(
                        f"[EngineManager] _install_from_source: Executable files in repo: {executables[:20]}"
                    )
                except OSError as e:
                    log.warning(
                        "[EngineManager] _install_from_source: Could not list repo files: %s", e
                    )

                self._install_error = f"Binary not found: {engine.binary_path}"
                return False

        dst_binary = self.engines_dir / engine.name
        log.info(
            f"[EngineManager] _install_from_source: Copying binary {src_binary} -> {dst_binary}"
        )
        shutil.copy2(src_binary, dst_binary)
        os.chmod(dst_binary, 0o755)  # noqa: S103  # nosec B103  # nosemgrep: python.lang.security.audit.insecure-file-permissions.insecure-file-permissions  # engine binary must be world-executable to run
        log.info("[EngineManager] _install_from_source: Binary installed and made executable")

        # Copy extra files (personalities, books, weights, NNUE networks, etc.).
        # Shared glob-aware helper so version-specific names (e.g. Arasan's *.nnue)
        # resolve without hardcoding, matching the prebuilt path exactly.
        if engine.extra_files:
            log.info(
                f"[EngineManager] _install_from_source: Copying {len(engine.extra_files)} extra files/directories"
            )
            self._copy_extra_files(repo_dir, engine.extra_files)

        # No ownership fixup: the build runs as the service user, which the
        # postinst already grants ownership of engines/, so the files land owned
        # correctly. The previous `sudo chown -R pi:pi` had no sudoers grant (it
        # always failed), hardcoded the wrong user on non-pi installs, and could
        # not be granted safely -- passwordless root chown would let the service
        # user take ownership of any path on the system.
        update_progress(
            f"{engine.display_name} installed successfully", InstallStage.INSTALLING_FILES
        )
        log.info(f"[EngineManager] _install_from_source: Successfully installed '{engine.name}'")
        return True

    def _cleanup_build_dir(self, engine_name: str) -> None:
        """Remove an engine's source clone/build tree from the build temp dir.

        Invoked after every install attempt (success or failure). By this point
        the compiled binary and any extra files have been copied into the engines
        directory, so the clone/build tree under ``build_tmp/<name>`` -- often
        hundreds of MB (e.g. Arasan, Ethereal) -- serves no further purpose.
        Leaving it accumulates disk and, on constrained boards, memory pressure
        (stale Ethereal/Arasan trees were found lingering in production). This
        trades a cached clone (faster reinstall) for reclaimed space, which is the
        right call on space-limited devices.

        Best-effort: a cleanup failure must never fail an otherwise successful
        install, and a missing directory (system-package or bundled engines never
        create one) is a no-op.
        """
        build_dir = self.build_tmp / engine_name
        if not build_dir.exists():
            return
        try:
            shutil.rmtree(build_dir)
            log.info(f"[EngineManager] Cleaned build directory {build_dir}")
        except OSError as e:
            log.warning(f"[EngineManager] Failed to clean build directory {build_dir}: {e}")

    def uninstall_engine(self, engine_name: str) -> bool:
        """Uninstall an engine.

        Args:
            engine_name: Name of the engine to uninstall

        Returns:
            True if uninstallation succeeded. False when the engine's binary or
            install directory could not be removed; its install record is then
            kept, since the engine is still installed. An extra file left behind
            does not fail the uninstall.

        """
        log.info(f"[EngineManager] uninstall_engine: Starting uninstallation of '{engine_name}'")

        if engine_name not in ENGINES:
            log.error(
                f"[EngineManager] uninstall_engine: Unknown engine '{engine_name}' - not in ENGINES dict"
            )
            return False

        engine = ENGINES[engine_name]

        if not engine.can_uninstall:
            log.warning(
                f"[EngineManager] uninstall_engine: Engine '{engine_name}' cannot be uninstalled (can_uninstall=False)"
            )
            return False

        if engine.is_system_package:
            # Don't uninstall system packages - just remove symlink
            log.info(
                f"[EngineManager] uninstall_engine: '{engine_name}' is system package, only removing symlink"
            )
            link_path = self.engines_dir / engine.name
            if link_path.is_symlink():
                link_path.unlink()
                log.info(f"[EngineManager] uninstall_engine: Removed symlink {link_path}")
            elif link_path.exists():
                log.warning(
                    f"[EngineManager] uninstall_engine: {link_path} exists but is not a symlink"
                )
            else:
                log.debug(f"[EngineManager] uninstall_engine: No symlink found at {link_path}")
            log_event("engine_uninstall", f"Uninstalled {engine.display_name}", level="info")
            return True

        install_path = self.engines_dir / engine.name
        if engine_binary_subpath(engine_name):
            # Custom-script engine (e.g. Maia): the whole engines/<name>/ tree is
            # this engine's install (binary + weight subdirectories), so remove
            # it wholesale. Its extra_files live inside that tree, so no separate
            # extra-files cleanup is needed. The previous single-file logic called
            # unlink() on this directory (raising, and leaving the tree behind).
            if install_path.is_dir():
                try:
                    shutil.rmtree(install_path)
                except OSError as e:
                    log.error(  # noqa: TRY400 - a directory the service cannot remove; the message names it
                        "[EngineManager] uninstall_engine: Failed to remove directory %s: %s",
                        install_path,
                        e,
                    )
                    return False
                log.info(f"[EngineManager] uninstall_engine: Removed directory {install_path}")
            else:
                log.debug(
                    f"[EngineManager] uninstall_engine: Install directory not found at {install_path}"
                )
        else:
            # Single-file engine: remove the binary and any declared extra files.
            # exists() follows a link, so a link whose target is gone (an
            # imported engine after its provider was removed) is checked for
            # separately; unlink() removes the link and never its target.
            if install_path.exists() or install_path.is_symlink():
                try:
                    install_path.unlink()
                except OSError as e:
                    log.error(  # noqa: TRY400 - a binary the service cannot remove; the message names it
                        "[EngineManager] uninstall_engine: Failed to remove binary %s: %s",
                        install_path,
                        e,
                    )
                    return False
                log.info(f"[EngineManager] uninstall_engine: Removed binary {install_path}")
            else:
                log.debug(f"[EngineManager] uninstall_engine: Binary not found at {install_path}")

            # Remove extra files. Resolved with the same glob-aware helper as install
            # so version-specific names (e.g. *.nnue) are matched in engines_dir.
            for extra_path in expand_extra_files(self.engines_dir, engine.extra_files):
                try:
                    if extra_path.is_dir():
                        shutil.rmtree(extra_path)
                        log.info(
                            f"[EngineManager] uninstall_engine: Removed directory {extra_path}"
                        )
                    else:
                        extra_path.unlink()
                        log.info(f"[EngineManager] uninstall_engine: Removed file {extra_path}")
                except OSError as e:
                    # The engine is uninstalled; the file is only left behind.
                    log.warning(
                        "[EngineManager] uninstall_engine: Failed to remove %s: %s", extra_path, e
                    )

        self._remove_notices(engine_name)

        # Clean build directory
        build_dir = self.build_tmp / engine.name
        if build_dir.exists():
            try:
                shutil.rmtree(build_dir)
                log.info(f"[EngineManager] uninstall_engine: Cleaned build directory {build_dir}")
            except OSError as e:
                log.warning(
                    f"[EngineManager] uninstall_engine: Failed to clean build directory {build_dir}: {e}"
                )
        else:
            log.debug(f"[EngineManager] uninstall_engine: No build directory at {build_dir}")

        # Clear the current installed ref but keep the working-ref history: an
        # uninstall does not erase the fact that those refs once built here.
        self._record_store.record_uninstall(engine_name)

        log.info(f"[EngineManager] uninstall_engine: Successfully uninstalled '{engine_name}'")
        log_event("engine_uninstall", f"Uninstalled {engine.display_name}", level="info")
        return True

    def is_installing(self) -> bool:
        """Check if an installation is in progress."""
        is_running = self._install_thread is not None and self._install_thread.is_alive()
        return is_running

    def get_installing_engine(self) -> str | None:
        """Get the name of the engine currently being installed, if any."""
        if self.is_installing():
            return self._installing_engine
        return None

    def get_install_progress(self) -> str:
        """Get the current installation progress message."""
        return self._install_progress

    def get_install_error(self) -> str | None:
        """Get the last installation error, if any."""
        return self._install_error

    # =========================================================================
    # Install Queue Methods
    # =========================================================================

    def add_progress_listener(self, callback: Callable[[str, str, str], None]) -> None:
        """Add a listener for install progress events.

        Args:
            callback: Function called with (engine_name, status, message)
                      status is one of: "queued", "installing", "completed", "failed", "cancelled"

        """
        self._progress_callbacks.append(callback)
        log.debug(
            f"[EngineManager] Added progress listener, total: {len(self._progress_callbacks)}"
        )

    def remove_progress_listener(self, callback: Callable[[str, str, str], None]) -> None:
        """Remove a progress listener."""
        if callback in self._progress_callbacks:
            self._progress_callbacks.remove(callback)
            log.debug(
                f"[EngineManager] Removed progress listener, remaining: {len(self._progress_callbacks)}"
            )

    def _notify_progress(self, engine_name: str, status: str, message: str) -> None:
        """Notify all listeners of progress; see :func:`notify_observers` for failure handling."""
        notify_observers(
            self._progress_callbacks,
            engine_name,
            status,
            message,
            context="EngineManager progress",
        )

    def notify_install_activity(self, engine_name: str, status: str, message: str) -> None:
        """Report install activity observed elsewhere to this process's listeners.

        Engine installs run in the web process, so nothing in the board process
        emits progress events for them. The board's settings-socket handler calls
        this when an ``engine_install_status`` command arrives, which lets the
        status-bar indicator consume web installs through the listener interface
        it already implements instead of a second parallel path.

        Note this reports on an install this manager is not running: is_installing
        stays False. See :meth:`active_install_engine` for the question a widget
        should ask about what is running anywhere.
        """
        self._notify_progress(engine_name, status, message)

    def active_install_engine(self) -> str | None:
        """Name the engine being installed anywhere on this device, or None.

        Covers an install this process is running and one the web process is
        running, the latter read from the shared persisted state. Both are needed
        by the board's status bar, which is rebuilt from scratch on every screen
        change: a widget created mid-install has no event to learn from, and the
        events it missed went to the widget it replaced.

        Read from disk on every call because this process is not the writer. A
        cached answer would describe whatever was happening the first time the
        board looked.
        """
        local = self.get_installing_engine()
        if local is not None:
            return local
        status = INSTALL_STATE_STORE.observed_status_dict()
        return status["engine"] if status["active"] else None

    def queue_engine(self, engine_name: str) -> bool:
        """Add an engine to the install queue.

        Args:
            engine_name: Name of the engine to queue

        Returns:
            True if engine was queued (False if already queued/installing or unknown)

        """
        if engine_name not in ENGINES:
            log.warning(f"[EngineManager] queue_engine: Unknown engine '{engine_name}'")
            return False

        if self.is_installed(engine_name):
            log.info(f"[EngineManager] queue_engine: '{engine_name}' already installed")
            return False

        with self._queue_lock:
            # Check if already in queue
            for item in self._queue:
                if item.name == engine_name and item.status in (
                    InstallStatus.QUEUED,
                    InstallStatus.INSTALLING,
                ):
                    log.info(f"[EngineManager] queue_engine: '{engine_name}' already in queue")
                    return False

            # Add to queue
            queued = QueuedEngine(name=engine_name)
            self._queue.append(queued)
            log.info(
                f"[EngineManager] queue_engine: Added '{engine_name}' to queue (position {len(self._queue)})"
            )

        self._notify_progress(engine_name, "queued", "Queued for installation")

        # Start queue worker if not running
        self._start_queue_worker()

        return True

    def queue_engines(self, engine_names: list[str]) -> int:
        """Add multiple engines to the install queue.

        Args:
            engine_names: List of engine names to queue

        Returns:
            Number of engines successfully queued

        """
        count = 0
        for name in engine_names:
            if self.queue_engine(name):
                count += 1
        log.info(f"[EngineManager] queue_engines: Queued {count}/{len(engine_names)} engines")
        return count

    def queue_recommended(self) -> int:
        """Queue recommended engines for a fresh install.

        Queues a balanced set of engines covering different strengths and styles.

        Returns:
            Number of engines queued

        """
        # Recommended set: one top-tier, one specialty, one lightweight
        recommended = ["berserk", "rodentIV", "ct800", "zahak"]
        log.info(f"[EngineManager] queue_recommended: Queueing recommended engines: {recommended}")
        return self.queue_engines(recommended)

    def cancel_queued(self, engine_name: str) -> bool:
        """Cancel a queued (not yet installing) engine.

        Args:
            engine_name: Engine to cancel

        Returns:
            True if cancelled (False if not found or already installing)

        """
        with self._queue_lock:
            for item in self._queue:
                if item.name == engine_name and item.status == InstallStatus.QUEUED:
                    item.status = InstallStatus.CANCELLED
                    log.info(f"[EngineManager] cancel_queued: Cancelled '{engine_name}'")
                    self._notify_progress(engine_name, "cancelled", "Installation cancelled")
                    return True
        return False

    def clear_queue(self) -> int:
        """Cancel all queued (not yet installing) engines.

        Returns:
            Number of engines cancelled

        """
        count = 0
        with self._queue_lock:
            for item in self._queue:
                if item.status == InstallStatus.QUEUED:
                    item.status = InstallStatus.CANCELLED
                    count += 1
                    self._notify_progress(item.name, "cancelled", "Installation cancelled")
        log.info(f"[EngineManager] clear_queue: Cancelled {count} queued engines")
        return count

    def get_queue_status(self) -> list[dict]:
        """Get the current queue status.

        Returns:
            List of dicts with queue item info

        """
        with self._queue_lock:
            return [
                {
                    "name": item.name,
                    "display_name": ENGINES[item.name].display_name
                    if item.name in ENGINES
                    else item.name,
                    "status": item.status.value,
                    "progress": item.progress,
                    "error": item.error,
                    "estimated_minutes": ENGINES[item.name].estimated_install_minutes
                    if item.name in ENGINES
                    else 0,
                }
                for item in self._queue
                if item.status in (InstallStatus.QUEUED, InstallStatus.INSTALLING)
            ]

    def get_queue_history(self, limit: int = 10) -> list[dict]:
        """Get recent completed/failed installations.

        Args:
            limit: Maximum number of items to return

        Returns:
            List of dicts with completed install info

        """
        with self._queue_lock:
            completed = [
                {
                    "name": item.name,
                    "display_name": ENGINES[item.name].display_name
                    if item.name in ENGINES
                    else item.name,
                    "status": item.status.value,
                    "error": item.error,
                    "duration_seconds": (item.completed_at - item.started_at)
                    if item.started_at and item.completed_at
                    else None,
                }
                for item in self._queue
                if item.status
                in (InstallStatus.COMPLETED, InstallStatus.FAILED, InstallStatus.CANCELLED)
            ]
            return completed[-limit:]

    def is_queue_active(self) -> bool:
        """Check if the queue is actively processing."""
        return (
            self._queue_running
            and self._queue_worker_thread is not None
            and self._queue_worker_thread.is_alive()
        )

    def _start_queue_worker(self) -> None:
        """Start the queue worker thread if not already running."""
        if self._queue_worker_thread is not None and self._queue_worker_thread.is_alive():
            return

        self._queue_running = True
        self._queue_worker_thread = threading.Thread(
            target=self._queue_worker, name="engine-install-queue", daemon=True
        )
        self._queue_worker_thread.start()
        log.info("[EngineManager] Queue worker thread started")

    def _queue_worker(self) -> None:
        """Background worker that processes the install queue."""
        log.info("[EngineManager] Queue worker: Starting")

        while self._queue_running:
            # Find next queued item
            next_item: QueuedEngine | None = None
            with self._queue_lock:
                for item in self._queue:
                    if item.status == InstallStatus.QUEUED:
                        next_item = item
                        break

            if next_item is None:
                # No more items, exit worker
                log.info("[EngineManager] Queue worker: No more items, exiting")
                break

            # Install this engine
            engine_name = next_item.name
            log.info(f"[EngineManager] Queue worker: Processing '{engine_name}'")

            with self._queue_lock:
                next_item.status = InstallStatus.INSTALLING
                next_item.started_at = time.time()

            self._notify_progress(engine_name, "installing", "Starting installation...")

            def progress_callback(msg: str, item=next_item, name=engine_name):
                with self._queue_lock:
                    item.progress = msg
                self._notify_progress(name, "installing", msg)

            try:
                success = self.install_engine(engine_name, progress_callback)

                with self._queue_lock:
                    next_item.completed_at = time.time()
                    if success:
                        next_item.status = InstallStatus.COMPLETED
                        log.info(
                            f"[EngineManager] Queue worker: '{engine_name}' completed successfully"
                        )
                        self._notify_progress(engine_name, "completed", "Installation complete")
                    else:
                        next_item.status = InstallStatus.FAILED
                        next_item.error = self._install_error
                        log.error(
                            f"[EngineManager] Queue worker: '{engine_name}' failed: {self._install_error}"
                        )
                        self._notify_progress(
                            engine_name, "failed", self._install_error or "Installation failed"
                        )

            except Exception as e:
                # Thread boundary: the item is marked failed and the queue moves on.
                log.exception("[EngineManager] Queue worker: '%s' exception", engine_name)
                with self._queue_lock:
                    next_item.completed_at = time.time()
                    next_item.status = InstallStatus.FAILED
                    next_item.error = str(e)
                self._notify_progress(engine_name, "failed", str(e))

        self._queue_running = False
        log.info("[EngineManager] Queue worker: Stopped")


_engine_manager: Lazy[EngineManager] = Lazy(EngineManager)


def get_engine_manager() -> EngineManager:
    """Get the engine manager singleton."""
    return _engine_manager.get()
