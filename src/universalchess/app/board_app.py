#!/usr/bin/env python3
# Universal Bluetooth Relay
#
# Copyright (C) 2025-2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Universal Bluetooth Relay with BLE and RFCOMM Support

This relay connects to a target device via Bluetooth Classic SPP (RFCOMM)
and relays data between that device and a client connected to this relay.
Also provides BLE service matching millennium.py for host connections.

BLE Implementation:
- Uses direct D-Bus/BlueZ GATT implementation (no thirdparty dependencies)
- Matches the working millennium_sniffer.py implementation
- Supports BLE without pairing (like real Millennium board)
- Supports RFCOMM with pairing (Serial Port Profile)

Usage:
    python3 -m universalchess.main
"""

import argparse
import functools
import os
import signal
import sys
import threading
import time

# Slow imports follow, reported on the startup splash the bootstrap put on the
# panel. Each note is a no-op when this module is imported without one (tests,
# tooling), which is the point: nothing here touches hardware.
import time as _import_time
from typing import TYPE_CHECKING, Any

from universalchess.app import startup_splash
from universalchess.app.app_services import AppServices
from universalchess.app.bluetooth_plan import plan_bluetooth
from universalchess.app.game_runtime import GameRuntime
from universalchess.app.game_step import GameAction, claim_game_step
from universalchess.app.key_recovery import KeyRecovery
from universalchess.app.lifecycle import Lifecycle
from universalchess.app.menu_step import (
    POSITIONS_MENU_TOKEN,
    MenuAction,
    StartupRestore,
    claim_menu_step,
    plan_startup_restore,
)
from universalchess.app.modals import Modals
from universalchess.app.pending_work import PendingWork
from universalchess.app.session import AppState, Session
from universalchess.app.shutdown import (
    quiesce_controller,
    released_by,
    run_teardown,
)
from universalchess.board import board, display_settings

# Initialize display FIRST, before board module is imported
# This allows showing a splash screen while the board initializes
from universalchess.board.logging import log
from universalchess.board.settings import SettingsWriteError
from universalchess.board.wireless_capability import get_wireless_capability
from universalchess.connectivity import radio as connectivity_radio
from universalchess.epaper import (
    IconMenuEntry,
    IconMenuWidget,
    KeyboardWidget,
    SplashScreen,
    show_fullscreen_splash,
)
from universalchess.epaper.framework.render_wait import wait_for_render
from universalchess.epaper.help_dialog import HelpDialogWidget
from universalchess.epaper.info_dialog import InfoDialogWidget
from universalchess.epaper.status_bar import STATUS_BAR_HEIGHT
from universalchess.epaper.text_scale import read_text_size
from universalchess.i18n import t
from universalchess.managers.bluetooth_status_state import (
    TRANSPORT_BLE,
    TRANSPORT_RFCOMM,
)
from universalchess.managers.bluez_pairing import BluezUnavailableError
from universalchess.managers.game.coach_coordinator import LOADING_TEXT, UNAVAILABLE_TEXT
from universalchess.managers.game.resume_policy import choose_resume_target
from universalchess.managers.hint_lines import HINT_MULTIPV_MIN, hint_line_count
from universalchess.managers.menu_memory import remember_if_row, show_remembered_menu
from universalchess.managers.pause_warning import PAUSE_CONFIRM_KEY, confirm_pausing_running_game
from universalchess.menus import (
    AccountView,
    _get_players_summary,
    engine_picker_label,
    handle_accounts_menu,
    handle_chromecast_menu,
    handle_engine_detail_menu,
    handle_engine_manager_menu,
    handle_positions_menu,
    mask_token,
    player_summary,
    reset_all_settings,
    run_add_account_flow,
    seat_title,
    show_engine_install_progress,
    wifi_network_rows,
    wifi_status_icon,
)
from universalchess.menus.client_connected_confirm import (
    NEW_GAME_KEY,
)
from universalchess.menus.time_control_presets import preset_label, time_control_label
from universalchess.players.settings import (
    GAME_SECTION,
    PLAYER1_SECTION,
    PLAYER2_SECTION,
    AllSettings,
    default_player_name,
)
from universalchess.state.chess_game import get_chess_game
from universalchess.utils.holders import Cell, Lazy
from universalchess.utils.positions import (
    load_positions_config,
)
from universalchess.utils.session_state import (
    SESSION_STATE_SECTION,
    VIEW_GAME,
    VIEW_MENU,
    VIEW_NONE,
    VIEW_SETTINGS,
    SessionSnapshot,
    plan_startup,
)
from universalchess.utils.settings_persistence import (
    MenuContext,
)
from universalchess.utils.wifi import (
    connect_to_wifi,
    get_wifi_password_from_board,
    scan_wifi_networks,
)

_import_start = _import_time.time()

try:
    startup_splash.note("splash.bluetooth")
    log.info("[Startup] Importing bluetooth...")
    import bluetooth  # noqa: F401 - preloaded under the splash; used by rfcomm_server and relay

    log.debug(f"[Import timing] bluetooth: {(_import_time.time() - _import_start) * 1000:.0f}ms")
    _import_start = _import_time.time()
except Exception as e:
    log.error(f"[Startup] Failed to import bluetooth: {e}", exc_info=True)
    raise

try:
    startup_splash.note("splash.glib")
    log.info("[Startup] Importing GLib...")
    from gi.repository import GLib

    log.debug(f"[Import timing] GLib: {(_import_time.time() - _import_start) * 1000:.0f}ms")
    _import_start = _import_time.time()
except Exception as e:
    log.error(f"[Startup] Failed to import GLib: {e}", exc_info=True)
    raise

try:
    startup_splash.note("splash.chess")
    log.info("[Startup] Importing chess...")
    import chess

    log.debug(f"[Import timing] chess: {(_import_time.time() - _import_start) * 1000:.0f}ms")
    _import_start = _import_time.time()

    import chess.engine

    log.debug(f"[Import timing] chess.engine: {(_import_time.time() - _import_start) * 1000:.0f}ms")
    _import_start = _import_time.time()
except Exception as e:
    log.error(f"[Startup] Failed to import chess: {e}", exc_info=True)
    raise

import pathlib  # noqa: F401 - timed startup import step

log.debug(f"[Import timing] pathlib: {(_import_time.time() - _import_start) * 1000:.0f}ms")
_import_start = _import_time.time()

try:
    startup_splash.note("splash.graphics")
    log.info("[Startup] Importing PIL...")
    from PIL import Image, ImageDraw, ImageFont  # noqa: F401 - preloaded under the splash

    log.debug(f"[Import timing] PIL: {(_import_time.time() - _import_start) * 1000:.0f}ms")
    _import_start = _import_time.time()
except Exception as e:
    log.error(f"[Startup] Failed to import PIL: {e}", exc_info=True)
    raise

try:
    startup_splash.note("splash.managers")
    log.info("[Startup] Importing managers...")
    from universalchess.controllers import ControllerManager
    from universalchess.managers import (
        BleManager,
        ConnectionManager,
        DisplayManager,
        MenuManager,
        ProtocolManager,
        RelayManager,
        RfcommManager,
        WebCommandInterrupt,
        is_break_result,
        is_play_start,
        is_refresh_result,
        signal_from,
    )
    from universalchess.managers.rfcomm_server import RfcommServer

    log.debug(f"[Import timing] managers: {(_import_time.time() - _import_start) * 1000:.0f}ms")
except Exception as e:
    log.error(f"[Startup] Failed to import managers: {e}", exc_info=True)
    raise

log.info("[Startup] All imports completed successfully")

# All imports complete
startup_splash.note("splash.initializing")


# Display dimensions
DISPLAY_WIDTH = 128
DISPLAY_HEIGHT = 296

# Path to original DGT Centaur software (shared with the web UI via paths.py).
from universalchess.paths import CENTAUR_SOFTWARE

if TYPE_CHECKING:
    from collections.abc import Callable

    from universalchess.epaper.paged_dialog import PagedDialogWidget
    from universalchess.menus.board_context import BoardMenuContext
    from universalchess.services.centaur_engine_proxy.config import ProxyConfig
    from universalchess.services.centaur_engine_proxy.failure import EngineFailureMonitor
    from universalchess.services.game_gapfill import GameGapFiller

# Global state
# Whether the board keeps running, how it stops, and the teardown guard. See
# app/lifecycle.py; this replaced a `running` flag and a `kill` int that every
# stop had to set together.
_lifecycle = Lifecycle()
# Which screen is showing and where the menu resumes. See app/session.py; the
# screen was a bare enum and "a menu is showing" was eight copies of the same
# two-term comparison.
_session = Session()
# The handles to the running game -- protocol, display, controller, coach, Lichess
# session -- which are built together and must be discarded together. See
# app/game_runtime.py; these were seven module flags cleared one at a time.
_game = GameRuntime()
# The menu manager, connection manager, Bluetooth, relay and Wi-Fi services main()
# builds and keeps for the life of the process. See app/app_services.py.
_services = AppServices()
# Work requested on the serial, Bluetooth and web threads and performed on the
# main loop, which must be the only thread that mutates the game or the display.
# Each of these was a bare module flag whose test-and-clear could drop a request
# that arrived between the two statements; see app/pending_work.py.
_pending = PendingWork()
# The category of the last position started. The Positions menu writes it back
# through this list, so it is held here for the life of the process rather than
# rebuilt per call: a list rebuilt at the call site would discard the write,
# leaving "return to the position just played" with nothing to return to and
# sending the user back to the category list instead.
_positions_category_ref: list[str | None] = [None]

# The overlays that consume board keys before the menu or the game sees them,
# in the order they are offered one. See app/modals.py.
_modals = Modals()


def _set_active_keyboard_widget(widget) -> None:
    """Route board keys to a text-entry widget, or stop routing them there."""
    if widget is None:
        _modals.keyboard.hide()
    else:
        _modals.keyboard.show(widget)


def _clear_active_keyboard_widget() -> None:
    """Stop routing board keys to the text-entry widget."""
    _modals.keyboard.hide()


def _present_menu_help(title: str, body: "str | None") -> None:
    """Show the focused menu entry's help tip as a modal, blocking until dismissed.

    Registered with MenuManager as the help presenter. Runs on the menu thread
    (the thread blocked in show_menu); the events thread feeds keys to the dialog
    via the help overlay in ``_handle_key``, where UP/DOWN page a
    tip that needs more than one panel and any other key dismisses it. When there
    is no help text for the focused entry, the menu is simply re-displayed
    (no modal), so HELP never exits the menu.

    Args:
        title: Focused entry label (used as the dialog heading).
        body: Help tip text, or None when the entry has no tip.

    """
    if not body:
        return
    _show_dialog(
        lambda update: HelpDialogWidget(update, title=title, body=body, text_size=read_text_size())
    )


def _show_dialog(build: "Callable[[Callable[..., object]], PagedDialogWidget]") -> None:
    """Show a paged modal over the current menu, blocking until dismissed.

    Shared by the HELP tips and the System Info readout. The events thread feeds
    keys to the dialog via the help overlay in ``_handle_key``: UP/DOWN page, any
    other key dismisses, and the dialog closes itself after an idle timeout.

    Args:
        build: Makes the dialog, given the display's update callback. Nothing is
            built when the board has no display manager.

    """
    # The board's framework display manager owns widget add/remove and modal
    # layering (the same one MenuManager.show_menu renders the menu through), so
    # the modal overlays the menu and removal reveals it again.
    fdm = getattr(board, "display_manager", None)
    if fdm is None:
        return

    widget = build(fdm.update)
    _modals.help_dialog.show(widget)
    try:
        fdm.add_widget(widget)
        widget.wait_for_dismiss()
    finally:
        _modals.help_dialog.hide()
        try:
            fdm.remove_widget(widget)
        except Exception:
            # Boundary: this runs inside show_menu; a raise would unwind the menu
            # underneath, and from the root menu end the app.
            log.exception("[App] Removing the dialog failed")


def _bind_error_splash(widget) -> None:
    """Route board keys to a dismissible error splash, or clear that routing.

    Called by ``show_dismissible_splash`` with the widget while it is on screen
    and with ``None`` when it is removed, so a failed render cannot leave keys
    swallowed.
    """
    if widget is None:
        _modals.error_splash.hide()
    else:
        _modals.error_splash.show(widget)


def _new_menu_context() -> "BoardMenuContext":
    """Build a menu context that reports a failing action or refused save on an error splash."""
    from universalchess.menus.board_context import BoardMenuContext

    return BoardMenuContext(
        report_action_failure=_report_menu_action_failure,
        report_save_refused=_report_menu_save_refused,
    )


def _report_menu_action_failure() -> None:
    """Tell the user the selected action did not complete; the log has its traceback."""
    if _services.menu_manager is not None:
        _services.menu_manager.show_error(t("common.action_failed"))


def _report_menu_save_refused() -> None:
    """Tell the user a setting was not saved; the log names the file and the cause."""
    if _services.menu_manager is not None:
        _services.menu_manager.show_error(t("common.save_failed"))


# The passkey widget on screen while a keyboard pairs, or None.
_active_passkey_widget = Cell(None)

# What a web ``return_from_centaur`` does while Original Centaur runs in
# translate mode, or None outside a session. Set by _run_centaur_translate:
# the native-exit request while the serial tap runs, the plain stop otherwise.
_centaur_return_handler = Cell(None)

# The running Original Centaur session's EngineFailureMonitor, or None outside
# a session. Set by both launch modes for the length of the handoff.
_centaur_engine_failure = Cell(None)

# How long a splash saying why Original Centaur was not launched stays up
# before the menu returns.
LAUNCH_REFUSAL_SPLASH_SECONDS = 3

# Incoming-pairing confirmation state. The modal overlay (see _modals) shows the
# numeric code and Pair/Reject options when a phone/app pairs to the board; the
# lock ensures only one confirmation runs at a time.
_pairing_confirm_lock = threading.Lock()
PAIRING_CONFIRM_TIMEOUT_SECONDS = 30.0


def _get_keyboard_text_sink():
    """Return the active text-entry widget for Bluetooth-keyboard characters.

    The Bluetooth keyboard manager calls this to decide whether a printable
    keystroke should be typed into an on-screen field (e.g. the WiFi password)
    or ignored. Only widgets that accept characters (expose ``handle_char``)
    qualify; the navigation key mappings are applied regardless.
    """
    widget = _modals.keyboard.widget
    if widget is not None and hasattr(widget, "handle_char"):
        return widget
    return None


def _on_display_passkey(passkey) -> None:
    """Show or clear the Bluetooth pairing passkey on the e-paper.

    Invoked by the BlueZ pairing agent (on the D-Bus/GLib thread) when a
    keyboard pairing needs a passkey displayed. ``passkey`` is the formatted
    string to show, or None to remove the display when pairing finishes or is
    cancelled. The display work cannot fail for an outside reason, so a failure
    is a defect; it is logged with its traceback and not propagated, so it
    cannot break the pairing handshake.
    """
    # Mirror the passkey (or its clearing) to the web UI regardless of whether a
    # local display is available, so a web-initiated pairing shows the code.
    _broadcast_bt_event("bt_passkey", {"passkey": passkey})
    try:
        display_mgr = getattr(board, "display_manager", None)
        if display_mgr is None:
            return
        widget = _active_passkey_widget.get()
        if passkey is None:
            if widget is not None:
                display_mgr.remove_widget(widget)
                _active_passkey_widget.set(None)
            return
        from universalchess.epaper.passkey_widget import PasskeyWidget

        if widget is None:
            widget = PasskeyWidget(display_mgr.update, passkey=passkey)
            _active_passkey_widget.set(widget)
            display_mgr.add_widget(widget)
        else:
            widget.set_passkey(passkey)
    except Exception:
        # Boundary: the BlueZ agent calls this mid-pairing; the display must never break it.
        log.exception("[App] Updating the passkey display failed")


def _confirm_pairing_on_board(passkey) -> bool:
    """Show a modal Pair/Reject prompt for an incoming Bluetooth pairing.

    Invoked by the BlueZ pairing agent (on a worker thread) when a phone or chess
    app pairs to the board. Displays the numeric-comparison ``passkey`` (None for
    just-works pairing) and blocks until the user accepts on the board, declines,
    or ``PAIRING_CONFIRM_TIMEOUT_SECONDS`` elapses. Returns True only on an
    explicit Pair selection, so an unattended board or an unknown device is
    refused rather than paired silently.

    Only one confirmation runs at a time; a second concurrent request is refused
    rather than clobbering the first prompt. Keys reach the overlay via the
    high-priority hook in ``key_callback`` regardless of menu/game state.
    """
    display_mgr = getattr(board, "display_manager", None)
    if display_mgr is None or not display_mgr.initialized:
        return False  # No visible panel to ask on - refuse.

    if not _pairing_confirm_lock.acquire(blocking=False):
        log.warning("[App] Pairing confirm already active; rejecting new request")
        return False
    try:
        from universalchess.menus.pairing_confirm import (
            REJECT_KEY,
            build_pairing_confirm_entries,
            is_pairing_accepted,
        )

        def make_entry(key, label, icon_name, selectable):
            return IconMenuEntry(key=key, label=label, icon_name=icon_name, selectable=selectable)

        entries = build_pairing_confirm_entries(passkey, make_entry)
        reject_index = next(i for i, entry in enumerate(entries) if entry.key == REJECT_KEY)

        confirm_menu = IconMenuWidget(
            0,
            0,
            128,
            296,
            display_mgr.update,
            entries=entries,
            selected_index=reject_index,
            text_size=read_text_size(),
        )
        # Render as a modal overlay so removing it restores whatever screen
        # (menu or game) was underneath without rebuilding it here.
        confirm_menu.is_modal = True

        _modals.pairing_confirm.show(confirm_menu)
        # Mirror the prompt to the web UI so it can show the code and let the
        # user accept/reject there too (resolved via _resolve_web_pairing_confirm).
        _broadcast_bt_event("bt_pair_request", {"passkey": passkey, "active": True})
        display_mgr.add_widget(confirm_menu)
        # add_widget renders a partial refresh, which draws full-screen content
        # at low e-paper contrast (the "faded" look). Force a full refresh so the
        # modal appears crisply over whatever screen was underneath.
        display_mgr.update(full=True, immediate=True)
        board.beep(board.SOUND_GENERAL)

        timer = threading.Timer(
            PAIRING_CONFIRM_TIMEOUT_SECONDS, lambda: confirm_menu.cancel_selection("TIMEOUT")
        )
        timer.daemon = True
        timer.start()
        try:
            result = confirm_menu.wait_for_selection(initial_index=reject_index)
        finally:
            timer.cancel()

        accepted = is_pairing_accepted(result)
        log.info(f"[App] Pairing confirm result={result} accepted={accepted}")
        return accepted
    finally:
        if _modals.pairing_confirm.showing:
            try:
                display_mgr.remove_widget(_modals.pairing_confirm.widget)
                # Match the show path with a full refresh so the restored
                # screen underneath redraws crisply rather than faded.
                display_mgr.update(full=True, immediate=True)
            except Exception:
                # Boundary: the answer stands, and the lock below must be released
                # or every later pairing is refused.
                log.exception("[App] Removing the pairing prompt failed")
            _modals.pairing_confirm.hide()
        # Tell the web UI the prompt is gone so it can dismiss its mirror.
        _broadcast_bt_event("bt_pair_request", {"active": False})
        _pairing_confirm_lock.release()


def _broadcast_bt_event(event_type: str, data: dict | None = None) -> None:
    """Publish a Bluetooth pairing event to the web UI (board -> web).

    Reuses the game broadcaster's generic event channel (game.sock), which the
    web app already forwards verbatim to SSE clients. Used to mirror the board's
    pairing passkey and incoming-pair prompt to the web Connectivity page so the
    user can see the passkey and accept a pairing from either surface. The send
    already reports a socket failure as False, so what raises is a defect (such
    as a value JSON cannot encode); it is logged with its traceback and not
    raised, because the BlueZ agent calls this mid-pairing.
    """
    from universalchess.services.game_broadcast import get_broadcaster

    try:
        get_broadcaster().broadcast_event(event_type, data)
    except Exception:
        # Boundary: the web mirror must never break pairing.
        log.exception("[App] Broadcasting %s failed", event_type)


def _bluez_pairing_manager():
    """Return the host-side keyboard pairing manager, creating it on first use."""
    if _services.bluez_pairing_manager is None:
        from universalchess.managers import BluezPairingManager

        _services.bluez_pairing_manager = BluezPairingManager()
    return _services.bluez_pairing_manager


def _pair_keyboard_board_initiated(address: str) -> bool:
    """Pair a keyboard the user explicitly chose, with the agent auto-accepting.

    Both keyboard-pairing entry points -- the board's Pair-Keyboard menu and the
    web UI -- must route through here so they behave identically. The pairing is
    flagged board-initiated, which makes the BlueZ agent auto-accept the
    numeric-comparison/just-works confirmation rather than raising a Pair/Reject
    prompt the user cannot satisfy: a real keyboard has no display to compare a
    code against, so that prompt would only time out (the observed "check the
    code" failure when pairing from the web UI, which previously skipped the
    flag). The flag is always cleared so a later *incoming* pairing keeps its
    on-board confirmation gate.

    Centralising the flag here -- the single seam that owns both managers --
    keeps ``bluez_pairing`` decoupled from the BLE agent and prevents any one
    entry point from forgetting to set it.
    """
    pairing_manager = _bluez_pairing_manager()
    if _services.ble_manager is not None:
        _services.ble_manager.begin_keyboard_pairing()
    try:
        return bool(pairing_manager.pair_keyboard(address))
    finally:
        if _services.ble_manager is not None:
            _services.ble_manager.end_keyboard_pairing()


def _start_web_pairing(address: str) -> None:
    """Pair a keyboard requested from the web UI, on a background thread.

    Runs the shared board-initiated pairing flow (the same one the board menu
    uses, so the auto-accept agent behaviour is identical) off the IPC subscriber
    thread because it blocks for the duration of the BlueZ handshake. The board's
    KeyboardDisplay agent still services any passkey; ``_on_display_passkey``
    mirrors that passkey to the web. The start and final result are broadcast so
    the web card can show progress. An invalid address from the web or BlueZ not
    answering is a warning; anything else is a defect, logged with its
    traceback. Either way the web is told the pairing failed.
    """
    if not address:
        return

    def worker():
        _broadcast_bt_event("bt_pair_result", {"address": address, "status": "started"})
        success = False
        try:
            success = _pair_keyboard_board_initiated(address)
        except (ValueError, BluezUnavailableError) as e:
            log.warning("[App] Web pairing of %s failed: %s", address, e)
        except Exception:
            # Boundary: top of the pairing thread; the web must still get the result.
            log.exception("[App] Web pairing of %s failed", address)
        # Clear any lingering passkey on both surfaces, then report the outcome.
        _on_display_passkey(None)
        _broadcast_bt_event("bt_pair_result", {"address": address, "success": success})

    threading.Thread(target=worker, daemon=True, name="web-bt-pair").start()


def _resolve_web_pairing_confirm(accept: bool) -> None:
    """Resolve the board's active incoming-pairing prompt from a web decision.

    When a phone/app pairs to the board, ``_confirm_pairing_on_board`` shows a
    modal and blocks on its selection. A web user can accept/reject the same
    request; this injects that decision by completing the modal's wait with the
    Pair or Reject key, so whichever surface acts first decides. A no-op if no
    prompt is currently active (e.g. it already timed out).
    """
    widget = _modals.pairing_confirm.widget
    if widget is None:
        log.debug("[App] Web pairing confirm with no active prompt; ignoring")
        return
    from universalchess.menus.pairing_confirm import PAIR_KEY, REJECT_KEY

    widget.cancel_selection(PAIR_KEY if accept else REJECT_KEY)


def _broadcast_chromecast_state() -> None:
    """Mirror the board's Chromecast state to the web UI (board -> web).

    Registered as a ChromecastState observer and also invoked on demand for a
    'chromecast_status' command, so the web Connectivity page reflects the
    streaming state (idle/connecting/streaming/error + device) that the board
    process owns. A send failure is contained by ``_broadcast_bt_event``.
    """
    from universalchess.connectivity import chromecast as cast
    from universalchess.state import get_chromecast

    _broadcast_bt_event("chromecast_state", cast.status_payload(get_chromecast()))


def _broadcast_battery_status() -> None:
    """Mirror the board's battery level/charger state to the web UI (board -> web).

    Registered as a SystemState battery observer and also invoked on demand for a
    'request_battery_status' pull, so the web navbar indicator reflects the level
    and charging state that only the board process can read (via the controller).
    The send reports a socket failure as False; a defect raises to the observer
    loop or the subscriber callback, each of which logs it with its traceback.
    """
    from universalchess.services.game_broadcast import broadcast_battery_status
    from universalchess.state import get_system

    state = get_system()
    broadcast_battery_status(
        state.battery_level,
        state.battery_percent,
        state.charger_connected,
    )


def _broadcast_clock_status() -> None:
    """Mirror the board's live clock to the web LiveBoard (board -> web).

    Registered as a ChessClockState tick and state-change observer and invoked on
    demand for a 'request_clock_status' pull, so the web clock reflects the
    countdown the board process owns. The web interpolates the active side
    locally between these events. The send reports a socket failure as False; a
    defect raises to the clock's observer loop or the subscriber callback, each
    of which logs it with its traceback and leaves the countdown running.
    """
    from universalchess.services.game_broadcast import broadcast_clock_status
    from universalchess.state import get_chess_clock

    clock = get_chess_clock()
    broadcast_clock_status(
        clock.white_time,
        clock.black_time,
        clock.active_color,
        clock.is_running,
        clock.is_paused,
        clock.timed_mode,
        kept_by_app=clock.kept_by_app,
    )


def _persist_ticking_clock() -> None:
    """Save the thinking side's remaining time with the game.

    The web and the e-paper show the live countdown. The move row does not
    change until the next move, so without this a resume restores the time at
    the last move and the side who was thinking gets those seconds back. The
    write itself runs on the game's task worker; a defect queuing it raises to
    the clock's observer loop, which logs it and leaves the countdown running.
    """
    protocol = getattr(_game, "protocol", None)
    manager = getattr(protocol, "game_manager", None) if protocol is not None else None
    if manager is not None:
        manager.persist_live_clocks()


def _persist_gap_fill_result(game_db_id: int, result) -> None:
    """Write one gap-fill analysis to its move row and tell the web about it.

    Runs on the analysis worker thread. A short-lived session is opened per
    result rather than holding one open for the whole fill: a SQLAlchemy session
    may only be used on its owning thread, and results arrive seconds apart (one
    engine search each), so the cost is irrelevant next to the search itself.
    """
    from sqlalchemy.exc import SQLAlchemyError
    from sqlalchemy.orm import sessionmaker

    from universalchess.db import models
    from universalchess.managers.game.move_persistence import update_move_analysis
    from universalchess.services.game_broadcast import broadcast_position_analysed

    session = sessionmaker(bind=models.engine)()
    try:
        updated = update_move_analysis(session, game_db_id=game_db_id, result=result)
    except SQLAlchemyError as e:
        log.warning("[GapFill] Failed to persist analysis for game %s: %s", game_db_id, e)
        session.rollback()
        return
    finally:
        session.close()

    if updated:
        broadcast_position_analysed(game_db_id, result.fen, result.eval_score_cp, result.best_move)


def _handle_web_analyze_game(game_id) -> None:
    """Queue a stored game's unanalysed plies at the review page's request.

    Handled off the main loop: it reads the game's moves and puts positions on
    the analysis service's queue, doing no display or game-lifecycle work. The
    live game keeps playing and analysing throughout; gap-fill results are
    matched back by FEN to the game that asked for them.
    """
    if not isinstance(game_id, int) or game_id <= 0:
        log.warning(f"[GapFill] Ignoring analyze_game with invalid id: {game_id!r}")
        return

    from sqlalchemy.exc import SQLAlchemyError
    from sqlalchemy.orm import sessionmaker

    from universalchess.db import models

    session = sessionmaker(bind=models.engine)()
    try:
        game = session.query(models.Game).filter(models.Game.id == game_id).first()
        if game is None:
            log.warning(f"[GapFill] Game id={game_id} not found")
            return
        rows = [
            (row.move or "", row.fen, row.eval_score)
            for row in session.query(models.GameMove)
            .filter(models.GameMove.gameid == game_id)
            .order_by(models.GameMove.id)
            .all()
        ]
        chess960 = bool(getattr(game, "chess960", False))
        start_fen = getattr(game, "start_fen", None) or chess.STARTING_FEN
    except SQLAlchemyError as e:
        log.warning("[GapFill] Failed to read game %s: %s", game_id, e)
        return
    finally:
        session.close()

    _gap_filler.get().fill(game_id, rows, start_fen, chess960)


def _build_gap_filler() -> "GameGapFiller":
    """Create the gap filler that queues a stored game's plies and persists each result."""
    from universalchess.services.analysis import get_analysis_service
    from universalchess.services.game_gapfill import GameGapFiller

    return GameGapFiller(get_analysis_service(), _persist_gap_fill_result)


_gap_filler: "Lazy[GameGapFiller]" = Lazy(_build_gap_filler)


def _handle_web_chromecast_command(command: str, parsed: dict) -> None:
    """Apply a web Chromecast command (start/stop/status) on the board.

    start/stop drive the board's ChromecastService singleton (which owns the
    active stream and the e-paper snapshots it serves); status just re-broadcasts
    the current state for a page that just loaded. Runs off the main loop because
    the service manages its own threads. A missing pychromecast is handled by
    the service; a defect raises to the settings subscriber, which logs it with
    its traceback.
    """
    from universalchess.services import get_chromecast_service
    from universalchess.services.chromecast import (
        CAST_SOURCES,
        SOURCE_LIVE_BOARD,
        write_use_live_board,
    )

    if command == "chromecast_start":
        device = parsed.get("device")
        if device:
            source = parsed.get("source")
            if source in CAST_SOURCES:
                write_use_live_board(source == SOURCE_LIVE_BOARD)
            get_chromecast_service().start_streaming(device)
    elif command == "chromecast_stop":
        # Optional device: stop a single cast, or all when omitted ("Stop all").
        device = parsed.get("device")
        get_chromecast_service().stop_streaming(device or None)
    elif command == "chromecast_status":
        _broadcast_chromecast_state()


# Menu navigation (path/indices) and the session view-state snapshot share one
# section: menu position is part of "the state the app was in", so it is stored
# alongside the rest of the session rather than in a separate [MenuState] block.
MENU_STATE_SECTION = SESSION_STATE_SECTION
# Menu ids the main menu and the Settings list remember their last choice under,
# matching their catalog containers.
MAIN_MENU_ID = "main"
SETTINGS_MENU_ID = "settings"

# Seconds the app must run after applying a session restore before the crash-loop
# guard counter is cleared. Long enough to cover the initial render and settling,
# short enough that a genuine restore-induced crash loop trips the guard within a
# few systemd restarts rather than persisting a false positive.
_RESTORE_STABLE_UPTIME_SECONDS = 30

# Default settings (used for type inference and missing values)
PLAYER1_DEFAULTS = {
    "color": "white",
    "type": "human",
    "name": "",
    "engine": "stockfish",
    "elo": "Default",
    "hand_brain_mode": "normal",
    "think_time": 5,
}

PLAYER2_DEFAULTS = {
    "color": "black",  # Player 2 color (opposite of player 1)
    "type": "engine",
    "name": "",
    "engine": "stockfish",
    "elo": "Default",
    "hand_brain_mode": "normal",
    "think_time": 5,
}

# Game settings defaults are the GameSettings dataclass field defaults (a single
# source of truth); AllSettings.load derives the read set from the dataclass, so
# no hand-maintained game-defaults dict is needed here. Player 2 still needs the
# non-dataclass defaults below (black/engine) as per-key overrides.


# ============================================================================
# Settings Persistence
# ============================================================================


def _read_settings() -> AllSettings:
    """Read the player and game settings from centaur.ini."""
    return AllSettings.load(
        player1_section=PLAYER1_SECTION,
        player2_section=PLAYER2_SECTION,
        game_section=GAME_SECTION,
        player1_defaults=PLAYER1_DEFAULTS,
        player2_defaults=PLAYER2_DEFAULTS,
        log=log,
    )


# Read on first use; main() and every web settings change reread it.
_settings: Lazy[AllSettings] = Lazy(_read_settings)


def _get_settings() -> AllSettings:
    """Return the settings, reading them from centaur.ini on first use."""
    return _settings.get()


def _load_game_settings():
    """Reread the settings from centaur.ini and log what they are."""
    _settings.replace(_read_settings()).log_summary()


def _apply_alert_preferences():
    """Push the persisted in-play alert preferences onto the live game state.

    The alert rule (state/alerts) is a pure function of position + preferences, so
    the running state has to be handed the current settings: once at startup and
    again after every hot reload, since a warning can be switched off from the web
    mid-game. Re-showing/hiding an already-visible alert is not done here -- the
    main loop's widget rebuild calls ChessGameState.refresh_alerts(), which must
    run on the main thread.
    """
    from universalchess.state import get_chess_game
    from universalchess.state.alerts import AlertPreferences

    preferences = AlertPreferences.from_game_settings(_get_settings().game)
    get_chess_game().set_alert_preferences(preferences)
    log.info(f"[Settings] Alert preferences applied: {preferences}")


def _save_player1_setting(key: str, value):
    """Save a Player 1 setting to centaur.ini."""
    _get_settings().player1.set(key, value)


def _save_player2_setting(key: str, value):
    """Save a Player 2 setting to centaur.ini."""
    _get_settings().player2.set(key, value)


def _save_game_setting(key: str, value):
    """Save a general game setting to centaur.ini.

    An ``alert_*`` write also re-pushes the alert preferences: they are handed to
    the game state as a value rather than re-read per alert, so a board-menu
    toggle would otherwise not take effect until the next restart. The web path
    re-pushes via _on_settings_changed instead.
    """
    _get_settings().game.set(key, value)
    if key.startswith("alert_"):
        _apply_alert_preferences()


# Dict accessors for compatibility with menu functions that expect dicts
def _player1_settings_dict() -> dict[str, Any]:
    """Get Player 1 settings as a dict."""
    return _get_settings().player1.to_dict()


def _player2_settings_dict() -> dict[str, Any]:
    """Get Player 2 settings as a dict."""
    return _get_settings().player2.to_dict()


def _game_settings_dict() -> dict[str, Any]:
    """Get game settings as a dict."""
    return _get_settings().game.to_dict()


def _player_config_changed_since_game_start() -> bool:
    """True when player-defining settings differ from the running game's.

    The signature itself lives on ``AllSettings`` (pure settings logic). Returns
    False when no game signature has been captured yet (no game built), so
    callers treat "unknown" as "no change" and keep the existing behavior.
    """
    if _game.player_signature is None:
        return False
    return _get_settings().player_config_signature() != _game.player_signature


def _list_chess_sprite_sheets() -> list[str]:
    """List available chess sprite-sheet identifiers for the display menu.

    Uses the app-wide ResourceLoader singleton; returns an empty list if it has
    not been initialized yet.
    """
    from universalchess import resources as resources_module

    loader = resources_module.get_resource_loader()
    if loader is None:
        return []
    return loader.list_chess_sprite_sheets()


def _chess_sprite_preview(sheet_name: str):
    """Return a sheet's black-king preview as an ``(image, mask)`` pair, or None.

    Used by the Board > Sprites radio list to show each sheet's piece as the row
    icon. Returns None when the loader or sheet is unavailable so the menu falls
    back to its drawn icon.
    """
    from universalchess import resources as resources_module

    loader = resources_module.get_resource_loader()
    if loader is None:
        return None
    image, mask = loader.get_chess_piece_preview(sheet_name, "k")
    if image is None:
        return None
    return image, mask


_menu_context: Lazy[MenuContext] = Lazy(
    lambda: MenuContext.load(section=MENU_STATE_SECTION, log=log)
)


def _get_menu_context() -> MenuContext:
    """Return the menu navigation context, loading it from storage on first use."""
    return _menu_context.get()


def _clear_menu_state():
    """Clear the saved menu state.

    Called when starting a game or explicitly going back to the main menu,
    to ensure the next startup shows the main menu.
    """
    ctx = _get_menu_context()
    ctx.clear()


# Global session view-state snapshot (persists what the user was looking at so a
# restart/shutdown restores the exact view: board, coach panel, or paused menu).
_session_snapshot: Lazy[SessionSnapshot] = Lazy(
    lambda: SessionSnapshot.load(section=SESSION_STATE_SECTION, log=log)
)


def _get_session_snapshot() -> SessionSnapshot:
    """Return the session snapshot, loading it from storage on first use."""
    return _session_snapshot.get()


def _current_game_db_id() -> int:
    """Return the live game's database id, or 0 when there is none.

    A brand-new game has no row until its first move is persisted (id stays -1
    until then); such a game is reported as 0 so the snapshot records "no
    specific game yet" and startup falls back to the incomplete-game lookup.
    """
    if _game.protocol is not None and _game.protocol.game_manager is not None:
        gid = _game.protocol.game_manager.game_db_id
        if gid and gid > 0:
            return gid
    return 0


def _record_session_view(
    view: str, *, game_db_id: int | None = None, analysis_selection: int | None = None
) -> None:
    """Persist the current view-state so the next boot restores it exactly.

    Write-through (rather than saving only on shutdown) so the state is correct
    even after an ungraceful kill or power loss -- the e-paper retains its last
    image, so the software must match it. Only the provided fields change; the
    rest of the snapshot (including the crash-loop counter) is preserved.

    Args:
        view: One of the session_state VIEW_* values.
        game_db_id: New current-game id to record; None leaves it unchanged.
        analysis_selection: New coach selection to record; None leaves it
            unchanged.

    """
    snapshot = _get_session_snapshot()
    changed = False
    if snapshot.app_view != view:
        snapshot.app_view = view
        changed = True
    if game_db_id is not None and snapshot.game_db_id != game_db_id:
        snapshot.game_db_id = game_db_id
        changed = True
    if analysis_selection is not None and snapshot.analysis_selection != analysis_selection:
        snapshot.analysis_selection = analysis_selection
        changed = True
    # Only persist on an actual change so this is safe to call every main-loop
    # iteration (e.g. while the menu is showing) without thrashing centaur.ini.
    if changed:
        snapshot.save()


def _capture_menu_for_resume():
    """Snapshot the current menu navigation path for a later game suspend.

    Captured at the moment the game is entered from the menu (PLAY / piece lift /
    client connect), before the blocking menu stack unwinds - the unwind clears
    the live MenuContext, so reading it afterwards would lose the position. When
    the game is later suspended back to the menu, this snapshot re-enters the
    same submenu (see the restore block in main()). Held on the session rather
    than persisted config, so it does not affect cross-boot startup restoration.
    """
    _session.capture_menu_path(_get_menu_context().get_restore_path())


# ============================================================================
# Game Resume Functions
# ============================================================================


