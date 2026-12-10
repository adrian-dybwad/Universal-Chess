# Copyright (C) 2025-2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Chromecast streaming service.

Manages the Chromecast connection and streaming lifecycle. The board can stream
to several devices at once, so the service holds one independent connection
thread per device (see ``_DeviceStream``); the observable state lives in
state/chromecast.py.

Connection robustness notes (fixes for the previously "buggy" casting):
  * Discovery is *targeted* by friendly name (``get_listed_chromecasts``) instead
    of a full network scan on every connect/reconnect, so starting and recovering
    are fast and do not churn the zeroconf browser.
  * ``wait``/``block_until_active`` use explicit timeouts so a flaky device cannot
    hang a stream thread forever.
  * Liveness is detected via the socket-client connection flag rather than the
    receiver's app display name, which could be None and threw the old loop into
    a reconnect-thrash cycle.

Also provides the e-paper JPEG export function used for web/Chromecast streaming.
"""

import contextlib
import os
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass

try:
    from universalchess.board.logging import log
except ImportError:
    import logging

    log = logging.getLogger(__name__)

# Path for e-paper static JPEG (used by web and Chromecast streaming)
from universalchess.board.settings import Settings
from universalchess.paths import EPAPER_STATIC_JPG
from universalchess.state import get_chromecast as get_chromecast_state
from universalchess.utils.holders import Lazy

# Connection tuning (seconds). Bounded so a single misbehaving device cannot
# wedge its stream thread.
_CONNECT_TIMEOUT = 15.0
_MEDIA_ACTIVE_TIMEOUT = 15.0
_RETRY_WAIT = 10.0
_MONITOR_POLL = 2.0
_DISCONNECT_TIMEOUT = 3.0
_CAST_CONTENT_TYPE = "image/jpeg"


@dataclass(frozen=True)
class CastBackend:
    """What casting uses from pychromecast and the board's network.

    Attributes:
        discover: Finds a device by friendly name, returning
            ``(chromecasts, browser)`` as ``pychromecast.get_listed_chromecasts``.
        discover_all: Scans for every device, returning ``(chromecasts,
            browser)`` as ``pychromecast.get_chromecasts``.
        errors: What the device and its network raise when it refuses, drops,
            or does not answer; any other exception is a defect.
        local_ip: The board's address the device fetches the stream from, or
            a false value when the board has none.

    """

    discover: Callable[[str], tuple[list, object]]
    discover_all: Callable[[], tuple[list, object]]
    errors: tuple[type[BaseException], ...]
    local_ip: Callable[[], str | bool]

    def stop_discovery(self, browser: object) -> None:
        """Stop the zeroconf browser a discovery left running; a failure is logged.

        The devices are already collected when this runs, so a browser that
        cannot be stopped costs a background thread, not the discovery.
        """
        _tear_down(browser.stop_discovery, "stop discovery", self.errors)


def load_cast_backend() -> CastBackend:
    """Import pychromecast, which the board installs and development machines may not.

    Imported here, not at module load, so the boot path that writes the
    e-paper JPEG does not pay for pychromecast and zeroconf.

    Raises:
        ImportError: pychromecast or one of its dependencies is not installed.

    """
    import pychromecast

    from universalchess.board import network

    def discover(name: str) -> tuple[list, object]:
        return pychromecast.get_listed_chromecasts(friendly_names=[name])

    return CastBackend(
        discover=discover,
        discover_all=pychromecast.get_chromecasts,
        errors=(pychromecast.PyChromecastError, OSError),
        local_ip=network.check_network,
    )


def _tear_down(
    step: Callable[[], object], what: str, expected: tuple[type[BaseException], ...]
) -> None:
    """Run one teardown step; a failure is logged and the teardown goes on.

    A device that is already gone fails its teardown as ``expected``, which is
    a debug line. Any other failure is logged with its traceback.
    """
    try:
        step()
    except expected as e:
        log.debug("[ChromecastService] Could not %s: %s", what, e)
    except Exception:
        # Teardown boundary: the remaining steps and streams must still be stopped.
        log.exception("[ChromecastService] Could not %s", what)


def media_state_action(player_state: str | None) -> str:
    """Return how the stream loop should respond to a Chromecast player state.

    Chromecast can pause a live MJPEG URL without dropping the socket. If the
    loop only watches socket liveness, the receiver sits paused until its
    screensaver takes over. ``PAUSED`` needs an explicit play command; ``IDLE``
    means the receiver has left media playback and the stream should reconnect.
    """
    normalized = (player_state or "").upper()
    if normalized == "PAUSED":
        return "play"
    if normalized == "IDLE":
        return "reconnect"
    return "keep"


# The /video feeds a cast can show, named in the start command and the URL.
SOURCE_LIVE_BOARD = "live_board"
SOURCE_CLASSIC = "classic"
CAST_SOURCES = (SOURCE_LIVE_BOARD, SOURCE_CLASSIC)

# The cast source setting, shared by the board's Chromecast menu, the web's
# Connectivity page and the stream thread.
_SOURCE_SECTION = "chromecast"
_SOURCE_KEY = "use_live_board"


def parse_config_bool(value: str | None, *, default: bool = True) -> bool:
    """Parse a config boolean written as True/False, on/off, yes/no, or 1/0."""
    if value is None:
        return default
    normalized = str(value).strip().lower()
    if normalized in ("true", "on", "1", "yes"):
        return True
    if normalized in ("false", "off", "0", "no"):
        return False
    return default


def read_use_live_board() -> bool:
    """Return whether casts show the Live Board feed; True until a choice is saved."""
    return parse_config_bool(Settings.read(_SOURCE_SECTION, _SOURCE_KEY, "True"), default=True)


def write_use_live_board(use_live_board: bool) -> None:
    """Save the cast source.

    Raises:
        SettingsWriteError: centaur.ini could not be written.

    """
    Settings.write(_SOURCE_SECTION, _SOURCE_KEY, "True" if use_live_board else "False")


def read_cast_source() -> str:
    """Return the name of the feed the cast source setting selects."""
    return SOURCE_LIVE_BOARD if read_use_live_board() else SOURCE_CLASSIC


def stream_path(source: str) -> str:
    """Return the /video path for a cast showing ``source``.

    The Chromecast receiver caches a media URL for the running stream. Carrying
    the source in the URL keeps a stream started from either UI tied to the
    selected layout instead of depending on later config reads.
    """
    return f"/video?source={source}"


def compose_epaper_rgb(bw_image, red_image):
    """Compose a white/black/red RGB preview from the B/W and RED planes.

    Mirrors the tri-color panel: white background, black where the B/W plane is
    black, red where the red plane is set (red wins, matching the panel where a
    red pixel is forced white in the B/W buffer). Both planes share the same
    orientation/size.

    Args:
        bw_image: B/W plane (mode '1' or 'L'; black = 0).
        red_image: RED-plane mask (mode '1'; red = 0, not-red = 255).

    Returns:
        An RGB PIL Image.

    """
    from PIL import Image

    bw = bw_image.convert("1")
    rgb = Image.new("RGB", bw.size, (255, 255, 255))
    width, height = bw.size
    box = (0, 0, width, height)

    # Black where the B/W plane is black (mask = 255 at black pixels).
    black_mask = bw.point(lambda p: 255 if p == 0 else 0, mode="1")
    rgb.paste((0, 0, 0), box, black_mask)

    # Red where the red plane is set (painted after black so red wins).
    red_mask = red_image.convert("1").point(lambda p: 255 if p == 0 else 0, mode="1")
    rgb.paste((220, 0, 0), box, red_mask)
    return rgb


def write_epaper_jpg(image, red_image=None) -> str:
    """Write the provided Pillow Image to web/static/epaper.jpg for streaming.

    The image will be converted to a JPEG-compatible mode if needed.
    The image is rotated 180 degrees before saving to correct orientation
    for Chromecast streaming.

    Args:
        image: PIL Image to save (the black/white plane).
        red_image: Optional RED-plane mask (three-color mode). When provided, the
            saved preview is composed in RGB (white/black/red) so the dashboard
            mirrors the red ink; None saves the plain B/W image as before.

    Returns:
        Path where image was saved

    Raises:
        TypeError: If image is not a PIL Image
        OSError: If the static folder cannot be created or the file written;
            the caller reports it.

    """
    from PIL import Image

    if not isinstance(image, Image.Image):
        raise TypeError("write_epaper_jpg expects a PIL Image")

    parent = os.path.dirname(EPAPER_STATIC_JPG)
    if parent:
        os.makedirs(parent, exist_ok=True)

    if red_image is not None:
        img = compose_epaper_rgb(image, red_image)
    else:
        img = image
        if img.mode not in ("L", "RGB"):
            img = img.convert("L")

    # Rotate 180 degrees to correct orientation for streaming
    img = img.rotate(180)
    img.save(EPAPER_STATIC_JPG, format="JPEG")
    return EPAPER_STATIC_JPG


def discard_epaper_jpg() -> None:
    """Remove web/static/epaper.jpg so no frame from an earlier run is served.

    The file is on disk and survives a reboot, and ``/screen.jpg`` serves
    whatever it holds, so the remote view showed the previous boot's last
    frame as the current screen until this boot drew one. Called at display
    bring-up; an absent file (fresh install) is the expected case, not an error.
    """
    with contextlib.suppress(FileNotFoundError):
        os.remove(EPAPER_STATIC_JPG)


class _DeviceStream:
    """One Chromecast device's connection + monitor thread.

    Owns a single pychromecast device, its background thread, and a stop event.
    Reports progress by writing this device's entry in the shared
    ChromecastState (keyed by friendly name), so multiple streams coexist.
    """

    def __init__(self, name: str, state, load_backend: Callable[[], CastBackend]):
        self.name = name
        self._state = state
        self._load_backend = load_backend
        self._backend: CastBackend | None = None
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._cc = None

    def start(self) -> None:
        """Spawn the connection/monitor thread for this device."""
        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self._loop,
            name=f"chromecast-{self.name}",
            daemon=True,
        )
        self._thread.start()
        log.info(f"[ChromecastService] Starting stream to: {self.name}")

    def stop(self) -> None:
        """Signal the thread to stop, stop media, and disconnect."""
        self._stop_event.set()
        cc = self._cc
        if cc is not None:
            _tear_down(
                cc.media_controller.stop, f"stop media on {self.name}", self._device_errors()
            )
        if self._thread is not None:
            self._thread.join(timeout=3.0)
            if self._thread.is_alive():
                log.warning(f"[ChromecastService] {self.name} thread did not stop in time")
            self._thread = None
        self._disconnect()

    def _device_errors(self) -> tuple[type[BaseException], ...]:
        """Return what this device raises when it is gone; nothing before the backend loads."""
        return () if self._backend is None else self._backend.errors

    def _disconnect(self) -> None:
        cc = self._cc
        self._cc = None
        if cc is not None:
            # pychromecast 14 raises TimeoutError when the socket thread outlives
            # the timeout; without one, a wedged socket blocks the caller forever.
            _tear_down(
                lambda: cc.disconnect(timeout=_DISCONNECT_TIMEOUT),
                f"disconnect {self.name}",
                (*self._device_errors(), TimeoutError),
            )

    def _report_failure(self, message: str) -> bool:
        """Show ``message`` on this device and wait to retry; True when stopped meanwhile."""
        self._state.set_error(self.name, message[:30])
        if self._stop_event.wait(_RETRY_WAIT):
            return True
        self._state.set_reconnecting(self.name)
        return False

    def _loop(self) -> None:
        """Connect to this device and keep the stream alive until stopped."""
        try:
            backend = self._load_backend()
        except ImportError:
            log.exception("[ChromecastService] Cannot cast to %s without pychromecast", self.name)
            self._state.set_error(self.name, "Missing pychromecast")
            return
        self._backend = backend

        while not self._stop_event.is_set():
            browser = None
            try:
                # Targeted discovery: only look for this device, not the whole
                # network. Much faster than get_chromecasts() and avoids
                # churning a full zeroconf browser on every (re)connect.
                chromecasts, browser = backend.discover(self.name)
                if self._stop_event.is_set():
                    break
                if not chromecasts:
                    if self._report_failure("Device not found"):
                        break
                    continue

                cc = chromecasts[0]
                self._cc = cc
                cc.wait(timeout=_CONNECT_TIMEOUT)
                # Discovery is no longer needed once connected; release it so we
                # are not holding a background mDNS listener while streaming.
                backend.stop_discovery(browser)
                browser = None
                if self._stop_event.is_set():
                    break

                ip = backend.local_ip()
                if not ip:
                    if self._report_failure("No network"):
                        break
                    continue

                mc = cc.media_controller
                stream_url = f"http://{ip}{stream_path(read_cast_source())}&t={time.time()}"
                log.info(f"[ChromecastService] {self.name}: streaming {stream_url}")
                mc.play_media(stream_url, _CAST_CONTENT_TYPE, stream_type="LIVE", autoplay=True)
                mc.block_until_active(timeout=_MEDIA_ACTIVE_TIMEOUT)
                mc.play()
                self._state.set_streaming(self.name)
                log.info(f"[ChromecastService] Streaming to {self.name}")

                # Liveness: poll the socket connection rather than the receiver
                # app name (which can be None and previously caused reconnect
                # thrashing). Break out to reconnect if the socket drops.
                while not self._stop_event.is_set():
                    sc = getattr(cc, "socket_client", None)
                    if sc is not None and getattr(sc, "is_connected", True) is False:
                        log.info(f"[ChromecastService] {self.name}: connection dropped")
                        break
                    try:
                        mc.update_status()
                        player_state = getattr(mc.status, "player_state", None)
                        action = media_state_action(player_state)
                        if action == "play":
                            log.info(f"[ChromecastService] {self.name}: media paused, resuming")
                            mc.play()
                        elif action == "reconnect":
                            log.info(f"[ChromecastService] {self.name}: media idle, reconnecting")
                            break
                    except backend.errors as e:
                        # Retried on the next poll; the socket check above
                        # reconnects a device that has gone.
                        log.debug(
                            "[ChromecastService] %s: media status check failed: %s", self.name, e
                        )
                    if self._stop_event.wait(_MONITOR_POLL):
                        break

                if self._stop_event.is_set():
                    break
                self._state.set_reconnecting(self.name)
            except backend.errors as e:
                log.warning("[ChromecastService] %s: %s", self.name, e)
                if self._report_failure(str(e)):
                    break
            except Exception as e:
                # Thread loop boundary: a defect must not end casting to this device.
                log.exception("[ChromecastService] %s: stream failed", self.name)
                if self._report_failure(str(e)):
                    break
            finally:
                if browser is not None:
                    backend.stop_discovery(browser)
                self._disconnect()

        self._disconnect()
        log.info(f"[ChromecastService] {self.name}: stream loop ended")


class ChromecastService:
    """Service managing Chromecast streaming to one or more devices.

    Holds one ``_DeviceStream`` per active device. Starting a new device adds a
    stream without disturbing the others; stopping targets a single device or,
    with no argument, every device. State is published to the shared
    ChromecastState which notifies observers (status bar + web mirror).

    Widgets should import from state/, not this service.
    """

    def __init__(
        self,
        stream_factory: Callable[[str], object] | None = None,
        load_backend: Callable[[], CastBackend] = load_cast_backend,
    ):
        """Initialize the service.

        Args:
            stream_factory: Optional factory ``name -> stream`` used to create a
                per-device stream. Injected in tests; defaults to a real
                ``_DeviceStream`` bound to the shared state.
            load_backend: Supplies the pychromecast backend each real stream
                connects through; called on the stream's thread.

        """
        self._state = get_chromecast_state()
        self._streams: dict[str, object] = {}
        self._lock = threading.Lock()
        self._load_backend = load_backend
        self._stream_factory = stream_factory or self._default_stream_factory

    def _default_stream_factory(self, name: str) -> _DeviceStream:
        return _DeviceStream(name, self._state, self._load_backend)

    # -------------------------------------------------------------------------
    # Properties (delegate to state for reads)
    # -------------------------------------------------------------------------

    @property
    def state(self) -> int:
        """Aggregate streaming state across all devices."""
        return self._state.state

    @property
    def device_name(self) -> str | None:
        """Name of an active device (back-compat single value)."""
        return self._state.device_name

    @property
    def error_message(self) -> str | None:
        """First device error message, if any."""
        return self._state.error_message

    @property
    def is_active(self) -> bool:
        """True if any device is streaming or attempting to stream."""
        return self._state.is_active

    @property
    def active_devices(self) -> list[str]:
        """Names of devices with a live stream object, in start order."""
        with self._lock:
            return list(self._streams.keys())

    # -------------------------------------------------------------------------
    # Observer management (delegate to state)
    # -------------------------------------------------------------------------

    def add_observer(self, callback) -> None:
        """Add an observer to be notified on state changes."""
        self._state.add_observer(callback)

    def remove_observer(self, callback) -> None:
        """Remove an observer."""
        self._state.remove_observer(callback)

    # -------------------------------------------------------------------------
    # Streaming control
    # -------------------------------------------------------------------------

    def start_streaming(self, device_name: str | None) -> bool:
        """Start streaming to a device, adding it to the active set.

        Starting a device that is already tracked refreshes that device's stream
        instead of returning a no-op. A Chromecast can abandon media playback
        while the board still has a reconnecting thread for the same friendly
        name; refreshing avoids leaving the UI stuck on a stale attempt.

        Args:
            device_name: Friendly name of the Chromecast device.

        Returns:
            True if the device is (now) streaming/connecting, False if the name
            was empty.

        """
        if not device_name:
            return False
        old_stream = None
        with self._lock:
            if device_name in self._streams:
                old_stream = self._streams.pop(device_name)

        if old_stream is not None:
            log.info(f"[ChromecastService] Refreshing stream to: {device_name}")
            old_stream.stop()
            self._state.set_idle(device_name)

        with self._lock:
            stream = self._stream_factory(device_name)
            self._streams[device_name] = stream
        self._state.set_connecting(device_name)
        stream.start()
        return True

    def stop_streaming(self, device_name: str | None = None) -> None:
        """Stop one device's stream, or all devices when ``device_name`` is None."""
        with self._lock:
            if device_name is None:
                streams = list(self._streams.items())
                self._streams.clear()
            else:
                stream = self._streams.pop(device_name, None)
                streams = [(device_name, stream)] if stream is not None else []

        if device_name is None:
            log.info("[ChromecastService] Stopping all streams")
        for name, stream in streams:
            stream.stop()
            self._state.set_idle(name)


# -----------------------------------------------------------------------------
# Singleton instance
# -----------------------------------------------------------------------------

_instance: Lazy[ChromecastService] = Lazy(ChromecastService)


def get_chromecast_service() -> ChromecastService:
    """Get the global Chromecast service instance."""
    return _instance.get()