def _build_resume_data(models, session, game) -> dict | None:
    """Build the resume payload for a Game row, or None if it cannot be resumed.

    Shared by the incomplete-game (legacy) and by-id (session restore) lookups so
    both produce the same shape. Returns None when the game has only the starting
    position (no played moves), which is not resumable. Includes the stored
    ``result`` and ``termination`` so a *finished* game can be resumed with its
    exact game-over state rather than prompting for a move.

    Args:
        models: The db.models module (passed in to avoid re-importing).
        session: Active SQLAlchemy session used to read the moves.
        game: The Game ORM row to build resume data for.

    Returns:
        Resume dict (id, source, fen, moves, white, black, clocks, eval_scores,
        result, termination, practice, ...) or None when the game has no played
        moves.

    """
    moves = (
        session.query(models.GameMove)
        .filter(models.GameMove.gameid == game.id)
        .order_by(models.GameMove.id.asc())
        .all()
    )

    if not moves:
        log.debug(f"[Resume] Game {game.id} has no moves, cannot resume")
        return None

    last_move = moves[-1]
    last_fen = last_move.fen
    # The last move's clocks are the remainders when that move was played. The
    # side then on move keeps counting, and those seconds are on the game row.
    # Prefer them so resume does not give that thinking time back. Fall back to
    # the move row for games stored before the live columns existed.
    live_white = getattr(game, "live_white_clock", None)
    live_black = getattr(game, "live_black_clock", None)
    if live_white is not None and live_black is not None:
        white_clock = live_white
        black_clock = live_black
    else:
        white_clock = getattr(last_move, "white_clock", None)
        black_clock = getattr(last_move, "black_clock", None)

    # Skip the empty starting-position row; resume only with actual played moves.
    move_list = [m.move for m in moves if m.move]
    if not move_list:
        log.debug(
            f"[Resume] Game {game.id} has no actual moves (only starting position), not resuming"
        )
        return None

    eval_scores = [
        getattr(m, "eval_score", None)
        for m in moves
        if m.move and getattr(m, "eval_score", None) is not None
    ]

    # Per-position analysis for the web: keyed by FEN so the resumed game's eval
    # chart and best-move arrow are available immediately, instead of blank until
    # every ply is re-analysed. Includes the initial-position row (unlike
    # eval_scores, which feeds the e-paper graph and skips it). getattr guards a
    # row read from a database created before the best_move column existed.
    position_analyses = [
        (m.fen, getattr(m, "eval_score", None), getattr(m, "best_move", None)) for m in moves
    ]

    result = game.result
    termination = getattr(game, "termination", None)
    # Chess960 metadata. getattr guards databases created before these columns
    # existed (the migration adds them, but a row read mid-upgrade may lack them).
    # start_fen is stored only for 960 games; fall back to the initial position
    # row's FEN, which is the game's true start regardless of variant.
    chess960 = bool(getattr(game, "chess960", False))
    start_fen = getattr(game, "start_fen", None) or moves[0].fen
    web_play = bool(getattr(game, "web_play", False))
    log.info(
        f"[Resume] Loaded game: id={game.id}, source={game.source}, "
        f"moves={len(move_list)}, result={result}, chess960={chess960}, "
        f"last_fen={last_fen[:30]}..."
    )
    if white_clock is not None and black_clock is not None:
        log.info(f"[Resume] Clock times: white={white_clock}s, black={black_clock}s")
    if eval_scores:
        log.info(f"[Resume] Eval scores: {len(eval_scores)} positions")

    return {
        "id": game.id,
        "source": game.source,
        "fen": last_fen,
        "moves": move_list,
        "white": game.white,
        "black": game.black,
        "white_clock": white_clock,
        "black_clock": black_clock,
        "eval_scores": eval_scores,
        "position_analyses": position_analyses,
        "result": result,
        "termination": termination,
        "chess960": chess960,
        "start_fen": start_fen,
        "web_play": web_play,
        "site": getattr(game, "site", None),
        "practice": bool(getattr(game, "practice", False)),
    }


def _get_incomplete_game() -> dict | None:
    """Check if there's an incomplete game that can be resumed.

    An incomplete game is one where result is NULL (not completed, not abandoned).
    Games marked with '*' are explicitly abandoned and should not be resumed.
    Used as the fallback when the session never recorded a view (a fresh device,
    or one upgraded from before the session snapshot).

    Returns:
        Dictionary with game data if found, None otherwise.

    """
    try:
        from sqlalchemy.orm import sessionmaker

        from universalchess.db import models

        Session = sessionmaker(bind=models.engine)
        session = Session()

        try:
            # Get the most recent game with NULL result (incomplete, not abandoned)
            game = (
                session.query(models.Game)
                .filter(
                    models.Game.result == None  # NULL means in progress
                )
                .order_by(models.Game.id.desc())
                .first()
            )

            if game is None:
                log.debug("[Resume] No incomplete games found")
                return None

            return _build_resume_data(models, session, game)
        finally:
            session.close()

    except Exception:
        # Runs at startup outside the main loop's handler: anything escaping
        # here would stop the app, and systemd's restart would hit it again.
        log.exception("[Resume] Error checking for incomplete game")
        return None


def _get_game_by_id(game_id: int) -> dict | None:
    """Load a specific game for resume by its database id, regardless of result.

    Unlike :func:`_get_incomplete_game`, this returns finished games too, so a
    game the user was viewing after it ended (game-over screen / coach review)
    can be brought back exactly. Abandoned games (result '*') are excluded: they
    were explicitly discarded and must not reappear.

    Args:
        game_id: The Game row id recorded in the session snapshot.

    Returns:
        Resume dict, or None if the game is missing, abandoned, or unplayable.

    """
    if game_id <= 0:
        return None
    try:
        from sqlalchemy.orm import sessionmaker

        from universalchess.db import models

        Session = sessionmaker(bind=models.engine)
        session = Session()

        try:
            game = session.query(models.Game).filter(models.Game.id == game_id).first()

            if game is None:
                log.debug(f"[Resume] Game id={game_id} not found")
                return None
            if game.result == "*":
                log.debug(f"[Resume] Game id={game_id} was abandoned, not resuming")
                return None

            return _build_resume_data(models, session, game)
        finally:
            session.close()

    except Exception:
        # Startup boundary, as in _get_incomplete_game.
        log.exception(f"[Resume] Error loading game id={game_id}")
        return None


def _resolve_resume_target(snapshot) -> dict | None:
    """Pick the game to resume for a session snapshot, or None.

    Resumes the exact game the snapshot recorded (which may be finished, so it
    can be restored to its game-over state). A recorded session that names no
    game resumes nothing: an in-progress game it does not name was paused and
    left, and is resumed from Games. Only a session that never recorded a view
    falls back to the most recent incomplete game; see
    :func:`choose_resume_target`.

    Args:
        snapshot: The loaded :class:`SessionSnapshot`.

    Returns:
        Resume dict for the game to resume, or None when nothing is resumable.

    """
    recorded = _get_game_by_id(snapshot.game_db_id) if snapshot.game_db_id > 0 else None
    return choose_resume_target(
        recorded, _get_incomplete_game(), view_recorded=snapshot.app_view != VIEW_NONE
    )


def resume_assumes_saved_position(web_play: bool) -> bool:
    """Whether resume should take the saved position as already set up.

    A game played from the website board never moved the physical pieces. The
    saved position already includes the opponent's reply, and correction mode
    would wait for a scan that does not have those pieces. Resume assumes that
    position and keeps playing from it.
    """
    return bool(web_play)


def _resume_game(game_data: dict) -> bool:
    """Resume a stored game.

    Sets up the GameManager with the saved game state and starts game mode. A
    practice game resumes as a practice game (BACK returns to Positions).
    Checks if physical board matches the resumed position and enters correction
    mode if not. If it's the engine's turn, triggers the engine to move.

    Args:
        game_data: Dictionary from _get_incomplete_game()

    Returns:
        True if game was successfully resumed, False otherwise

    """
    try:
        import chess

        log.info(f"[Resume] Resuming game {game_data['id']}...")

        # Start game mode from standard starting position
        # Moves will be replayed to reach the resumed position
        # Do NOT pass starting_fen here - that would skip to the final position
        # before move replay, causing move replay to fail
        # Suppress initial move requests until the saved move list has been replayed.
        # Without this, LocalController may request a move on an incomplete board state,
        # which can produce illegal Hand+Brain suggestions (e.g., moves onto own pieces).
        _start_game_mode(
            suppress_initial_move_request=True,
            is_position_game=bool(game_data.get("practice")),
        )

        if _game.protocol is None or _game.protocol.game_manager is None:
            log.error("[Resume] Failed to start game mode")
            return False

        gm = _game.protocol.game_manager

        # Set the database game ID so updates go to the right record
        gm.game_db_id = game_data["id"]

        # Record the resumed game's id so a subsequent restart resumes this same
        # game (including a finished one) rather than falling back to the most
        # recent incomplete game. _start_game_mode reset it to 0.
        _record_session_view(VIEW_GAME, game_db_id=game_data["id"])

        # Get game state for proper mutation with observer notification
        from universalchess.state import get_chess_game
        from universalchess.state.chess_game import ChessGameState

        game_state = get_chess_game()

        # Configure a non-standard start BEFORE replaying moves. This covers two
        # cases: a Chess960 game (whose stored castling moves use the king-onto-rook
        # encoding, e.g. "e1h1", legal only with the chess960 flag set) and a game
        # set up from a mid-game position ("Play Game from here"), whose moves are
        # only legal from that start. Replaying either onto the standard opening
        # would fail. A game begun from the standard opening keeps the default start
        # (GameManager.__init__ already reset to standard).
        start_fen = game_data.get("start_fen")
        is_chess960 = bool(game_data.get("chess960"))
        if is_chess960 or (start_fen and start_fen != chess.STARTING_FEN):
            game_state.configure_start(start_fen, chess960=is_chess960)

        # Replay all the moves to get to the current position
        # Use game_state.push_uci() to ensure observers are notified
        for move_uci in game_data["moves"]:
            try:
                game_state.push_uci(move_uci)
            except ValueError as e:
                # python-chess's illegal and malformed move errors.
                log.warning(f"[Resume] Illegal move in history: {move_uci} - {e}")

        # Suppression covers the replay only. Lifting it here, before the
        # finished / matching / correction branches, keeps a resume that starts
        # in correction from leaving the LocalController unable to request a
        # move for the rest of the game (the app-disconnect hand-back relies on it).
        if _game.controller and _game.controller.local_controller:
            _game.controller.local_controller.set_suppress_move_requests(False)

        # Verify we reached the expected position
        current_fen = game_state.fen
        if current_fen != game_data["fen"]:
            log.warning(
                f"[Resume] FEN mismatch after replay. Expected: {game_data['fen']}, Got: {current_fen}"
            )

        log.info(f"[Resume] Game resumed successfully at position: {current_fen[:50]}...")

        # Baseline the clock onto the replayed position before any turn event can
        # fire. The DisplayManager configured the clock while the board was still
        # empty (it is built before these moves are replayed), so the first turn
        # event after the resume would otherwise walk the whole history and
        # credit an increment for every replayed ply. Unconditional: a game
        # persisted without clock times (games created from history store none)
        # must not earn that phantom time either.
        if _game.display:
            _game.display.sync_clock_to_position()

        # Restore clock times if available
        white_clock = game_data.get("white_clock")
        black_clock = game_data.get("black_clock")
        if white_clock is not None and black_clock is not None and _game.display:
            _game.display.set_clock_times(white_clock, black_clock)
            log.info(f"[Resume] Clock times restored: white={white_clock}s, black={black_clock}s")

        # Restore eval score history if available
        eval_scores = game_data.get("eval_scores", [])
        if eval_scores:
            from universalchess.services.analysis import get_analysis_service

            get_analysis_service().restore_history(eval_scores)
            log.info(f"[Resume] Eval scores restored: {len(eval_scores)} positions")

        # Seed the per-position cache so the web's eval chart and best-move arrow
        # are populated for the resumed game without re-running the engine.
        position_analyses = game_data.get("position_analyses") or []
        if position_analyses:
            from universalchess.services.analysis import get_analysis_service

            get_analysis_service().restore_position_results(position_analyses)

        # A finished game (result recorded) is resumed for review/takebacks, not
        # continued play: reproduce its game-over state and do not prompt a move
        # or force board correction. Board-terminal endings (checkmate/stalemate)
        # already fired the game-over event during move replay (push_move detects
        # the terminal position); manual endings (resignation, draw agreement,
        # time forfeit) are not derivable from the position, so the stored result
        # and termination are re-applied. A later takeback clears the result (see
        # GameManager._check_takeback) so the game becomes live again.
        result = game_data.get("result")
        if result is not None:
            termination = game_data.get("termination")
            if not game_state.is_game_over:
                game_state.set_result(result, termination)
            if _game.display:
                _game.display.stop_clock()
            # Run a fresh evaluation of the final position so the board shows a
            # running analysis score while reviewing a finished game, matching
            # the web client (which analyzes regardless of game-over state). The
            # score is already in the restored history graph when evals were
            # stored, so refresh the displayed score without extending the graph;
            # when nothing was stored, seed the graph with this single point.
            if _game.display is not None and _game.display.analysis_widget is not None:
                from universalchess.services.analysis import get_analysis_service

                get_analysis_service().analyze_current_position(add_to_history=not eval_scores)
            log.info(
                f"[Resume] Restored finished game (result={result}, termination={termination})"
            )
            return True

        # Replay paints each ply as it lands. A reply that arrives while the
        # previous frame is still drawing leaves the panel on the move before
        # that reply. One more draw of the position replay just reached.
        board_widget = getattr(_game.display, "chess_board_widget", None) if _game.display else None
        if board_widget is not None:
            board_widget.invalidate_and_update()

        side_to_move = "WHITE" if game_state.turn == chess.WHITE else "BLACK"

        if resume_assumes_saved_position(game_data.get("web_play")):
            log.info("[Resume] Website board game; assuming the saved position")
            log.info("[Resume] Triggering %s turn", side_to_move)
            gm.continue_loaded_game_on_web_board()
            return True

        # Check if physical board matches the resumed position
        current_physical_state = board.getChessState()
        expected_logical_state = game_state.to_piece_presence_state()

        if current_physical_state is not None and expected_logical_state is not None:
            if not ChessGameState.states_match(current_physical_state, expected_logical_state):
                log.warning(
                    "[Resume] Physical board does not match resumed position, entering correction mode"
                )
                gm.guide_pieces_to_loaded_game(current_physical_state, expected_logical_state)
            else:
                log.info("[Resume] Physical board matches resumed position")
                log.info("[Resume] Triggering %s turn", side_to_move)
                gm.continue_loaded_game()
        else:
            log.warning("[Resume] Could not validate physical board state")

        return True

    except Exception:
        # Callers fall back to the menu on False. At startup an exception would
        # stop the app instead, and systemd's restart would resume the same game
        # into the same failure.
        log.exception("[Resume] Error resuming game")
        return False


def _resume_game_by_id(game_id: int) -> bool:
    """Resume a stored game onto the live board by its database id.

    This backs the web "Resume" action. Unlike the boot/session resume paths --
    which deliberately skip abandoned games (see :func:`_get_game_by_id`) -- this
    resumes both in-progress (NULL result) and abandoned ("*") games, because the
    user explicitly asked to continue that specific game. Any game currently
    running is paused via :func:`_pause_current_game`, so it stays in progress
    and resumable later; the requested game is then reactivated (its "*" result
    cleared to NULL by :func:`reactivate_game_for_resume`) and replayed through
    :func:`_resume_game`, which starts game mode (setting ``app_state`` to GAME)
    and records the session view. Finished games are rejected as review-only.

    Args:
        game_id: The Game row id to resume.

    Returns:
        True when the game was resumed, False when it is missing, finished,
        has no resumable moves, or could not be resumed.

    """
    if game_id <= 0:
        return False

    # Already the live game: nothing to pause or reload.
    if (
        _game.protocol is not None
        and getattr(_game.protocol, "game_manager", None) is not None
        and _game.protocol.game_manager.game_db_id == game_id
    ):
        log.info(f"[Resume] Game id={game_id} is already the live game")
        return True

    try:
        from sqlalchemy.orm import sessionmaker

        from universalchess.db import models
        from universalchess.managers.game.database import reactivate_game_for_resume

        Session = sessionmaker(bind=models.engine)
        session = Session()
        try:
            game = session.query(models.Game).filter(models.Game.id == game_id).first()
            if game is None:
                log.warning(f"[Resume] Game id={game_id} not found")
                return False
            # Reactivate (abandoned "*" -> NULL) and confirm resumability; a
            # finished game is review-only and rejected here.
            if not reactivate_game_for_resume(session, game_id):
                log.warning(f"[Resume] Game id={game_id} is finished; not resumable")
                return False
            game_data = _build_resume_data(models, session, game)
        finally:
            session.close()
    except Exception:
        # A web command runs on the main loop; the board stays on its current
        # screen instead of the loop ending.
        log.exception(f"[Resume] Error loading game id={game_id}")
        return False

    if game_data is None:
        log.warning(f"[Resume] Game id={game_id} has no resumable moves; nothing to resume")
        return False

    # The game is now live (NULL result after reactivation); force resume to treat
    # it as continued play rather than reproducing a finished-game review state.
    game_data["result"] = None

    # Pause any running game only now that the target is confirmed resumable.
    _pause_current_game()
    return _resume_game(game_data)


# ============================================================================
# Position Loading Functions
# ============================================================================


def _lichess_is_a_player() -> bool:
    """True when either Players slot is Lichess."""
    from universalchess.menus.positions_menu import position_unavailable_with_lichess

    settings = _get_settings()
    return position_unavailable_with_lichess(settings.player1.type, settings.player2.type)


def _alert_position_unavailable_with_lichess(_message: str | None = None) -> None:
    """Show the Positions-unavailable splash on the e-paper."""
    from universalchess.menus.positions_menu import POSITION_UNAVAILABLE_WITH_LICHESS
    from universalchess.players.lichess.lobby import show_lichess_error

    text = _message or POSITION_UNAVAILABLE_WITH_LICHESS
    if _services.menu_manager is not None:
        show_lichess_error(_services.menu_manager, "Positions", text)


def _refuse_position_start_if_lichess() -> bool:
    """Alert and return True when a custom FEN cannot start with a Lichess slot."""
    if not _lichess_is_a_player():
        return False
    _alert_position_unavailable_with_lichess()
    return True


def _start_from_position(
    fen: str,
    position_name: str,
    hint_move: str | None = None,
    record: bool = False,
    chess960: bool = False,
) -> bool:
    """Start a game from a predefined position.

    Sets up the game with the given FEN position and enters correction mode
    to guide the user in setting up the physical board.

    Returns False without starting when a Players slot is Lichess: a live
    Lichess game always starts from the opening, so a custom FEN would desync
    this board from the remote opponent. Callers that need an on-screen alert
    show it before invoking this.

    By default the game is practice: it is saved to the database marked as
    practice (listed and resumable in Games like any game), and the back button
    returns to the Positions menu without a resign prompt. When ``record`` is
    True the game is a normal recorded game instead (resign prompt on back).
    This is used by "Play Game from here" on the web review page, where the user
    plays a real game from a reviewed position.
    Recording a non-standard start relies on the start FEN being persisted (see
    ``move_persistence.persist_move_and_maybe_create_game``) so the game resumes
    from that position after a restart rather than the standard opening.

    Args:
        fen: FEN string of the position to load
        position_name: Display name of the position (for logging)
        hint_move: Optional UCI move string (e.g., 'e2e4') to show as LED hint
        record: When True, start a recorded game instead of a practice game.
        chess960: When True, parse and play the FEN as Chess960 so non-standard
            castling rights on a forked mid-game position stay legal.

    Returns:
        True if position was loaded successfully, False otherwise

    """
    if _lichess_is_a_player():
        log.warning("[Positions] Refused: Lichess cannot start from a FEN")
        return False

    try:
        import chess

        from universalchess.managers import EVENT_BLACK_TURN, EVENT_WHITE_TURN

        log.info(f"[Positions] Loading position: {position_name}")
        log.info(f"[Positions] FEN: {fen}")
        if hint_move:
            log.info(f"[Positions] Hint move: {hint_move}")

        # Validate FEN
        try:
            test_board = chess.Board(fen, chess960=chess960)
        except ValueError as e:
            log.warning("[Positions] Invalid FEN: %s", e)
            return False

        # Validate hint move if provided
        hint_from_sq = None
        hint_to_sq = None
        if hint_move and len(hint_move) >= 4:
            try:
                hint_from_sq = chess.parse_square(hint_move[0:2])
                hint_to_sq = chess.parse_square(hint_move[2:4])
                # Validate move is legal in this position
                hint_chess_move = chess.Move.from_uci(hint_move)
                if hint_chess_move not in test_board.legal_moves:
                    log.warning(f"[Positions] Hint move {hint_move} is not legal in position")
                    hint_from_sq = None
                    hint_to_sq = None
            except (ValueError, IndexError) as e:
                log.warning(f"[Positions] Invalid hint move format {hint_move}: {e}")
                hint_from_sq = None
                hint_to_sq = None

        # Start game mode. A practice position is stored marked as practice and
        # changes the back behavior; a recorded "play from here" game
        # (record=True) is a normal game. Either way the non-standard start FEN
        # is persisted so the game resumes from it.
        _start_game_mode(starting_fen=fen, is_position_game=not record)

        if _game.protocol is None or _game.protocol.game_manager is None:
            log.error("[Positions] Failed to start game mode")
            return False

        gm = _game.protocol.game_manager

        # Establish the loaded position as the game's START, not just the live
        # board. configure_start sets _start_fen (and notifies observers, so the
        # ChessBoardWidget still updates), which makes the authoritative
        # history_positions()/start_fen the web navigates and analyses by describe
        # THIS position. set_position updates only the board, which left the
        # analysis/best-move source pointing at the previous start (the standard
        # opening): the board rendered the loaded position while the web best-move
        # indicator analysed the opening and drew an opening development move.
        # Predefined catalog positions are standard chess (chess960=False); a
        # fork from a live Chess960 game passes chess960=True so castling stays
        # legal.
        from universalchess.state import get_chess_game
        from universalchess.state.chess_game import ChessGameState

        game_state = get_chess_game()
        game_state.configure_start(fen, chess960=chess960)

        log.info(f"[Positions] Position loaded: {game_state.fen}")

        # Check if physical board matches the loaded position
        current_physical_state = board.getChessState()
        expected_logical_state = game_state.to_piece_presence_state()

        if current_physical_state is not None and expected_logical_state is not None:
            if not ChessGameState.states_match(current_physical_state, expected_logical_state):
                log.info(
                    "[Positions] Physical board does not match position, entering correction mode"
                )
                board.beep(board.SOUND_GENERAL, event_type="game_event")

                # Store hint for after correction mode exits
                if hint_from_sq is not None and hint_to_sq is not None:
                    gm.set_pending_hint(hint_from_sq, hint_to_sq)

                gm.guide_pieces_to_loaded_game(current_physical_state, expected_logical_state)
            else:
                log.info("[Positions] Physical board matches position")
                board.beep(board.SOUND_GENERAL, event_type="game_event")

                # Check if position is already a terminal state (checkmate, stalemate, etc.)
                outcome = game_state.board.outcome(claim_draw=True)
                if outcome is not None:
                    # Game is already over - set result on game state (widget observes and shows)
                    result_string = game_state.result or str(game_state.board.result())
                    termination = str(outcome.termination).replace("Termination.", "")
                    log.info(
                        f"[Positions] Position is already terminal: {termination} ({result_string})"
                    )

                    # Set result triggers game over widget via observer
                    game_state.set_result(result_string, termination)
                    if _game.display:
                        _game.display.stop_clock()
                else:
                    # Show hint LEDs if provided
                    if hint_from_sq is not None and hint_to_sq is not None:
                        log.info(
                            f"[Positions] Showing hint LEDs: {hint_move} ({hint_from_sq} -> {hint_to_sq})"
                        )
                        from universalchess.utils.led import LED_INTENSITY_DEFAULT, LED_SPEED_SLOW

                        # Use slow speed (hint-style) and standard intensity for position hints
                        board.ledFromTo(
                            hint_from_sq,
                            hint_to_sq,
                            intensity=LED_INTENSITY_DEFAULT,
                            speed=LED_SPEED_SLOW,
                            repeat=0,
                        )

                    # Board is correct - trigger turn event
                    if gm.event_callback is not None:
                        if game_state.turn == chess.WHITE:
                            log.info("[Positions] White to move")
                            gm.event_callback(EVENT_WHITE_TURN)
                        else:
                            log.info("[Positions] Black to move")
                            gm.event_callback(EVENT_BLACK_TURN)
        else:
            log.warning("[Positions] Could not validate physical board state")

        return True

    except Exception:
        # Callers (the Positions menu and a web command) report False and keep
        # the board on the menu instead of ending the main loop.
        log.exception("[Positions] Error loading position")
        return False


def _play_from_history(
    start_fen: str,
    moves_uci: list,
    white: str | None,
    black: str | None,
    chess960: bool = False,
    *,
    source_file: str = "web-play-from-here",
    analysis_for_fen=None,
) -> bool:
    """Start a recorded game seeded with a transferred move history.

    Backs "Play Game from here" on the web review page when the viewed ply is past
    the start, and "New game from this position" on the board move-list overlay:
    instead of setting up a bare FEN (which starts cold with no history and no
    database row until a later move), the reviewed game's moves up to the viewed
    ply are transferred so the live board continues with the full PGN intact.

    Reuses the existing resume machinery rather than duplicating game setup: the
    validated sequence is persisted as a fresh in-progress game
    (:func:`move_persistence.create_game_from_moves`), then that game is resumed
    (:func:`_resume_game`) exactly as an interrupted game would be -- replaying the
    history, restoring the position, and prompting the player to correct the
    physical board and continue. The new game is created BEFORE the current game
    is paused so a failure to build it leaves the running game untouched. The
    current game stays in progress, resumable from Games.

    Args:
        start_fen: FEN the transferred sequence starts from.
        moves_uci: UCI moves (reviewed game up to the viewed ply); non-empty.
        white: White player name for the new record (from the reviewed game).
        black: Black player name for the new record.
        chess960: True to build/persist the game as Chess960 so king-onto-rook
            castling UCIs replay correctly.
        source_file: Stored on the new game record's ``source`` column.
        analysis_for_fen: Optional FEN -> analysis lookup copied onto the new
            move rows. Resume resets the live analysis cache and restores the
            graph from those columns; without this the new game's graph is empty.

    Returns:
        True if the game was created and resumed; False otherwise.

    """
    if _refuse_position_start_if_lichess():
        return False

    from sqlalchemy.orm import sessionmaker

    from universalchess.db import models
    from universalchess.managers.game.move_persistence import create_game_from_moves

    Session = sessionmaker(bind=models.engine)
    session = Session()
    try:
        game_id = create_game_from_moves(
            session,
            start_fen=start_fen,
            moves_uci=moves_uci,
            game_info={"white": white or "", "black": black or ""},
            chess960=chess960,
            source_file=source_file,
            analysis_for_fen=analysis_for_fen,
        )
    finally:
        session.close()

    if not game_id:
        log.warning("[PlayFromHistory] Could not persist transferred history")
        return False

    _pause_current_game()
    game_data = _get_game_by_id(game_id)
    if game_data is None:
        log.warning(f"[PlayFromHistory] New game id={game_id} not resumable")
        return False
    return _resume_game(game_data)


# ============================================================================
# Engine/Settings Helpers
# ============================================================================


def _get_installed_engines() -> list[str]:
    """Get list of engines available for selection.

    :func:`~universalchess.managers.engine_manager.playable_engines` applies the
    selectability rule (catalog engines that are a system package or installed,
    plus custom engines whose binary is present), so this returns that set
    directly. Kept as the named entry point the board picker and callers use.

    Returns:
        List of selectable engine names, sorted alphabetically.

    """
    from universalchess.managers.engine_manager import playable_engines

    return playable_engines()


# ============================================================================
# Menu Functions (moved to universalchess.menus helpers)
# ============================================================================


def _show_menu(
    entries: list[IconMenuEntry],
    initial_index: int = 0,
    on_index_change: "Callable[[int], None] | None" = None,
) -> str:
    """Display a menu and wait for selection.

    Uses the MenuManager singleton for menu management.
    MenuManager.show_menu() handles clearing widgets and adding status bar.

    Args:
        entries: List of menu entry configurations to display
        initial_index: Index of the entry to select initially (for returning to parent menus)
        on_index_change: Called with the new index on every cursor move.

    Returns:
        Selected entry key, "BACK", "HELP", "SHUTDOWN", "CLIENT_CONNECTED", or "PIECE_MOVED"

    """
    # Clamp initial_index to valid range
    if initial_index < 0 or initial_index >= len(entries):
        initial_index = 0

    # MenuManager.show_menu() clears widgets and adds status bar
    result = _services.menu_manager.show_menu(
        entries, initial_index=initial_index, on_index_change=on_index_change
    )
    return result.key


def _start_game_mode(
    starting_fen: str | None = None,
    is_position_game: bool = False,
    suppress_initial_move_request: bool = False,
):
    """Transition from menu to game mode.

    Initializes game handler and display manager, shows chess widgets.
    Uses settings from AllSettings (configurable via Settings menu).

    Args:
        starting_fen: FEN string for initial position. If None, uses standard starting position.
        is_position_game: If True, this is a practice position game:
                         - Stored marked as practice
                         - Back button returns to the Positions menu (no resign prompt)
        suppress_initial_move_request: If True, suppresses the LocalController's initial
                                      move request when players become ready. Used for
                                      resume, where moves are replayed AFTER game mode starts.

    """
    log.info(f"[App] Transitioning to GAME mode (position_game={is_position_game})")

    from universalchess.players.lichess import (
        LichessGameMode,
    )
    from universalchess.players.lichess.lobby import (
        active_lichess_account,
        effective_lichess_players,
        show_lichess_error,
    )
    from universalchess.players.lichess.match import (
        START_PLAYING_SPLASH_SECONDS,
        LichessSeekError,
        lichess_seek_from_settings,
        player1_is_white,
    )
    from universalchess.players.lichess.session import LichessPlaySession

    # Piece lift, client connect and boot resume stash nothing (ATTACH, no seek).
    join_request = _pending.lichess_join.take()
    join = join_request.payload if join_request is not None else None
    _pending.cancel_game_start.clear()
    settings = _get_settings()
    # A stashed join is the Lichess lobby (or its web equivalent) asking for a
    # Lichess game outright, so the pairing it runs with is derived rather than
    # read from the Players slots: those buttons must not start a local game
    # because neither slot happens to be set to Lichess.
    lobby_start = join is not None
    p1, p2 = effective_lichess_players(settings.player1, settings.player2, lobby_start=lobby_start)
    is_lichess = p1.type == "lichess" or p2.type == "lichess"
    lichess_seek = None
    if is_lichess:
        join_mode = join["mode"] if join else LichessGameMode.ATTACH
        try:
            account = active_lichess_account(settings)
            rating_range = (account or {}).get("range") or ""
            lichess_seek = lichess_seek_from_settings(
                settings,
                rating_range=rating_range,
                require_clock=(join_mode == LichessGameMode.NEW),
                lobby_seek=lobby_start,
            )
        except LichessSeekError as e:
            log.warning(f"[App] Lichess start refused ({e.code}): {e.message}")
            if _services.menu_manager is not None:
                show_lichess_error(_services.menu_manager, "Lichess", e.message)
            return

    # Tear down any prior game first. Since a game can now be suspended (managers
    # kept alive) behind the menu, an explicit "start new game" path (e.g. player
    # config -> START_GAME) could otherwise overwrite the manager globals and
    # leak the suspended game's threads/resources.
    if _game.protocol is not None or _game.display is not None or _game.controller is not None:
        _cleanup_game()

    # Clear saved menu state since we're now in a game
    _clear_menu_state()
    _game.is_position_game = is_position_game
    _session.enter_game()

    # Record the game view for cross-restart restoration. game_db_id is reset to
    # 0 here (the row does not exist until the first move) and the coach
    # selection to 0 (a fresh game opens on the board); the GameManager reports
    # the real id once the first move stores it (see _record_live_game_id).
    _record_session_view(VIEW_GAME, game_db_id=0, analysis_selection=0)

    from universalchess.managers.game.resume_policy import should_persist_game

    # Every local game is saved, practice included. Lichess games are continued
    # from the lobby, not as a local Human vs Engine row.
    save_to_database = should_persist_game(is_remote=is_lichess)

    # Get player settings. The lobby pairing is derived again from the settings
    # read here, so a reload during teardown cannot leave the game built from
    # slots that were replaced in the meantime.
    settings = _get_settings()
    p1, p2 = effective_lichess_players(settings.player1, settings.player2, lobby_start=lobby_start)

    # Record the player config this game is built from, and clear any pending
    # rebuild request (this start already reflects the latest settings). A later
    # board-reset new game compares against this to detect a settings change.
    _game.player_signature = settings.player_config_signature()
    _pending.player_rebuild.clear()
    _pending.lichess_next.clear()
    # A fresh start rebuilds the DisplayManager and its layout from current
    # settings, so any layout rebuild an interrupted new game had scheduled is
    # already satisfied here.
    _pending.layout_rebuild.clear()

    # player1.color (Players → Swap Sides) is which colour stands at the near
    # end, where Player 1 sits. Local and Lichess games both honour it: a
    # Lichess pairing used to force White here so the pieces and the panel
    # disagreed with a board set up as Black. The sensors and LEDs follow it
    # for this game's lifetime.
    player1_holds_white = player1_is_white(p1.color)
    board.set_white_near(white_near=player1_holds_white)

    # Create White and Black players. Ponder is a game setting rather than a slot
    # setting, and the Lichess seek/join belong to this start, so all three are
    # supplied here; every other decision is the slot's own (see players/factory).
    from universalchess.players.factory import build_player

    def create_player(ps, color: chess.Color):
        """The player for one slot, playing ``color`` in this game."""
        return build_player(
            ps,
            color,
            ponder=settings.game.ponder,
            lichess_seek=lichess_seek,
            lichess_join=join,
        )

    if player1_holds_white:
        white_player = create_player(p1, chess.WHITE)
        black_player = create_player(p2, chess.BLACK)
    else:
        white_player = create_player(p2, chess.WHITE)
        black_player = create_player(p1, chess.BLACK)

    log.info(f"[App] Created players: {white_player.name} (White) vs {black_player.name} (Black)")

    # Check for special modes
    is_two_player = p1.type == "human" and p2.type == "human"
    lichess_session = LichessPlaySession.from_players(white_player, black_player)
    _game.lichess_session = lichess_session

    # Get analysis engine path if analysis mode is enabled
    # The engine registry handles sharing - if a player engine uses the same binary,
    # the registry returns the same instance with serialized access
    from universalchess.paths import get_engine_path

    game = settings.game
    analysis_mode = game.analysis_mode
    analysis_engine_path = get_engine_path(game.analysis_engine) if analysis_mode else None

    # Apply the per-position analysis time preset. Set before the first position is
    # queued (each request captures the current limit), so a game starts analysing
    # at the configured depth/time. "quick" (0.3s) is the historical default.
    if analysis_mode:
        from universalchess.players.settings import analysis_time_seconds
        from universalchess.services.analysis import get_analysis_service

        seconds = analysis_time_seconds(game.analysis_time_preset)
        get_analysis_service().set_time_limit(seconds)
        log.info(f"[App] Analysis time: {game.analysis_time_preset} ({seconds}s per position)")

    # Chess960: generate a random Fischer Random start for a fresh normal game.
    # Skipped for position games (they load a specific FEN), for resume
    # (suppress_initial_move_request; _resume_game restores its own stored start),
    # and when a starting_fen was already supplied. The FEN is applied via
    # configure_start AFTER the GameManager is constructed (its __init__ resets
    # state), mirroring how _start_from_position applies a custom position. It is
    # deliberately NOT passed to DisplayManager: set_fen on a not-yet-960 board
    # would drop the non-standard castling rights.
    chess960_start_fen = None
    if (
        game.chess960
        and starting_fen is None
        and not is_position_game
        and not suppress_initial_move_request
    ):
        from universalchess.state.chess960 import random_chess960_fen

        chess960_start_fen, chess960_position_number = random_chess960_fen()
        log.info(
            f"[App] Chess960 enabled: starting from position #{chess960_position_number} "
            f"({chess960_start_fen})"
        )

    # Create LED controller with configurable intensity
    # LED brightness can be set in display settings (1-10, default 5)
    from universalchess.utils.led import LedController

    led_intensity = game.led_brightness
    led_controller = LedController(board, intensity=led_intensity)
    led_callbacks = led_controller.get_callbacks()
    log.info(f"[App] LED controller initialized (intensity={led_intensity})")

    # Resolve the full time control (preset / custom / legacy minutes) from
    # settings so the clock supports increment, delay, stages, and asymmetric
    # times -- not just the legacy symmetric minutes. A Lichess game's control
    # arrives on ``gameFull``, not the Game menu: start untimed so deferred
    # widget paint does not show a local 30-minute clock, then replace the spec
    # when the stream delivers it.
    from universalchess.state.time_control import TimeControl, build_time_control

    time_control_spec = (
        TimeControl.sudden_death_minutes(0)
        if lichess_session is not None
        else build_time_control(game)
    )

    # Create DisplayManager - handles all game widgets (chess board, analysis, clock)
    # Analysis runs in a background thread so it doesn't block move processing
    # Hand-brain hints are set per-player via the display manager's set_brain_hint()
    # Lichess seek: splash first, defer the board paint so _init_widgets does
    # not wipe "Waiting for game" before the e-paper shows it.
    if lichess_session is not None:
        from universalchess.players.lichess.lobby import show_lichess_waiting_splash

        show_lichess_waiting_splash(
            board.display_manager,
            lichess_session.waiting_mode,
            seek=lichess_seek,
            awaiting_opponent=lichess_session.awaiting_opponent,
        )

    from universalchess.epaper.orientation import (
        app_session_orientation,
        epaper_orientation,
        seated_human_color,
    )

    # Lichess: the stream names the seated colour later, so the waiting splash
    # stays facing player 1. Local: a solo human on the far side turns the
    # panel now; two humans or no human leave it facing player 1.
    if lichess_session is not None:
        orientation = epaper_orientation(p1.color)
    else:
        orientation = epaper_orientation(p1.color, seated_human_color(p1.type, p1.color, p2.type))

    _game.display = DisplayManager(
        flip_board=orientation.board_from_black,
        face_far_end=orientation.face_far_end,
        show_analysis=game.show_analysis,
        analysis_engine_path=analysis_engine_path,
        initial_fen=starting_fen,
        time_control=game.time_control,
        show_board=game.show_board,
        show_clock=game.show_clock,
        show_graph=game.show_graph,
        analysis_mode=analysis_mode,
        led_from_to_hint_callback=led_callbacks.from_to_hint,
        led_off_callback=led_callbacks.off,
        time_control_spec=time_control_spec,
        engine_move_clock_delay_seconds=game.engine_move_clock_delay_seconds,
        defer_widgets=lichess_session is not None,
    )
    log.info(
        f"[App] DisplayManager initialized (time_control={time_control_spec.describe()}, "
        f"analysis_mode={analysis_mode}, "
        f"board={game.show_board}, clock={game.show_clock}, "
        f"analysis={game.show_analysis}, "
        f"graph={game.show_graph})"
    )

    def _abort_cancelled_game_start() -> bool:
        """Honor BACK that arrived while this start was still constructing."""
        if not _pending.cancel_game_start.requested():
            return False
        log.info("[App] Game cancelled before players started")
        if lichess_session is not None:
            from universalchess.players.lichess.lobby import show_lichess_cancelling_splash

            show_lichess_cancelling_splash(board.display_manager)
            _return_to_menu("Lichess cancel")
        else:
            _return_to_menu("BACK pressed")
        return True

    if _abort_cancelled_game_start():
        return

    def _resign(color: chess.Color) -> None:
        """Record a resignation by ``color`` and tell both players about it.

        The two steps always go together: recording alone ends the game on the
        board while a Lichess opponent's game stays open on the server. Every
        resign gesture -- BACK menu, kings-in-center, king lift -- goes through
        here so none of them can do one without the other.
        """
        game_manager.handle_resign(color)
        if player_manager:
            player_manager.on_resign(color)

    # Back menu result handler
    def _on_back_menu_result(result: str):
        """Handle result from back menu (resign/draw/leave/cancel/exit).

        In 2-player mode, result can be 'resign_white' or 'resign_black' to
        indicate which side is resigning.

        Resign/draw do NOT return to the menu here. The DisplayManager has
        already rebuilt the board (with a live GameOverWidget) before invoking
        this callback, so recording the result makes the end-of-game screen
        appear over the board - exactly like checkmate. The game stays on screen
        so the final position can be pondered; the user leaves later via PLAY
        (which tears the finished game down) or BACK.
        """
        # Reset the kings-in-center menu flag (in case this was triggered by that menu)
        game_manager.reset_kings_in_center_menu()

        if result == "resign":
            from universalchess.state import get_chess_game

            resign_color = get_chess_game().turn
            _resign(resign_color)
        elif result == "resign_white":
            _resign(chess.WHITE)
        elif result == "resign_black":
            _resign(chess.BLACK)
        elif result == "draw":
            game_manager.handle_draw()
        elif result == "leave":
            _return_to_menu("Lichess leave")
        elif result == "abort":
            if player_manager:
                player_manager.abort_remote_games()
            _return_to_menu("Lichess abort")
        elif result == "exit":
            cleanup_and_exit(reason="User selected 'exit' from game menu", system_shutdown=True)
        # cancel is handled by DisplayManager (restores display)

    # For position games, back button returns to positions menu
    def _on_position_game_back():
        """Handle back press for position games - signal return to positions menu.

        Cannot call handle_positions_menu() directly here because we're inside
        the key callback chain and _show_menu() would block waiting for key events
        from the same callback thread. Instead, set a flag and let the main loop handle it.
        """
        log.info("[App] Position game back pressed - signaling return to positions menu")
        _cleanup_game()
        _pending.positions_menu_return.request()
        _session.show_menu()

    def _on_takeback():
        """Handle takeback - remove last analysis score and stale coach cache.

        The DB row for the undone move (with its coach statement) is deleted by
        GameManager; here the in-memory coach cache for that ply is invalidated too.
        Without this, the next move played into the same ply would show the undone
        move's coach comment (cached by (game, ply)), coaching a move that is no
        longer on the board.

        The pop has already been applied to the shared game state by the time this
        callback runs, so the undone move's 1-based ply is the current move count
        plus one -- the same ply index the coach coordinator keys on.

        Note: Clock active color is updated automatically by DisplayManager._on_position_change
        which observes game state changes. No explicit clock switch needed here.
        """
        from universalchess.services.analysis import get_analysis_service
        from universalchess.state import get_chess_game

        get_analysis_service().remove_last_score()
        if _game.coach is not None:
            removed_ply = len(get_chess_game().board.move_stack) + 1
            _game.coach.invalidate_ply(removed_ply)
        log.debug("[App] Takeback: removed last analysis score and coach cache")

    # Create GameManager and set LED callbacks
    from universalchess.managers.game import GameManager

    game_manager = GameManager(save_to_database=save_to_database, practice=is_position_game)
    game_manager.on_game_id_changed = _record_live_game_id
    game_manager.on_time_control = _game.display.set_time_control_spec
    game_manager.on_clock_started = _game.display.start_clock
    # Apply the Chess960 start now that the GameManager constructor has reset the
    # shared game state. configure_start sets the chess960 flag before the FEN so
    # castling rights parse correctly, and notifies the board widget (subscribed
    # during DisplayManager construction) to render the target 960 position.
    if chess960_start_fen is not None:
        from universalchess.state import get_chess_game

        get_chess_game().configure_start(chess960_start_fen, chess960=True)

    # Clear stale evaluation history/score from any prior game. AnalysisState is a
    # process-wide singleton that survives a game teardown (cleanup only stops the
    # worker, it does not clear the state), and the freshly built analysis widget
    # subscribes to that same singleton. The EVENT_NEW_GAME reset only fires on a
    # physical board reset, so a game started programmatically here (e.g. the
    # Players menu "Start NEW Game", a positions game, or resume) would otherwise
    # display the previous game's eval graph until the first move. Resetting after
    # the start position is established notifies the already-subscribed widget with
    # cleared state; the resume path repopulates it afterwards via restore_history.
    from universalchess.services.analysis import get_analysis_service

    get_analysis_service().reset()

    game_manager.set_led_callbacks(led_callbacks)
    # Drive the e-paper setup status / board preview during Chessnut puzzle setup.
    game_manager.set_setup_display_handler(_game.display.on_setup_display)

    # Wire the AI move-review coach: stepping the analysis widget to a move lazily
    # fetches/persists and shows that move's coach statement in the board area.
    _wire_coach_coordinator(_game.display, game_manager)

    # Create ProtocolManager with GameManager dependency
    _game.protocol = ProtocolManager(game_manager=game_manager)

    # Create PlayerManager (callbacks wired by game_manager.set_player_manager)
    from universalchess.players import PlayerManager

    player_manager = PlayerManager(
        white_player=white_player,
        black_player=black_player,
        status_callback=lambda msg: log.info(f"[Player] {msg}"),
    )
    # Wires move_callback, error_callback, and pending_move_callback to GameManager
    _game.protocol.set_player_manager(player_manager)

    # A draw offered from the back menu is an offer, not an automatic agreement:
    # an engine opponent evaluates the position and may decline. Human-vs-human
    # games have no engine, so the offer is accepted (mutual agreement).
    def _resolve_draw_offer() -> bool:
        from universalchess.managers.game.draw_offer import opponent_accepts_draw
        from universalchess.state import get_chess_game

        return opponent_accepts_draw(player_manager, get_chess_game().board)

    _game.display.set_draw_offer_resolver(_resolve_draw_offer)

    log.info(
        f"[App] Game components created: White={white_player.name}, Black={black_player.name}, save_to_db={save_to_database}"
    )

    # Create ControllerManager for routing events to local/remote controllers
    _game.controller = ControllerManager(game_manager)

    # Create local controller (for human/engine games)
    local_controller = _game.controller.create_local_controller()
    local_controller.set_player_manager(player_manager)
    local_controller.set_suppress_move_requests(suppress_initial_move_request)

    # Hand+Brain wires hint/LED cues; other players no-op.
    def _on_brain_hint(color: str, piece_symbol: str) -> None:
        """Display brain hint on the clock widget."""
        _game.display.set_brain_hint(color, piece_symbol)

    def _on_piece_squares_led(squares: list[int]) -> None:
        """Light up squares for piece type selection (REVERSE mode)."""
        led_callbacks.array(squares, repeat=0)

    def _on_invalid_selection_flash(squares: list[int], flash_count: int) -> None:
        """Flash squares rapidly to indicate invalid piece selection."""
        led_callbacks.array_fast(squares, repeat=flash_count)

    white_player.bind_board_cues(
        brain_hint=_on_brain_hint,
        piece_squares_led=_on_piece_squares_led,
        invalid_selection_flash=_on_invalid_selection_flash,
    )
    black_player.bind_board_cues(
        brain_hint=_on_brain_hint,
        piece_squares_led=_on_piece_squares_led,
        invalid_selection_flash=_on_invalid_selection_flash,
    )

    local_controller.set_takeback_callback(_on_takeback)

    # Wire ready callback through local controller (respects active state)
    # Note: move_callback is already wired by game_manager.set_player_manager()
    # to GameManager._on_player_move which handles all player moves (human+engine)
    player_manager.set_ready_callback(local_controller.on_all_players_ready)

    # Create remote controller (for Bluetooth app connections)
    # Wire protocol detection callback to swap engine player with remote player
    _game.controller.create_remote_controller(
        send_callback=sendMessage, protocol_detected_callback=_game.protocol.on_protocol_detected
    )

    if lichess_session is not None:
        from universalchess.epaper import InfoOverlayWidget

        _info_overlay = InfoOverlayWidget(
            0,
            216,
            128,
            80,
            board.display_manager.update,
            text_size=read_text_size(),
        )

        def _set_lichess_result(result: str, termination: str) -> None:
            from universalchess.state import get_chess_game

            get_chess_game().set_result(result, termination)

        lichess_session.attach(
            player_manager=player_manager,
            game_display=_game.display,
            panel=board.display_manager,
            info_overlay=_info_overlay,
            menu_manager=_services.menu_manager,
            beep=lambda: board.beep(board.SOUND_GENERAL),
            set_game_result=_set_lichess_result,
            splash_seconds=START_PLAYING_SPLASH_SECONDS,
            rewind_to_move_count=game_manager.sync_move_count,
            catch_up_moves=game_manager.apply_uci_history,
            player1_color=p1.color,
            on_unfinished_game=_schedule_lichess_after_unfinished,
        )

    # BACK on the waiting splash must cancel before players start. start()
    # authenticates on this thread; wiring the handler afterwards left BACK
    # swallowed (remote ply-0 owns the key, but on_back_pressed was still None).
    _game.protocol.set_on_promotion_needed(_game.display.show_promotion_menu)

    def _face_the_apps_opponent(app_color: chess.Color | None) -> None:
        """Turn the e-paper to the user against a connected app; to the setup once it leaves."""
        turned = (
            orientation
            if app_color is None
            else app_session_orientation(p1.color, app_plays_white=app_color == chess.WHITE)
        )
        _game.display.reorient(
            board_from_black=turned.board_from_black, face_far_end=turned.face_far_end
        )

    _game.protocol.set_on_app_color_change(_face_the_apps_opponent)
    if is_position_game:
        _game.protocol.set_on_back_pressed(_on_position_game_back)
    elif lichess_session is not None:

        def _on_lichess_back():
            lichess_session.on_back(
                stop_players=_game.protocol.stop_players,
                return_to_menu=_return_to_menu,
                show_back_menu=lambda **kwargs: _game.display.show_back_menu(
                    _on_back_menu_result, **kwargs
                ),
            )

        _game.protocol.set_on_back_pressed(_on_lichess_back)
    else:
        _game.protocol.set_on_back_pressed(
            lambda: _game.display.show_back_menu(
                _on_back_menu_result, is_two_player=_game.protocol.is_two_player_mode
            )
        )

    if _abort_cancelled_game_start():
        return

    # Activate local controller by default (this starts players)
    _game.controller.activate_local()

    # LichessPlayer.start() authenticates on this thread. BACK on the events
    # thread can _return_to_menu and clear the game runtime before the
    # rest of this function runs. Calling methods on None raised AttributeError
    # ('set_on_promotion_needed'), which the main loop treated as a clean exit.
    if _game.protocol is None:
        log.info("[App] Game cancelled during player start")
        return

    # Note: Turn indicator comes from ChessGameState which the clock widget observes directly.
    # No need to manually set clock active color here.

    # Kings-in-center gesture (DGT resign/draw) - only for 2-player mode
    # In engine games, players should only move pieces indicated by LEDs
    # Uses the same back menu as the BACK button - just with a beep to confirm gesture
    if is_two_player and not is_position_game:

        def _on_kings_in_center():
            board.beep(
                board.SOUND_GENERAL, event_type="game_event"
            )  # Beep to confirm gesture recognized
            _game.display.show_back_menu(_on_back_menu_result, is_two_player=True)

        _game.protocol.set_on_kings_in_center(_on_kings_in_center)
        # Cancel callback dismisses menu when pieces are returned to position
        _game.protocol.set_on_kings_in_center_cancel(_game.display.cancel_menu)

    # King-lift resign gesture - works in any game mode for human player's king
    # When king is held off board for 3+ seconds, show resign confirmation
    def _on_king_lift_resign_result(result: str):
        """Handle result from king-lift resign menu.

        Like the BACK menu resign, this does NOT return to the menu. The
        DisplayManager rebuilt the board (with a live GameOverWidget) before
        invoking this callback, so recording the resignation shows the
        end-of-game screen over the board, leaving the final position on screen
        to be pondered. The user leaves later via PLAY or BACK.
        """
        # Reset the menu flag
        game_manager.reset_king_lift_resign_menu()

        if result == "resign":
            # Get the color of the king that was lifted
            king_color = game_manager.move_state.king_lifted_color
            if king_color is not None:
                _resign(king_color)
            else:
                # Fallback - shouldn't happen but handle gracefully
                from universalchess.state import get_chess_game

                resign_color = get_chess_game().turn
                _resign(resign_color)
        # cancel is handled by DisplayManager (restores display)

    def _on_king_lift_resign(king_color):
        """Handle king-lift resign gesture."""
        _game.display.show_king_lift_resign_menu(king_color, _on_king_lift_resign_result)

    _game.protocol.set_on_king_lift_resign(_on_king_lift_resign)
    _game.protocol.set_on_king_lift_resign_cancel(_game.display.cancel_menu)

    # Terminal position callback - triggered when correction mode exits on a position
    # that is already checkmate, stalemate, or insufficient material
    def _on_terminal_position(result: str, termination: str):
        """Handle terminal position detection after correction mode exits."""
        log.info(f"[App] Terminal position detected: {termination} ({result})")
        # Set result triggers game over widget via observer
        from universalchess.state import get_chess_game

        get_chess_game().set_result(result, termination)
        _game.display.stop_clock()

    _game.protocol.set_on_terminal_position(_on_terminal_position)
    _game.protocol.set_on_engine_wait(_game.display.show_engine_waits)
    _game.protocol.set_on_engine_wait_end(_game.display.hide_engine_waits)

    # Wire up flag callback for when a player's time expires
    def _on_flag(color: str):
        """Handle time expiration - ends the game.

        This callback is called from the clock's timer thread. The flag handling
        is dispatched to a separate thread to avoid the timer thread trying to
        join itself when stop_clock() is called.
        """

        def _handle_flag():
            log.info(f"[App] {color.capitalize()} flagged (time expired)")
            flagged_color = chess.WHITE if color == "white" else chess.BLACK
            game_manager.handle_flag(flagged_color)
            _game.display.stop_clock()
            # Game over will be shown via the event callback when handle_flag triggers termination event

        import threading

        threading.Thread(target=_handle_flag, name="FlagHandler", daemon=True).start()

    _game.display.set_on_flag(_on_flag)

    # Set up resume callback to restore pending move LEDs
    _game.display.set_on_resume(game_manager.restore_pending_move_leds)

    # Wire up event callback to handle game events
    from universalchess.managers import EVENT_BLACK_TURN, EVENT_NEW_GAME, EVENT_WHITE_TURN

    _clock_started = False
    game_manager.on_remote_app_session = _on_remote_app_session

    def _on_game_event(event):
        nonlocal _clock_started
        if event == EVENT_NEW_GAME:
            from universalchess.services.analysis import get_analysis_service

            get_analysis_service().reset()
            # A new game started in place on the board (reset / setup-position)
            # does NOT go through _start_game_mode, so mirror its session reset
            # here: clear the recorded game id (and coach selection) so a restart
            # before the new game's first move resumes nothing rather than the
            # game it replaced, which stays paused in Games. The id the first
            # move stores is recorded by _record_live_game_id.
            _record_session_view(VIEW_GAME, game_db_id=0, analysis_selection=0)
            # A board-reset / setup-position new game restarts play in place,
            # reusing this DisplayManager whose time-control spec was captured at
            # game start. Re-resolve it from the current settings so a control
            # changed since (notably the delay/"timer" mode from the web or board
            # menu) takes effect for this fresh game, matching the full
            # _start_game_mode start path. build_time_control only reads in-memory
            # settings, so this is safe on the controller event thread (as is the
            # existing reset_clock below). A Lichess game rebuilds the remote
            # player instead of starting a local-clock game; applying the Game
            # menu here would replace the server clock for a frame.
            if lichess_session is None:
                from universalchess.state.time_control import build_time_control

                _game.display.set_time_control_spec(build_time_control(_get_settings().game))
                _game.display.reset_clock()
            # Clear brain hints for both players on new game
            _game.display.clear_brain_hint("white")
            _game.display.clear_brain_hint("black")
            # Drop the previous game's cached coach statements. A board-reset new
            # game reuses this coordinator (it is only rebuilt via
            # _start_game_mode), so without this a new move could show an old
            # game's cached statement for the same ply.
            if _game.coach is not None:
                _game.coach.clear_cache()
            # Note: GameOverWidget clears itself via position_change observer
            # Reset clock started flag for new game
            _clock_started = False
            # Note: Turn indicator comes from ChessGameState - clock widget observes directly
            # If we're in a position game and the starting position is set up,
            # signal transition to normal game mode
            if _game.is_position_game:
                log.info(
                    "[App] Starting position detected in position game - signaling switch to normal game"
                )
                _pending.switch_to_normal_game.request()
            elif _player_config_changed_since_game_start():
                # A board-reset new game reuses the current player objects, but
                # player-defining settings changed since they were built (e.g. the
                # engine was changed from the web). Defer a full rebuild to the main
                # thread so the new game uses the new players/engine. This callback
                # runs on the controller event thread; game/display teardown must
                # run on the main thread (mirrors the switch-to-normal-game slot). A
                # full rebuild also re-lays-out the display, so no separate
                # layout rebuild is needed in this branch.
                log.info(
                    "[App] New game on board with changed player settings - scheduling player rebuild"
                )
                _pending.player_rebuild.request()
            elif player_manager.requires_rebuild_on_new_game:
                # In-place reset only clears the local board. A remote player
                # would keep streaming the old game, and the waiting splash
                # is owned by _start_game_mode. Rebuild on the main thread; a
                # Lichess rebuild asks before posting a new seek (PLAY / lobby /
                # web New Game skip that prompt because they are explicit).
                log.info("[App] New game on board during remote play - scheduling rebuild")
                _pending.player_rebuild.request()
            elif _game.display.layout_needs_rebuild():
                # The reused widgets no longer match current settings (the
                # set_time_control_spec above may have flipped timed<->untimed).
                # Defer the layout rebuild to the main thread so this new game is
                # laid out like a full start, regardless of how it began.
                log.info(
                    "[App] New game on board with layout-affecting setting change - scheduling layout rebuild"
                )
                _pending.layout_rebuild.request()
        elif event == EVENT_WHITE_TURN or event == EVENT_BLACK_TURN:
            # Start clock on first turn event (game has truly started)
            # Turn indicator is handled by ChessClockWidget observing ChessGameState directly
            if lichess_session is not None:
                lichess_session.dismiss_started_splash()
            if game_manager.is_remote_app_session:
                # The connected app owns the live clock. Do not start or
                # increment the UC clock; remaining time stays frozen until
                # disconnect. Mark started so a later local turn does not
                # double-start; session exit resumes it.
                _clock_started = True
                log.debug("[App] Skipping UC clock start/increment - remote app session")
            else:
                if not _clock_started:
                    _game.display.start_clock()
                    _clock_started = True
                    log.debug("[App] Clock started")
                # Apply time-control effects (Fischer increment, Bronstein giveback,
                # stage time) for any move just completed. Driven by the game's ply
                # count, so calling it on every turn event is safe and idempotent:
                # the initial turn (no move yet) and repeated/resume events add
                # nothing. Lichess remaining already includes increment; crediting
                # it locally as well would add it twice until the next gameState.
                if lichess_session is None:
                    _game.display.apply_clock_move()
        elif isinstance(event, str) and event.startswith("Termination."):
            # Game ended (checkmate, stalemate, resign, draw, etc.)
            # GameOverWidget already showed itself via ChessGameState observer
            # Just stop the clock
            _game.display.stop_clock()
            # A finished game keeps a non-NULL result, so it is no longer found
            # by the incomplete-game lookup; record its id so a restart resumes
            # this exact game to its game-over state for review/takebacks.
            _record_session_view(VIEW_GAME, game_db_id=_current_game_db_id())

    local_controller.set_external_event_callback(_on_game_event)

    # Register the controller with ConnectionManager - this also processes any queued data
    _services.connection_manager.set_controller_manager(_game.controller)


def _cleanup_game():
    """Discard the game and everything queued for it.

    Used when exiting a game, whether returning to menu or positions menu. The
    game's own handles are released by ``GameRuntime.close()``, which owns the
    order they require; what remains here is the state held by collaborators that
    outlive the game. Both are dropped before the engine sweep below, so an engine
    at ref zero afterwards is one only the ended game was using.
    """
    # Piece lifts queued for the game being discarded, which would otherwise be
    # replayed as the first move of the next one.
    _pending.piece_events.clear()

    # Stop routing board-client data into a game that is being dismantled.
    _services.connection_manager.clear_handler()

    _game.close()

    # Unload engines the ended game was using but nothing references anymore.
    # The players (via ProtocolManager) and the analysis engine (via
    # DisplayManager) have released their handles above, so any engine now at
    # ref zero belongs only to the game just torn down. Reaping it here -- before
    # the next game acquires its engines -- means switching engines (e.g.
    # Ethereal back to Stockfish) frees the previous engine's process instead of
    # leaving it resident and adding to memory pressure.
    try:
        from universalchess.services.engine_registry import get_engine_registry

        evicted = get_engine_registry().evict_unused()
        if evicted:
            log.info(f"[App] Unloaded {evicted} unused engine(s) after game teardown")
    except Exception:
        # Engine quit failures are absorbed inside evict_unused, so this is a
        # defect; reclaiming memory is optional and the teardown must finish.
        log.exception("Error evicting unused engines")


def _return_to_menu(reason: str):
    """Return from game mode to menu mode.

    Cleans up game handler and display manager. For position games, returns to
    the positions menu. For regular games, returns to the main menu.

    Args:
        reason: Reason for returning to menu (for logging)

    """
    # Check if this was a position game BEFORE cleanup clears the flag
    was_position_game = _game.is_position_game

    log.info(f"[App] Returning to menu: {reason} (was_position_game={was_position_game})")
    _cleanup_game()

    # The game has truly ended (not suspended), so any captured suspend position
    # is stale - drop it so the menu opens at the root rather than re-entering a
    # submenu the user is no longer playing through.
    _session.forget_menu_path()

    if was_position_game:
        # Reopen the Positions menu at the position just played rather than the
        # bare main menu. Positions is a main-menu entry, so this is a MENU view:
        # a restart here restores the main menu, not Settings.
        _pending.positions_menu_return.request()
        _session.show_menu()
        _record_session_view(VIEW_MENU, game_db_id=0)
    else:
        _session.show_menu()
        # The game is fully torn down (not suspended), so clear the current-game
        # id: a restart must not resume a game the user has left. A finished game
        # dismissed to the menu is cleared here too, so it does not reappear.
        _record_session_view(VIEW_MENU, game_db_id=0)


def _has_suspended_game() -> bool:
    """Return True when a resumable game is in progress.

    A game is "suspended" when its managers are still alive (``_game.is_running``)
    but the full menu is showing. The game must not be over - a
    finished game is cleaned up, not suspended, so the next PLAY starts a new
    one. Drives the PLAY-button action and the RESUME/PLAY menu relabel.
    """
    if not _game.is_running:
        return False
    from universalchess.state import get_chess_game

    return not get_chess_game().is_game_over


def _suspend_game():
    """Suspend the running game back to the full menu.

    Pauses the clock and turns LEDs off via the display manager but keeps every
    game manager alive so the game can be resumed. Switches to MENU state.
    Menu navigation state is intentionally preserved (not cleared) so the menu
    reappears where the user last left it.

    A finished game (checkmate/stalemate/resign/flag) is not resumable, so PLAY
    on a game-over screen tears the game down via _return_to_menu() instead.
    This keeps the invariant that a live ``_game.protocol`` behind the menu
    always means a resumable game, so the next PLAY starts fresh without leaking
    the finished game's managers.
    """
    from universalchess.state import get_chess_game

    if get_chess_game().is_game_over:
        _return_to_menu("PLAY pressed after game over")
        return
    if _game.display:
        # Stop the clock and LEDs immediately (suspend() pauses the clock as its
        # first action, before the slower render), then show a "Suspending"
        # splash so the button press gets instant on-screen feedback while the
        # main loop builds and renders the (slower) full menu over it.
        _game.display.suspend()
        _game.display.show_splash(t("power.suspending"))
    _session.show_menu()
    # Record the paused-game-behind-menu state: the game stays resumable (its id
    # is kept) but the menu is what shows, so a restart reopens the menu with the
    # game still paused rather than jumping onto the board.
    _record_session_view(VIEW_MENU, game_db_id=_current_game_db_id())
    log.info("[App] Game suspended to menu")


def _resume_game_mode():
    """Resume a suspended game and return to the game screen.

    Rebuilds the board widgets and restores the clock/LEDs via
    ``_game.display.resume()``, then switches back to GAME state so input
    routing returns to the game controller.
    """
    _session.enter_game()
    if _game.display:
        _game.display.resume()
    _record_session_view(VIEW_GAME, game_db_id=_current_game_db_id())
    log.info("[App] Game resumed from menu")


def _on_move_list_action(result: str, ply: int) -> None:
    """Apply take-back or new-game from the highlighted move-list ply.

    Takeback truncates the live game so ``ply`` is the last remaining move.
    New game first warns that the current game will be paused (a second
    overlay, answered on the display's thread); once confirmed,
    :func:`_start_new_game_from_ply` starts it. Cancel is a no-op (the overlay
    already restored the board).
    """
    if result == "takeback":
        if _game.protocol is not None and _game.protocol.game_manager is not None:
            _game.protocol.game_manager.takeback_to_ply(ply)
        if _game.display is not None:
            _game.display.select_analysis_ply(0)
            _record_session_view(VIEW_GAME, analysis_selection=0)
        return

    if result != "new_game" or _game.display is None:
        return

    def on_pause_warning_answered(answer: str) -> None:
        if answer == "new_game":
            _start_new_game_from_ply(ply)

    _game.display.show_new_game_pause_warning(on_pause_warning_answered)


def _start_new_game_from_ply(ply: int) -> None:
    """Start a recorded game from the moves through ``ply`` of the game on the board.

    The same path as web "Play Game from here". The current game is paused: it
    stays in the database in progress, resumable from Games.
    """
    from universalchess.menus.move_list_menu import (
        history_to_transfer,
        snapshot_analyses_for_positions,
    )
    from universalchess.services.analysis import (
        get_analysis_service,
        position_analysis_from_stored,
    )
    from universalchess.state import get_chess_game

    state = get_chess_game()
    positions = state.history_positions()
    transferred = history_to_transfer(positions=positions, ply=ply)
    if transferred is None:
        log.warning(f"[App] New game from ply {ply} has no transferable history")
        return
    start_fen, moves_uci = transferred
    chess960 = state.chess960
    white = ""
    black = ""
    stored_by_fen = {}
    if _game.protocol is not None and _game.protocol.game_manager is not None:
        gm = _game.protocol.game_manager
        info = gm.game_info or {}
        white = info.get("white") or ""
        black = info.get("black") or ""
        session = gm.database_session
        if session is not None and gm.game_db_id >= 0:
            from universalchess.db import models

            for row in session.query(models.GameMove).filter_by(gameid=gm.game_db_id):
                stored = position_analysis_from_stored(
                    row.fen,
                    getattr(row, "eval_score", None),
                    getattr(row, "best_move", None),
                )
                if stored is not None:
                    stored_by_fen[row.fen] = stored
    snapshot = snapshot_analyses_for_positions(
        positions=positions,
        ply=ply,
        live_lookup=get_analysis_service().get_position_analysis,
        stored_lookup=stored_by_fen.get,
    )
    log.info(
        f"[App] New game from reviewed ply {ply}: {len(moves_uci)} moves, "
        f"chess960={chess960}, analysed={len(snapshot)}"
    )
    if not _play_from_history(
        start_fen,
        moves_uci,
        white,
        black,
        chess960,
        source_file="board-move-list",
        analysis_for_fen=snapshot.get,
    ):
        log.warning("[App] Failed to start new game from reviewed position")


def _is_play_start(result) -> bool:
    """True when the menu result is PLAY (button) or the main-menu PLAY row."""
    return is_play_start(result)


def _live_game_is_remote() -> bool:
    """True when the running game has a player attached to an external game.

    Answers a different question from ``_lichess_is_a_player``, which reports
    what the saved Players slots say. A game started from the Lichess lobby runs
    with a pairing derived for that game alone, which those slots do not name,
    so only the live players can say whether the board is in a remote game.
    """
    player_manager = getattr(_game.protocol, "player_manager", None)
    return bool(getattr(player_manager, "requires_rebuild_on_new_game", False))


def _schedule_lichess_after_unfinished(termination: str) -> None:
    """Offer Lobby / Seek (BACK refuses) after a remote Lichess game ends.

    Sets the same flag as a board-reset during remote play so the main loop
    shows ``board_reset_rebuild_action``. ``termination`` selects the header
    (resign, abort, mate, ...) instead of the board-reset question. The stream
    thread must not open that menu itself.
    """
    _pending.player_rebuild.request()
    _pending.lichess_next.request(termination)


def _stash_lichess_seek() -> None:
    """Mark the next ``_start_game_mode`` as a new Lichess seek."""
    if _pending.lichess_join.requested():
        return
    from universalchess.players.lichess.lobby import explicit_lichess_seek_join

    _pending.lichess_join.request(explicit_lichess_seek_join())


def _stash_explicit_lichess_seek() -> None:
    """Stash a new seek for PLAY / New Game when a Players slot is Lichess.

    The slots are what gates it: PLAY on a Human vs Engine board must start that
    game rather than seek. The Lichess lobby's own buttons do not come through
    here -- they stash their join directly, which is what lets them seek
    whatever the slots are set to.
    """
    if not _lichess_is_a_player():
        return
    _stash_lichess_seek()


def _enter_game(*, explicit_lichess_seek: bool = False):
    """Enter the game screen from the menu, resuming or starting as appropriate.

    Single entry point for every menu->game transition (PLAY button, piece lift,
    client connect, settings break-out). When a suspended game exists it is
    resumed so PLAY never discards an in-progress game; otherwise a fresh game is
    started (and menu navigation state cleared). Piece lift and client connect
    do not post a Lichess seek; PLAY and New Game pass ``explicit_lichess_seek``.
    Any piece events queued while the menu was showing are forwarded as the first
    move, and an already-connected client is switched to remote control.
    """
    if _has_suspended_game() and not _player_config_changed_since_game_start():
        _resume_game_mode()
    else:
        from universalchess.players.lichess.lobby import (
            explicit_lichess_seek_join,
            skip_unsolicited_lichess_start,
        )

        if skip_unsolicited_lichess_start(
            is_lichess=_lichess_is_a_player(),
            has_join=_pending.lichess_join.requested(),
            explicit_seek=explicit_lichess_seek,
        ):
            log.info("[App] Lichess start skipped; PLAY or New Game required to seek")
            _pending.piece_events.clear()
            return
        if (
            explicit_lichess_seek
            and _lichess_is_a_player()
            and not _pending.lichess_join.requested()
        ):
            _pending.lichess_join.request(explicit_lichess_seek_join())
        # No suspended game, or the suspended game's players are stale because
        # player-defining settings changed since it began (e.g. engine changed
        # from the web). Start fresh so the new players/engine take effect rather
        # than resuming the old game, once the player agrees to pause it.
        if _has_suspended_game():
            log.info(
                "[App] Player settings changed since the suspended game began - starting a new game"
            )
        if not _start_new_game_from_menu():
            return

    # Forward piece events queued while the menu was showing (e.g. the lift that
    # triggered entry) so they are processed as the first move. The queue may
    # grow during forwarding as more events arrive, so drain until empty.
    while (queued := _pending.piece_events.next()) is not None:
        pe, field, ts = queued
        log.info(f"[App] Forwarding piece event: field={field}, event={pe}")
        if _game.controller:
            _game.controller.on_field_event(pe, field, ts)
        elif _game.protocol:
            _game.protocol.receive_field(pe, field, ts)

    # If a client is already connected, switch to remote control.
    if _services.client_connected:
        if _game.controller:
            _game.controller.activate_remote()
        if _game.protocol:
            _game.protocol.on_app_connected()


def _start_new_game_from_menu() -> bool:
    """Start a new game from a menu, first warning that a suspended game will be paused.

    Every menu start that replaces a game suspended behind the menu comes
    through here: PLAY after the players changed, Players > Start Game, and a
    Lichess lobby start. The suspended game stays in progress, resumable from
    Games. Any answer but confirm -- Cancel, or a break such as an app
    connecting -- starts nothing and drops what was queued for the new game (a
    stashed Lichess join, the piece lift that asked for it), so it does not
    start the next game instead.

    Returns:
        True when a game was started.

    """
    if _has_suspended_game() and confirm_pausing_running_game(_show_menu) != PAUSE_CONFIRM_KEY:
        log.info("[App] New game declined; the suspended game stays suspended")
        _pending.lichess_join.clear()
        _pending.piece_events.clear()
        return False
    _get_menu_context().clear()
    _start_game_mode()
    return True


def _record_live_game_id(game_db_id: int) -> None:
    """Record the running game's database id in the session snapshot, keeping the view.

    The GameManager reports every change: the id its first move stores, and -1
    when it leaves its game for a new one in place (the pieces set back to the
    start). Recording each change is what lets a restart resume the game being
    played and nothing else; -1 is recorded as 0, no game.
    """
    _record_session_view(_get_session_snapshot().app_view, game_db_id=max(game_db_id, 0))


def _pause_current_game() -> None:
    """Leave the running game in progress before an action replaces it.

    The game's row keeps its NULL result, so it stays resumable from Games; the
    caller tears down its managers. A timed Lichess game is left on the server
    (abort, or resign if abort is no longer allowed) so the opponent is not
    stranded; correspondence is disconnected only, so it can be resumed later.
    No-op when no game is running.
    """
    if _game.protocol is None:
        return
    player_manager = getattr(_game.protocol, "player_manager", None)
    if player_manager is not None:
        player_manager.leave_remote_games()


def _abort_current_game() -> None:
    """Record any in-progress game as abandoned (DB result = "*").

    Called before the web Abort, the one action that ends the running game
    rather than replacing it (replacing actions use :func:`_pause_current_game`).
    Leaves remote games as pausing does, then marks the live game abandoned so
    the history reflects the abort, and leaves teardown to the caller
    (``_return_to_menu`` cleans up managers). No-op when no game is running.
    The abandon's database write contains its own failures, so anything raised
    here is a defect and reaches the caller.
    """
    _pause_current_game()
    game_manager = getattr(_game.protocol, "game_manager", None)
    if game_manager is None:
        return
    game_manager.abandon_current_game()


def _handle_web_return_from_centaur() -> None:
    """Return from a running translate-mode Centaur session, as a held BACK does.

    Outside a session there is nothing to return from, so the command is
    logged and ignored.
    """
    handler = _centaur_return_handler.get()
    if handler is None:
        log.info("[centaur-serial] return requested with no Centaur session running; ignored")
        return
    log.info("[centaur-serial] return requested from the web")
    handler()


def _handle_centaur_engine_failure(parsed: dict) -> None:
    """End a running Original Centaur session whose engine the proxy saw exit.

    Outside a session there is nothing to end, so the report is logged and
    ignored: it comes over a socket that outlives every session.
    """
    monitor = _centaur_engine_failure.get()
    if monitor is None:
        log.info("[centaur] engine failure reported with no Centaur session running; ignored")
        return
    monitor.report(parsed)


def _on_board_command(parsed: dict) -> None:
    """Receive a web board-control command (runs on the subscriber thread).

    Stores the command for the main thread to apply (display/game work must not
    happen here) and, whenever any menu is on screen, cancels its selection with
    ``WEB_COMMAND``. The MenuManager latches that and raises ``WebCommandInterrupt``
    from every nested ``show_menu``, so the command unwinds to the main loop from
    any menu depth (root or a deep settings submenu) rather than being swallowed.
    During a game no menu widget is active, so the command is instead picked up by
    the main loop's per-iteration poll of the board-command slot.
    """
    command = parsed.get("command")
    # Live waveform-profile change: defer to the main thread (it re-inits the
    # panel and forces a full refresh -- display work). Does not need to unwind a
    # menu, since the per-iteration poll applies it from any app_state.
    if command == "display_profile":
        _pending.display_profile.request(parsed)
        return
    # Bluetooth pairing commands are handled here (off the main loop): pairing
    # runs on its own worker thread and confirming an incoming pairing only
    # resolves an already-displayed modal, so neither needs main-thread display
    # or game-lifecycle work like setup_position/abort_game do.
    if command == "bt_pair":
        _start_web_pairing(parsed.get("address"))
        return
    if command == "bt_pair_confirm":
        _resolve_web_pairing_confirm(bool(parsed.get("accept")))
        return
    if command in ("chromecast_start", "chromecast_stop", "chromecast_status"):
        _handle_web_chromecast_command(command, parsed)
        return
    # Gap-fill of a stored game under review: reads move rows and puts positions
    # on the analysis queue. No display or game-lifecycle work, so it is handled
    # here rather than unwinding whatever the board is showing.
    if command == "analyze_game":
        _handle_web_analyze_game(parsed.get("game_id"))
        return
    if command == "reset_inactivity":
        board.signal_web_activity()
        return
    # The main loop is blocked inside the Centaur handoff, so this cannot be
    # deferred to it; the handler only signals the tap or runs the pinned stop.
    if command == "return_from_centaur":
        _handle_web_return_from_centaur()
        return
    from universalchess.services.centaur_engine_proxy.failure import ENGINE_FAILED_COMMAND

    if command == ENGINE_FAILED_COMMAND:
        _handle_centaur_engine_failure(parsed)
        return
    # Answer to an install request the board made. Handled here, not deferred: the
    # menu thread is blocked waiting for it, and the main loop it would be
    # deferred to is that same thread, so deferring would guarantee the timeout it
    # exists to avoid.
    if command == "engine_install_reply":
        from universalchess.services.install_control import get_install_control

        get_install_control().deliver_reply(parsed)
        return
    # An install started or ended in the web process. Fanned out to the progress
    # listeners so the status-bar indicator shows a build this process is not
    # running -- which, since the web owns every install, is all of them.
    if command == "engine_install_status":
        from universalchess.managers.engine_manager import get_engine_manager

        get_engine_manager().notify_install_activity(
            parsed.get("engine") or "",
            parsed.get("status") or "",
            parsed.get("message") or "",
        )
        return
    # Web remote button press (interactive board control). Enqueuing onto the
    # board's key queue is thread-safe and does no display/game work, so it is
    # handled here off the main loop; board.eventsThread then dispatches it on
    # its own thread exactly like a physical press. long_press holds the key past
    # the events thread's threshold (e.g. PLAY long-press starts the shutdown
    # countdown). Signal web activity so remote control keeps the board awake,
    # mirroring how a physical press resets the inactivity timeout.
    if command == "key_press":
        try:
            board.signal_web_activity()
            board.inject_key(parsed.get("key"), long_press=bool(parsed.get("long_press")))
        except (ValueError, RuntimeError) as e:
            log.warning(f"[App] Ignoring web key_press: {e}")
        return

    _pending.board_command.request(parsed)
    # Cancel whenever a menu widget is active, regardless of MENU vs SETTINGS
    # app_state: a settings submenu (app_state == SETTINGS) must also unwind, or
    # the web command would block until the on-board user pressed a key. In GAME
    # state no menu widget is active, so this is skipped and the main loop's poll
    # applies the command.
    if _services.menu_manager is not None and _services.menu_manager.active_widget is not None:
        _services.menu_manager.cancel_selection("WEB_COMMAND")


def _process_pending_display_profile() -> None:
    """Apply a pending live waveform-profile change on the main thread.

    Re-reads the selection from settings (already persisted by the web app),
    resolves it against the *active* controller (so a UC8151D panel gets a
    UC8151D profile and an SSD1680 panel gets an SSD16xx one), then asks the
    display Manager (which owns the EPD and its scheduler) to adopt it and
    force a full refresh -- so the panel re-renders the current screen with the
    new waveform/voltages without a reboot. A no-op when no display Manager
    exists or its panel did not initialize at boot: the settings are already
    saved, and the next boot's probe reads them.
    """
    requested = _pending.display_profile.take()
    if requested is None:
        return
    manager = board.display_manager
    if manager is None or not manager.initialized:
        return
    from universalchess.app import display_boot
    from universalchess.epaper.framework.waveshare import panel_models

    key = display_settings.read_waveform_profile_key()
    model = panel_models.get_model(display_settings.read_panel_key())
    current_panel = manager.epd.PANEL_KEY
    # A different glass means a different driver. Swapping the object is what
    # loads that controller's init; applying a waveform on the old driver
    # would send the previous command set to the new panel.
    if model.explicit and current_panel != model.key:
        log.info(f"[App] Switching e-paper panel to {model.key}")
        display_boot.switch_to_panel(
            manager,
            model,
            key,
            three_color=display_settings.read_flag("three_color"),
            partial_only=display_settings.read_flag("partial_only"),
        )
    elif not model.explicit and current_panel != panel_models.PANEL_AUTO:
        log.info("[App] Switching e-paper panel back to automatic probe")
        display_boot.switch_to_automatic(
            manager,
            key,
            display_settings.read_flag("three_color"),
        )
    elif (
        manager.epd.partial_only_supported
        and display_settings.read_flag("partial_only") != manager.epd.partial_only
    ):
        # Do this before a waveform refresh. Applying the waveform first would
        # run the 4-gray update the switch exists to skip.
        enabled = display_settings.read_flag("partial_only")
        log.info(f"[App] Applying partial-only refresh: {enabled}")
        manager.apply_partial_only(enabled)
    else:
        # The same rule the boot path uses. Under Automatic the family is the
        # Centaur driver that probed successfully; a replacement panel resolves
        # within its own recipes, and a panel with no waveform table gets None.
        family = None if model.explicit else manager.epd.CONTROLLER
        profile = panel_models.waveform_for(model, key, family)
        if profile is not None:
            log.info(f"[App] Applying display profile live: {profile.key} (panel={model.key})")
            manager.apply_waveform_profile(profile)

    # Three-color (red) mode is toggled through the same display-tuning settings,
    # so apply it on the same live path. Only when it actually changed, to avoid a
    # second ~12-15s full refresh when only the waveform/contrast was edited.
    # Only glass with red ink takes it; the stored switch may be left on from
    # a panel that had it.
    desired_three_color = (
        display_settings.read_flag("three_color") and manager.epd.panel.three_color_supported
    )
    current_three_color = bool(getattr(manager.epd, "three_color", False))
    if desired_three_color != current_three_color:
        log.info(f"[App] Applying three-color mode live: {desired_three_color}")
        manager.apply_three_color(desired_three_color)

    # Update batching is part of the same display-tuning settings. It only
    # changes how the scheduler folds future request bursts (no panel re-init or
    # full refresh), so apply it unconditionally -- the setter is idempotent.
    batch_updates = display_settings.read_flag("batch_updates", default=True)
    log.info(f"[App] Applying update batching live: {batch_updates}")
    manager.set_batch_updates(batch_updates)


def _process_pending_board_command() -> None:
    """Apply a pending web board-control command on the main thread.

    Handles 'setup_position' (abort any running game, then set up the position),
    'abort_game' (abort and return to the menu), 'new_game' (pause and start a
    fresh game), 'lichess_start' (lobby New Game / Ongoing / Challenge from the
    web), 'reset_settings', 'shutdown', 'reboot' and 'run_centaur'. Each
    runs the same board-side code path as the corresponding e-paper menu action so
    the web and on-board behavior are identical. Runs only from the main loop so
    display widgets, game managers and in-memory settings are mutated on the main
    thread.

    The main loop ends the app on any exception, so a defect in one command is
    logged with its traceback here instead, as the menu boundary does for the
    same actions on the board. Shutdown, reboot and the Centaur handoff end the
    process with ``SystemExit``, which passes through.
    """
    requested = _pending.board_command.take()
    if requested is None:
        return
    cmd = requested.payload
    try:
        _apply_board_command(cmd)
    except Exception:
        # Boundary: an exception leaving here reaches the main loop, which ends the app.
        log.exception("[App] Web %s command failed", cmd.get("command"))


def _apply_board_command(cmd: dict) -> None:
    """Dispatch one web board-control command; see ``_process_pending_board_command``."""
    command = cmd.get("command")
    if command == "setup_position":
        fen = cmd.get("fen")
        if not fen:
            log.warning("[App] setup_position command missing FEN")
            return
        name = cmd.get("name") or "Position"
        hint = cmd.get("hint")
        record = bool(cmd.get("record"))
        moves = cmd.get("moves")
        # "Play Game from here" past the opening ply transfers the reviewed game's
        # move history into a fresh recorded game so the live board continues with
        # the full PGN, not from a bare FEN. Recording is implied by carrying a
        # history; without moves (or ply 0) this is the plain position setup.
        if record and moves:
            start_fen = cmd.get("start_fen") or fen
            chess960 = bool(cmd.get("chess960"))
            log.info(
                f"[App] Web setup_position with history: {name} "
                f"({len(moves)} moves, chess960={chess960})"
            )
            if not _play_from_history(
                start_fen, moves, cmd.get("white"), cmd.get("black"), chess960
            ):
                log.warning(f"[App] Web play-from-history failed for {name}")
        else:
            log.info(f"[App] Web setup_position: {name} (record={record})")
            if _refuse_position_start_if_lichess():
                return
            _pause_current_game()
            if not _start_from_position(fen, name, hint, record=record):
                log.warning(f"[App] Web setup_position failed for {name}")
    elif command == "abort_game":
        log.info("[App] Web abort_game")
        if _game.protocol is not None:
            _abort_current_game()
            _return_to_menu("Web abort")
    elif command == "new_game":
        # Start a fresh game with the current player settings -- the same outcome
        # as PLAY / "New Game" in the on-board players menu. Any running game is
        # paused (it stays in progress, resumable from Games); then
        # _start_game_mode tears down the prior game and starts a standard game.
        # The web page has already warned the player.
        log.info("[App] Web new_game")
        _stash_explicit_lichess_seek()
        _pause_current_game()
        _start_game_mode()
    elif command == "lichess_start":
        # Same join stash as the board lobby (New Game / Ongoing / Challenge),
        # then the shared Human vs Lichess start. Invalid params are ignored so
        # a truncated web payload cannot seek with an empty game id.
        from universalchess.players.lichess.lobby import lichess_join_from_web_params

        join = lichess_join_from_web_params(cmd)
        if join is None:
            log.warning("[App] Web lichess_start ignored: invalid params")
        else:
            _pending.lichess_join.request(join)
            log.info(f"[App] Web lichess_start mode={join['mode']}")
            _pause_current_game()
            _start_game_mode()
    elif command == "make_move":
        # Move played from the web Control page. Applied through the active
        # GameManager exactly like an on-board move (validated, executed, opponent
        # notified), but as a "web move" that decouples the physical board until a
        # real piece is touched. Ignored when no game is running.
        uci = cmd.get("uci")
        if not uci:
            log.warning("[App] make_move command missing uci")
        elif _game.protocol is not None and _game.protocol.game_manager is not None:
            log.info(f"[App] Web make_move: {uci}")
            if not _game.protocol.game_manager.submit_web_move(uci):
                log.warning(f"[App] Web make_move rejected: {uci}")
        else:
            log.warning("[App] Web make_move ignored: no active game")
    elif command == "resume_game":
        # Resume a stored game (abandoned "*" or in-progress NULL) back onto the
        # live board. Any running game is first paused so it stays resumable,
        # then the requested game is reactivated and replayed.
        # _resume_game_by_id -> _resume_game -> _start_game_mode sets app_state to
        # GAME, so the main loop transitions into gameplay on the next iteration.
        game_id = cmd.get("game_id")
        if not isinstance(game_id, int) or game_id <= 0:
            log.warning(f"[App] resume_game command missing/invalid game_id: {game_id}")
        else:
            log.info(f"[App] Web resume_game: id={game_id}")
            if not _resume_game_by_id(game_id):
                log.warning(f"[App] Web resume_game failed for id={game_id}")
    elif command == "reset_settings":
        # Same reset path as the on-board Reset Settings menu (after its confirm);
        # the web confirms in the browser. Clears the sections and reloads
        # defaults in this process so the board reflects the reset without a
        # restart.
        log.info("[App] Web reset_settings")
        reset_all_settings(
            _load_game_settings,
            log,
            board,
            GAME_SECTION,
            PLAYER1_SECTION,
            PLAYER2_SECTION,
        )
    elif command == "shutdown":
        # Same shutdown path as the Power menu's Shutdown (splash + hardware
        # cleanup via _shutdown -> cleanup_and_exit).
        log.info("[App] Web shutdown")
        from universalchess.services.power import perform_shutdown

        perform_shutdown(_shutdown)
    elif command == "reboot":
        # Same reboot path as the Power menu's Reboot (LED sweep + _shutdown).
        log.info("[App] Web reboot")
        from universalchess.services.power import perform_reboot

        perform_reboot(board, _shutdown)
    elif command == "run_centaur":
        # Same handoff as the main menu's Original Centaur action.
        log.info("[App] Web run_centaur")
        _launch_original_centaur()
    else:
        log.warning(f"[App] Unknown board command: {command}")


def _rebuild_players_for_new_game(lichess_reason: str | None) -> None:
    """Restart play with players re-read from settings, asking first when remote.

    A board-reset new game was detected while player-defining settings had changed
    (e.g. the engine was changed from the web), so the stale players must be torn
    down and rebuilt. Runs on the main loop because it rebuilds the display.

    Args:
        lichess_reason: Why a remote game ended, which makes the prompt report the
            termination instead of offering a new seek. None for a local rebuild.

    """
    from universalchess.players.lichess.lobby import board_reset_rebuild_action

    # The live players decide, not the saved slots: a game started from the lobby
    # runs with a Lichess pairing the slots do not name, and rebuilding it without
    # asking would drop a game in progress for a local one.
    is_remote = _lichess_is_a_player() or _live_game_is_remote()
    # Home-rank confirm (no remote termination) starts a local game. Correspondence
    # is left intact and continued from the lobby; a seek is not posted.
    action = board_reset_rebuild_action(
        _services.menu_manager,
        is_lichess=is_remote,
        reason=lichess_reason,
        start_local=is_remote and lichess_reason is None,
    )

    if action == "menu":
        log.info(f"[App] Lichess next-game prompt declined (reason={lichess_reason})")
        _return_to_menu("Lichess seek declined")
        return

    if action == "local":
        log.info("[App] Home-rank confirm during remote play - starting local game")
        _cleanup_game()
        _start_game_mode()
        return

    if action == "lobby":
        # The pieces are back at the start (or the remote game already ended) and
        # the lobby was asked for, so leave before the lobby is drawn, then start
        # whatever the lobby stashes (ongoing game, challenge, or seek).
        log.info(f"[App] Lichess lobby opened after next-game prompt (reason={lichess_reason})")
        _return_to_menu("Lichess lobby")
        lobby_result = _handle_lichess_menu()
        if is_break_result(lobby_result):
            _enter_game(explicit_lichess_seek=_is_play_start(lobby_result))
        elif signal_from(lobby_result) == "START_GAME":
            _start_new_game_from_menu()
        return

    if action == "seek":
        # Unconditional: the prompt above already decided, and the slots that gate
        # _stash_explicit_lichess_seek may not name Lichess for a lobby-started game.
        _stash_lichess_seek()

    log.info("[App] Rebuilding game with updated player settings (new engine/players)")
    _cleanup_game()
    _start_game_mode()


def _apply_web_settings_to_live_game() -> None:
    """Apply a settings change pushed from the web to the running game.

    Keeps display/sprite toggles taking effect live, matching the on-board display
    menu. Called from the main loop, never from the subscriber thread that raised
    the flag, because it rebuilds widgets.

    A Chess960 toggle changes the starting layout and cannot be applied to a game
    already in progress: with no moves played the game is restarted through the
    normal start path so the e-paper and web board reflect the switch immediately,
    and otherwise the change is deferred to the next new game. The time control
    follows the same policy, so a running clock is never reset mid-game.
    """
    from universalchess.state import get_chess_game
    from universalchess.state.chess960 import variant_change_requires_restart
    from universalchess.state.time_control import (
        build_time_control,
        time_control_change_requires_reconfigure,
    )

    game_state = get_chess_game()
    desired_chess960 = bool(_get_settings().game.chess960)

    if not _game.is_position_game and variant_change_requires_restart(
        game_state.chess960, desired_chess960, game_state.is_game_in_progress
    ):
        log.info(
            f"[App] Chess960 toggled to {desired_chess960} on an unstarted "
            "game - restarting to apply the new start position"
        )
        _cleanup_game()
        _start_game_mode()
        return

    log.info("[App] Applying web settings change to live display")
    if not _game.display:
        return

    # Re-resolve the time control so a timer/delay-mode change reaches the live
    # e-paper clock and turn indicator, matching the web (which re-fetches settings
    # on change). Applied before the rebuild so the rebuilt clock widget adopts
    # the new spec (times + timed layout). A Lichess game's clock is the
    # server's, not the Game menu.
    if _game.lichess_session is None:
        desired_tc = build_time_control(_get_settings().game)
        if time_control_change_requires_reconfigure(
            _game.display.time_control_spec, desired_tc, game_state.is_game_in_progress
        ):
            _game.display.set_time_control_spec(desired_tc)
    _game.display.show_game_widgets()


# Maps a recorded level-1 menu token (what is saved directly under "Settings" in
# the navigation path) back to the Settings list entry key that reopens it, so
# full-depth restore can re-enter the correct branch and let the engine auto-
# descend the rest of the saved chain. The engine-backed handlers record their
# catalog container id (e.g. "connectivity"). A token already equal to an entry
# key (or absent from this map) is returned unchanged.
_SETTINGS_ENTRY_BY_CONTAINER = {
    "settings.players": "Players",
    "settings.display": "Display",
    "settings.sound": "Sound",
    "settings.game": "Game",
    "settings.agents": "Agents",
    "connectivity": "Connectivity",
    "system": "System",
}


def _settings_entry_for_token(token: str | None) -> str | None:
    """Return the Settings entry key that reopens a saved level-1 menu token."""
    if token is None:
        return None
    return _SETTINGS_ENTRY_BY_CONTAINER.get(token, token)


def _handle_positions_menu(*, return_to_last_position: bool = False) -> None:
    """Open the Positions menu and act on what the user chose there.

    Positions is a main-menu entry, a peer of PLAY, because choosing a position
    starts a game from it. Its list is built from positions.ini rather than from
    the catalog, so it records its own navigation token (POSITIONS_MENU_TOKEN)
    where the catalog-driven menus record a container id.

    The main-menu row, the startup restore, and the return after a position game
    ends all come through here so the three react identically: a board event or
    PLAY enters the game, a started position game leaves no menu path behind, and
    backing out returns to the main menu.

    Args:
        return_to_last_position: Skip the category list and reopen the position
            the last position game was started from. Used when that game ends, so
            leaving the board lands where the position was chosen.

    """
    ctx = _get_menu_context()
    ctx.enter_menu(POSITIONS_MENU_TOKEN)
    try:
        result = handle_positions_menu(
            load_positions_config=lambda: load_positions_config(log),
            start_from_position=_start_from_position,
            show_menu=_show_menu,
            board=board,
            log=log,
            last_position_category_ref=_positions_category_ref,
            return_to_last_position=return_to_last_position,
            is_game_in_progress=_has_suspended_game,
            lichess_as_player=_lichess_is_a_player,
            show_alert=_alert_position_unavailable_with_lichess,
            cursor_memory=ctx,
        )
    finally:
        ctx.leave_menu()

    if is_break_result(result):
        # A client connected, a piece moved, or PLAY while the menu was open.
        ctx.clear()
        _enter_game(explicit_lichess_seek=_is_play_start(result))
    elif result:
        # A position game was started: _start_from_position has already switched
        # to GAME, so drop the menu path the game is now playing out of.
        ctx.clear()


def _handle_settings(initial_selection: str | None = None):
    """Handle the Settings submenu.

    Displays settings options and handles their selection.
    Includes game settings (Engine, ELO, Color) and system settings (Sound, Shutdown, Reboot).

    Uses MenuContext for full navigation state tracking including selection indices
    at each menu level.

    Args:
        initial_selection: If provided, immediately navigate to this submenu
                          (used when restoring menu state on startup).

    """
    _session.enter_settings()
    # Record that Settings is on screen so a restart reopens it (the exact
    # submenu is restored from the menu navigation path). Preserves game_db_id so
    # a game paused behind Settings stays resumable.
    _record_session_view(VIEW_SETTINGS)
    ctx = _get_menu_context()

    # Enter Settings menu - handles both fresh navigation and restoration.
    ctx.enter_menu("Settings")

    # Handle initial selection for state restoration
    pending_selection = initial_selection

    while _session.in_settings:
        entries = _build_settings_entries()

        if pending_selection:
            # Restoring into a submenu: the cursor stood on its row when the
            # user descended, so backing out lands on it.
            result = pending_selection
            pending_selection = None
            remember_if_row(entries, ctx, SETTINGS_MENU_ID, result)
        else:
            result = show_remembered_menu(_show_menu, entries, memory=ctx, menu_id=SETTINGS_MENU_ID)

        # Handle settings refresh - rebuild entries with updated values
        if is_refresh_result(result):
            continue

        # Handle special results that should break out of all menus
        if is_break_result(result):
            ctx.clear()
            _session.show_menu()
            return result

        if result == "BACK":
            ctx.pop()  # Pop Settings from the stack
            _session.show_menu()
            return None

        if result == "SHUTDOWN":
            # Do not clear the menu path: every shutdown path (LONG_PLAY, the
            # Power menu, inactivity, restart, crash) preserves it so the next
            # launch restores to the exact submenu. cleanup_and_exit freezes
            # persistence, so the deep position already on disk survives.
            _shutdown("Shutdown")
            return None

        if result == "Players":
            # No enter_menu/leave_menu wrapper: the engine records its own
            # container (settings.players) so the navigation path is single-level
            # per menu (not a redundant display-name level on top of it), which is
            # what full-depth restore replays. Same for the other engine handlers.
            players_result = _handle_players_menu()
            if is_break_result(players_result):
                ctx.clear()
                _session.show_menu()
                return players_result
            if players_result == "START_GAME":
                # Player configuration complete, start game. Declining the pause
                # warning keeps the suspended game and stays in Settings.
                _session.show_menu()
                _stash_explicit_lichess_seek()
                if _start_new_game_from_menu():
                    return None
                continue

        elif result == "Display":
            display_result = _handle_display_menu()
            if is_break_result(display_result):
                ctx.clear()
                _session.show_menu()
                return display_result

        elif result == "Sound":
            sound_result = _handle_sound_menu()
            if is_break_result(sound_result):
                ctx.clear()
                _session.show_menu()
                return sound_result

        elif result == "Game":
            game_result = _handle_game_menu()
            if is_break_result(game_result):
                ctx.clear()
                _session.show_menu()
                return game_result

        elif result == "Agents":
            agents_result = _handle_agents_menu()
            if is_break_result(agents_result):
                ctx.clear()
                _session.show_menu()
                return agents_result

        elif result == "Connectivity":
            connectivity_result = _handle_connectivity_menu()
            if is_break_result(connectivity_result):
                ctx.clear()
                _session.show_menu()
                return connectivity_result

        elif result == "Engines":
            engines_result = _run_engine_manager_menu()
            if is_break_result(engines_result):
                ctx.clear()
                _session.show_menu()
                return engines_result

        elif result == "System":
            system_result = _handle_system_menu()
            if is_break_result(system_result):
                ctx.clear()
                _session.show_menu()
                return system_result

    return None


# ============================================================================
# Player Menu Handlers
# ----------------------------------------------------------------------------
# The Players menus are data-driven by the shared catalog (settings.players ->
# settings.player_detail) and run through the engine. main.py supplies only the
# board glue: value stores (per-player settings), computed summary labels, and
# the actions for the genuinely board-specific interactions (keyboard name
# entry, dynamic engine/ELO lists, Lichess). Player 1 and Player 2 share the one
# field.player.* node set; each detail menu binds the engine's "player" store to
# that player. The colour at the near end is Swap Sides on the Players menu.
# ============================================================================


def _prompt_player_name(player_num: int) -> None:
    """Open the on-board keyboard to edit a player's name, then persist it.

    Board-specific interaction backing the ``edit_name`` action of the
    data-driven player menu (the web edits the same ``field.player.name`` node
    via a text input). Saving an empty string clears the name; the menu then
    shows the per-slot default ("Player N") via the player_name compute.
    """
    label = default_player_name(player_num)
    save_setting = _save_player1_setting if player_num == 1 else _save_player2_setting
    settings_dict = _player1_settings_dict if player_num == 1 else _player2_settings_dict

    log.info(f"[Settings] Opening keyboard for {label} name entry")
    board.display_manager.clear_widgets(addStatusBar=False)

    current_name = settings_dict().get("name", "")
    keyboard = KeyboardWidget(board.display_manager.update, title=f"{label} Name", max_length=20)
    keyboard.text = current_name or ""
    _set_active_keyboard_widget(keyboard)

    wait_for_render(board.display_manager.add_widget(keyboard), 2.0, "Keyboard widget")

    try:
        result = keyboard.wait_for_input(timeout=300.0)
        if result is not None:
            save_setting("name", result)
            log.info(f"[Settings] {label} name saved: '{result or '(default)'}'")
            board.beep(board.SOUND_GENERAL)
        else:
            log.info(f"[Settings] {label} name entry cancelled")
    finally:
        _set_active_keyboard_widget(None)


def _prompt_game_text(field: str, title: str, max_length: int = 200) -> None:
    """Open the on-board keyboard to edit a ``game`` string setting, then save it.

    Board-specific interaction backing the ``edit_coach_*`` text actions of the
    data-driven Game submenu (the web edits the same nodes via text inputs).
    Saving persists to centaur.ini's ``[game]`` section via the game settings
    store, mirroring ``_prompt_player_name``. An empty result clears the value.

    ``field`` is the settings field identifier (e.g. ``coach_persona`` or an
    agent-namespaced key). Logging interpolates only the constant UI ``title``
    (e.g. "API Key"), never ``field`` nor the entered ``result`` value: ``field``
    can be the ``coach_api_key`` key, which static analysis (CodeQL
    py/clear-text-logging) treats as a sensitive source, and ``result`` may be
    the credential itself.
    """
    log.info("[Settings] Opening keyboard for %s entry", title)
    board.display_manager.clear_widgets(addStatusBar=False)

    current_value = _game_settings_dict().get(field, "")
    keyboard = KeyboardWidget(board.display_manager.update, title=title, max_length=max_length)
    keyboard.text = current_value or ""
    _set_active_keyboard_widget(keyboard)

    wait_for_render(board.display_manager.add_widget(keyboard), 2.0, "Keyboard widget")

    try:
        result = keyboard.wait_for_input(timeout=300.0)
        if result is not None:
            _save_game_setting(field, result)
            log.info("[Settings] %s saved", title)
            board.beep(board.SOUND_GENERAL)
        else:
            log.info("[Settings] %s entry cancelled", title)
    finally:
        _set_active_keyboard_widget(None)


def _coach_config():
    """Build a CoachConfig from the current game settings.

    ``enabled`` reflects the Coach selector's master switch: when the coach is set
    to "Disabled" (coach id ``off``) coaching is off regardless of how well the
    agent is configured, so is_configured() gates all coach network calls.
    """
    from universalchess.coaches import registry as coaches
    from universalchess.services.coach import CoachConfig

    g = _game_settings_dict()
    return CoachConfig(
        provider=g.get("coach_provider", "none"),
        api_key=g.get("coach_api_key", ""),
        model=g.get("coach_model", ""),
        base_url=g.get("coach_base_url", ""),
        enabled=g.get("coach_id", coaches.AUTO) != coaches.OFF,
    )


def _agent_is_configured(agent_id, game):
    """True when ``agent_id`` has an API key and every required setting.

    Uses the agent's own :meth:`Agent.is_configured` against the credentials stored
    under its namespaced ``coach_*_<id>`` keys, so the "listable" rule matches the
    rule that gates coaching rather than being duplicated here.
    """
    from universalchess.agents import registry as agents_reg
    from universalchess.agents.base import AgentConfig
    from universalchess.managers.game import coach_settings

    agent = agents_reg.get_agent(agent_id)
    if agent is None:
        return False
    ns = coach_settings.namespaced_key
    cfg = AgentConfig(
        api_key=game.get(ns(coach_settings.API_KEY_BASE, agent_id), ""),
        model=game.get(ns(coach_settings.MODEL_BASE, agent_id), ""),
        base_url=game.get(ns(coach_settings.BASE_URL_BASE, agent_id), ""),
    )
    return agent.is_configured(cfg)


def _configured_agents():
    """Return list_agents() info for agents that are fully configured.

    Backs the Game > Agent selector: an agent is offered only once it can actually
    power the coach (API key present, plus base URL for agents that require one).
    """
    from universalchess.agents import registry as agents_reg

    game = _game_settings_dict()
    return [info for info in agents_reg.list_agents() if _agent_is_configured(info["id"], game)]


def _resolved_coach():
    """Resolve the active coach from the coach_id setting and the opponent's Elo.

    Returns the Coach instance (built-in or user-provided), or None when no
    coaches are registered. Used both to supply the persona for prompts and to
    show which coach is active.
    """
    from universalchess.coaches import registry as coaches

    p1 = _player1_settings_dict()
    p2 = _player2_settings_dict()
    coach_id = _game_settings_dict().get("coach_id", coaches.AUTO)
    return coaches.resolve_coach(coach_id, coaches.resolve_opponent_elo(p1, p2))


def _coach_selected_label() -> str:
    """Concise label for the active coach, for the board Coach row.

    For Auto, shows the Elo-resolved coach in parentheses (e.g. "Auto (Myron)");
    for an explicit selection, the coach's name. Falls back to the raw setting when
    no coach can be resolved (e.g. no coaches registered).
    """
    from universalchess.coaches import registry as coaches

    coach_id = _game_settings_dict().get("coach_id", coaches.AUTO)
    if coach_id == coaches.OFF:
        return "Disabled"
    coach = _resolved_coach()
    if coach is None:
        return "Auto" if coach_id == coaches.AUTO else coach_id
    if coach_id == coaches.AUTO:
        return f"Auto ({coach.name})"
    return coach.name


def _coach_persona(side_to_move: str, *, is_potential_move: bool):
    """Resolve the coaching persona for a move in the current game.

    Selects the coach (explicit or Elo-matched) and its persona for the move's
    context (the human's own move/hint vs. the opponent's move). Returns None when
    no coach is available, in which case the service falls back to its default
    voice.
    """
    from universalchess.coaches import registry as coaches

    p1 = _player1_settings_dict()
    p2 = _player2_settings_dict()
    coach_id = _game_settings_dict().get("coach_id", coaches.AUTO)
    return coaches.resolve_persona(
        coach_id,
        coaches.resolve_opponent_elo(p1, p2),
        human_color=coaches.resolve_human_color(p1, p2),
        is_potential_move=is_potential_move,
        side_to_move=side_to_move,
    )


def _build_coach_request(ply: int):
    """Build a CoachRequest for a 1-based ply from the live game state.

    Reconstructs the position before the move from the in-memory move stack (fast,
    no DB access on the display thread) so the coach can describe the move. Returns
    None when the ply is out of range. Eval context is intentionally left unset
    here to keep move stepping responsive; it is filled in off the display thread
    by the coordinator's enrichment hook (see ``_wire_coach_coordinator``) before
    the AI call.
    """
    import chess

    from universalchess.coaches import registry as coaches
    from universalchess.coaches.base import MoveContext
    from universalchess.managers.game.coach_request_builder import describe_placement
    from universalchess.managers.game.move_facts import summarize_move_facts
    from universalchess.services.coach import CoachRequest
    from universalchess.state import get_chess_game
    from universalchess.utils.chess_notation import format_move

    board_obj = get_chess_game().board
    chess960 = bool(board_obj.chess960)
    moves = list(board_obj.move_stack)
    if ply < 1 or ply > len(moves):
        return None

    position = board_obj.root()
    for played in moves[: ply - 1]:
        position.push(played)
    move = moves[ply - 1]
    # Format the move in the user's chosen notation so the coach refers to it the
    # same way the board move list does. An illegal move (corrupt stack) falls back
    # to UCI rather than dropping the request.
    notation = _game_settings_dict().get("notation", "figurine")
    from universalchess.services import language_service

    language = language_service.current_coach_language_name()
    fen_before = position.fen()
    move_uci = move.uci()
    try:
        move_text = format_move(position, move, notation)
    except (ValueError, AssertionError):
        move_text = move_uci
    side_to_move = "white" if position.turn == chess.WHITE else "black"
    # Whose move this is decides both the persona and the prompt framing. Derive
    # both from the same move-context rule so they can never disagree (persona
    # coaching the opponent while the prompt addresses the player as the mover).
    human_color = coaches.resolve_human_color(_player1_settings_dict(), _player2_settings_dict())
    is_opponent_move = (
        coaches.select_move_context(False, side_to_move, human_color) is MoveContext.OPPONENT_MOVE
    )
    # Authoritative placement of the resulting position (what the coach describes),
    # so the model relies on an explicit piece list rather than parsing the FEN.
    position_after = position.copy(stack=False)
    if move in position_after.legal_moves:
        position_after.push(move)
    board_after_text = describe_placement(position_after)
    # Numbered-SAN history up to and including this move, for narrative context
    # (plans/opening) -- not the source of truth for the board (that is placement).
    history_board = board_obj.root()
    history_parts = []
    for played in moves[:ply]:
        if history_board.turn == chess.WHITE:
            history_parts.append(f"{history_board.fullmove_number}.")
        try:
            history_parts.append(history_board.san(played))
        except (ValueError, AssertionError):
            history_parts.append(played.uci())
        history_board.push(played)
    move_history = " ".join(history_parts)
    return CoachRequest(
        fen_before=fen_before,
        move_text=move_text,
        side_to_move=side_to_move,
        move_number=position.fullmove_number,
        facts=tuple(summarize_move_facts(fen_before, move_uci, chess960=chess960)),
        is_opponent_move=is_opponent_move,
        persona=_coach_persona(side_to_move, is_potential_move=False),
        language=language,
        chess960=chess960,
        move_uci=move_uci,
        board_after_text=board_after_text,
        move_history=move_history,
    )


# Time budget for the coach's MultiPV candidate-line analysis. Short because it
# runs lazily off the display thread for one reviewed move at a time; long enough
# to rank the top few moves meaningfully.
_COACH_MULTIPV_ANALYSIS_SECONDS = 0.5


def _coach_multipv_lines(fen: str, chess960: bool = False):
    """Engine MultiPV lines for the side to move in ``fen``, or () when unavailable.

    Returns pre-formatted candidate-move strings (best first) for the AI coach when
    ``coach_multipv`` > 1, by running a short MultiPV analysis on the shared analysis
    engine. Best-effort: returns an empty tuple when MultiPV is disabled, no analysis
    engine is available, the FEN is unusable, or the analysis fails, so coaching
    proceeds without lines rather than erroring. The pondering player uses a separate
    dedicated engine, so this shared-engine analysis never touches a ponder search.

    ``chess960`` must be True for a Fischer Random game so the analysed board is
    built 960-aware: this makes python-chess auto-send ``UCI_Chess960`` to the
    engine and generate king-onto-rook castling, and lets the lines be formatted (a
    960 castle is illegal on a standard board).
    """
    game = _get_settings().game
    try:
        multipv = int(game.coach_multipv)
    except (TypeError, ValueError):
        return ()
    if multipv <= 1:
        return ()

    import chess
    import chess.engine

    from universalchess.managers.game.coach_request_builder import format_candidate_lines
    from universalchess.paths import get_engine_path
    from universalchess.services.engine_registry import get_engine_registry

    engine_path = get_engine_path(game.analysis_engine)
    if not engine_path:
        return ()

    registry = get_engine_registry()
    handle = registry.acquire(str(engine_path))
    if handle is None:
        return ()
    try:
        board = chess.Board(fen, chess960=chess960)
        infos = handle.analyse(
            board,
            chess.engine.Limit(time=_COACH_MULTIPV_ANALYSIS_SECONDS),
            multipv=multipv,
        )
    except (chess.engine.EngineError, TimeoutError, ValueError) as e:
        # A dead or stalled engine, or a FEN the board rejects.
        log.info(f"[Coach] MultiPV analysis failed: {e}")
        return ()
    finally:
        registry.release(handle)

    notation = _game_settings_dict().get("notation", "figurine")
    return format_candidate_lines(fen, infos, notation, chess960=chess960)


def _coach_candidate_lines(fen_before: str, chess960: bool = False):
    """MultiPV candidate moves for the position before a move (the mover's options)."""
    return _coach_multipv_lines(fen_before, chess960=chess960)


def _coach_opponent_reply_lines(fen_before: str, move_uci: str, chess960: bool = False):
    """MultiPV replies for the opponent in the position *after* the played move.

    Grounds "what the opponent can do" in engine-verified, legal replies so the
    coach references a real move instead of inventing one. Returns () when there is
    no played move, the move is illegal in ``fen_before``, or MultiPV is disabled/
    unavailable (same best-effort contract as :func:`_coach_candidate_lines`).
    """
    if not move_uci:
        return ()

    import chess

    try:
        board = chess.Board(fen_before, chess960=chess960)
        played = chess.Move.from_uci(move_uci)
    except ValueError:
        return ()
    if played not in board.legal_moves:
        return ()
    board.push(played)
    return _coach_multipv_lines(board.fen(), chess960=chess960)


def _wire_coach_coordinator(display_manager, game_manager):
    """Connect analysis-widget move selection to the lazy AI coach fetch.

    Registers a coordinator so selecting a move resolves its statement
    (cache -> database -> AI service) and shows it in the board area, fetching
    only moves that have no stored statement. A fresh coordinator per game keeps
    its in-memory cache scoped to that game.
    """
    from dataclasses import replace

    from universalchess.managers.game import coach_models
    from universalchess.managers.game.coach_coordinator import CoachCoordinator
    from universalchess.managers.game.coach_persistence import get_move_evals

    # Refresh the model list from the provider on each new game so the Coach Model
    # dropdown always reflects the account's currently available models (no-op when
    # no provider/key is configured). Runs on a background thread.
    coach_models.refresh_models_async(_coach_config())

    def _enrich_with_evals(request, game_db_id, ply):
        """Attach stored eval scores and MultiPV candidate lines to a request.

        Runs on the coach worker thread (not ``_build_coach_request``) because it
        touches the database (stored evals) and, when ``coach_multipv`` > 1, runs a
        short engine analysis for the engine's top candidate moves. Keeping this
        off the display thread means the move-review keypress that selects a ply
        stays responsive. All context here is best-effort: missing evals leave the
        eval fields None and a failed/absent MultiPV analysis leaves candidate
        lines empty rather than aborting coaching.
        """
        eval_before_cp, eval_after_cp = get_move_evals(game_db_id, ply)
        if eval_before_cp is not None or eval_after_cp is not None:
            request = replace(
                request,
                eval_before_cp=eval_before_cp,
                eval_after_cp=eval_after_cp,
            )

        candidate_lines = _coach_candidate_lines(request.fen_before, request.chess960)
        if candidate_lines:
            request = replace(request, candidate_lines=candidate_lines)

        # Ground the opponent's replies (position after the played move) so the coach
        # references a real, legal reply instead of inventing one. Same MultiPV gate
        # and best-effort contract as candidate lines.
        opponent_reply_lines = _coach_opponent_reply_lines(
            request.fen_before, request.move_uci, request.chess960
        )
        if opponent_reply_lines:
            request = replace(request, opponent_reply_lines=opponent_reply_lines)
        return request

    coordinator = CoachCoordinator(
        build_request=_build_coach_request,
        get_config=_coach_config,
        get_game_db_id=lambda: game_manager.game_db_id,
        set_text=display_manager.set_coach_text,
        enrich_request=_enrich_with_evals,
    )
    display_manager.set_coach_selection_callback(coordinator.on_selection)
    _game.coach = coordinator
    return coordinator


def _show_hint_coach_async(
    display_manager,
    fen_before: str,
    move_uci: str,
    *,
    show: "Callable[[str], None] | None" = None,
    unavailable_text: str | None = None,
) -> None:
    """Generate the hinted move's coach statement off-thread and show it.

    The hint itself (LEDs + move text on the alert strip) appears immediately;
    the coaching remark for the recommended move is fetched on a daemon thread so
    the ? keypress never blocks on the network, then shown in the board-area coach
    panel. A repeated identical hint (same position + recommended move) reuses the
    in-memory cached statement so pressing ? again is free. No-op when the coach
    is unconfigured.

    ``show`` receives the statement (default: the display's show_hint_coach). A
    statement that can't be produced shows nothing, unless ``unavailable_text``
    is given: a panel already showing a loading text needs it replaced.
    """
    from universalchess.managers.game import coach_tips

    config = _coach_config()
    if not config.is_configured():
        return

    notation = _game_settings_dict().get("notation", "figurine")
    from universalchess.services import language_service

    language = language_service.current_coach_language_name()
    # A hint is a move the player is considering, so it always uses the player-move
    # persona. Include the coach id in the cache key so switching coach regenerates.
    import chess

    side_to_move = "white" if chess.Board(fen_before).turn == chess.WHITE else "black"
    persona = _coach_persona(side_to_move, is_potential_move=True)
    resolved = _resolved_coach()
    persona_key = resolved.id if resolved is not None else ""
    from universalchess.state import get_chess_game

    chess960 = bool(get_chess_game().chess960)

    coach_tips.show_tip_async(
        lambda: (
            coach_tips.get_tip_statement(
                config,
                fen_before,
                move_uci,
                notation=notation,
                persona=persona,
                persona_key=persona_key,
                language=language,
                chess960=chess960,
            )
            or unavailable_text
        ),
        show if show is not None else display_manager.show_hint_coach,
    )


def _build_players_context():
    """Build the context for the top-level Players menu (settings.players).

    Exposes both players' settings (for the seat titles, the summary labels,
    the colour icons, and Swap Sides, which writes ``player1.color``) and the
    row actions: opening each player's detail
    menu, managing online accounts from Accounts on the Account picker (opened
    from the main-menu Lichess Lobby), and starting the game.
    ``open_player*`` forwards only a break result up (so a game started from a
    sub-menu unwinds); ``open_accounts`` opens the multi-account manager;
    ``start_game`` returns the START_GAME token the Settings handler turns
    into a new game.
    """
    ctx = _new_menu_context()
    ctx.register_store("player1", lambda key: _player1_settings_dict()[key], _save_player1_setting)
    ctx.register_store("player2", lambda key: _player2_settings_dict()[key], _save_player2_setting)
    ctx.register_value(
        "player1_seat", lambda _node: seat_title(1, _player1_settings_dict()["color"])
    )
    ctx.register_value(
        "player2_seat", lambda _node: seat_title(2, _player1_settings_dict()["color"])
    )
    ctx.register_value("player1_summary", lambda _node: player_summary(_player1_settings_dict()))
    ctx.register_value("player2_summary", lambda _node: player_summary(_player2_settings_dict()))
    ctx.register_action("open_player1", lambda: _open_player_detail(1))
    ctx.register_action("open_player2", lambda: _open_player_detail(2))
    ctx.register_action("open_accounts", lambda: signal_from(_handle_accounts_menu()))
    ctx.register_action("start_game", lambda: "START_GAME")
    ctx.register_store(
        "game",
        lambda key: _game_settings_dict()[key],
        lambda key, value: _save_game_setting(key, value),
    )
    return ctx


def _build_player_detail_context(player_num: int):
    """Build the context for one player's detail menu (settings.player_detail).

    Binds the engine's generic "player" store to the chosen player's settings,
    registers the Engine/ELO list providers (installed engines, per-engine
    levels) backing those provider-backed selects, and the board interactions the
    detail rows invoke (name keyboard). The store returns the real
    stored values (an unset name reads as ""); the per-slot "Player N" default for
    the Name row is supplied by the ``player_name`` compute ({fn:player_name}) so the
    store, the keyboard prefill, and the game's PGN name all see the same truthful
    value. Changing the engine resets ELO to Default, since ELO levels are
    engine-specific.
    """
    if player_num == 1:
        settings_dict = _player1_settings_dict
        save_setting = _save_player1_setting
    else:
        settings_dict = _player2_settings_dict
        save_setting = _save_player2_setting

    def player_get(key):
        return settings_dict()[key]

    def player_set(key, value):
        save_setting(key, value)
        log.info(f"[Settings] Player{player_num} {key} changed to {value}")
        if key == "engine":
            # ELO levels are engine-specific (a level valid for one engine is
            # meaningless for another), so changing the engine resets ELO to
            # Default -- the cascade the imperative engine picker performed inline.
            save_setting("elo", "Default")
            log.info(f"[Settings] Player{player_num} elo reset to Default (engine changed)")

    def installed_engines():
        """Rows for the Engine select: installed engines, with reverse-H+B compat."""
        from universalchess.menus.engine import MenuRow

        settings = settings_dict()
        is_reverse_hb = (
            settings["type"] == "hand_brain" and settings.get("hand_brain_mode") == "reverse"
        )
        return [
            MenuRow(
                key=engine,
                label=engine_picker_label(engine, is_selected=False, show_compat=is_reverse_hb),
                icon="engine",
            )
            for engine in _get_installed_engines()
        ]

    def engine_levels():
        """Rows for the ELO select: the levels the current engine defines."""
        from universalchess.menus.engine import MenuRow
        from universalchess.services import uci_schema

        return [
            MenuRow(key=level["value"], label=level["label"], icon="elo")
            for level in uci_schema.strength_sections_for_engine(settings_dict()["engine"])
        ]

    ctx = _new_menu_context()
    ctx.register_store("player", player_get, player_set)
    ctx.register_provider("installed_engines", installed_engines)
    ctx.register_provider("engine_levels", engine_levels)
    # Name row display: the stored name, or the per-slot default ("Player N")
    # when unset. Computed (not a static valueDefault) because the default is
    # per-slot; the value store stays truthful (an unset name reads as "") so
    # the keyboard prefill and the game's PGN name see the real empty value.
    ctx.register_value(
        "player_name",
        lambda _node: settings_dict().get("name") or default_player_name(player_num),
    )
    ctx.register_action("edit_name", lambda: _prompt_player_name(player_num))
    ctx.register_store(
        "game",
        lambda key: _game_settings_dict()[key],
        lambda key, value: _save_game_setting(key, value),
    )
    return ctx


def _open_player_detail(player_num: int) -> str | None:
    """Run one player's detail menu; forward only a break result to the caller."""
    from universalchess.menus.board_context import run_engine_menu

    result = run_engine_menu(
        "settings.player_detail", _build_player_detail_context(player_num), _services.menu_manager
    )
    if result is not None and result.is_break:
        return result.key
    return None


def _handle_players_menu():
    """Handle the Players submenu via the shared menu engine.

    Returns "START_GAME" when the user chooses Start Game, a break MenuSelection
    when a game/connection event unwinds all menus, or None on BACK -- matching
    the contract the Settings handler expects.
    """
    from universalchess.menus.board_context import run_engine_menu

    result = run_engine_menu("settings.players", _build_players_context(), _services.menu_manager)
    if result is None:
        return None
    if result.key == "START_GAME":
        return "START_GAME"
    if result.is_break:
        return result
    return None


def _get_wifi_password_from_board(ssid: str) -> str | None:
    """Get WiFi password using keyboard widget (delegated to wifi_service)."""

    def _factory(update_fn, title, max_len):
        return KeyboardWidget(update_fn, title=title, max_length=max_len)

    return get_wifi_password_from_board(
        board=board,
        log=log,
        ssid=ssid,
        keyboard_factory=_factory,
        set_active_keyboard=lambda w: _set_active_keyboard_widget(w),
        clear_active_keyboard=_clear_active_keyboard_widget,
    )


def _get_installed_version() -> str:
    """Get the installed Universal Chess version from dpkg.

    Returns:
        Version string (e.g., "2.0.0") or empty string if not found.

    """
    import subprocess  # nosec B404 - fixed, trusted 'dpkg' query below

    try:
        result = subprocess.run(
            ["dpkg", "-l"],  # noqa: S607  # nosec B603 B607
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        if result.returncode == 0:
            for line in result.stdout.split("\n"):
                if "universal-chess" in line:
                    parts = line.split()
                    if len(parts) >= 3:
                        return parts[2].strip()
    except (OSError, subprocess.TimeoutExpired) as e:
        log.debug(f"[Info] Failed to get version: {e}")
    return ""


def _build_game_context():
    """Build a BoardMenuContext whose ``game`` store wraps centaur.ini settings.

    Reads resolve through ``_game_settings_dict`` (GameSettings.to_dict, which
    always includes every persisted field and its default) and writes through
    ``_save_game_setting``. Shared by every board menu bound to game settings
    (Display, Time Control, ...).
    """

    def game_get(key):
        return _game_settings_dict()[key]

    def game_set(key, value):
        _save_game_setting(key, value)
        log.info(f"[Settings] game.{key} changed to {value}")
        if key == "time_control":
            # Selecting a base-minutes value makes the legacy minutes authoritative,
            # so clear any active preset -- otherwise build_time_control keeps
            # resolving the preset and the chosen minutes would have no effect.
            _save_game_setting("time_control_preset", "")
            log.info("[Settings] game.time_control_preset cleared (base minutes chosen)")
        if key == "coach_provider":
            # Model ids are provider-specific, so a model chosen for the previous
            # provider is invalid for the new one (and would be sent verbatim,
            # causing a 404). Reset to blank so the provider default (or a fresh
            # pick from the new provider's list) is used.
            _save_game_setting("coach_model", "")
            log.info("[Settings] game.coach_model reset (provider changed)")

    ctx = _new_menu_context()
    ctx.register_store("game", game_get, game_set)
    return ctx


def _build_settings_context():
    """Build the BoardMenuContext for rendering the top-level Settings list.

    Supplies the one computed label the list shows: the Players summary
    (P1 vs P2) on the Players row. The other rows (Game, Display, Sound,
    Positions, Connectivity, Engines, System) are static labels. Rendering only --
    the surrounding loop owns dispatch/app-state -- so no actions are registered.
    """
    ctx = _new_menu_context()
    ctx.register_value(
        "players_summary",
        lambda _node: _get_players_summary(_player1_settings_dict(), _player2_settings_dict()),
    )
    return ctx


def _build_main_menu_context():
    """Build the BoardMenuContext for rendering the root Main menu.

    Supplies the runtime variations the catalog cannot express on its own:
    ``centaur_available`` (Original Centaur), ``lichess_available`` (a saved
    Lichess token), and the ``play_label`` compute (RESUME vs PLAY). Rendering
    only -- the root loop owns dispatch -- so no actions are registered.
    """

    def main_get(key):
        if key == "centaur_available":
            # Require a complete install (executable + engines/ + fonts/), not just
            # the executable: a partial import would launch Centaur into a splash
            # that hangs with no engine/fonts. Shared gate with the web UI.
            from universalchess.services.centaur_import import centaur_app_installed

            return centaur_app_installed()
        if key == "lichess_available":
            from universalchess.players.lichess.accounts import list_lichess_credentials

            return bool(list_lichess_credentials())
        raise KeyError(f"unknown main store key: {key!r}")

    def main_set(key, value):
        raise NotImplementedError(f"main store is read-only (key={key!r})")

    def play_label(node):
        # Keep the PLAY/RESUME strings in the catalog; choose by suspended-game
        # state so the row tells the user whether selecting it resumes or starts.
        # A suspended game whose player settings changed will start fresh (see
        # _enter_game), so show PLAY rather than RESUME in that case.
        will_resume = _has_suspended_game() and not _player_config_changed_since_game_start()
        return node["label_in_progress"] if will_resume else node["label"]

    ctx = _new_menu_context()
    ctx.register_store("main", main_get, main_set)
    ctx.register_value("play_label", play_label)
    return ctx


def _build_main_menu_entries():
    """Render the root Main menu through the menu engine.

    Structure, labels, and icons come from the shared ``main`` catalog container:
    the top row's PLAY/RESUME label is a computed token, Lichess is gated by
    ``visibleWhen`` on ``main.lichess_available`` (a saved token), and Original
    Centaur is gated on ``centaur_available``. Positions and Settings share an
    ``epaper.row`` so they sit half-width on one line. The root loop still
    dispatches by entry key (Universal, Lichess, Positions, Settings, Centaur).
    """
    from universalchess.menus.board_context import render_container

    return render_container("main", _build_main_menu_context())


def _show_main_menu() -> str:
    """Show the root Main menu on the row its cursor was last on, and return the selection.

    The top entry relabels to RESUME when a game is suspended (managers alive)
    so PLAY resumes it, and Original Centaur is hidden when the Centaur
    software is absent -- both resolved by the engine from the shared catalog.

    The cursor row is recorded as it moves, so pressing the PLAY button (which
    selects nothing) and coming back from the game reopens the menu where the
    cursor stood. A row that is no longer shown opens the menu on the first row.
    """
    return show_remembered_menu(
        _show_menu, _build_main_menu_entries(), memory=_get_menu_context(), menu_id=MAIN_MENU_ID
    )


def _build_settings_entries():
    """Render the top-level Settings list through the menu engine.

    Structure, labels, and icons come from the shared ``settings`` catalog
    container (Players summary and Time Control state resolved via the settings
    context), so the board and web render the same rows from one source. The
    surrounding loop still maps the selected entry key (Players, TimeControl,
    Display, ...) to its handler, because that navigation/app-state glue does not
    belong in the catalog.
    """
    from universalchess.menus.board_context import render_container

    return render_container("settings", _build_settings_context())


def _build_display_context():
    """Build a BoardMenuContext for the Display menu.

    Extends the shared game context with the ``sprite_sheets`` dynamic provider,
    a pure data source returning one row per installed sheet (with its black-king
    preview as the row glyph). The engine then drives the toggles, the LED range
    cycler, the conditional Show Graph row, and -- via the catalog node's
    ``itemBind`` -- the inline sprite radio set (the engine attaches each row's
    set_value behavior and the radio marker, so this provider carries no
    dispatch/marking logic).

    The ``analysis`` store is registered (read-only here) because the Show
    Analysis / Show Graph rows gate on ``analysis.mode`` via the catalog: with
    Live Analysis off the analysis widget never renders, so those toggles are
    disabled. Without the store, building the rows would raise on the missing
    ``analysis`` reference.
    """
    from universalchess.menus.engine import MenuRow

    ctx = _build_game_context()
    _register_analysis_store(ctx)

    def sprite_sheets():
        """Pure data source: one row per installed sheet with its preview glyph.

        The radio behavior (write chess_sprites on select) and the radio marker
        are owned by the engine via the catalog node's ``itemBind`` -- this
        provider returns only the list and each sheet's preview image/mask.
        """
        from universalchess.resources import ResourceLoader

        rows = []
        for sheet in _list_chess_sprite_sheets():
            preview = _chess_sprite_preview(sheet)
            image, mask = preview if preview is not None else (None, None)
            # Humanise the id so the e-paper list shows "Original Mods", not the
            # raw "original_mods" -- matching the web selector's labelling.
            label = ResourceLoader.sprite_sheet_label(sheet)
            rows.append(
                MenuRow(key=sheet, label=label, icon="positions", icon_image=image, icon_mask=mask)
            )
        return rows

    ctx.register_provider("sprite_sheets", sprite_sheets)
    return ctx


def _handle_display_menu():
    """Handle the Display submenu (board visibility, sprite sheet, analysis/graph
    visibility, LED brightness).

    Driven by the shared menu engine: structure, labels, icons, the LED range
    cycler, and the Show-Graph-requires-Show-Analysis gating all come from the
    ``settings.display`` catalog node; the board adapter only supplies the game
    value store and the sprite-sheet provider. Sound is a separate sibling
    submenu (see _handle_sound_menu).
    """
    from universalchess.menus.board_context import run_engine_menu

    return run_engine_menu("settings.display", _build_display_context(), _services.menu_manager)


# Catalog ``bind.key`` (shared with the web) -> board sound_settings key. The
# board historically uses singular keys (piece_event) while the catalog/web use
# plural (piece_events); the adapter owns this translation so the shared catalog
# stays platform-neutral and no persisted setting names change.
_SOUND_BIND_TO_STORE_KEY = {
    "enabled": "enabled",
    "piece_events": "piece_event",
    "game_events": "game_event",
    "errors": "error",
    "key_press": "key_press",
}


def _build_sound_context():
    """Build a BoardMenuContext whose ``sound`` store wraps sound_settings.

    Reads resolve through ``get_sound_settings`` and writes through
    ``set_sound_setting``, translating catalog bind keys to the board's setting
    keys. Enabling the master switch beeps, preserving the prior board behavior.
    """
    from universalchess.epaper import sound_settings

    def sound_get(key):
        return sound_settings.get_sound_settings()[_SOUND_BIND_TO_STORE_KEY[key]]

    def sound_set(key, value):
        store_key = _SOUND_BIND_TO_STORE_KEY[key]
        sound_settings.set_sound_setting(store_key, enabled=bool(value))
        if store_key == "enabled" and value:
            board.beep(board.SOUND_GENERAL)

    ctx = _new_menu_context()
    ctx.register_store("sound", sound_get, sound_set)
    return ctx


def _handle_sound_menu():
    """Handle the Sound submenu (per-category sound effect toggles).

    Driven by the shared menu engine: rows, labels, icons, and the master-first
    order come from the ``settings.sound`` catalog node; the board adapter only
    supplies the sound value store.
    """
    from universalchess.menus.board_context import run_engine_menu

    return run_engine_menu("settings.sound", _build_sound_context(), _services.menu_manager)


# ============================================================================
# System Menu (data-driven)
# ----------------------------------------------------------------------------
# The System subtree (info, sleep timer, updates, reset, power) and its nested
# Power and Reset-confirm menus are defined by the shared catalog (``system`` /
# ``power`` / ``system.reset.confirm`` containers) and run through the engine.
# main.py supplies only the board glue: a ``system`` store backing the Sleep
# Timer select (``sleep_seconds`` read/write), and the actions that open the
# Updates sub-menu, show the Info readout, or perform an effect (reset,
# shutdown, reboot, cancel). Info is a paged text readout rather than a menu
# because its rows are not actions; the engine simply invokes it as an action.
# ============================================================================


def _run_engine_manager_menu():
    """Run the (dynamic) Engine Manager menu; return its break/None result."""
    return handle_engine_manager_menu(
        menu_manager=_services.menu_manager,
        log=log,
        cursor_memory=_get_menu_context(),
        handle_detail_menu=lambda engine: handle_engine_detail_menu(
            engine=engine,
            menu_manager=_services.menu_manager,
            board=board,
            log=log,
            show_install_progress=show_engine_install_progress,
        ),
    )


def _register_analysis_store(ctx):
    """Register the ``analysis`` store (``mode``/``engine``) on a board context.

    The catalog models analysis under its own store (``analysis.mode``/
    ``analysis.engine``), but the board persists both as game settings
    (``analysis_mode``/``analysis_engine``); this getter/setter owns that name
    translation so the shared catalog stays platform-neutral. Shared by the Game
    submenu (which reads *and writes* the values) and the Display submenu (which
    only reads ``mode`` to gate the Show Analysis / Show Graph rows), so both
    resolve the same setting rather than duplicating the mapping.
    """

    def analysis_get(key):
        settings = _game_settings_dict()
        if key == "mode":
            return bool(settings["analysis_mode"])
        if key == "engine":
            return settings["analysis_engine"]
        raise KeyError(f"unknown analysis store key: {key!r}")

    def analysis_set(key, value):
        if key == "mode":
            _save_game_setting("analysis_mode", bool(value))
            log.info(f"[Settings] Analysis mode set to {bool(value)}")
            return
        if key == "engine":
            _save_game_setting("analysis_engine", value)
            log.info(f"[Settings] Analysis engine changed to {value}")
            return
        raise NotImplementedError(f"unknown analysis store key: {key!r}")

    ctx.register_store("analysis", analysis_get, analysis_set)


def _build_game_menu_context():
    """Build the BoardMenuContext for the data-driven Game submenu.

    Combines the shared ``game`` store (Time Control, read/write) with the
    ``analysis`` store (``mode`` and ``engine`` read/write, persisted on
    toggle/pick) plus the ``installed_engines`` provider backing the Analysis
    Engine select and the concise Time Control label compute. This single context
    backs the ``settings.game`` container, which groups exactly the settings the
    web shows under its Game tab (Time Control, Live Analysis, Analysis Engine).
    The Analysis Engine row is gated on ``mode`` via the catalog's ``visibleWhen``
    so it only appears when Live Analysis is enabled. AI coach/agent settings live
    under the sibling ``settings.agents`` container (see
    :func:`_build_agents_menu_context`).
    """
    ctx = _build_game_context()

    def installed_engines():
        """Rows for the Analysis Engine select: the installed engines."""
        from universalchess.menus.engine import MenuRow

        return [
            MenuRow(key=engine, label=engine, icon="engine") for engine in _get_installed_engines()
        ]

    def coaches_rows():
        """Rows for the Coach select: Disabled + Auto + every registered coach.

        Disabled (key ``off``) is the coaching master switch -- it turns coaching
        off regardless of the chosen agent. Auto (key ``auto``) picks a coach by
        the opponent's Elo; the remaining rows are the built-in and user coaches
        (weakest first), labelled with name and target Elo to keep the e-paper row
        concise.
        """
        from universalchess.coaches import registry as coaches
        from universalchess.menus.engine import MenuRow

        rows = [
            MenuRow(key=coaches.OFF, label=t("common.disabled"), icon="settings"),
            MenuRow(key=coaches.AUTO, label=t("common.auto"), icon="engine"),
        ]
        rows.extend(
            MenuRow(key=info["id"], label=f"{info['name']} ({info['elo']})", icon="engine")
            for info in coaches.list_coaches()
        )
        return rows

    def agents_choices():
        """Rows for the Agent selector: every *fully-configured* registered agent.

        Only agents that have an API key and every required setting (a base URL for
        agents that need one) are listed, since an unconfigured agent cannot power
        the coach. There is no Disabled entry here: disabling coaching lives on the
        Coach selector (Coach = "Disabled"), and this row is greyed out while the
        coach is disabled. A user-dropped agent module appears automatically once
        configured.
        """
        from universalchess.menus.engine import MenuRow

        rows = []
        for info in _configured_agents():
            rows.append(MenuRow(key=info["id"], label=info["name"], icon="agents"))
        return rows

    def time_control_presets():
        """Rows for the Time Control preset select: Basic, every preset, Custom.

        Sourced from the shared preset builder (single source of truth for the
        controls the clock understands, shared with the web) so the board list
        cannot drift from what build_time_control can resolve, and so the board
        renders the identical list the web does. Each row carries the preset's
        full rules as ``help``, shown by the board help dialog -- the board's
        analog of the web's description block -- so the row label stays the short
        name. The list is bracketed by Basic (empty key -> no preset, reveals the
        base-minutes row) and Custom (reveals the custom builder).
        """
        from universalchess.menus.engine import MenuRow
        from universalchess.menus.time_control_presets import preset_options

        return [
            MenuRow(key=opt["value"], label=opt["label"], icon="timer", help=opt["description"])
            for opt in preset_options()
        ]

    _register_analysis_store(ctx)
    ctx.register_provider("installed_engines", installed_engines)
    ctx.register_provider("coaches", coaches_rows)
    ctx.register_provider("agents_choices", agents_choices)
    ctx.register_provider("time_control_presets", time_control_presets)
    ctx.register_value("time_control", lambda _node: time_control_label(_get_settings().game))
    ctx.register_value(
        "time_control_preset_label", lambda _node: preset_label(_get_settings().game)
    )
    # Show which coach persona is active: for Auto, the Elo-resolved coach in
    # parentheses; for an explicit pick, that coach's name (falling back to the id).
    ctx.register_value("coach_selected_label", lambda _node: _coach_selected_label())
    return ctx


def _build_agents_menu_context():
    """Build the BoardMenuContext for the data-driven Agents submenu.

    Backs the ``settings.agents`` container, which lists every registered AI agent
    (built-in + user modules). Selecting an agent opens its detail submenu
    (``agents.detail``) to configure that agent's API key, model, and -- for agents
    that require one -- base URL, each stored under the agent's own namespaced
    ``coach_*_<id>`` keys. The coach persona and the choice of which agent powers
    coaching live under the Game submenu. Mirrors the web Agents tab (which lists
    all agents and their settings).

    A small transient ``agent_edit`` store carries which agent the detail screen is
    editing (set when a list row is chosen); its metadata drives the detail rows'
    visibility (free-text vs. live-select model; base-URL presence) and its
    api_key/model/base_url keys read/write that agent's namespaced game values.
    """
    from universalchess.agents import registry as agents_reg
    from universalchess.managers.game import coach_settings
    from universalchess.menus.engine import MenuRow

    ctx = _build_game_context()

    # The agent whose settings the detail screen edits. Populated by agent_select;
    # metadata fields gate the detail rows, credential fields proxy the namespaced
    # game values for the selected agent.
    editing = {"id": "", "name": "", "model_kind": "model", "requires_base_url": False}

    def _agent_value(base):
        """Current stored value of a base field for the agent being edited."""
        if not editing["id"]:
            return ""
        key = coach_settings.namespaced_key(base, editing["id"])
        return _game_settings_dict().get(key, "")

    def agent_edit_get(key):
        if key in editing:
            return editing[key]
        if key == "api_key":
            return _agent_value(coach_settings.API_KEY_BASE)
        if key == "model":
            return _agent_value(coach_settings.MODEL_BASE)
        if key == "base_url":
            return _agent_value(coach_settings.BASE_URL_BASE)
        # Gates the "Clear API Key" detail row so it appears only when a key is
        # actually stored (nothing to clear otherwise).
        if key == "has_api_key":
            return bool(_agent_value(coach_settings.API_KEY_BASE))
        raise NotImplementedError(f"agent_edit store has no key {key!r}")

    def agent_edit_set(key, value):
        # The model select persists through this store to the agent's namespaced
        # slot; api_key/base_url are edited via the text actions below. Metadata
        # keys are set in place (used only for the detail's visibility gates).
        base = {
            "api_key": coach_settings.API_KEY_BASE,
            "model": coach_settings.MODEL_BASE,
            "base_url": coach_settings.BASE_URL_BASE,
        }.get(key)
        if base is not None:
            if editing["id"]:
                _save_game_setting(coach_settings.namespaced_key(base, editing["id"]), value)
            return
        editing[key] = value

    ctx.register_store("agent_edit", agent_edit_get, agent_edit_set)

    def agents_rows():
        """Rows for the Agents list: every registered agent + whether it has a key."""
        rows = []
        game = _game_settings_dict()
        for info in agents_reg.list_agents():
            has_key = bool(
                game.get(coach_settings.namespaced_key(coach_settings.API_KEY_BASE, info["id"]), "")
            )
            rows.append(
                MenuRow(
                    key=info["id"],
                    label=f"{info['name']}\n"
                    + (t("common.set") if has_key else t("common.not_set")),
                    icon="agents",
                )
            )
        return rows

    def agent_models_rows():
        """Rows for the selected agent's Model select: Default + its live model list."""
        from universalchess.managers.game.coach_models import get_models_or_fallback
        from universalchess.services.coach import CoachConfig

        config = CoachConfig(
            provider=editing["id"],
            api_key=_agent_value(coach_settings.API_KEY_BASE),
            model=_agent_value(coach_settings.MODEL_BASE),
            base_url=_agent_value(coach_settings.BASE_URL_BASE),
        )
        rows = [MenuRow(key="", label=t("common.default"), icon="settings")]
        rows.extend(
            MenuRow(key=model_id, label=model_id, icon="engine")
            for model_id in get_models_or_fallback(config)
        )
        return rows

    def agent_select(agent_id):
        """Open the detail screen for the chosen agent, or ignore an unknown id."""
        from universalchess.menus.board_context import run_engine_menu

        agent = agents_reg.get_agent(agent_id)
        if agent is None:
            return None
        editing["id"] = agent_id
        editing["name"] = agent.name
        editing["model_kind"] = agent.model_field_kind
        editing["requires_base_url"] = agent.requires_base_url
        return signal_from(run_engine_menu("agents.detail", ctx, _services.menu_manager))

    def _prompt_agent_text(base, title, max_length=200):
        """Edit a namespaced credential field for the agent being edited."""
        if editing["id"]:
            _prompt_game_text(
                coach_settings.namespaced_key(base, editing["id"]), title, max_length=max_length
            )

    def clear_agent_api_key():
        """Remove the stored API key for the agent being edited.

        A blank key means "unset" everywhere (is_configured is false without one),
        so writing an empty value is the clear operation. The model and base URL are
        left intact so re-adding a key restores the prior configuration.
        """
        if editing["id"]:
            _save_game_setting(
                coach_settings.namespaced_key(coach_settings.API_KEY_BASE, editing["id"]), ""
            )

    ctx.register_provider("agents", agents_rows)
    ctx.register_provider("agent_models", agent_models_rows)
    # The API key is a secret: its board label shows only whether one is set, never
    # the key itself (the web renders it in a password input).
    ctx.register_value(
        "agent_key_status",
        lambda _node: (
            t("common.set") if _agent_value(coach_settings.API_KEY_BASE) else t("common.not_set")
        ),
    )
    # Blank model reads as "Default" (the agent default) rather than an empty line.
    ctx.register_value(
        "agent_model_label",
        lambda _node: _agent_value(coach_settings.MODEL_BASE) or t("common.default"),
    )
    ctx.register_value(
        "agent_base_url_label",
        lambda _node: _agent_value(coach_settings.BASE_URL_BASE) or t("common.not_set"),
    )
    ctx.register_action("agent_select", agent_select)
    ctx.register_action(
        "edit_agent_api_key",
        lambda: _prompt_agent_text(coach_settings.API_KEY_BASE, t("coach.api_key")),
    )
    ctx.register_action(
        "edit_agent_model",
        lambda: _prompt_agent_text(coach_settings.MODEL_BASE, t("coach.model"), max_length=60),
    )
    ctx.register_action(
        "edit_agent_base_url",
        lambda: _prompt_agent_text(coach_settings.BASE_URL_BASE, t("coach.base_url")),
    )
    ctx.register_action("clear_agent_api_key", clear_agent_api_key)
    return ctx


def _handle_game_menu():
    """Handle the Game submenu (Time Control + Live Analysis), engine-driven.

    Structure, labels, icons, and the Analysis-Engine visibility gate come from
    the ``settings.game`` catalog container; the board adapter supplies the
    game/analysis value stores, the dynamic engine-pick action, and the Time
    Control label. Mirrors the web Game tab, which renders the same catalog
    nodes -- the single source of truth for both platforms.
    """
    from universalchess.menus.board_context import run_engine_menu

    return run_engine_menu("settings.game", _build_game_menu_context(), _services.menu_manager)


def _handle_agents_menu():
    """Handle the Agents submenu (AI agent/service configuration), engine-driven.

    Structure and labels come from the ``settings.agents`` catalog container, which
    lists every registered agent; the board adapter supplies the ``agents`` list
    provider, the transient ``agent_edit`` selection store, the per-agent model
    provider, the key/model/base-URL labels, and the edit actions. Selecting an
    agent opens its ``agents.detail`` submenu. The coach persona and the choice of
    which agent powers coaching live under the Game submenu. Mirrors the web Agents
    tab, which lists all agents and their settings.
    """
    from universalchess.menus.board_context import run_engine_menu

    return run_engine_menu("settings.agents", _build_agents_menu_context(), _services.menu_manager)


def _update_status_state_and_label():
    """Return the (icon-state, summary label) pair for the Updates row.

    Both derive from the one update-service status so the row's state-mapped icon
    and its computed label cannot disagree: a pending update reads "ready", an
    available (not-yet-downloaded) version reads "available", otherwise the
    auto-update setting decides "auto"/"manual".
    """
    from universalchess.menus.update_menu import updates_row_state_and_label
    from universalchess.services.update_service import get_update_service

    return updates_row_state_and_label(get_update_service().get_status_dict())


def _system_info_fields() -> list[tuple[str, str]]:
    """Read the device's details and build the System Info (name, value) fields.

    Every OS read goes through a safe reader that degrades to ``None``, so a
    failed sensor, dpkg or sysfs read shows fewer fields instead of failing the
    action. Read on each open so the telemetry is current.
    """
    from universalchess.board import boot_report
    from universalchess.menus import about_menu

    return about_menu.build_system_info_fields(
        version=_get_installed_version(),
        system_info=about_menu.read_system_info_safely(log),
        hardware_info=about_menu.read_hardware_info_safely(log),
        wireless=about_menu.read_wireless_capability_safely(log),
        shutdown_was_incomplete=boot_report.shutdown_was_incomplete(),
    )


def _show_system_info() -> None:
    """Show System -> Info: the device details as a paged field list over the menu.

    Titled with the System row's own (localized) label so the heading matches
    what was selected. Returns None so the System menu stays open and redraws
    when the readout is dismissed.
    """
    from universalchess.menus.catalog.loader import get_catalog

    title = get_catalog().get_node("system.about")["label"]
    fields = _system_info_fields()
    _show_dialog(
        lambda update: InfoDialogWidget(
            update, title=title, fields=fields, text_size=read_text_size()
        )
    )


def _build_updates_context():
    """Build the BoardMenuContext for the data-driven Updates menu.

    The ``update`` store reads/writes the live update-service state: the
    auto-update toggle, the release channel (a select over the catalog's
    update_channel option set), and the read-only flags that drive row
    visibility (``has_pending`` for Install Pending, ``has_download`` for
    Download, plus ``available`` for the Download label). The ``auto_update_state``
    compute supplies the toggle's Enabled/Disabled label, and the actions invoke
    the imperative, splash-driven update flows.
    """
    from universalchess.menus.board_context import run_engine_menu
    from universalchess.menus.update_menu import (
        _show_update_splash,
        check_for_updates_interactive,
        download_update_interactive,
        find_local_deb_files,
        install_pending_interactive,
        perform_local_deb_install,
    )
    from universalchess.services.update_service import UpdateChannel, get_update_service

    svc = get_update_service()
    # Path of the .deb discovered by the Install-Local action, read back by the
    # confirmation's filename label and its Yes handler. Held per menu session so
    # the catalog confirm container stays a pure structure with no path of its own.
    local_deb = {"path": None}

    def update_get(key):
        status = svc.get_status_dict()
        if key == "auto_update":
            return bool(status["auto_update"])
        if key == "channel":
            return svc.get_channel().value
        if key == "has_pending":
            return bool(status["has_pending_update"])
        if key == "available":
            return status["available_version"] or ""
        if key == "local_deb_name":
            # Basename for the confirm label; empty until discovery sets a path.
            return os.path.basename(local_deb["path"]) if local_deb["path"] else ""
        if key == "has_download":
            # Download is offered only when an update is available but not yet
            # downloaded; once pending, the Install Pending row replaces it.
            return (not status["has_pending_update"]) and bool(status["available_version"])
        raise KeyError(f"unknown update store key: {key!r}")

    def update_set(key, value):
        if key == "auto_update":
            svc.set_auto_update(bool(value))
            log.info(f"[Update] Auto-update {'enabled' if value else 'disabled'}")
            return
        if key == "channel":
            svc.set_channel(UpdateChannel(value))
            log.info(f"[Update] Channel set to {value}")
            return
        raise NotImplementedError(f"update store key is read-only: {key!r}")

    def do_check():
        check_for_updates_interactive(board, log)

    def do_download():
        download_update_interactive(board, log)

    def do_install_pending():
        install_pending_interactive(board)

    def do_install_local():
        """Discover a local .deb, then open the data-driven confirm container.

        Discovery and the "no package" feedback are board side effects; the
        Install/Cancel gate and its filename label live in the catalog
        (``updates.install_local.confirm``). The discovered path is stashed for
        the confirm's Yes handler. Returns the confirm loop's break signal so a
        game/connection event still unwinds the menu stack.
        """
        deb_files = find_local_deb_files()
        if not deb_files:
            _show_update_splash(board, t("update.no_deb_found"))
            time.sleep(2)
            return None
        local_deb["path"] = deb_files[0]
        return signal_from(
            run_engine_menu("updates.install_local.confirm", ctx, _services.menu_manager)
        )

    def do_install_local_confirmed():
        """Install the discovered .deb (the confirm's Yes), then return to Updates."""
        perform_local_deb_install(board, log, local_deb["path"])
        return "BACK"

    ctx = _new_menu_context()
    ctx.register_store("update", update_get, update_set)
    ctx.register_value(
        "auto_update_state",
        lambda _node: t("common.enabled") if update_get("auto_update") else t("common.disabled"),
    )
    ctx.register_action("check_updates", do_check)
    ctx.register_action("download_update", do_download)
    ctx.register_action("install_pending", do_install_pending)
    ctx.register_action("install_local", do_install_local)
    ctx.register_action("install_local_confirmed", do_install_local_confirmed)
    ctx.register_action("cancel", lambda: "BACK")
    return ctx


def _run_update_menu():
    """Run the data-driven Updates menu; return its break/None result."""
    from universalchess.menus.board_context import run_engine_menu

    return run_engine_menu("updates", _build_updates_context(), _services.menu_manager)


def _reset_settings_confirmed() -> str:
    """Reset all settings then close the confirmation menu.

    Backs the Reset-confirm "Reset All Settings?" action. Runs the shared
    ``reset_all_settings`` (also used by the web Reset control) and returns BACK
    so the confirmation submenu closes and the System menu redraws. The success
    beep plays only when the reset reached disk; a failed one has beeped the
    error tone.
    """
    if reset_all_settings(
        _load_game_settings,
        log,
        board,
        GAME_SECTION,
        PLAYER1_SECTION,
        PLAYER2_SECTION,
    ):
        board.beep(board.SOUND_GENERAL)
    return "BACK"


def _build_system_context():
    """Build the BoardMenuContext for the System / Power / Reset subtree.

    The ``system`` store backs the data-driven Sleep Timer select: ``sleep_seconds``
    reads the current inactivity timeout (for the row's label/icon and the marked
    option) and writes the chosen seconds back through the board. The remaining
    System rows open the Updates sub-menu, show the Info readout, or perform an
    effect (reset, shutdown, reboot, cancel) via actions. (Live
    Analysis moved to the Game submenu, matching the web.)

    The Updates row needs three things beyond its action: ``update_state`` from
    the store for its icon and the ``updates_status`` compute for its summary
    label. They live here because the row sits in this menu, where the web also
    places it.
    """
    from universalchess import i18n
    from universalchess.menus.catalog import loader as catalog_loader
    from universalchess.services import (
        language_service,
        system_time_service,
        timezone_service,
        usb_gadget_service,
    )
    from universalchess.services.power import perform_reboot, perform_shutdown

    def system_get(key):
        if key == "sleep_seconds":
            return board.get_inactivity_timeout()
        if key == "timezone":
            return timezone_service.get_timezone()
        if key == "ntp_enabled":
            # None when the state could not be read; the toggle then renders
            # without a checkbox and selecting it enables sync, which is the
            # safe direction to move from "unknown".
            return system_time_service.get_status().ntp_enabled
        if key == "usb_gadget_mode":
            return usb_gadget_service.get_status().desired
        if key == "ui_language":
            return language_service.get_language()
        if key == "update_state":
            return _update_status_state_and_label()[0]
        raise KeyError(f"unknown system store key: {key!r}")

    def system_set(key, value):
        if key == "sleep_seconds":
            board.set_inactivity_timeout(int(value))
            log.info(f"[Settings] Inactivity timeout set to {int(value)}s")
            return
        if key == "timezone":
            # Persist + apply to the OS clock; an invalid zone from the curated
            # board list should not happen, but a failed apply is logged (not
            # raised) so the menu still records the choice.
            try:
                applied = timezone_service.set_timezone(str(value))
                log.info(f"[Settings] Timezone set to {value} (applied={applied})")
            except ValueError:
                log.warning(f"[Settings] Rejected invalid timezone: {value!r}")
            return
        if key == "ntp_enabled":
            # A failed apply is logged rather than raised (usually a missing sudo
            # grant on a hand-installed board), matching the timezone path; the
            # menu re-reads the real OS state on its next draw either way, so a
            # refused change simply shows the toggle snapping back.
            applied = system_time_service.set_ntp_enabled(bool(value))
            log.info(f"[Settings] Network time sync set to {bool(value)} (applied={applied})")
            return
        if key == "usb_gadget_mode":
            try:
                applied = usb_gadget_service.set_mode(str(value))
                log.info(f"[Settings] USB gadget mode set to {value} (applied={applied})")
            except ValueError:
                log.warning(f"[Settings] Rejected invalid USB gadget mode: {value!r}")
            return
        if key == "ui_language":
            # Persist the UI locale, then refresh the cached catalog language so
            # the very next menu render (below) is drawn in the new language. An
            # unsupported code from the fixed board list should not happen, but a
            # bad value is logged (not raised) so the menu still redraws.
            try:
                language_service.set_language(str(value))
                catalog_loader.refresh_active_language()
                i18n.refresh_active_language()
                log.info(f"[Settings] UI language set to {value}")
            except ValueError:
                log.warning(f"[Settings] Rejected invalid UI language: {value!r}")
            return
        raise NotImplementedError(f"unknown system store key: {key!r}")

    def do_shutdown():
        # Clear menu state first so no stale menu survives the shutdown, then
        # hand off to the shared power helper (also used by the web Power
        # control). Control does not return: _shutdown tears the process down.
        _get_menu_context().clear()
        perform_shutdown(_shutdown)

    def do_reboot():
        _get_menu_context().clear()
        perform_reboot(board, _shutdown)

    ctx = _new_menu_context()
    ctx.register_store("system", system_get, system_set)
    ctx.register_value("updates_status", lambda _node: _update_status_state_and_label()[1])
    ctx.register_action("open_updates", lambda: signal_from(_run_update_menu()))
    ctx.register_action("about", _show_system_info)
    ctx.register_action("reset_confirm", _reset_settings_confirmed)
    ctx.register_action("cancel", lambda: "BACK")
    ctx.register_action("shutdown", do_shutdown)
    ctx.register_action("reboot", do_reboot)
    return ctx


def _handle_system_menu():
    """Handle the System submenu (info, sleep timer, updates, reset, power).

    Driven by the shared menu engine: structure, labels, icons, the Power and
    Reset-confirm subtrees, and the dynamic Sleep Timer label/Analysis icon all
    come from the ``system`` catalog container; the board adapter supplies the
    read-only system store, the Sleep Timer label, and the row actions. Break
    results from any dynamic sub-menu (e.g. PLAY/piece-moved) propagate so the
    whole menu stack unwinds. Connectivity lives in its own submenu (see
    _handle_connectivity_menu).
    """
    from universalchess.menus.board_context import run_engine_menu

    return run_engine_menu("system", _build_system_context(), _services.menu_manager)


def _wifi_status_rows():
    """Provide the merged WiFi status-and-enable row for the data-driven menu.

    The status readout and the enable/disable toggle were merged: this single
    row shows the live status text and signal-bucketed icon (re-read on each
    rebuild) *and* is the enable control. It carries the ``wifi.enabled`` toggle
    node -- a selectable node with the big vertical readout chrome -- so the
    board renderer draws the readout and selecting the row flips the radio
    (dispatch sees the toggle's bind). Placing the enable control on the first
    row keeps it in a predictable place across menus. The node's ``key`` is
    ``"Info"`` so this row maps back to it on selection.
    """
    from universalchess.epaper import wifi_info
    from universalchess.menus.catalog.loader import get_catalog
    from universalchess.menus.engine import MenuRow

    status = wifi_info.get_wifi_status()
    enabled = bool(status["enabled"])
    return [
        MenuRow(
            key="Info",
            label=wifi_info.format_status_label(status),
            icon=wifi_status_icon(status),
            node=get_catalog().get_node("wifi.enabled"),
            selectable=True,
            # Enable-state footer so the merged status row reads as a toggle: a
            # checkbox + Enabled/Disabled drawn under the status readout.
            description=t("common.enabled") if enabled else t("common.disabled"),
            trailing_icon="checkbox_checked" if enabled else "checkbox_empty",
        )
    ]


def _wifi_no_networks_splash():
    """Show a brief 'No networks found' splash (matches the pre-engine scaffold)."""
    board.display_manager.clear_widgets(addStatusBar=False)
    promise = board.display_manager.add_widget(
        SplashScreen(
            board.display_manager.update,
            message=t("wifi.no_networks"),
            leave_room_for_status_bar=False,
        )
    )
    wait_for_render(promise, 2.0, "'No networks found' splash")
    time.sleep(2)


def _build_wifi_context():
    """Build the BoardMenuContext for the data-driven WiFi menu (``wifi`` container).

    The ``wifi`` store exposes the radio's enabled flag (read from the live
    status, written by enabling/disabling the radio); ``wifi_status`` yields the
    live readout row; ``wifi_enable_state`` supplies the toggle's Enabled/Disabled
    label. ``wifi_scan`` performs the one-off (slow) scan, caches the result, and
    opens the data-driven ``wifi.networks`` list; each network row is an actionable
    provider item whose ``wifi_connect`` action (looked up by SSID in the cache)
    runs the password keyboard + connect. The scan stays imperative (a slow side
    effect), but the network *list* and its per-item behavior are catalog-driven.
    """
    from universalchess.epaper import wifi_info
    from universalchess.menus.board_context import run_engine_menu

    # Last scan result, keyed for the provider/connect action. Cached so the
    # network list redraws (e.g. after a connect attempt) without re-scanning;
    # only an explicit Scan refreshes it.
    scan_cache = {"networks": []}

    def wifi_get(key):
        if key == "enabled":
            return bool(wifi_info.get_wifi_status()["enabled"])
        raise NotImplementedError(f"wifi store has no key {key!r}")

    def wifi_set(key, value):
        if key != "enabled":
            raise NotImplementedError(f"wifi store has no key {key!r}")
        if value:
            wifi_info.enable_wifi()
        else:
            wifi_info.disable_wifi()

    ctx = _new_menu_context()

    def wifi_scan():
        """Scan once, cache the result, then open the catalog-driven network list."""
        log.info("[WiFi] Starting network scan...")
        networks = scan_wifi_networks(board, log)
        log.info(f"[WiFi] Scan complete, found {len(networks)} networks")
        scan_cache["networks"] = networks
        if not networks:
            _wifi_no_networks_splash()
            return None
        return signal_from(run_engine_menu("wifi.networks", ctx, _services.menu_manager))

    def wifi_connect(ssid):
        """Connect to the selected SSID, prompting for a password if it is secured."""
        net = next((n for n in scan_cache["networks"] if n["ssid"] == ssid), None)
        if net is None:
            return
        if net.get("security", "") != "":
            password = _get_wifi_password_from_board(ssid)
            if password is None:
                return
            connect_to_wifi(board, log, ssid, password)
        else:
            connect_to_wifi(board, log, ssid, None)
        return

    ctx.register_store("wifi", wifi_get, wifi_set)
    ctx.register_provider("wifi_status", _wifi_status_rows)
    ctx.register_provider("wifi_networks", lambda: wifi_network_rows(scan_cache["networks"]))
    ctx.register_value(
        "wifi_enable_state",
        lambda _node: t("common.enabled") if wifi_get("enabled") else t("common.disabled"),
    )
    ctx.register_action("wifi_scan", wifi_scan)
    ctx.register_action("wifi_connect", wifi_connect)
    return ctx


def _run_wifi_settings_menu():
    """Run the data-driven WiFi menu (status/scan/enable) via the shared engine.

    The WiFi rows -- the status readout, Scan, the enable toggle, and the scanned
    *network list* (with its per-network connect behavior) -- all live in the
    catalog (``wifi`` and ``wifi.networks`` containers). The only code-driven
    parts that remain are (1) the live-status *subscription* lifecycle wired here,
    which refreshes the open menu when the radio's connection state changes, and
    (2) the slow scan and the password keyboard, run inside the ``wifi_scan`` /
    ``wifi_connect`` actions. Invoked as the ``open_wifi`` action of the
    data-driven Connectivity menu.

    The status callback injects a non-break ``WIFI_REFRESH`` selection; the engine
    loop finds no row for it and redraws, rebuilding the rows from fresh status.
    """
    from universalchess.epaper import wifi_info
    from universalchess.menus.board_context import run_engine_menu

    def _on_wifi_status_change(status: dict):
        if _services.menu_manager.active_widget is not None:
            log.debug(
                f"[WiFi] Status changed, refreshing menu: connected={status.get('connected')}"
            )
            _services.menu_manager.cancel_selection("WIFI_REFRESH")

    wifi_info.subscribe(_on_wifi_status_change)
    try:
        # Default focus on Scan. The first row is the merged status/enable
        # control; focusing Scan avoids toggling the radio off on the first press.
        return run_engine_menu(
            "wifi", _build_wifi_context(), _services.menu_manager, initial_key="Scan"
        )
    finally:
        wifi_info.unsubscribe(_on_wifi_status_change)


def _bluetooth_status_rows():
    """Provide the single live Bluetooth status button for the data-driven menu.

    Built from the in-process :class:`BluetoothStatusState` snapshot (the board's
    single source of truth, also broadcast to the web) so the board and web show
    the same thing, re-read on each rebuild so the open menu stays live. The
    readout is ONE merged button (see
    :func:`universalchess.menus.bluetooth_status_view.bluetooth_status_menu_rows`)
    carrying the device identity (icon, host name, MAC), the live connection, and
    the advertising state ("Broadcasting" + the names apps should look for), with
    a failure/heal/off state folded into the same button rather than extra rows.

    That single button is also the enable/disable control: it carries the
    selectable ``bluetooth.enabled`` toggle node (vertical readout chrome), so
    selecting it flips the radio, placing the enable control in a predictable
    place. The row keys ``"Info"`` so the selected row maps back to that node.

    The device name comes from the launch args and the MAC from BlueZ, read the
    same way as the web Bluetooth card; everything else (connection,
    advertising, names, heal) comes from the snapshot so the readout has one
    source of truth.

    The patched-stack (non-stock bluetoothd) warning is not shown here; it lives
    in the web System Information card (see board.hardware_info).
    """
    from universalchess.connectivity import bluetooth as _bt_conn
    from universalchess.managers.bluetooth_status_state import (
        get_bluetooth_status_state,
    )
    from universalchess.menus.bluetooth_status_view import bluetooth_status_menu_rows
    from universalchess.menus.catalog.loader import get_catalog
    from universalchess.menus.engine import MenuRow

    device_name = _services.device_name if _services.device_name is not None else "DGT PEGASUS"
    address = _bt_conn.get_adapter_identity(log=log)["address"]
    snapshot = get_bluetooth_status_state().to_dict()
    toggle_node = get_catalog().get_node("bluetooth.enabled")
    # Radio state from the same check as the status bar and the toggle's store,
    # so the footer's checkbox and Enabled/Disabled label match both.
    enabled = connectivity_radio.bluetooth_enabled()

    rows = bluetooth_status_menu_rows(snapshot, device_name, address)
    return [
        MenuRow(
            key=row["key"],
            label=row["label"],
            icon=row["icon"],
            # The merged readout button is itself the enable/disable control.
            node=toggle_node,
            selectable=True,
            # Enable-state footer so the button reads as a toggle: a checkbox +
            # Enabled/Disabled drawn under the status readout.
            description=t("common.enabled") if enabled else t("common.disabled"),
            trailing_icon="checkbox_checked" if enabled else "checkbox_empty",
        )
        for row in rows
    ]


def _build_bluetooth_context():
    """Build the BoardMenuContext for the data-driven Bluetooth menu (``bluetooth``).

    The ``bluetooth`` store exposes the radio's enabled flag (the status bar's
    rfkill check); the
    ``bluetooth_status`` provider yields the live readout rows; the
    ``bluetooth_enable_state`` value supplies the toggle's Enabled/Disabled label.

    Paired-device management is now data-driven too: the ``bt_device`` store holds
    the selected device the detail container renders, the
    ``bluetooth_paired_devices`` provider fills the list, ``bt_device_status``
    labels the detail header, and the connect/disconnect/forget/remove actions
    perform the BlueZ side effects (with splash feedback) -- returning ``"BACK"``
    when the device is gone so the engine pops the detail back to the (re-queried)
    list. Connect's auth-failure path opens the ``bluetooth.device.stale`` confirm
    container; a removal there exits the detail to the list. Keyboard pairing
    stays imperative (a continuous discovery scan with on-board passkey display),
    exposed as the ``bluetooth_pair`` action.
    """
    from universalchess.connectivity import bluetooth as _bt_conn
    from universalchess.menus.bluetooth_menu import (
        _has_friendly_name,
        bluez_not_responding_rows,
        keyboard_rows,
        paired_device_rows,
        show_splash,
    )
    from universalchess.menus.board_context import run_engine_menu

    # The device the detail screen acts on, set when a list row is selected and
    # mutated in place as connect/disconnect change its state (the loop redraws,
    # so visibleWhen flips Connect<->Disconnect). ``pairing.removed`` lets the
    # auth-failure confirm tell the connect action to exit the detail to the list.
    device = {"address": None, "name": "", "connected": False}
    pairing = {"removed": False}

    def bt_get(key):
        if key == "enabled":
            return connectivity_radio.bluetooth_enabled()
        raise NotImplementedError(f"bluetooth store has no key {key!r}")

    def bt_set(key, value):
        if key != "enabled":
            raise NotImplementedError(f"bluetooth store has no key {key!r}")
        _bt_conn.set_enabled(bool(value), log)

    def bt_device_get(key):
        return device[key]

    def bt_device_set(key, value):
        device[key] = value

    def paired_provider():
        try:
            devices = _bluez_pairing_manager().list_paired_devices()
        except BluezUnavailableError as e:
            log.warning("[Bluetooth] Paired devices not listed: %s", e)
            return bluez_not_responding_rows()
        return paired_device_rows(devices)

    def device_select(address):
        """Open the detail screen for the chosen paired device.

        The list's non-selectable empty-state row is keyed ``__none__`` and never
        dispatches; a stale address that vanished between list builds is ignored.
        BlueZ not answering is said on screen and keeps the list open; the menu
        boundary's "Action failed" and traceback are for defects.
        """
        if address == "__none__":
            return None
        try:
            devices = _bluez_pairing_manager().list_paired_devices()
        except BluezUnavailableError as e:
            log.warning("[Bluetooth] Paired device %s not opened: %s", address, e)
            _services.menu_manager.show_error(t("bluetooth.not_responding"))
            return None
        chosen = next((d for d in devices if d["address"] == address), None)
        if chosen is None:
            return None
        device["address"] = chosen["address"]
        device["name"] = str(chosen.get("name") or chosen["address"])
        device["connected"] = bool(chosen.get("connected", False))
        return signal_from(run_engine_menu("bluetooth.device.detail", ctx, _services.menu_manager))

    def device_connect():
        mgr = _bluez_pairing_manager()
        address, name = device["address"], device["name"]
        show_splash(board, t("bluetooth.connecting_device", name=name[:14]))
        status_fn = getattr(mgr, "connect_device_status", None)
        status = (
            status_fn(address)
            if status_fn is not None
            else ("ok" if mgr.connect_device(address) else "failed")
        )
        if status == "ok":
            show_splash(board, t("common.connected"), hold_seconds=2.0)
            device["connected"] = True
            return None
        if status == "auth_failed":
            # The peer rejected the saved bond; ask whether to remove it. A
            # removal forgets the device, so exit the detail back to the list.
            pairing["removed"] = False
            run_engine_menu("bluetooth.device.stale", ctx, _services.menu_manager)
            if pairing["removed"]:
                return "BACK"
            device["connected"] = False
            return None
        show_splash(board, t("bluetooth.connect_failed"), hold_seconds=2.0)
        device["connected"] = False
        return None

    def device_disconnect():
        mgr = _bluez_pairing_manager()
        show_splash(board, t("bluetooth.disconnecting", name=device["name"][:14]))
        ok = mgr.disconnect_device(device["address"])
        show_splash(
            board,
            t("bluetooth.disconnected") if ok else t("bluetooth.disconnect_failed"),
            hold_seconds=2.0,
        )
        # A successful disconnect clears the link; a failure leaves it up.
        device["connected"] = not ok

    def device_forget():
        mgr = _bluez_pairing_manager()
        show_splash(board, t("bluetooth.forgetting", name=device["name"][:14]))
        ok = mgr.forget_device(device["address"])
        show_splash(
            board,
            t("bluetooth.forgotten") if ok else t("bluetooth.forget_failed"),
            hold_seconds=2.0,
        )
        return "BACK" if ok else None  # gone -> pop detail to the re-queried list

    def device_remove_pairing():
        mgr = _bluez_pairing_manager()
        show_splash(board, t("bluetooth.forgetting", name=device["name"][:14]))
        ok = mgr.forget_device(device["address"])
        show_splash(
            board,
            t("bluetooth.pairing_removed") if ok else t("bluetooth.forget_failed"),
            hold_seconds=2.0,
        )
        pairing["removed"] = ok
        return "BACK"  # exit the stale-pairing confirm

    # -- keyboard pairing (continuous discovery + on-board passkey) ----------
    # Like the WiFi scan, the imperative parts (a background discovery thread and
    # the refresh-on-found subscription) live here while the list screen is the
    # data-driven ``bluetooth.keyboards`` container. ``kbd`` carries the running
    # scan's handles to the provider and the pair action.
    kbd = {}

    def keyboards_provider():
        current = kbd.get("current_named")
        scanning = kbd.get("scanning")
        return keyboard_rows(current() if current else [], scanning() if scanning else False)

    def pair_select(address):
        """Pair the chosen keyboard, winding down discovery first.

        The provider's placeholder rows (``__scanning__``/``__none__``) are
        non-selectable and never reach here; a vanished address is ignored. An
        active inquiry keeps the controller busy and makes the pairing connect
        time out, so the scan is stopped and joined before pairing.
        """
        if address in ("__scanning__", "__none__"):
            return None
        current = kbd.get("current_named")
        selected = next(
            (d for d in (current() if current else []) if d["address"] == address),
            None,
        )
        if selected is None:
            return None
        stop = kbd.get("stop_scan")
        thread = kbd.get("scan_thread")
        if stop is not None:
            stop.set()
        if thread is not None:
            thread.join(timeout=6.0)
        show_splash(board, t("bluetooth.pairing", name=selected["name"][:14]))
        ok = _pair_keyboard_board_initiated(address)
        show_splash(
            board,
            t("bluetooth.keyboard_paired") if ok else t("bluetooth.pairing_failed"),
            hold_seconds=2.0,
        )
        return "BACK"

    def pair_keyboard_flow():
        """Start continuous keyboard discovery, then run the data-driven list.

        Discovery runs for the lifetime of the screen (real keyboards answer a
        BR/EDR inquiry on their own schedule; some advertise only intermittently),
        repopulating the list as keyboards arrive. Only friendly-named devices are
        surfaced -- a keyboard often appears mid-discovery with an address-only
        name before BlueZ resolves it. Each discovery (and scan end) cancels the
        open selection so the engine redraws the list from fresh results, the same
        mechanism the live WiFi/Bluetooth-status menus use.
        """
        mgr = _bluez_pairing_manager()
        found = {}
        found_lock = threading.Lock()
        stop_scan = threading.Event()
        scan_ended = threading.Event()

        def current_named():
            with found_lock:
                return [d for d in found.values() if _has_friendly_name(d)]

        def on_found(dev):
            address = dev.get("address")
            if not address or not _has_friendly_name(dev):
                return
            with found_lock:
                existing = found.get(address)
                if existing is not None:
                    if existing.get("name") == dev.get("name"):
                        return
                    existing.update(dev)
                else:
                    found[address] = dev
            if not stop_scan.is_set() and _services.menu_manager is not None:
                _services.menu_manager.cancel_selection("BT_KBD_REFRESH")

        def run_scan():
            try:
                mgr.discover_keyboards_stream(on_found, stop_scan)
            except Exception:
                # Thread boundary: the menu waits on scan_ended either way.
                log.exception("[BTKeyboard] keyboard discovery failed")
            finally:
                scan_ended.set()
                if not stop_scan.is_set() and _services.menu_manager is not None:
                    _services.menu_manager.cancel_selection("BT_KBD_REFRESH")

        scan_thread = threading.Thread(target=run_scan, daemon=True)
        kbd["current_named"] = current_named
        kbd["scanning"] = lambda: not scan_ended.is_set()
        kbd["stop_scan"] = stop_scan
        kbd["scan_thread"] = scan_thread
        log.info("[BTKeyboard] starting continuous keyboard discovery...")
        scan_thread.start()
        try:
            return signal_from(run_engine_menu("bluetooth.keyboards", ctx, _services.menu_manager))
        finally:
            stop_scan.set()
            scan_thread.join(timeout=6.0)

    ctx = _new_menu_context()
    ctx.register_store("bluetooth", bt_get, bt_set)
    ctx.register_store("bt_device", bt_device_get, bt_device_set)
    ctx.register_provider("bluetooth_status", _bluetooth_status_rows)
    ctx.register_provider("bluetooth_paired_devices", paired_provider)
    ctx.register_provider("bluetooth_keyboards", keyboards_provider)
    ctx.register_value(
        "bluetooth_enable_state",
        lambda _node: t("common.enabled") if bt_get("enabled") else t("common.disabled"),
    )
    ctx.register_value(
        "bt_device_status",
        lambda _node: (
            f"{device['name'][:18]}\n"
            + (t("common.connected") if device["connected"] else t("common.not_connected"))
        ),
    )
    ctx.register_action("bluetooth_device_select", device_select)
    ctx.register_action("bluetooth_connect", device_connect)
    ctx.register_action("bluetooth_disconnect", device_disconnect)
    ctx.register_action("bluetooth_forget", device_forget)
    ctx.register_action("bluetooth_remove_pairing", device_remove_pairing)
    ctx.register_action("cancel", lambda: "BACK")
    ctx.register_action("bluetooth_pair_select", pair_select)
    ctx.register_action("bluetooth_pair", pair_keyboard_flow)
    return ctx


def _run_bluetooth_settings_menu():
    """Run the data-driven Bluetooth menu (status/enable/devices/pair).

    The status readout, advertised names, the connected-emulator detail, the
    advertising-failure row, and the enable toggle all live in the catalog
    (``bluetooth`` container) and are filled by the ``bluetooth_status`` provider
    from the live engine. The only code-driven parts are (1) the engine
    *subscription* wired here, which refreshes the open menu the instant a
    device/client connects or disconnects or advertising changes, and (2) the
    Devices/Pair imperative sub-flows run by their actions. Invoked as the
    ``open_bluetooth`` action of the data-driven Connectivity menu.

    The observer injects a non-break ``BT_REFRESH`` selection; the engine loop
    finds no row for it and redraws, rebuilding the rows from fresh status.
    """
    from universalchess.managers.bluetooth_status_state import (
        get_bluetooth_status_state,
    )
    from universalchess.menus.board_context import run_engine_menu

    state = get_bluetooth_status_state()

    def _on_bt_status_change():
        if _services.menu_manager.active_widget is not None:
            _services.menu_manager.cancel_selection("BT_REFRESH")

    state.add_observer(_on_bt_status_change)
    try:
        # Default focus on Devices. The first row is the merged status/enable
        # control; focusing Devices avoids toggling the radio off on the first
        # press. Focus by key (not a fixed index) so it stays correct if the
        # readout layout changes.
        return run_engine_menu(
            "bluetooth",
            _build_bluetooth_context(),
            _services.menu_manager,
            initial_key="ManageDevices",
        )
    finally:
        state.remove_observer(_on_bt_status_change)


def _run_chromecast_menu():
    """Run the (imperative) Chromecast menu; return break/None.

    Invoked as the ``open_chromecast`` action of the data-driven Connectivity
    menu.
    """
    from universalchess.services import get_chromecast_service

    return handle_chromecast_menu(
        show_menu=_show_menu,
        board=board,
        log=log,
        get_chromecast_service=get_chromecast_service,
    )


def _build_connectivity_context():
    """Build the BoardMenuContext for the data-driven Connectivity menu.

    Connectivity routes WiFi / Bluetooth / Chromecast into still-imperative
    sub-flows (each forwarding any break result through ``_signal_from``) and
    exposes USB Gadget as a ``select`` bound to ``system.usb_gadget_mode``.

    The ``hardware`` store gates the WiFi and Bluetooth rows (their
    ``visibleWhen``): a plain Pi Zero has no wireless die, so those rows would
    open menus whose every control is inert. USB Gadget and Chromecast are not
    gated -- the board still reaches the network over the USB Ethernet gadget.
    """
    from universalchess.services import usb_gadget_service

    def hardware_get(key):
        # Re-read per render rather than caching: a USB Wi-Fi/Bluetooth dongle can
        # be attached while the board runs, and the probe is two directory scans.
        capability = get_wireless_capability()
        if key == "has_wifi":
            return capability.has_wifi
        if key == "has_bluetooth":
            return capability.has_bluetooth
        raise KeyError(f"unknown hardware store key: {key!r}")

    def hardware_set(key, value):
        raise NotImplementedError(f"hardware store is read-only (key={key!r})")

    def system_get(key):
        if key == "usb_gadget_mode":
            return usb_gadget_service.get_status().desired
        raise KeyError(f"unknown system store key: {key!r}")

    def system_set(key, value):
        if key == "usb_gadget_mode":
            try:
                applied = usb_gadget_service.set_mode(str(value))
                log.info(f"[Settings] USB gadget mode set to {value} (applied={applied})")
            except ValueError:
                log.warning(f"[Settings] Rejected invalid USB gadget mode: {value!r}")
            return
        raise NotImplementedError(f"unknown system store key: {key!r}")

    ctx = _new_menu_context()
    ctx.register_store("hardware", hardware_get, hardware_set)
    ctx.register_store("system", system_get, system_set)
    ctx.register_action("open_wifi", lambda: signal_from(_run_wifi_settings_menu()))
    ctx.register_action("open_bluetooth", lambda: signal_from(_run_bluetooth_settings_menu()))
    ctx.register_action("open_chromecast", lambda: signal_from(_run_chromecast_menu()))
    return ctx


def _handle_connectivity_menu():
    """Run the data-driven Connectivity menu (WiFi, Bluetooth, USB Gadget, Chromecast).

    Driven by the shared engine over the ``connectivity`` catalog container; the
    board adapter supplies the open_* actions and the system store for USB Gadget.
    """
    from universalchess.menus.board_context import run_engine_menu

    return run_engine_menu("connectivity", _build_connectivity_context(), _services.menu_manager)


# =============================================================================
# Lichess Online Play
# =============================================================================


def _handle_lichess_menu():
    """Handle Lichess submenu - delegates to service."""
    from universalchess.players.lichess.lobby import (
        handle_lichess_menu,
        lichess_connection_for_account,
    )
    from universalchess.players.lichess.match import lichess_account_id

    return handle_lichess_menu(
        get_lichess_connection_fn=lambda: lichess_connection_for_account(
            lichess_account_id(_get_settings()), log
        ),
        menu_manager=_services.menu_manager,
        start_lichess_game_fn=_start_lichess_game,
        handle_accounts_menu_fn=_handle_accounts_menu,
        log=log,
        list_account_choices_fn=_lichess_play_account_choices,
        bind_account_fn=_bind_lichess_play_account,
        rated_fn=lambda: bool(_get_settings().game.lichess_rated),
        set_rated_fn=lambda rated: _save_game_setting("lichess_rated", rated),
        clock_fn=lambda: str(_get_settings().game.lichess_clock or ""),
        set_clock_fn=lambda clock: _save_game_setting("lichess_clock", clock),
        color_fn=lambda: str(_get_settings().game.lichess_color or ""),
        set_color_fn=lambda color: _save_game_setting("lichess_color", color),
        player1_color_fn=lambda: str(_get_settings().player1.color or "white"),
        cursor_memory=_get_menu_context(),
    )


def _lichess_play_account_choices():
    """Account picker rows for the lobby's Account row."""
    from universalchess.players.lichess.accounts import lichess_play_account_choices

    return lichess_play_account_choices(_get_settings())


def _bind_lichess_play_account(account_id: str) -> None:
    """Persist the lobby's account pick.

    Stored with the game settings rather than on a Players slot, which is where
    it used to go: with neither slot set to Lichess there was no slot to write
    to, so the pick was dropped and everything -- the lobby lists and the seek
    alike -- carried on as the default credential.
    """
    _save_game_setting("lichess_account", account_id)


def _start_lichess_game(lichess_config) -> bool:
    """Stash a Lichess join so Settings can start the game after menus unwind.

    Seek color, clock, and rated come from Players settings and the lobby Clock,
    Color, and Rated rows; this only carries the lobby's join ids (ongoing game or
    challenge). Starting here left the Players menu loop alive: it redrew
    player rows over the board (analysis still painted below). The lobby
    returns START_GAME; Settings calls ``_start_game_mode`` once the nested
    menus have exited.
    """
    _pending.lichess_join.request(
        {
            "mode": lichess_config.mode,
            "game_id": getattr(lichess_config, "game_id", "") or "",
            "challenge_id": getattr(lichess_config, "challenge_id", "") or "",
            "challenge_direction": getattr(lichess_config, "challenge_direction", "in") or "in",
        }
    )
    return True


def _capture_account_field(field: dict):
    """Prompt for one Add-Account field via the on-screen keyboard.

    Returns the entered string, or None if the user cancelled (BACK), which the
    add flow treats as abandoning the whole account so a partial one is never
    saved. Registers the keyboard as the active widget so board keys reach it,
    mirroring the token/password entry paths, and always clears it afterwards.
    """
    title = field.get("label") or field.get("key") or "Value"
    board.display_manager.clear_widgets(addStatusBar=False)
    keyboard = KeyboardWidget(board.display_manager.update, title=title, max_length=64)
    _set_active_keyboard_widget(keyboard)
    wait_for_render(board.display_manager.add_widget(keyboard), 5.0, "Keyboard widget")
    try:
        return keyboard.wait_for_input(timeout=300.0)
    finally:
        _clear_active_keyboard_widget()


def _handle_accounts_menu():
    """Handle the multi-account Accounts menu for online service credentials.

    Lists every saved account (type + resolved identity + masked secret) plus an
    "Add Account" row. Add picks an account type from the catalog's
    ``accountTypes`` definition, collects that type's fields via the on-screen
    keyboard, and saves the account (authenticating to resolve/uniquely key it).
    Selecting an account offers a confirm-gated Delete. Identity is persisted per
    account, so painting the list needs no network call.
    """
    from universalchess.menus.accounts_menu import choose_account_type
    from universalchess.menus.catalog import get_catalog
    from universalchess.players.lichess.accounts import (
        add_lichess_credential,
        host_id_of,
        label_of,
        list_lichess_credentials,
    )
    from universalchess.players.lichess.hosts import LICHESS_HOSTS, get_host
    from universalchess.players.lichess.lobby import resolve_lichess_identity, show_lichess_error
    from universalchess.services import account_store

    catalog = get_catalog()

    account_store.ensure_lichess_migrated(
        resolver=lambda fields: resolve_lichess_identity(
            fields.get("api_token", ""), log, host_id=fields.get("host") or ""
        )
    )

    def _list_views():
        views = []
        for account in list_lichess_credentials():
            host = get_host(host_id_of(account))
            masked = mask_token(account.get("api_token"))
            views.append(
                AccountView(
                    type_id=account.type,
                    account_id=account.id,
                    identity=label_of(account),
                    type_label=host.label,
                    masked_secret=masked,
                    icon="lichess",
                )
            )
        return views

    def _type_choices():
        return [
            (
                definition["id"],
                definition.get("label", definition["id"]),
                definition.get("icon", "account"),
            )
            for definition in catalog.account_types()
        ]

    def _add(type_id: str):
        if type_id != "lichess" or not catalog.has_account_type(type_id):
            return
        definition = catalog.account_type(type_id)
        host_id = choose_account_type(
            _services.menu_manager,
            [(host.id, host.label, "lichess") for host in LICHESS_HOSTS],
        )
        if not host_id:
            return

        def _submit(values):
            values = {**values, "host": host_id}
            result = add_lichess_credential(
                values,
                resolver=lambda fields: resolve_lichess_identity(
                    fields.get("api_token", ""),
                    log,
                    host_id=fields.get("host") or host_id,
                ),
            )
            if result.error is None:
                log.info("[Accounts] Added Lichess account '%s'", result.account.id)
                board.beep(board.SOUND_GENERAL)
                return True, ""
            return False, result.message or t("accounts.could_not_add")

        run_add_account_flow(
            definition["fields"],
            capture_field=_capture_account_field,
            submit=_submit,
            notify=lambda message: show_lichess_error(_services.menu_manager, "Account", message),
        )

    def _delete(type_id: str, account_id: str):
        if account_store.delete_account(type_id, account_id):
            log.info("[Accounts] Deleted %s account '%s'", type_id, account_id)
            board.beep(board.SOUND_GENERAL)

    return handle_accounts_menu(
        menu_manager=_services.menu_manager,
        list_accounts=_list_views,
        account_type_choices=_type_choices,
        add_account_fn=_add,
        delete_account_fn=_delete,
        cursor_memory=_get_menu_context(),
    )


def _shutdown(message: str, reboot: bool = False):
    """Shutdown (or reboot) the system from a menu selection.

    The shutdown splash is shown by cleanup_and_exit(), so every shutdown path
    (menu, long-press PLAY, inactivity timeout) gives consistent on-screen
    feedback from a single place.

    Args:
        message: Menu label that triggered the shutdown (logged as the reason).
        reboot: If True, reboot instead of shutdown.

    """
    reason = f"User selected '{message}' from menu"
    cleanup_and_exit(reason=reason, system_shutdown=True, reboot=reboot)


def _run_centaur_binary(cmd, *, cwd, env=None):
    """Run the original Centaur executable, capturing its output for diagnosis.

    Centaur is a long-running foreground process, so ``subprocess`` PIPE capture
    would deadlock once it writes past the pipe buffer. Its stdout+stderr are
    therefore redirected (merged) to a dedicated append-only ``centaur.log``
    beside the event log, which captures the full output in order without that
    risk. Previously the launch used ``subprocess.run(..., check=False)`` with
    inherited stdio and discarded the result, so a crash of the handed-over
    software left no trace and no exit status.

    The exit is always classified (see ``classify_centaur_exit``): an expected
    termination (the return/exit chord) is logged at info, while a crash or other
    non-zero exit is logged at error and emitted to the Event Log so it is
    visible in Settings. Returns the process exit code, or ``-1`` if the launch
    itself failed.
    """
    import datetime
    import subprocess  # nosec B404 - fixed centaur command, no shell, no user input

    from universalchess.services.event_log import centaur_log_path, log_event
    from universalchess.services.power import classify_centaur_exit

    centaur_log = centaur_log_path()
    log.info("[centaur] launching %s (cwd=%s); output -> %s", cmd, cwd, centaur_log)
    try:
        centaur_log.parent.mkdir(parents=True, exist_ok=True)
        started = datetime.datetime.now(datetime.UTC).isoformat()
        with open(centaur_log, "ab") as out:
            out.write(f"\n===== centaur launch {started} cmd={cmd} =====\n".encode())
            out.flush()
            # stderr merged into stdout so one stream holds the full log in order;
            # a file (not PIPE) avoids the buffer-fill deadlock on this
            # long-running process. check=False: the exit is classified below.
            result = subprocess.run(  # noqa: S603  # nosec B603 - fixed centaur argv, no shell, no user input
                cmd, cwd=cwd, env=env, stdout=out, stderr=subprocess.STDOUT, check=False
            )
    except OSError as exc:
        log.warning("[centaur] failed to launch %s: %s", cmd, exc)
        log_event("centaur", f"Original Centaur failed to launch: {exc}", level="error")
        return -1
    except Exception as exc:
        # Boundary: in direct mode a raise skips the restart and leaves the board dead.
        log.exception("[centaur] failed to launch %s", cmd)
        log_event("centaur", f"Original Centaur failed to launch: {exc}", level="error")
        return -1

    log_text = ""
    try:
        raw = centaur_log.read_text(encoding="utf-8", errors="replace")
        mark = f"===== centaur launch {started}"
        idx = raw.rfind(mark)
        log_text = raw[idx:] if idx >= 0 else raw[-8192:]
    except OSError:
        log_text = ""
    level, message = classify_centaur_exit(result.returncode, log_text=log_text)
    if level == "error":
        log.error("[centaur] %s (code %d); see %s", message, result.returncode, centaur_log)
        log_event("centaur", f"{message}. See centaur.log for details.", level="error")
    else:
        log.info("[centaur] %s (code %d)", message, result.returncode)
    return result.returncode


def _stop_original_centaur() -> None:
    """Terminate the running Original Centaur through the pinned root helper.

    The helper runs as root, so it also ends direct mode's root Centaur. It
    skips the DGT software's save, so it is the fallback of the native exit.
    """
    import subprocess  # nosec B404

    from universalchess.services.power import CENTAUR_STOP_CMD

    log.info("[centaur] terminating centaur")
    subprocess.run(CENTAUR_STOP_CMD, check=False)  # noqa: S603  # nosec B603 - pinned helper argv, no shell, no user input


def _configured_centaur_engine() -> "ProxyConfig":
    """Return the Original Centaur card's engine config, as the engine proxy reads it."""
    from universalchess.board.settings import Settings
    from universalchess.services.centaur_engine_proxy.config import load_proxy_config

    return load_proxy_config(Settings.read)


def _start_engine_failure_monitor() -> "EngineFailureMonitor":
    """Register a new session's EngineFailureMonitor and return it.

    The engine is named from the board's own setting, never from the proxy's
    report.
    """
    from universalchess.managers.engine_manager import engine_display_name
    from universalchess.services.centaur_engine_proxy.failure import EngineFailureMonitor
    from universalchess.services.event_log import log_event

    monitor = EngineFailureMonitor(
        engine_display_name(_configured_centaur_engine().engine_name),
        stop_centaur_fn=_stop_original_centaur,
        log_event_fn=log_event,
    )
    _centaur_engine_failure.set(monitor)
    return monitor


def _centaur_exit_splash_text(monitor: "EngineFailureMonitor") -> str:
    """Return what the panel says once Centaur has exited, as Universal Chess restarts."""
    if monitor.failed:
        return t("splash.centaur_engine_failed", engine=monitor.engine_display_name)
    return t("splash.returning")


def _hold_launch_refusal_splash(message: str, description: str) -> None:
    """Show why Original Centaur was not launched, long enough to be read.

    Nothing has been torn down, so the menu returns when the caller does.
    """
    board.display_manager.clear_widgets(addStatusBar=False)
    promise = board.display_manager.add_widget(
        SplashScreen(
            board.display_manager.update,
            message=message,
            leave_room_for_status_bar=False,
        )
    )
    wait_for_render(promise, 10.0, description)
    time.sleep(LAUNCH_REFUSAL_SPLASH_SECONDS)


def _run_centaur() -> None:
    """Launch the original DGT Centaur software.

    This hands over control to the Centaur software and exits. Returns only
    when the Centaur executable is missing.
    """
    # Show loading screen (full screen, no status bar)
    board.display_manager.clear_widgets(addStatusBar=False)
    promise = board.display_manager.add_widget(
        SplashScreen(
            board.display_manager.update,
            message=t("splash.loading"),
            leave_room_for_status_bar=False,
        )
    )
    wait_for_render(promise, 10.0, "Loading splash")

    # Pause events and cleanup
    board.pauseEvents()
    board.cleanup(leds_off=True)
    time.sleep(1)

    # subprocess launches Centaur and stops this service below without a shell;
    # the launch goes through the pinned helper (NOPASSWD on that one path).
    import subprocess  # nosec B404

    from universalchess.services.power import (
        CENTAUR_DIRECT_LAUNCH_CMD,
        perform_centaur_handoff,
        return_to_universal_chess,
    )

    centaur_dir = os.path.dirname(CENTAUR_SOFTWARE)

    def _launch_centaur(software_path: str) -> None:
        # 0o755 is the conventional mode for an executable program (not data);
        # the helper also ensures the bit as root if this is denied.
        try:
            os.chmod(software_path, 0o755)  # noqa: S103  # nosec B103  # nosemgrep: python.lang.security.audit.insecure-file-permissions.insecure-file-permissions
        except OSError as e:
            log.warning(f"Could not set execute permissions on centaur: {e}")
        # The helper cds to the binary's directory and execs it as root. Output
        # is captured to centaur.log and the exit is classified/logged by
        # _run_centaur_binary (a crash is no longer silent). sudo -n so a missing
        # grant fails immediately rather than prompting for a password this
        # service has no terminal to answer.
        _run_centaur_binary(CENTAUR_DIRECT_LAUNCH_CMD, cwd=centaur_dir)

    def _return_to_universal() -> None:
        # Take the panel back before drawing: unlike translate mode, direct mode
        # released the hardware to centaur, so SPI and the GPIO lines are closed
        # and the scheduler is stopped. Then say the exit was registered, before
        # the restart is asked for -- it kills this process, so a splash after it
        # would never render, and the panel would otherwise sit on centaur's last
        # frame for the settle plus a full service start, which reads as a crash.
        # Reacquiring only arms a re-init and starts the scheduler thread; SPI and
        # the GPIO lines reopen on its first refresh. The splash is cosmetic while
        # the restart below is not: letting a failure escape would skip
        # return_to_universal_chess and leave the unit stopped with a dead board
        # -- the exact outcome that call exists to avoid.
        try:
            board.display_manager.reacquire_hardware()
        except Exception:
            # Boundary: the restart below must run whatever went wrong here.
            log.exception("Could not reacquire the panel after centaur exited")
        show_fullscreen_splash(board.display_manager, _centaur_exit_splash_text(engine_failure))

        # Centaur has exited; restart this service so Universal Chess comes back
        # (a plain `stop` would leave the board dead -- see return_to_universal_chess).
        return_to_universal_chess(
            run_fn=lambda cmd: subprocess.run(cmd, check=False),  # noqa: S603  # nosec B603 - fixed restart argv, no shell, no user input
            exit_fn=sys.exit,
        )

    # The handoff releases the e-paper (SPI fd + GPIO lines) BEFORE launching
    # centaur so the two processes do not contend for the panel. board.cleanup()
    # above released only the serial port.
    engine_failure = _start_engine_failure_monitor()
    try:
        launched = perform_centaur_handoff(
            display_manager=board.display_manager,
            software_path=CENTAUR_SOFTWARE,
            launch_fn=_launch_centaur,
            on_centaur_exit_fn=_return_to_universal,
        )
    finally:
        _centaur_engine_failure.set(None)
    if not launched:
        log.error(f"Centaur executable not found at {CENTAUR_SOFTWARE}")
        return

    # Unreachable in practice: _return_to_universal restarts the service (killing
    # this process) or exits non-zero. Kept as a defensive terminal exit.
    sys.exit()


def _run_centaur_translate() -> None:
    """Launch original DGT Centaur in "translate" mode (display routed via UC).

    Unlike :func:`_run_centaur` (direct mode, which releases the panel so centaur
    drives it natively), translate mode keeps UC's renderer alive and owning the
    panel. centaur runs under the LD_PRELOAD shim, which virtualizes its panel:
    it never touches the real SPI/GPIO and instead streams its DC-tagged SPI
    bytes to UC's gateway, which decodes them and re-renders each frame through
    UC's driver stack onto whatever panel is fitted. This is what lets a
    UC8151D-speaking centaur display correctly on, e.g., an SSD1680 panel.

    Two constraints are load-bearing and were verified on hardware:
    - The serial board is released (``board.cleanup``) so centaur owns it, but
      the e-paper is NOT released -- UC keeps rendering it.
    - centaur is launched WITHOUT sudo. As root, ``RPi.GPIO`` maps ``/dev/mem``
      (which the shim does not intercept) instead of ``/dev/gpiomem`` (which it
      does), so DC tracking -- and thus command/data tagging -- would be dead.
      The service already runs as ``pi``, so a plain launch keeps it non-root.
    """
    from universalchess.services.centaur_display.shim_builder import (
        ShimBuildError,
        ensure_display_shim,
    )

    # Translate mode LD_PRELOADs the display shim into centaur. The shim is a
    # natively-compiled .so that is never shipped as a binary (it must match
    # centaur's 32-bit ARM ABI), so build it from the shipped source if it is
    # missing or stale. Do this BEFORE any teardown so a failure leaves UC fully
    # intact. If it fails we must NOT launch: an un-shimmed centaur silently
    # drives the real panel (no interception) -- the exact failure this path
    # exists to prevent -- so fail loudly and stay in Universal Chess.
    try:
        ensure_display_shim()
    except ShimBuildError as e:
        log.warning("Centaur display shim unavailable; aborting translate launch: %s", e)
        _hold_launch_refusal_splash(t("splash.shim_build_failed"), "Shim build failure splash")
        return

    # This splash names the held-BACK exit gesture, and it is the only chance to:
    # once centaur paints, the panel is its own and UC cannot address the user
    # again until it exits. Only translate mode may say it -- the serial tap below
    # is what watches for the hold -- which is why direct mode keeps the plain
    # loading text instead of advertising an exit nothing would act on.
    board.display_manager.clear_widgets(addStatusBar=False)
    promise = board.display_manager.add_widget(
        SplashScreen(
            board.display_manager.update,
            message=t("splash.centaur_hold_back"),
            leave_room_for_status_bar=False,
        )
    )
    wait_for_render(promise, 10.0, "Loading splash")

    # Release the serial board (centaur takes it) but keep the e-paper alive.
    board.pauseEvents()
    board.cleanup(leds_off=True)
    time.sleep(1)

    import subprocess  # nosec B404

    from universalchess import paths
    from universalchess.paths import CENTAUR_DISPLAY_SHIM
    from universalchess.services.centaur_display import (
        DEFAULT_SOCKET_PATH,
        CentaurDisplayGateway,
        ThreadedGatewayServer,
        render_and_signal,
    )
    from universalchess.services.centaur_serial import (
        SERIAL_HOLD_TIMEOUT_SECONDS,
        NativeExitSequencer,
        PieceInHandTracker,
        SerialTap,
        ThreadedSerialTap,
    )
    from universalchess.services.power import (
        perform_centaur_translate_handoff,
        return_to_universal_chess,
    )

    centaur_dir = os.path.dirname(CENTAUR_SOFTWARE)
    # Hold board->Centaur serial until the first translated frame. The T5D
    # driver calls image.tobytes() on a None framebuffer if a battery event
    # arrives before the first paint; the shim makes that paint slower than
    # native serial, so the race wins intermittently in translate mode.
    first_frame = threading.Event()
    gateway = CentaurDisplayGateway(
        render_fn=render_and_signal(board.display_manager.display_frame, first_frame)
    )
    server = ThreadedGatewayServer(gateway, socket_path=DEFAULT_SOCKET_PATH)

    # Serial tap: a transparent PTY man-in-the-middle on the board port so UC can
    # observe lift/place and key events while centaur drives the board, and so a
    # held BACK returns control to UC. The tap must swap the EXACT node centaur
    # opens (verified by strace): /dev/ttyS0 on the Zero/Zero2W, matching the
    # reference proxy tools/dev-tools/proxies/centaur.py. It must NOT be tapped on
    # /dev/serial0 -- centaur never opens serial0, so tapping it left centaur on
    # the real UART while the tap also held it, starving centaur until it hung.
    # The node is fixed (relay.TAP_DEVICE) because the root helper permits no other.

    # Terminating centaur unblocks the blocking launch_fn, which runs the normal
    # teardown (restore port, stop gateway) and then restarts the UC service
    # (return_to_universal_chess) so Universal Chess comes back.
    # The held-BACK and web returns: press Play/Pause for Centaur so it saves
    # and exits by itself, falling back to the plain stop when it cannot.
    native_exit = NativeExitSequencer(
        running_marker_exists=lambda: os.path.exists(paths.CENTAUR_RUNNING_MARKER),
        stop_centaur_fn=_stop_original_centaur,
    )

    # Piece-in-hand overlay (display-only) is gated behind a flag: it re-broadcasts
    # a lightweight pending-move overlay from this process, whereas the
    # authoritative position/PGN comes from the UCI proxy in a separate process.
    # It is left off by default until relay latency is validated on hardware (the
    # plan's Phase 1), then can be enabled with UC_CENTAUR_SERIAL_WEB_FEEDBACK=1.
    def _publish_pending(pending: str | None) -> None:
        import chess

        from universalchess.paths import get_current_fen
        from universalchess.services.game_broadcast import (
            broadcast_game_state,
            set_pending_move,
        )

        set_pending_move(pending)
        fen = get_current_fen()
        probe = chess.Board(fen)
        broadcast_game_state(
            fen=fen,
            turn="w" if probe.turn == chess.WHITE else "b",
            move_number=probe.fullmove_number,
            pending_move=pending,
        )

    piece_tracker = (
        PieceInHandTracker(_publish_pending)
        if os.environ.get("UC_CENTAUR_SERIAL_WEB_FEEDBACK") == "1"
        else None
    )

    def _on_serial_event(event: object) -> None:
        if piece_tracker is not None:
            piece_tracker.observe(event)

    serial_tap = ThreadedSerialTap(
        SerialTap(),
        on_event=_on_serial_event if piece_tracker is not None else None,
        native_exit=native_exit,
        release_event=first_frame,
        release_timeout_seconds=SERIAL_HOLD_TIMEOUT_SECONDS,
    )

    def _start_serial() -> None:
        # Best-effort: the tap is an enhancement, not required for translate mode.
        # A failure restores the port (ThreadedSerialTap.start guarantees it) and
        # is logged; centaur still runs on the real port. Only a running tap can
        # press PLAY, so only then does a web return go to native_exit.
        try:
            serial_tap.start()
        except Exception:
            log.exception("[centaur-serial] tap failed to start; continuing without it")
            return
        _centaur_return_handler.set(native_exit.request)

    def _stop_serial() -> None:
        _centaur_return_handler.set(_stop_original_centaur)
        try:
            serial_tap.stop()
        except Exception:
            # Runs in the handoff's finally, where an exception would replace the
            # handoff's own result or error.
            log.exception("[centaur-serial] tap stop error")

    def _start_gateway() -> None:
        # Clear UC's widgets so only centaur's frames render, then start serving.
        board.display_manager.clear_widgets(addStatusBar=False)
        server.start()

    def _launch_centaur(software_path: str) -> None:
        try:
            os.chmod(software_path, 0o755)  # noqa: S103  # nosec B103  # nosemgrep: python.lang.security.audit.insecure-file-permissions.insecure-file-permissions
        except OSError as e:
            log.warning(f"Could not set execute permissions on centaur: {e}")
        # Launch as the current (pi) user -- NOT via sudo -- so RPi.GPIO uses
        # /dev/gpiomem (intercepted by the shim). LD_PRELOAD injects the shim;
        # the socket env tells it where to forward frames.
        env = dict(os.environ)
        env["LD_PRELOAD"] = CENTAUR_DISPLAY_SHIM
        env["UC_CENTAUR_DISPLAY_SOCK"] = DEFAULT_SOCKET_PATH
        env["UC_CENTAUR_BUSY_IDLE_HIGH"] = "1"
        # Output captured to centaur.log; exit classified/logged (see
        # _run_centaur_binary) so a shimmed-centaur crash is recorded, not lost.
        _run_centaur_binary(["./centaur"], cwd=centaur_dir, env=env)

    # Until the tap runs, and after it stops, a web return can only stop centaur.
    _centaur_return_handler.set(_stop_original_centaur)
    engine_failure = _start_engine_failure_monitor()
    try:
        launched = perform_centaur_translate_handoff(
            software_path=CENTAUR_SOFTWARE,
            start_gateway_fn=_start_gateway,
            launch_fn=_launch_centaur,
            stop_gateway_fn=server.stop,
            start_serial_fn=_start_serial,
            stop_serial_fn=_stop_serial,
        )
    finally:
        _centaur_return_handler.set(None)
        _centaur_engine_failure.set(None)
    if not launched:
        log.error(f"Centaur executable not found at {CENTAUR_SOFTWARE}")
        return

    # Say on the panel that the exit was registered, before the restart is asked
    # for -- it kills this process, so a splash after it would never render.
    # Coming back takes the settle pause plus a full service start, and the panel
    # would otherwise hold centaur's last frame throughout, which reads as the
    # board having crashed. Translate mode still owns the panel here (it never
    # released it), and e-ink holds the image with no power, so this stays up
    # across the restart until UC's own startup splash replaces it.
    show_fullscreen_splash(board.display_manager, _centaur_exit_splash_text(engine_failure))

    # centaur has exited; restart this service so Universal Chess comes back (a
    # plain `stop` would leave the board dead -- see return_to_universal_chess).
    return_to_universal_chess(
        run_fn=lambda cmd: subprocess.run(cmd, check=False),  # noqa: S603  # nosec B603 - fixed restart argv, no shell, no user input
        exit_fn=sys.exit,
    )


def _refuse_launch_if_engine_missing() -> bool:
    """Refuse the launch when Original Centaur's engine does not resolve.

    Returns True when the launch was refused. Runs before any teardown, with
    the engine proxy's own resolution: Centaur starts its engine before
    painting and waits forever when it cannot, so a launch without one would
    leave the launch splash up with Universal Chess stopped. A refusal names
    the engine on the panel and in the Event Log.
    """
    from universalchess.managers.engine_manager import engine_display_name
    from universalchess.services.centaur_engine_proxy.config import resolve_engine_command
    from universalchess.services.centaur_engine_proxy.failure import engine_missing_event
    from universalchess.services.event_log import log_event

    config = _configured_centaur_engine()
    if resolve_engine_command(config) is not None:
        return False
    engine = engine_display_name(config.engine_name)
    message = engine_missing_event(engine)
    log.warning("[centaur] %s", message)
    log_event("centaur", message, level="warning")
    _hold_launch_refusal_splash(
        t("splash.centaur_engine_missing", engine=engine), "Missing engine splash"
    )
    return True


def _launch_original_centaur() -> None:
    """Launch the original Centaur software in the user-selected mode.

    Both the on-board "Original Centaur" menu action and the web action funnel
    through here so they behave identically. The mode is the ``[centaur]
    direct_mode`` setting (exposed as the System card's "Direct Mode" toggle):

    - default / unchecked -> translate mode (:func:`_run_centaur_translate`):
      centaur runs under the display shim and UC re-renders its frames onto
      whatever panel is fitted, so it works regardless of the panel centaur
      expects.
    - checked -> direct mode (:func:`_run_centaur`): UC releases the panel and
      centaur drives it natively (only correct when the fitted panel matches the
      controller centaur's build speaks).

    Both modes stop Universal Chess once centaur exits.
    """
    from universalchess.board.settings import Settings
    from universalchess.services import get_system_service
    from universalchess.services.centaur_import import ensure_factory_marker
    from universalchess.services.power import centaur_direct_mode_enabled

    if _refuse_launch_if_engine_missing():
        return

    # Stop UC's own board polling before centaur is given the UART, for both
    # modes: SystemPollingService asks the controller for DGT_SEND_BATTERY_INFO
    # every five seconds, and releasing the port does not stop it -- the next
    # poll simply reopens whatever now sits at the node. UC and centaur are then
    # two masters on one board link, each consuming the replies the other is
    # waiting for, so centaur's startup PING fails and it powers itself off
    # before drawing anything. This runs first, ahead of the best-effort marker
    # write below, so a marker failure cannot leave the poller running. stop()
    # is guarded and idempotent, so calling it when polling never started is a
    # no-op. Nothing restarts it here: both modes end by restarting the service.
    get_system_service().stop()

    # Without settings/factory.info, centaur boots into its factory hardware-test +
    # calibration "Test Screen" (and never leaves, since that calibration does not
    # complete in this integration). Seed the marker so it boots to play, for both
    # the on-board and web launch paths that funnel through here.
    try:
        ensure_factory_marker()
    except OSError as e:
        log.warning(f"Could not ensure centaur factory marker: {e}")

    if centaur_direct_mode_enabled(Settings.read):
        _run_centaur()
    else:
        _run_centaur_translate()


# ============================================================================
# BLE Callbacks for BleManager
# ============================================================================


def _on_ble_data_received(data: bytes, client_type: str):
    """Handle data received from BLE client.

    Routes data to ConnectionManager which handles queuing if ProtocolManager is not
    yet ready (e.g., during menu -> game transition).

    Args:
        data: Raw bytes received from BLE client
        client_type: Type of client ('millennium', 'pegasus', 'chessnut')

    """
    _services.connection_manager.receive_data(data, client_type)


def _record_client_link(transport: str, emulator: str | None) -> None:
    """Record a connected chess app in the live Bluetooth status, or clear it.

    The status only feeds the board and web indicators, so a fault here must not
    cost the user their connection: the connect handler routes the app into a
    game after this returns. The status state contains its own broadcast and
    observer failures, so what raises here is a defect; it is logged with its
    traceback and not raised.

    Args:
        transport: TRANSPORT_BLE or TRANSPORT_RFCOMM, or None to clear the link.
        emulator: The emulated board a BLE link is speaking as; None for RFCOMM.

    """
    from universalchess.managers import bluetooth_status_state

    try:
        state = bluetooth_status_state.get_bluetooth_status_state()
        if transport is None:
            state.client_disconnected()
        else:
            state.client_connected(transport, emulator=emulator)
    except Exception:
        # Boundary: the client routing that follows must still run.
        log.exception("[Client] Recording the link in the Bluetooth status failed")


def _on_client_connected(transport: str, *, emulator: str | None = None) -> None:
    """Route a chess app connecting over BLE or classic RFCOMM into a game.

    One handler for both transports. It was two -- this one for BLE, a copy nested
    in main() for RFCOMM -- which drifted: RFCOMM lost the menu snapshot and the
    controller handover, and BLE never recorded the link in the live status. Each
    difference was a bug on one transport only, which is why they went unnoticed.

    Args:
        transport: TRANSPORT_BLE or TRANSPORT_RFCOMM.
        emulator: For BLE, the board being emulated ('millennium' / 'pegasus' /
            'chessnut'), which is also how the client is named on screen and in the
            log. None for RFCOMM, which is named by its transport.

    """
    # What to call this client in the log and the queued request.
    label = emulator or transport

    log.info(f"[Client] Connected over {transport} ({label})")
    _record_client_link(transport, emulator)

    # Case 1: a game with a move played is running - ask before pausing it. The
    # controller is held until the answer, so recognising the app's protocol
    # does not hand it the game behind the question. A game with no move played
    # has nothing to pause and is handed over in Case 4.
    if _session.in_game and _game.protocol is not None and get_chess_game().is_game_in_progress:
        log.info("[Client] Connected while in game - showing confirmation dialog")
        if _game.controller:
            _game.controller.hold_remote()
        _show_ble_connection_confirm(emulator)
        return

    # Case 2: a menu is on screen - cancel its selection, which the main loop reads
    # as "enter the game". The navigation is snapshotted first: cancelling unwinds
    # the menu stack and clears the live path, so a later suspend would have
    # nothing to reopen and would land at the top of the main menu.
    if _session.showing_menu and _services.menu_manager.active_widget is not None:
        log.info(f"[Client] Connected in {_session.state.name} - cancelling menu to start game")
        _capture_menu_for_resume()
        _services.menu_manager.cancel_selection("CLIENT_CONNECTED")
        return  # ProtocolManager is notified once game mode has started

    # Case 3: between menus, with no widget to cancel - leave it for the main loop.
    if _session.showing_menu:
        log.info(f"[Client] Connected between menus ({_session.state.name}) - queuing game start")
        _pending.ble_client.request(label)
        return

    # Case 4: the game screen is up with no move played, or before its protocol
    # exists. Hand the board over now, or it goes on driving itself and ignores
    # the connected app.
    log.info("[Client] Connected with no move played - handing the board to the app")
    _hand_board_to_app()


def _hand_board_to_app() -> None:
    """Put the game under the connected app: remote moves on, app session started.

    Without it the board goes on driving itself, and the app sees a board that
    ignores it.
    """
    if _game.controller:
        _game.controller.activate_remote()
    if _game.protocol:
        _game.protocol.on_app_connected()


def _on_remote_app_session(_active: bool) -> None:
    """Bring the panel's refresh mode in line after a chess-app session changes.

    GameManager.set_remote_app_session has already paused or resumed the
    clock, and it alone decides whether the clock runs again: it resumes only
    a timed clock in an unfinished game. Pausing or resuming here as well
    started the clock of a finished or untimed game on disconnect, because
    resume() on a stopped clock calls start().
    """
    if _game.display is None:
        return
    _game.display.sync_clock_refresh_mode()


def _on_client_disconnected() -> None:
    """Return the board to local play when the chess app disconnects.

    Telling the controller is what ends remote mode. Without it the board keeps
    routing moves to a link that is gone, so pieces moved on the board do nothing
    -- which is what happened on RFCOMM, whose copy of this handler omitted it.
    """
    log.info("[Client] Disconnected")
    _record_client_link(None, None)
    # Restore the original engine (if it was swapped for a Human named after
    # the app) before requesting a move, otherwise the engine never thinks
    # on disconnect.
    if _game.protocol:
        _game.protocol.on_app_disconnected()
    if _game.controller:
        _game.controller.on_bluetooth_disconnected()


def _show_ble_connection_confirm(emulator: str | None):
    """Ask whether a chess app that connected during a game may end it.

    The header names the app and the focus starts on Cancel; see
    ``menus.client_connected_confirm``. Either answer hands the board to the app.
    With no game display there is no one to ask, so Cancel's outcome is taken:
    the game is kept and the app gets the board. Returning without it left the
    app connected to a board that ignored it.

    The new game starts in place on the same game, as a start-position reset
    does. Tearing the game down and building another gave the app emulators
    that never saw its handshake, so it went silent. It starts after the
    hand-over, which releases the controller held for the question: before
    it, the new-game event would not reach the app.

    An answer given after the app disconnected keeps the game and resumes the
    clock the question paused: the disconnect ended the hold, and handing the
    game over then stopped the local controller for an app that was gone, so
    the engine never moved again.

    Args:
        emulator: The board the app is speaking as, or None when it names none
            (RFCOMM).

    """

    def _on_confirm_result(result: str):
        """Handle confirmation dialog result."""
        if _game.controller is not None and not _game.controller.is_remote_held:
            log.info("[BLE] The app left before the answer (%s) - keeping the game", result)
            if _game.display is not None:
                _game.display.resume_clock_after_menu()
            return
        _hand_board_to_app()
        if result == NEW_GAME_KEY:
            log.info("[BLE] User chose to pause the game and start a new one")
            if _game.protocol:
                _game.protocol.start_new_game()
        else:
            log.info("[BLE] User cancelled - keeping current game")

    if _game.display is None:
        log.info("[BLE] No display to ask on - keeping the game for the app")
        _hand_board_to_app()
        return

    _game.display.show_client_connected_confirm(emulator, _on_confirm_result)


# ============================================================================
# sendMessage callback for ProtocolManager
# ============================================================================


def sendMessage(data):
    """Send a message via BLE or BT classic.

    Routes data to the appropriate transport based on current connection state:
    - BLE: Uses BleManager.send_notification() which routes to correct protocol
    - RFCOMM: Uses RfcommServer.send()

    Args:
        data: Message data bytes (already formatted with messageType, length, payload)

    """
    tosend = bytearray(data)

    # Symmetric counterpart to the "[<PROTO> RX]" log emitted by ConnectionManager
    # for inbound data. Logging here - the single outbound choke point for every
    # emulator and both transports (BLE + RFCOMM) - means the full bidirectional
    # conversation can be read or grepped as one stream without per-emulator logging.
    client_label = _services.client_label
    log.info(
        f"[{client_label.upper()} TX] {len(tosend)} bytes - {' '.join(f'{b:02x}' for b in tosend)}"
    )

    # In relay mode, messages are forwarded to the relay target, so don't send back to client
    if _services.relay_mode:
        log.debug("[sendMessage] Relay mode enabled - not sending to client")
        return

    # Send via BLE if connected (BleManager handles protocol routing)
    if _services.ble_connected:
        # Imported here: a BLE manager exists only where dbus is installed.
        from dbus.exceptions import DBusException

        try:
            log.debug(
                f"[sendMessage] Sending {len(tosend)} bytes via BLE "
                f"({_services.ble_manager.client_type})"
            )
            _services.ble_manager.send_notification(bytes(tosend))
        except DBusException as e:
            # Emitting the notification fails when the client dropped mid-send.
            log.warning("[sendMessage] Error sending via BLE: %s", e)

    # Send via RFCOMM if connected
    if _services.rfcomm_connected:
        if not _services.rfcomm_server.send(bytes(tosend)):
            log.error("[sendMessage] Error sending via RFCOMM")


def _show_shutdown_splash(
    message: str, timeout: float = 5.0, show_battery: bool = False, tagline: str | None = None
) -> None:
    """Render a full-screen shutdown splash on the panel.

    Always targets ``board.display_manager`` - the low-level epaper Manager that
    owns the panel in every app state. The game-level ``DisplayManager`` global is
    deliberately not used: it implements none of the widget API and forwards those
    calls to ``board.display_manager``, so routing splashes through it during a
    game raised AttributeError that was silently swallowed - which is why the
    shutdown splashes never appeared mid-game. Delegates to the shared, unit-tested
    ``show_fullscreen_splash`` so the choice of panel manager lives in one place.

    Args:
        message: Text to show on the splash.
        timeout: Seconds to wait for the render to complete.
        show_battery: When True, draw the current battery level below the message.
        tagline: Optional byline drawn under "UNIVERSAL".

    """
    show_fullscreen_splash(
        board.display_manager, message, timeout=timeout, show_battery=show_battery, tagline=tagline
    )


def _stop_system_polling() -> None:
    """Stop the background poller for battery, WiFi and temperature."""
    from universalchess.services import get_system_service

    get_system_service().stop()


def _shutdown_engine_registry() -> None:
    """Close every loaded engine process."""
    from universalchess.services.engine_registry import get_engine_registry

    get_engine_registry().shutdown()


def cleanup_and_exit(
    reason: str = "Normal exit",
    system_shutdown: bool = False,
    reboot: bool = False,
    exit_code: int = 0,
):
    """Clean up connections and resources, then exit the process.

    Properly stops all threads and closes all resources before exiting.
    This includes:
    - RFCOMM manager pairing thread
    - Relay manager (shadow target connection)
    - Game handler and its game manager thread
    - Display manager (analysis engine and widgets)
    - Board events and serial connection
    - Sockets and BLE mainloop

    Args:
        reason: Description of why the exit is happening (logged for debugging)
        system_shutdown: If True, trigger system shutdown/reboot after cleanup
        reboot: If True and system_shutdown is True, reboot instead of poweroff
        exit_code: Process exit status. Defaults to 0 (clean). The main loop's
            ``finally`` passes a non-zero code when the return-from-Centaur
            fallback (services.power.return_to_universal_chess) raised
            ``SystemExit(1)`` so this teardown does NOT swallow it into a clean
            exit -- systemd's ``Restart=on-failure`` needs the non-zero status to
            bring the board back after Original Centaur on a stock (no
            passwordless-sudo) board. See services.power.restart_exit_code.

    """
    # Reached from the signal handler and from the main loop's finally block.
    if not _lifecycle.begin_cleanup():
        log.debug(f"Cleanup already done, skipping: {reason}")
        return

    try:
        log.info(f"[Cleanup] Starting cleanup: {reason}")
        _lifecycle.stop(reason)

        # Freeze the menu navigation path before any teardown. cleanup ends in
        # sys.exit(), whose SystemExit unwinds the blocked menu stack and runs
        # every run_engine_menu ``finally: leave_menu`` -- which would pop the
        # persisted path back up to the top and defeat full-depth restore. The
        # deepest position is already on disk (saved when the user entered it),
        # so freezing persistence here keeps it intact for the next launch. A
        # deliberate power-off still clears first (main loop ctx.clear before
        # _shutdown), so only unexpected restarts/crashes restore.
        _get_menu_context().freeze()

        # Show the shutdown splash immediately for every shutdown path - menu
        # selection, long-press PLAY, and inactivity timeout all funnel through
        # here - so shutdown always gives prompt on-screen feedback before the
        # (potentially several-second) subsystem teardown below. The pending-update
        # and final shutdown stages replace this with their own splashes.
        if system_shutdown:
            _show_shutdown_splash(
                t("power.rebooting") if reboot else t("power.shutting_down"), timeout=10.0
            )

        # Stop an engine install before the Pi goes down, so an hour of build
        # survives as a resume point instead of a part-written tree. Done here,
        # before any teardown, because asking the web needs the sockets that the
        # cleanup below closes. Never allowed to prevent the power-off: the
        # request is best-effort and the machine is on its way down regardless.
        if system_shutdown:
            try:
                from universalchess.services.install_quiesce import (
                    stop_install_for_board_power_off,
                )

                stop_install_for_board_power_off()
            except Exception as e:
                log.error(f"[Cleanup] Error stopping engine install: {e}", exc_info=True)

        # Everything that can go before the panel is needed for the power-off
        # message. run_teardown isolates each step, so one subsystem refusing to
        # stop cannot cost the controller its sleep command below.
        run_teardown(
            [
                ("RFCOMM server", released_by(_services.rfcomm_server, "stop")),
                ("Bluetooth keyboard manager", released_by(_services.bt_keyboard_manager, "stop")),
                ("relay manager", released_by(_services.relay_manager, "stop")),
                ("controller manager", released_by(_game.controller, "cleanup")),
                ("protocol manager", released_by(_game.protocol, "cleanup")),
                ("system polling service", _stop_system_polling),
                ("Wi-Fi power saving", released_by(_services.wifi_power_save, "stop")),
                ("engine registry", _shutdown_engine_registry),
                ("BLE manager", released_by(_services.ble_manager, "stop")),
                ("GLib mainloop", released_by(_services.mainloop, "quit")),
            ]
        )

        # For system shutdown (not reboot), display splash, put the controller to
        # sleep for visual feedback (beep, LEDs) and to stop battery drain. For
        # reboot, the sleep command is skipped as the board will restart anyway.
        # For SIGINT/normal exit, the controller is left running.
        #
        # Updates are never installed here: auto-update stages a build at startup
        # and the user installs it explicitly from Settings -> System (which runs
        # the detached install and restarts onto the new version). Shutdown stays
        # a pure power-down path.
        #
        # The fallback hook is not disarmed here. It is a oneshot pulled in by
        # shutdown.target, so stopping it while inactive is a no-op and it runs
        # at shutdown regardless; sleep_controller instead records the sleep so
        # the hook sees it and skips (see board.CONTROLLER_SLEPT_STAMP).
        if system_shutdown and not reboot:
            log.info("[Cleanup] Displaying shutdown splash screen...")
            _show_shutdown_splash(
                t("power.press_play"), timeout=5.0, show_battery=True, tagline=t("splash.tagline")
            )
            quiesce_controller(board)

        # The display goes after the shutdown splash and LEDs so the panel can
        # still show them, and the serial port goes last of all.
        run_teardown(
            [
                ("display manager", released_by(_game.display, "cleanup", for_shutdown=True)),
                ("board events", board.pauseEvents),
                ("board", released_by(board, "cleanup", leds_off=True)),
            ]
        )

        log.info("[Cleanup] Cleanup completed successfully")

        # If system shutdown requested, trigger poweroff/reboot at the end
        if system_shutdown:
            if reboot:
                log.info("[Cleanup] Requesting system reboot...")
                from universalchess.platform.system_power import request_reboot

                request_reboot()
            else:
                log.info("[Cleanup] Requesting system poweroff...")
                from universalchess.platform.system_power import request_poweroff

                request_poweroff()
    except Exception as e:
        log.error(f"[Cleanup] Unexpected error in cleanup: {e}", exc_info=True)

    log.info("Cleanup completed, exiting")
    sys.exit(exit_code)


def signal_handler(signum, _frame):
    """Handle termination signals"""
    cleanup_and_exit(f"Received signal {signum}")


# Consecutive unhandled key presses, and the point at which they mean the board
# has stopped routing keys and must be recovered. See app/key_recovery.py.
_key_recovery = KeyRecovery()


def _handle_unhandled_key(key_id, reason: str):
    """Handle an unhandled key event - log error and potentially recover.

    If too many keys fall through without being handled, the app is likely in
    a broken state (e.g., menu displayed but no active widget). Force recovery
    by cleaning up and returning to the main menu.

    Args:
        key_id: The key that was not handled
        reason: Description of why the key was not handled

    """
    recover = _key_recovery.record_unhandled()
    # Reaching the threshold clears the count, so report the threshold itself
    # rather than the 0 that is left behind.
    count = KeyRecovery.THRESHOLD if recover else _key_recovery.unhandled_count
    log.error(
        f"[App] UNHANDLED KEY: {key_id}, reason: {reason}, "
        f"app_state={_session.state}, count={count}/{KeyRecovery.THRESHOLD}"
    )

    if recover:
        log.error(
            f"[App] Too many unhandled keys ({KeyRecovery.THRESHOLD}) - forcing recovery to main menu"
        )

        # Force cleanup and return to menu
        try:
            _cleanup_game()
        except Exception:
            # Recovery from a broken state: the menu must come back even when
            # the teardown of that state fails.
            log.exception("[App] Error during recovery cleanup")

        # Force app_state to MENU so main loop will show the menu
        _session.show_menu()

        board.beep(board.SOUND_GENERAL, event_type="system")


def key_callback(key_id):
    """Handle a key press from the board.

    Offers the key to each consumer in priority order and records whether one of
    them took it. The bookkeeping is here rather than in each branch: it used to
    be repeated nineteen times, and a branch that handled a key but forgot it left
    the recovery counter climbing on keys that were working, until the board
    abandoned the game for the main menu after five of them.
    """
    log.info(f"[App] Key event received: {key_id}, screen={_session.state.name}")

    if _route_key(key_id):
        _key_recovery.record_handled()
    else:
        _handle_unhandled_key(key_id, _unhandled_key_reason())


def _route_key(key_id) -> bool:
    """Offer the key to each consumer in priority order; True when one took it.

    Shutdown and the held OK come first because they must work from any screen. An
    overlay (help tip, error splash, keyboard, pairing confirmation) comes next, in
    the order app/modals.py states; only the keyboard lets a key it has no use for
    continue past it. What remains is dispatched by screen.
    """
    if key_id == board.Key.LONG_PLAY:
        _request_shutdown_from_key()
        return True

    if key_id == board.Key.LONG_TICK:
        _open_move_list_actions()
        return True

    if _modals.handle_key(key_id):
        return True

    if _session.showing_menu:
        return _route_menu_key(key_id)

    if _session.in_game:
        return _route_game_key(key_id)

    return False


def _unhandled_key_reason() -> str:
    """Why no consumer took the key, for the log the recovery leaves behind."""
    if _session.showing_menu:
        return f"No active menu widget in {_session.state.name}"
    if _session.in_game:
        return "No controller or protocol handler in GAME mode"
    return f"Unknown screen or no handler: {_session.state}"


def _request_shutdown_from_key() -> None:
    """Ask the main loop to shut down, and let go of any blocking menu.

    The shutdown itself cannot happen here: this runs on the board events thread,
    where ``sys.exit()`` would end only that thread and leave the board running.
    """
    log.info("[App] LONG_PLAY key event received - setting shutdown flags")
    _lifecycle.request_shutdown("LONG_PLAY")
    if _services.menu_manager is not None and _services.menu_manager.active_widget is not None:
        _services.menu_manager.cancel_selection("SHUTDOWN")


def _open_move_list_actions() -> None:
    """Open the take-back / new-game overlay, if a reviewed move can take one.

    A held OK means this only during move-list review with no other menu on
    screen; everywhere else it does nothing. Always treated as handled by the
    router, so holding OK never counts towards recovery.
    """
    if not (
        _session.in_game
        and _game.display
        and not _game.display.is_menu_active()
        and not (
            _services.menu_manager is not None and _services.menu_manager.active_widget is not None
        )
    ):
        return

    from universalchess.menus.move_list_menu import (
        players_support_takeback,
        should_open_move_list_action_menu,
        takeback_is_available,
    )

    reviewing = _game.display.is_move_review_active()
    if not (
        should_open_move_list_action_menu(reviewing=reviewing, long_tick=True)
        and _game.display.move_list_widget is not None
    ):
        return

    ply = _game.display.move_list_widget.selected_ply()
    num_plies = _game.display.move_list_widget.num_plies()
    player_manager = None
    if _game.protocol is not None and _game.protocol.game_manager is not None:
        player_manager = _game.protocol.game_manager.player_manager
    _game.display.show_move_list_action_menu(
        lambda result, selected_ply=ply: _on_move_list_action(result, selected_ply),
        takeback_enabled=takeback_is_available(
            selected_ply=ply,
            num_plies=num_plies,
            supports_takeback=players_support_takeback(player_manager),
        ),
    )


def _route_menu_key(key_id) -> bool:
    """Offer the key to the menu on screen; True when it took it."""
    # PLAY in the menu starts a new game or resumes a suspended one. Cancel the
    # blocking menu with "PLAY"; is_break_result("PLAY") lets it bubble up from
    # nested Settings submenus to the main loop, which routes it through
    # _enter_game(). (LONG_PLAY for shutdown is handled before this.)
    if key_id == board.Key.PLAY:
        if _services.menu_manager is not None and _services.menu_manager.active_widget is not None:
            _capture_menu_for_resume()
            _services.menu_manager.cancel_selection("PLAY")
        return True

    # A menu still building replays the keys pressed during the load, so they are
    # handled rather than lost.
    if _services.menu_manager is not None and _services.menu_manager.is_loading:
        if _services.menu_manager.queue_key(key_id):
            return True

    if _services.menu_manager is not None and _services.menu_manager.active_widget is not None:
        return bool(_services.menu_manager.active_widget.handle_key(key_id))

    return False


def _route_game_key(key_id) -> bool:
    """Offer the key to the game screen's consumers; True when one took it.

    Priority: the display manager's own menu (resign/draw, promotion), then a
    MenuManager overlay (Lichess takeback/draw/challenge), then the app's own
    keys, then the game itself. Takeback Accept is a MenuManager.show_menu during
    a game; without its place here, OK would full-refresh the panel and BACK would
    open abort instead of selecting Accept.
    """
    if _game.display and _game.display.is_menu_active():
        _game.display.handle_key(key_id)
        return True

    if _services.menu_manager is not None and _services.menu_manager.handle_if_active(key_id):
        return True

    if key_id == board.Key.HELP:
        _show_move_hint()
        return True

    if key_id == board.Key.TICK:
        _handle_tick_in_game()
        return True

    if key_id == board.Key.PLAY:
        # Suspend the game back to the full menu (clock paused, LEDs off, managers
        # kept alive). PLAY from the menu later resumes it.
        _suspend_game()
        return True

    if (
        key_id in (board.Key.UP, board.Key.DOWN)
        and _game.display
        and _step_hint_or_move_list(-1 if key_id == board.Key.UP else 1)
    ):
        return True

    if _game.controller:
        _game.controller.on_key_event(key_id)
    elif _game.protocol:
        _game.protocol.receive_key(key_id)
    else:
        from universalchess.players.lichess.lobby import back_cancels_unready_game_start

        if key_id == board.Key.BACK and back_cancels_unready_game_start(has_game_managers=False):
            _pending.cancel_game_start.request()
            return True
        return False

    if key_id == board.Key.BACK:
        _leave_game_on_back()
    return True


def _show_move_hint() -> None:
    """Show (or dismiss) the hint for the side to move.

    Pressing ? while a hint is displayed toggles it off, so the same key both
    shows and dismisses the tip. A Hand+Brain player answers the key itself;
    otherwise the tip reuses the background analysis for this position and may
    arrive after this returns, because ? pressed before the search finishes is
    held by request_hint and called back once the result lands. The
    ``hint_multipv`` game setting is how many moves the hint then lists in the
    board area (see _step_hint_or_move_list). With a list, the coach's tip waits
    for TICK on the selected move (see _open_hint_tip); a single-move hint shows
    its tip on its own.
    """
    if _game.display and _game.display.is_hint_showing():
        _game.display.hide_hint()
        return

    if not (_game.display and _game.protocol and _game.protocol.game_manager):
        return

    from universalchess.state import get_chess_game

    game_board = get_chess_game().board

    player_manager = _game.protocol.game_manager.player_manager
    if player_manager:
        current_player = player_manager.get_current_player(game_board)
        help_result = current_player.help_key_result(game_board)
        if help_result is not None:
            if help_result.show_move is not None:
                _game.display.show_hint(help_result.show_move)
                log.info(f"[App] Player hint: {help_result.show_move.uci()}")
                _show_hint_coach_async(_game.display, game_board.fen(), help_result.show_move.uci())
            return

    hint_board = game_board.copy()
    hint_fen = hint_board.fen()
    line_count = hint_line_count(_game_settings_dict()["hint_multipv"])

    lists_moves = line_count > HINT_MULTIPV_MIN
    tip_on_tick = lists_moves and _coach_config().is_configured()

    def _on_hint_ready(hint_move):
        _game.display.show_hint_lines(hint_board, hint_move, line_count, tip_available=tip_on_tick)
        log.info(f"[App] Hint: {hint_move.uci()}")
        if not lists_moves:
            # Add the AI coach's remark about the recommended move.
            _show_hint_coach_async(_game.display, hint_fen, hint_move.uci())

    _game.display.request_hint(game_board, _on_hint_ready)


def _step_hint_or_move_list(direction: int) -> bool:
    """Step the showing ? hint's moves, else the move list; True when either stepped.

    UP (-1) and DOWN (1) move the selection in a multi-move hint's list while it
    is on the strip, or return from its coach tip to the list; no tip is fetched
    for a move stepped over. Otherwise they step the move-list
    widget's ply selection (selection 0 = the board, with the eval panel shown
    if analysis is on; 1..N select a played move and replace the board with that
    move's coach statement), wrapping around. False lets the key continue to the
    game.
    """
    hint = _game.display.step_hint(direction)
    if hint is not None:
        log.info("[App] Hint move: %s", hint.current.uci())
        return True
    if _game.display.step_analysis_selection(direction):
        # Persist the reviewed move so a restart reopens the same coach panel
        # (or the board when back on home).
        _record_session_view(
            VIEW_GAME,
            analysis_selection=_game.display.current_analysis_selection(),
        )
        return True
    return False


def _handle_tick_in_game() -> None:
    """Let a waiting engine move, else open the hint's coach tip, else page or refresh.

    After its reply is taken back by hand the engine waits, and the alert strip
    says TICK lets it move, so that comes before TICK's other meanings.
    """
    game_manager = _game.protocol.game_manager if _game.protocol is not None else None
    if game_manager is not None and game_manager.engine_waits_after_takeback:
        game_manager.let_waiting_engine_move()
        return
    if _game.display and _open_hint_tip(_game.display):
        return
    _page_coach_text_or_refresh()


def _open_hint_tip(display_manager: "DisplayManager") -> bool:
    """Open the coach's tip for the selected ? hint move; True when TICK opened one.

    The panel shows the loading text at once and the tip is fetched off-thread,
    delivered through show_hint_tip so it is dropped if another move is selected
    by then. False with no coach configured, no hint showing, or a coach panel
    already up, so TICK keeps paging or refreshing.
    """
    if not _coach_config().is_configured():
        return False
    hint = display_manager.open_hint_tip(LOADING_TEXT)
    if hint is None:
        return False
    log.info("[App] Coach tip for hint move: %s", hint.current.uci())
    _show_hint_coach_async(
        display_manager,
        hint.fen,
        hint.current.uci(),
        show=lambda text: display_manager.show_hint_tip(hint, text),
        unavailable_text=UNAVAILABLE_TEXT,
    )
    return True


def _page_coach_text_or_refresh() -> None:
    """Page through the coach statement on screen, or refresh the panel.

    OK while a coach statement or hint tip is showing pages through it (wrapping
    to the first page after the last) so a long statement can be read a page at a
    time. Otherwise OK forces a full e-paper refresh to clear ghosting. In menus
    OK means "select" and never reaches here.
    """
    if _game.display and _game.display.page_coach_text():
        return
    if board.display_manager:
        board.display_manager.update(full=True)


def _leave_game_on_back() -> None:
    """Return to the menu if BACK ends the game, rather than acting within it.

    BACK leaves after a game is over (checkmate, stalemate, resign, time forfeit)
    or before it has begun. A remote seek owns BACK at ply 0 for its cancel/abort
    menu, so leaving here would dismiss that handler -- and during player start it
    tore down the game runtime while _start_game_mode was still wiring callbacks.
    """
    from universalchess.state import get_chess_game

    game_state = get_chess_game()

    if game_state.is_game_over:
        log.info("[App] BACK after game over - returning to menu")
        _return_to_menu("Game over - BACK pressed")
        return

    if game_state.is_game_in_progress:
        return

    pm = _game.protocol.player_manager if _game.protocol is not None else None
    if pm is not None and pm.requires_rebuild_on_new_game:
        gm = _game.protocol.game_manager
        if gm is not None and gm.on_back_pressed is None:
            # The handler is wired just before activate_local. BACK in that window
            # must still cancel the seek that start() is about to post.
            _pending.cancel_game_start.request()
        return

    log.info("[App] BACK with no game - returning to menu")
    _return_to_menu("BACK pressed")


# Pending piece events for menu -> game transition
# Queue of (piece_event, field, time_in_seconds) tuples


def field_callback(piece_event, field, time_in_seconds):
    """Handle field events (piece lift/place) from the board.

    Routes field events based on priority:
    1. Active keyboard widget (for text input like WiFi password)
    2. Menu mode with piece lift: Start game mode (piece move starts game)
    3. Game mode: Forward to the protocol handler -> game_manager for piece detection

    Args:
        piece_event: 0 = lift, 1 = place
        field: Board field index (0-63)
        time_in_seconds: Event timestamp

    """
    # Priority 1: Active keyboard gets field events
    keyboard = _modals.keyboard.widget
    if keyboard is not None:
        # Convert piece_event to presence: 1 = place = present, 0 = lift = not present
        piece_present = piece_event == 1
        keyboard.handle_field_event(field, piece_present)
        return

    # Priority 2: Menu/Settings mode - piece events trigger game start
    # Queue events if:
    # - Menu is active (first event triggers game start), OR
    # - Game start is pending (events already queued, waiting for main thread to start game)
    active_widget = _services.menu_manager.active_widget if _services.menu_manager else None
    if _session.showing_menu:
        if active_widget is not None or len(_pending.piece_events) > 0:
            # Queue the piece event to forward after game mode starts
            # Multiple events may arrive before game mode is ready (e.g., LIFT then PLACE)
            _pending.piece_events.add((piece_event, field, time_in_seconds))
            log.info(
                f"[App] Piece event in {_session.state.name} - queued for game (field={field}, event={piece_event}, queue_size={len(_pending.piece_events)}, menu_active={active_widget is not None})"
            )
            # Only trigger game start on first event (avoid multiple cancel calls)
            if len(_pending.piece_events) == 1 and active_widget is not None:
                log.info("[App] Cancelling menu selection with PIECE_MOVED")
                _capture_menu_for_resume()
                _services.menu_manager.cancel_selection("PIECE_MOVED")
            elif active_widget is None:
                log.info(
                    "[App] Menu widget is None, events will be processed on next menu loop iteration"
                )
            return

    # Priority 3: Game mode
    if _session.in_game:
        # Route through controller manager (handles local vs remote routing)
        if _game.controller:
            _game.controller.on_field_event(piece_event, field, time_in_seconds)
        elif _game.protocol:
            # Fallback to protocol manager if controller not ready
            _game.protocol.receive_field(piece_event, field, time_in_seconds)
        else:
            # Game handler not yet created - queue event for when it's ready
            _pending.piece_events.add((piece_event, field, time_in_seconds))
            log.info(
                f"[App] Game handler not ready, queuing event (field={field}, event={piece_event}, queue_size={len(_pending.piece_events)})"
            )


def _main_loop_pass(
    ctx: MenuContext,
    snapshot: SessionSnapshot,
    startup_restore: StartupRestore,
    startup_completed_monotonic_seconds: float,
) -> None:
    """Do one step of the app: a menu showing, a game repair, or a settings wait.

    Each return goes back to the loop, which re-checks the app state.
    """
    # Clear the crash-loop guard once the app has run healthily for a
    # short period after applying the restore. A restore that crashes
    # the boot does so during startup (before this) or within the
    # first seconds, so surviving this window means the restore was
    # good and the attempt counter must not carry into the next boot.
    if (
        snapshot.restore_attempts != 0
        and time.monotonic() - startup_completed_monotonic_seconds > _RESTORE_STABLE_UPTIME_SECONDS
    ):
        log.info("[App] Session restore stable; clearing restore-attempt guard")
        snapshot.restore_attempts = 0
        snapshot.save()

    # Apply a pending live waveform-profile change (no reboot) from
    # any app_state: it only re-inits the panel and redraws the
    # current framebuffer, so it is independent of menu/game state.
    if _pending.display_profile.requested():
        _process_pending_display_profile()

    if _session.state == AppState.MENU:
        # One condition per pass, highest priority first, claimed so the
        # rest stay pending. See app/menu_step.py for the ranking.
        menu_step = claim_menu_step(
            _pending,
            _session,
            startup_restore,
            settings_entry_for_token=_settings_entry_for_token,
        )

        if menu_step.action is MenuAction.APPLY_BOARD_COMMAND:
            # Web set up a position / aborted while the menu was showing.
            # Runs here on the main thread.
            _process_pending_board_command()
            return  # Re-check app_state (may now be GAME)

        if menu_step.action is MenuAction.ENTER_GAME:
            log.info(
                "[App] Entering game from the menu"
                f" (client={menu_step.client_transport},"
                f" queued piece events={len(_pending.piece_events)})"
            )
            _enter_game()
            return  # Re-check app_state (now should be GAME)

        if menu_step.action is MenuAction.OPEN_SETTINGS:
            if menu_step.restore_path is not None:
                # Re-enter the saved navigation so the engine auto-descends
                # to where the suspended game was started.
                ctx.restore_from_path(menu_step.restore_path)
            log.info(f"[App] Opening Settings (submenu={menu_step.settings_submenu})")
            settings_result = _handle_settings(initial_selection=menu_step.settings_submenu)
            if is_break_result(settings_result):
                _enter_game(explicit_lichess_seek=_is_play_start(settings_result))
            return  # After settings, loop back to check state

        if menu_step.action is MenuAction.OPEN_POSITIONS:
            if menu_step.restore_path is not None:
                ctx.restore_from_path(menu_step.restore_path)
            log.info(f"[App] Opening Positions (at last position={menu_step.at_last_position})")
            _handle_positions_menu(return_to_last_position=menu_step.at_last_position)
            return  # Loop back to check state

        # Record that the main menu is on screen so a restart comes
        # back here. Idempotent (only writes on a view change), so it
        # is safe in this hot loop. game_db_id is preserved: a game
        # suspended behind the menu stays resumable.
        _record_session_view(VIEW_MENU)

        result = _show_main_menu()

        log.info(f"[App] Main menu selection: {result}")

        if result == "BACK":
            # BACK at the root menu has nowhere to go - there is no parent
            # menu and no meaningful standby state - so it simply stays on
            # the menu (re-renders on the next loop iteration).
            return

        if result == "SHUTDOWN":
            # Preserve the menu path (no ctx.clear): all shutdown
            # paths restore to where the user was on next launch;
            # cleanup_and_exit freezes persistence so the saved
            # position survives teardown.
            _shutdown("Shutdown")

        elif result == "Centaur":
            ctx.clear()
            _launch_original_centaur()
            # Note: the launch exits the process when centaur ends

        elif result == "Lichess":
            lobby_result = _handle_lichess_menu()
            if is_break_result(lobby_result):
                _enter_game(explicit_lichess_seek=_is_play_start(lobby_result))
            elif signal_from(lobby_result) == "START_GAME":
                _start_new_game_from_menu()

        elif result in ("Universal", "PLAY", "CLIENT_CONNECTED", "PIECE_MOVED"):
            # Start a new game or resume the suspended one. _enter_game()
            # decides which, forwards queued piece events, and wires up an
            # already-connected client. PLAY / Universal may seek; piece
            # lift and client connect do not.
            _enter_game(explicit_lichess_seek=_is_play_start(result))

        elif result == "Positions":
            _handle_positions_menu()

        elif result == "Settings":
            settings_result = _handle_settings()
            # A board event or PLAY pressed inside Settings breaks out to
            # enter (start or resume) the game.
            if is_break_result(settings_result):
                _enter_game(explicit_lichess_seek=_is_play_start(settings_result))
            # After settings, continue to main menu

        elif result == "HELP":
            # Could show about/help screen here
            pass

    elif _session.in_game:
        # One deferred repair per pass, highest priority first, claimed
        # so the rest stay pending. See app/game_step.py for the ranking.
        step = claim_game_step(_pending)

        if step.action is GameAction.SWITCH_TO_NORMAL_GAME:
            log.info("[App] Switching from position game to normal game")
            _cleanup_game()
            _start_game_mode(starting_fen=None, is_position_game=False)

        elif step.action is GameAction.REBUILD_PLAYERS:
            _rebuild_players_for_new_game(step.lichess_reason)

        elif step.action is GameAction.REBUILD_LAYOUT:
            # A board-reset / setup-mode new game reused widgets that no
            # longer match a layout-affecting setting changed since they
            # were built (e.g. a deferred time-control change that
            # flipped timed<->untimed). Rebuild only the layout --
            # lighter than a full game rebuild, and enough since the
            # players/engine are unchanged.
            log.info(
                "[App] Rebuilding display layout for new game (layout-affecting setting changed)"
            )
            if _game.display:
                _game.display.show_game_widgets()

        elif step.action is GameAction.RELOAD_SETTINGS:
            _apply_web_settings_to_live_game()

        elif step.action is GameAction.APPLY_BOARD_COMMAND:
            # Web set up a position / aborted while a game was running.
            # Applied here on the main thread (rebuilds the game display).
            _process_pending_board_command()

        else:
            # Stay in game mode - key_callback handles exit via _return_to_menu.
            # A web move (or any other deferred request) ends the wait
            # immediately; the timeout is only the idle cadence.
            _pending.idle(0.5)

    elif _session.in_settings:
        # Settings handled by _handle_settings loop
        time.sleep(0.1)


def _run_main_loop_pass(loop_pass: "Callable[[], None]") -> None:
    """Run one main-loop pass, recovering from what a menu raises up the stack.

    A web command and a refused settings write both unwind every nested menu
    at once. Either is handled here and the app carries on; anything else
    propagates and ends the app.
    """
    try:
        loop_pass()
    except WebCommandInterrupt:
        # A web board command (shutdown/reboot/reset/setup/...) was latched
        # and raised through the menu stack from whatever depth was on
        # screen, unwinding every nested loop at once. Clear the latch and
        # apply it here on the main thread. Shutdown/reboot/run_centaur tear
        # the process down; setup_position transitions to GAME; the rest
        # return to the main menu below. This is what makes web Shutdown/
        # Reboot work from a settings submenu, not only at the root menu.
        _services.menu_manager.clear_web_command()
        _process_pending_board_command()
        if _session.in_settings:
            # The interrupt unwound out of the Settings submenu loop; drop
            # its navigation state and show the main menu so the board is
            # usable again for non-exiting commands.
            _get_menu_context().clear()
            _session.show_menu()
    except SettingsWriteError:
        # A menu that saves outside the menu context's boundary (the
        # Lichess lobby, the engine manager) raised a refused write up
        # the stack. Tell the user it was not saved and go back to the
        # main menu, instead of ending the app below.
        log.exception("[App] A setting could not be saved")
        _report_menu_save_refused()
        if _session.in_settings:
            _get_menu_context().clear()
            _session.show_menu()


def main():
    """Main entry point.

    Initializes the app, shows the main menu, and handles menu selections.
    BLE/RFCOMM connections can trigger auto-transition to game mode.
    """
    log.info("[Main] Entering main()")

    try:
        log.info("[Main] Parsing arguments...")
        parser = argparse.ArgumentParser(description="Universal Chess")
        parser.add_argument(
            "--local-name",
            type=str,
            default="MILLENNIUM CHESS",
            help="Local name for BLE advertisement",
        )
        parser.add_argument(
            "--shadow-target",
            type=str,
            default="MILLENNIUM CHESS",
            help="Name of the target device to connect to in relay mode",
        )
        parser.add_argument(
            "--port", type=int, default=None, help="RFCOMM port for server (default: auto-assign)"
        )
        parser.add_argument(
            "--device-name", type=str, default="MILLENNIUM CHESS", help="Bluetooth device name"
        )
        parser.add_argument(
            "--relay",
            action="store_true",
            help="Enable relay mode - connect to shadow_target and relay data",
        )
        parser.add_argument("--no-ble", action="store_true", help="Disable BLE (GATT) server")
        parser.add_argument("--no-rfcomm", action="store_true", help="Disable RFCOMM server")
        parser.add_argument(
            "--standalone-engine",
            type=str,
            default="stockfish",
            help="UCI engine for standalone play when no app connected (e.g., stockfish, maia, ct800)",
        )
        parser.add_argument(
            "--engine-elo",
            type=str,
            default="Default",
            help="ELO level from engine's .uci file (e.g., 1350, 1700, 2000, Default)",
        )
        parser.add_argument(
            "--player-color",
            type=str,
            default="white",
            choices=["white", "black", "random"],
            help="Which color the human plays in standalone engine mode",
        )

        args = parser.parse_args()
        _services.device_name = args.device_name
        log.info("[Main] Arguments parsed successfully")
    except Exception as e:
        log.error(f"[Main] Failed to parse arguments: {e}", exc_info=True)
        raise

    _services.relay_mode = args.relay
    shadow_target_name = args.shadow_target

    try:
        log.info("[Main] Loading game settings...")
        _load_game_settings()
        _apply_alert_preferences()
        log.info("[Main] Game settings loaded")
    except Exception as e:
        log.error(f"[Main] Failed to load game settings: {e}", exc_info=True)
        # Continue anyway - settings are not critical

    # Promote a leftover single [lichess] token into a host:user credential.
    # Offline: only when username is already cached. Lichess Settings still
    # passes a resolver for tokens that never cached a name.
    try:
        from universalchess.services.account_store import ensure_lichess_migrated

        ensure_lichess_migrated(resolver=None)
    except Exception:
        # Startup steps below this point are optional; an exception here would
        # stop the app, and systemd's restart would hit it again.
        log.exception("[Main] Lichess credential migration skipped")

    # Vendor USB gadget ``on`` leaves Shared autoconnecting; re-apply the stored
    # preference when live disagrees so Client survives reboot without a UI click.
    try:
        from universalchess.services import usb_gadget_service

        if usb_gadget_service.reconcile_desired_mode():
            log.info("[Main] USB gadget: reconciled desired mode to live state")
    except Exception:
        # Optional startup step, as above.
        log.exception("[Main] USB gadget reconcile skipped")

    # Auto-update runs at startup only, and only ever *stages* an update -- it
    # checks the channel and downloads the newest build in the background, never
    # installing (an install restarts the services and would interrupt play). A
    # toolbar indicator then invites the user to install it from Settings ->
    # System. Gated on the auto-update setting; a no-op when it is off. The
    # download is backgrounded, so a slow/absent network never delays boot.
    try:
        from universalchess.services.update_service import get_update_service

        outcome = get_update_service().run_startup_update_check()
        log.info(f"[Main] Auto-update startup check: {outcome}")
    except Exception:
        # Optional startup step, as above.
        log.exception("[Main] Auto-update startup check failed")

    try:
        log.info("[Main] Initializing MenuManager...")
        _services.menu_manager = MenuManager.get_instance()
        _services.menu_manager.set_board(board)
        _services.menu_manager.set_dimensions(DISPLAY_WIDTH, DISPLAY_HEIGHT, STATUS_BAR_HEIGHT)
        _services.menu_manager.set_help_presenter(_present_menu_help)
        _services.menu_manager.set_error_splash_binder(_bind_error_splash)
        log.info("[Main] MenuManager initialized")
    except Exception as e:
        log.error(f"[Main] Failed to initialize MenuManager: {e}", exc_info=True)
        raise

    # Start settings subscriber for hot reload from web app
    # Must be after MenuManager init so we can refresh menus
    def _on_settings_changed():
        """Callback when settings are changed from web app.

        Runs on the settings-subscriber thread. Reloads the in-memory settings and
        refreshes any active menu directly, but defers rebuilding the live game
        display to the main loop via the settings-reload slot: display widgets must
        only be (re)built on the main thread, the same way the on-board display
        menu applies changes (see the GAME-state handling of this flag).
        """
        log.info("[Main] Settings changed from web app, reloading...")
        # The timezone may have changed via the web; refresh this process's libc
        # timezone cache so the e-paper wall clock (datetime.now()) reflects the
        # new zone without a restart. Harmless when the zone is unchanged.
        if hasattr(time, "tzset"):
            time.tzset()
        # Network time sync may have been toggled from the web. That process
        # dropped its own memoised reading, but this one caches separately, so
        # without this the System menu below could redraw the switch in its old
        # position and hold it there until the next rebuild after the window.
        from universalchess.services import system_time_service

        system_time_service.invalidate_status_cache()
        _load_game_settings()
        # A warning may have been switched on/off; the live state must resolve
        # alerts under the new preferences from the next move (and from the widget
        # rebuild below, which re-derives the currently shown alert).
        _apply_alert_preferences()
        # The UI language may have changed via the web; re-read it so the cached
        # localized catalog and the i18n string bundles switch locale before the
        # menu below re-renders. Harmless when the language is unchanged.
        from universalchess import i18n
        from universalchess.menus.catalog import loader as catalog_loader

        catalog_loader.refresh_active_language()
        i18n.refresh_active_language()
        # Refresh the current menu if one is active (so it shows updated values)
        if _services.menu_manager is not None:
            _services.menu_manager.refresh_menu()
        # Signal the main loop to rebuild the live display so display/sprite
        # changes apply mid-game (sound is read fresh per-beep, so needs no rebuild).
        # Only relevant in GAME state; menus already refresh above, and a game
        # start rebuilds widgets anyway, so avoid leaving a stale flag set.
        if _session.in_game:
            _pending.settings_reload.request()

    # Re-broadcast the current game state on demand. The web app sends this
    # request the moment a Live-board client connects without cached state
    # (e.g. after a web-service restart): the game->web socket is one-way with
    # no replay, so without an explicit pull the Live board would stay blank
    # until the next physical move. Responding immediately fills it at once.
    def _on_game_state_requested():
        """A web client connected and asked for the current game state."""
        log.debug("[Main] Web requested current game state, re-broadcasting")
        from universalchess.services.chess_game import get_chess_game_service

        get_chess_game_service().broadcast_state()

    # Re-broadcast the current Bluetooth status on demand. The web Connectivity
    # page sends this when it mounts (or after a web-service restart) without a
    # cached snapshot; the board -> web broadcast is one-way with no replay, so
    # this pulls the live engine state immediately.
    def _on_bt_status_requested():
        """A web client asked for the current Bluetooth status."""
        log.debug("[Main] Web requested current Bluetooth status, re-broadcasting")
        from universalchess.managers.bluetooth_status_state import get_bluetooth_status_state

        get_bluetooth_status_state().republish()

    # Re-broadcast the current battery status on demand. The web battery
    # indicator sends this when it mounts (or after a web-service restart)
    # without a cached snapshot; the board -> web broadcast is one-way with no
    # replay, so this pushes the current level/charger state immediately.
    def _on_battery_status_requested():
        """A web client asked for the current battery status."""
        log.debug("[Main] Web requested current battery status, re-broadcasting")
        _broadcast_battery_status()

    # Re-broadcast the current clock on demand. The web LiveBoard sends this when
    # it mounts (or after a web-service restart) without a cached snapshot; the
    # board -> web broadcast is one-way with no replay, so this pushes the current
    # times immediately instead of waiting for the next tick.
    def _on_clock_status_requested():
        """A web client asked for the current clock status."""
        log.debug("[Main] Web requested current clock status, re-broadcasting")
        _broadcast_clock_status()

    try:
        from universalchess.services.game_broadcast import get_settings_subscriber

        settings_subscriber = get_settings_subscriber()
        settings_subscriber.add_callback(_on_settings_changed)
        settings_subscriber.add_request_callback(_on_game_state_requested)
        settings_subscriber.add_bt_status_request_callback(_on_bt_status_requested)
        settings_subscriber.add_battery_status_request_callback(_on_battery_status_requested)
        settings_subscriber.add_clock_status_request_callback(_on_clock_status_requested)
        settings_subscriber.add_command_callback(_on_board_command)
        settings_subscriber.start()
        log.info("[Main] Settings subscriber started (hot reload enabled)")
    except Exception:
        # Continue anyway - hot reload is optional
        log.exception("[Main] Failed to start settings subscriber")

    # Mirror Chromecast state changes to the web Connectivity page. Observe the
    # always-present state singleton (not the lazily-created service) so the web
    # reflects start/stop/error transitions owned by the board process.
    from universalchess.state import get_chess_clock, get_chromecast, get_system

    get_chromecast().add_observer(_broadcast_chromecast_state)

    # Mirror battery level/charger changes to the web navbar indicator. The
    # SystemPollingService updates SystemState every 5s; this observer pushes
    # each change to the web over the game socket (board -> web).
    get_system().on_battery_change(_broadcast_battery_status)

    # Mirror the live clock to the web LiveBoard. Broadcast on every tick (so the
    # web can re-sync its interpolation each second) and on every state change
    # (start / pause / resume / turn switch), matching the e-paper clock widget's
    # own observers (board -> web).
    clock_state = get_chess_clock()
    clock_state.on_tick(_broadcast_clock_status)
    clock_state.on_tick(_persist_ticking_clock)
    clock_state.on_state_change(_broadcast_clock_status)

    try:
        log.info("[Main] Initializing ConnectionManager...")
        _services.connection_manager = ConnectionManager()
        log.info("[Main] ConnectionManager initialized")
    except Exception as e:
        log.error(f"[Main] Failed to initialize ConnectionManager: {e}", exc_info=True)
        raise

    # The panel and its splash came up during bootstrap, before this module was
    # imported. The splash is None when no controller could drive the panel;
    # board.display_manager is then the Manager whose init failed, which paints
    # nothing, so the board runs headless.
    splash = startup_splash.current()

    log.info("=" * 60)
    log.info("Universal Chess Starting")
    log.info("=" * 60)
    log.info("")

    # Persistent event-log marker: records each board start (with version) in the
    # Settings event-log viewer. Running as the service user, this also creates
    # the events file under that ownership early, so the root-run self-heal only
    # ever appends to a service-user-owned file (it bypasses permissions). The
    # version read is the only part that can fail; log_event is best-effort.
    from universalchess.services.event_log import log_event
    from universalchess.services.update_service import VERSION_FILE

    try:
        _version = VERSION_FILE.read_text().strip()
    except OSError:
        _version = "unknown"
    log_event("system", f"Board service started (v{_version})", level="info")
    log.info("Configuration:")
    log.info(f"  Device name:       {args.device_name}")
    log.info(f"  BLE:               {'Disabled' if args.no_ble else 'Enabled'}")
    log.info(f"  RFCOMM:            {'Disabled' if args.no_rfcomm else 'Enabled'}")
    log.info(f"  Relay mode:        {'Enabled' if args.relay else 'Disabled'}")
    if args.relay:
        log.info(f"  Shadow target:     {args.shadow_target}")
    log.info("")
    log.info("=" * 60)

    # Subscribe to board events - main.py is the single subscriber and routes events
    try:
        log.info("[Main] Subscribing to board events...")
        startup_splash.note("splash.events")
        board.subscribeEvents(
            key_callback, field_callback
        )  # Uses INACTIVITY_TIMEOUT_SECONDS default
        log.info("[Main] Board events subscribed")
    except Exception as e:
        log.error(f"[Main] Failed to subscribe to board events: {e}", exc_info=True)
        raise

    # Register signal handlers
    log.info("[Main] Registering signal handlers...")
    signal.signal(signal.SIGINT, signal_handler)
    signal.signal(signal.SIGTERM, signal_handler)
    log.info("[Main] Signal handlers registered")

    # Initialize and start services
    try:
        log.info("[Main] Starting services...")
        startup_splash.note("splash.services")

        # Start system polling service (battery, wifi, bluetooth)
        from universalchess.services import get_system_service

        _system_service = get_system_service()
        _system_service.start()
        log.info("[Main] SystemPollingService started")

        # Wi-Fi power saving off on the charger, on on battery. Skipped on a
        # board without Wi-Fi, where every apply would fail and be logged.
        from universalchess.board.wireless_capability import get_wireless_capability

        if get_wireless_capability().has_wifi:
            from universalchess.connectivity.radio import power_save_enabled
            from universalchess.services.wifi_power_save import (
                WifiPowerSaveController,
                set_wifi_power_save,
            )
            from universalchess.state import get_system

            _services.wifi_power_save = WifiPowerSaveController(
                get_system(),
                read_power_save=power_save_enabled,
                apply_power_save=set_wifi_power_save,
            )
            _services.wifi_power_save.start()
            log.info("[Main] Wi-Fi power saving follows the power source")

        # Initialize chess game service (registers for position change callbacks)
        from universalchess.services import get_chess_game_service

        _game_service = get_chess_game_service()
        log.info("[Main] ChessGameService initialized")

    except Exception as e:
        log.error(f"[Main] Failed to start services: {e}", exc_info=True)
        # Continue anyway - services are not critical for basic operation

    # What to bring up, decided once from the hardware and the flags. See
    # app/bluetooth_plan.py for why a board with no controller must not be asked
    # to start any of it.
    bluetooth = plan_bluetooth(
        has_controller=get_wireless_capability().has_bluetooth,
        ble_requested=not args.no_ble,
        rfcomm_requested=not args.no_rfcomm,
    )

    # Resolve the branded adapter alias (Universal Chess <mac tail>) once from the adapter's
    # own MAC and share it with BLE and RFCOMM so both set the same friendly
    # name. Falls back to the device name when the MAC cannot be read, so alias
    # branding never blocks Bluetooth bring-up. The alias is only the friendly
    # name a phone shows; the per-advertisement LocalNames apps discover by
    # (MILLENNIUM CHESS / DGT PEGASUS / Chessnut Air) are unaffected.
    adapter_alias = args.device_name
    if bluetooth.resolve_adapter_alias:
        from universalchess.managers.adapter_alias import resolve_adapter_alias

        resolved_alias = resolve_adapter_alias(log=log)
        adapter_alias = resolved_alias or args.device_name
        # The alias derives from the adapter MAC (a device identifier), so log only
        # how it was determined, not the value itself.
        log.info(
            "[Main] Adapter alias %s",
            "resolved from adapter MAC" if resolved_alias else "using device-name fallback",
        )

    # Setup BLE if enabled
    if bluetooth.start_ble:
        try:
            startup_splash.note("splash.ble")
            log.info("[Main] Initializing BLE manager...")
            _services.ble_manager = BleManager(
                device_name=args.device_name,
                on_data_received=_on_ble_data_received,
                # BLE reports which board it is emulating; that is the client's name.
                on_connected=lambda client_type: _on_client_connected(
                    TRANSPORT_BLE, emulator=client_type
                ),
                on_disconnected=_on_client_disconnected,
                relay_mode=_services.relay_mode,
                on_display_passkey=_on_display_passkey,
                on_confirm_pairing=_confirm_pairing_on_board,
                adapter_alias=adapter_alias,
            )
            log.info("[Main] BleManager created")

            # Create the GLib mainloop here (on the main thread) so that
            # cleanup_and_exit() can quit it.
            log.info("[Main] Creating GLib.MainLoop...")
            _services.mainloop = GLib.MainLoop()
            log.info("[Main] GLib.MainLoop created")

            # Bring BLE up off the startup critical path. ble_manager.start()
            # blocks for ~15s in BlueZ adapter-security calls (btmgmt stalls while
            # bluetoothd owns the management socket); running it inline froze the
            # splash on the "BLE..." stage. start_async() runs the identical setup
            # plus the mainloop on a background daemon thread, so the menu appears
            # immediately while BLE finishes initializing.
            log.info("[Main] Starting BLE manager (async)...")
            _services.ble_manager.start_async(_services.mainloop)
            log.info("[Main] BLE setup/mainloop thread started")
        except Exception as e:
            log.error(f"[Main] Failed to initialize BLE: {e}", exc_info=True)
            raise
    else:
        log.info(f"[Main] BLE not started: {bluetooth.ble_skipped_because}")

    # Setup RFCOMM if enabled
    if bluetooth.start_rfcomm:

        def _on_rfcomm_data(data: bytes):
            """Handle data received from RFCOMM client."""
            _services.connection_manager.receive_data(data, "rfcomm")

        # Create pairing manager. When BLE is enabled, our KeyboardDisplay
        # D-Bus agent (registered by BleManager) is the authoritative pairing
        # agent, so RFCOMM must not spawn bt-agent (which would register itself
        # as the default agent and, lacking KeyboardDisplay capability, prevent
        # passkey display for Bluetooth keyboards). When BLE is disabled there is
        # no D-Bus agent, so bt-agent remains the fallback.
        # RfcommManager.device_name is used solely to set the adapter Alias
        # (via system-alias), so it carries the branded alias. The SDP service
        # name stays args.device_name on the server below.
        rfcomm_pairing_manager = RfcommManager(
            device_name=adapter_alias,
            use_external_agent=not args.no_ble,
        )

        # Create and start RFCOMM server
        _services.rfcomm_server = RfcommServer(
            device_name=args.device_name,
            on_connected=lambda: _on_client_connected(TRANSPORT_RFCOMM),
            on_disconnected=_on_client_disconnected,
            on_data_received=_on_rfcomm_data,
            port=args.port,
            rfcomm_manager=rfcomm_pairing_manager,
            adapter_alias=adapter_alias,
        )
        _services.rfcomm_server.start(splash)
        log.info("[RFCOMM] Server started")
    else:
        log.info(f"[RFCOMM] Not started: {bluetooth.rfcomm_skipped_because}")

    # Start Bluetooth HID keyboard input. Reads paired keyboards via evdev and
    # injects events through the same key_callback the physical buttons use, so
    # navigation works everywhere; typed characters feed an active text field.
    try:
        from universalchess.managers import BluetoothKeyboardManager

        _services.bt_keyboard_manager = BluetoothKeyboardManager(
            on_button=key_callback,
            get_text_sink=_get_keyboard_text_sink,
            on_keyboard_connected=lambda: _on_display_passkey(None),
        )
        _services.bt_keyboard_manager.start()
        log.info("[Main] Bluetooth keyboard manager started")
    except Exception as e:
        log.error(f"[Main] Failed to start Bluetooth keyboard manager: {e}", exc_info=True)

    # Connect to shadow target if relay mode
    if _services.relay_mode:
        startup_splash.note("splash.relay")
        log.info("=" * 60)
        log.info(f"RELAY MODE - Connecting to {shadow_target_name}")
        log.info("=" * 60)

        # Callback for data received from shadow target
        def _on_shadow_data(data: bytes):
            """Handle data received from shadow target."""
            # Compare with emulator if in compare mode (using RemoteController)
            if _game.controller is not None and _game.controller.remote_controller is not None:
                remote = _game.controller.remote_controller
                match, _ = remote.compare_with_shadow(data)
                if match is False:
                    log.error("[Relay] MISMATCH: Emulator response differs from shadow host")
                elif match is True:
                    log.info("[Relay] MATCH: Emulator response matches shadow host")

            # Forward to RFCOMM client if connected
            if _services.rfcomm_connected:
                if not _services.rfcomm_server.send(data):
                    log.error("[Relay] Error sending to RFCOMM client")

            # Forward to BLE client if connected
            if _services.ble_connected:
                _services.ble_manager.send_notification(data)

        def _on_shadow_disconnected():
            """Handle shadow target disconnection."""
            log.warning("[Relay] Shadow target disconnected")

        # Create and start relay manager
        _services.relay_manager = RelayManager(
            target_name=shadow_target_name,
            on_data_from_target=_on_shadow_data,
            on_disconnected=_on_shadow_disconnected,
        )

        def connect_shadow():
            time.sleep(1)
            if _services.relay_manager.connect():
                log.info(f"[Relay] {shadow_target_name} connection established")
            else:
                log.error(f"[Relay] Failed to connect to {shadow_target_name}")
                _lifecycle.stop(f"Relay could not connect to {shadow_target_name}")

        shadow_thread = threading.Thread(target=connect_shadow, daemon=True)
        shadow_thread.start()

        # Configure ConnectionManager for relay mode
        _services.connection_manager.set_relay_manager(
            _services.relay_manager, _services.relay_mode
        )

    log.info("")
    log.info("Ready for connections and user input")
    log.info(f"Device name: {args.device_name}")
    if not args.no_ble:
        log.info("  BLE: Ready for GATT connections")
    if not args.no_rfcomm:
        log.info("  RFCOMM: Initializing in background...")
    log.info("")

    # Restore the exact view the app was in before the last stop. The session
    # snapshot records what the user was looking at (board, coach panel on a
    # move, or the menu with the game paused); the database supplies the game
    # itself. This layered decision replaces the old "resume any incomplete DB
    # game straight to the board" logic so a service restart or shutdown brings
    # the app back up "like nothing happened".
    snapshot = _get_session_snapshot()
    resume_target = _resolve_resume_target(snapshot)
    plan = plan_startup(snapshot, has_resumable_game=resume_target is not None)
    log.info(
        f"[App] Startup plan: {plan} (app_view={snapshot.app_view}, "
        f"game_db_id={snapshot.game_db_id})"
    )

    # Crash-loop guard: if applying the saved view keeps crashing the boot, stop
    # re-applying it. Persist an incremented attempt BEFORE the restore so a
    # crash is counted; the counter is reset once the app reaches steady state
    # (see the main loop). When the guard trips, plan_startup has already
    # returned the safe default, so clear the poison view-state for future boots.
    if plan.fell_back:
        log.warning(
            "[App] Session restore repeatedly failed; falling back to "
            "the safe default and clearing saved view-state"
        )
        snapshot.app_view = VIEW_NONE
        snapshot.game_db_id = 0
        snapshot.analysis_selection = 0
        snapshot.restore_attempts = 0
        snapshot.save()
    elif snapshot.app_view != VIEW_NONE:
        snapshot.restore_attempts += 1
        snapshot.save()

    # Capture the saved menu navigation path before any game resume clears it
    # (resume -> _start_game_mode -> _clear_menu_state), so the paused-menu case
    # can reopen the exact submenu afterwards.
    ctx = _get_menu_context()
    # Inject the process-wide navigation context into the menu engine so every
    # restorable container it enters is recorded onto this one context (and the
    # saved chain is auto-descended on restore). Done once here at the
    # composition root; the engine stays decoupled from the app otherwise.
    from universalchess.menus.board_context import set_nav_context

    set_nav_context(ctx)
    saved_menu_path = ctx.get_restore_path() if plan.restore_menu_path else []

    if plan.resume_game and resume_target is not None:
        if startup_splash.current():
            startup_splash.note("splash.resuming")
            # Hold the message long enough to be read before the game paints.
            time.sleep(0.5)
        if _resume_game(resume_target):
            log.info("[App] Successfully resumed game")
            _session.enter_game()
            if plan.suspend_after_resume:
                # Paused game behind the menu: build the managers so RESUME
                # continues the game, then suspend so the menu (not the board)
                # shows with the clock paused.
                _suspend_game()
            elif plan.analysis_selection > 0 and _game.display:
                # Reopen the coach panel on the exact move the user was reviewing.
                _game.display.select_analysis_ply(plan.analysis_selection)
        else:
            log.warning("[App] Failed to resume game, showing menu")
            _session.show_menu()
    else:
        if startup_splash.current():
            startup_splash.note("splash.ready")
            # Hold the message long enough to be read before the menu paints.
            time.sleep(0.3)
        _session.show_menu()

    # Set up menu restoration for the main loop.
    startup_restore = StartupRestore()
    if _session.state == AppState.MENU and plan.restore_menu_path:
        if plan.suspend_after_resume:
            # A game was resumed then suspended: reopen the exact submenu via the
            # same one-shot path used by in-session suspend/resume. _start_game_mode
            # cleared the live MenuContext, so the pre-captured path is used.
            _session.capture_menu_path(saved_menu_path)
        else:
            startup_restore = plan_startup_restore(
                saved_menu_path, settings_entry_for_token=_settings_entry_for_token
            )
            log.info(
                f"[App] Will restore menu position (settings={startup_restore.to_settings},"
                f" submenu={startup_restore.settings_submenu},"
                f" positions={startup_restore.to_positions},"
                f" full_path={ctx.path_str()})"
            )

    _startup_completed_at = time.monotonic()

    _uncaught_main_loop_error = False
    try:
        loop_pass = functools.partial(
            _main_loop_pass, ctx, snapshot, startup_restore, _startup_completed_at
        )
        while _lifecycle.keep_running:
            _run_main_loop_pass(loop_pass)

    except KeyboardInterrupt:
        log.info("[App] Interrupted by Ctrl+C")
    except Exception:
        log.exception("[App] Error in main loop")
        _uncaught_main_loop_error = True
    finally:
        # A non-zero SystemExit propagating into this finally means the
        # return-from-Centaur fallback asked systemd to restart us
        # (Restart=on-failure) because `sudo systemctl restart` was unavailable
        # on a stock board. Adopt its code so cleanup_and_exit does not force
        # exit(0) and swallow it -- otherwise systemd sees a clean stop and the
        # board stays dead. Captured before the import below, which does not
        # touch the in-flight exception. See services.power.restart_exit_code.
        _pending_exc = sys.exc_info()[1]
        from universalchess.services.power import process_exit_code

        _restart_code = process_exit_code(
            _pending_exc, uncaught_main_loop_error=_uncaught_main_loop_error
        )
        # Check if shutdown was requested from events thread (e.g., LONG_PLAY key)
        if _lifecycle.shutdown_requested:
            cleanup_and_exit("LONG_PLAY shutdown requested", system_shutdown=True)
        else:
            cleanup_and_exit("Main loop ended", exit_code=_restart_code)


if __name__ == "__main__":
    main()
