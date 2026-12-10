# Copyright (C) 2025-2026 Adrian Dybwad
#
# This file is part of the Universal-Chess project
# ( https://github.com/adrian-dybwad/Universal-Chess )
#
# Licensed under the GNU General Public License v3.0 or later.
# See LICENSE.md for details.

"""Engine manager menu helpers.

The board does not install engines. The web process owns every install -- it runs
the build, holds the persisted install state, and writes the resume points -- and
these screens ask it to act and render what it reports. That is what lets an
install started on the board be stopped from a phone, and one started from a phone
be stopped on the board.

The progress screen is the board's one long-blocking view: a source build can run
for an hour. It polls the key queue while it waits, the same way the shutdown
countdown does, and offers two ways out. BACK leaves the install running, because
waiting an hour in front of one screen is not a reasonable price for having
started a build; the status bar carries it from there and the engine's own screen
offers a way back. TICK opens the options, which is where Stop lives -- a build is
expensive to lose to a stray press, and a named row is discoverable in a way an
undocumented key is not.

Discard is offered once an install has stopped, and only then: deleting a tree a
compiler still holds open races the build instead of reclaiming finished work.
"""

import os
import time
from collections.abc import Callable
from typing import Any

from universalchess.epaper import SplashScreen
from universalchess.epaper.framework.render_wait import wait_for_render
from universalchess.epaper.icon_menu import IconMenuEntry
from universalchess.i18n import t
from universalchess.managers.menu import MenuSelection, is_break_result
from universalchess.managers.menu_memory import MenuCursorMemory, run_remembered_menu_loop
from universalchess.services import install_resume
from universalchess.services.install_control import get_install_control
from universalchess.utils.holders import Lazy

# Poll interval for the install progress screen. Paces the e-paper refresh and
# bounds how long a key press waits to be noticed.
_PROGRESS_POLL_SECONDS = 0.5

# Progress text is truncated to what the splash can show on one line.
_PROGRESS_LINE_CHARS = 28
_ERROR_LINE_CHARS = 30

# How long a message the user must read stays on screen before the menu returns.
_MESSAGE_DWELL_SECONDS = 3

# How long to wait for a splash to reach the panel before carrying on regardless.
_SPLASH_RENDER_TIMEOUT_SECONDS = 2.0

# Resume points for paused installs, read by the engine detail screen. Bound to
# the real engine build directory; injectable so tests stay out of /opt.

# Heading shown above each strength group. The panel has no colour or badges to
# carry a grouping, so the group is stated in a row of its own; without it a
# 1900-rated novelty engine reads as a peer of the strongest engine in the
# catalog. Keyed by the tier the shared view assigns.
TIER_HEADING_KEYS = {
    "top": "engine.tier_top",
    "strong": "engine.tier_strong",
    "specialty": "engine.tier_specialty",
}

# Operator-added engines get their own heading rather than joining a strength
# band: they carry no rating, so no band describes them.
CUSTOM_HEADING = "Custom"

# First row on the engine list: the shared 3–5-piece Syzygy folder. Kept out of
# the catalog view so an engine named "syzygy" cannot collide with it.
# First rows on the engine list: shared Hash/Threads, then the Syzygy folder.
# Keys are not engine names so a custom engine cannot collide with them.
SYZYGY_MENU_KEY = "syzygy"
ENGINE_DEFAULTS_MENU_KEY = "engine_defaults"
ENGINES_MENU_ID = "settings.engines"
ENGINE_DEFAULTS_MENU_ID = "settings.engines.defaults"
SYZYGY_MENU_ID = "settings.engines.syzygy"

_HASH_STEPS = (16, 32, 64, 128, 256, 512, 1024)
_THREAD_STEPS = (1, 2, 3, 4, 6, 8)
_OVERHEAD_STEPS = (10, 50, 100, 200, 500)


def _next_step(current: int, steps: tuple, cap: int | None = None) -> int:
    allowed = [step for step in steps if cap is None or step <= cap] or list(steps[:1])
    if current in allowed:
        return allowed[(allowed.index(current) + 1) % len(allowed)]
    for step in allowed:
        if step > current:
            return step
    return allowed[0]


def engine_defaults_list_entry(snapshot: dict[str, Any] | None = None) -> IconMenuEntry:
    """Engine-list row for app-wide Hash and Threads."""
    from universalchess.services import engine_defaults

    status = snapshot if snapshot is not None else engine_defaults.status()
    detail = t(
        "engine.defaults_detail",
        hash=status.get("hash") or 0,
        threads=status.get("threads") or 0,
    )
    return IconMenuEntry(
        key=ENGINE_DEFAULTS_MENU_KEY,
        label=f"{t('engine.defaults')}\n{detail}",
        icon_name="settings",
        enabled=True,
        selectable=True,
        height_ratio=0.8,
        layout="horizontal",
        font_size=12,
    )


def handle_engine_defaults_menu(
    menu_manager,
    *,
    read_status: Callable[[], dict[str, Any]] | None = None,
    set_values: Callable[[dict[str, Any]], None] | None = None,
    cursor_memory: MenuCursorMemory,
) -> MenuSelection | None:
    """Detail screen: Hash, Threads, Move Overhead. Probe knobs live under Tablebases.

    Reopens on the row the cursor was last on, kept in ``cursor_memory``.
    """
    from universalchess.services import engine_defaults

    read_status = read_status or engine_defaults.status
    set_values = set_values or engine_defaults.set_values

    def build_entries():
        status = read_status()
        hash_mb = int(status.get("hash") or 0)
        entries = [
            IconMenuEntry(
                key="note",
                label=t("engine.defaults_note"),
                icon_name="info",
                enabled=True,
                selectable=False,
                height_ratio=1.0,
                layout="horizontal",
                font_size=11,
            ),
        ]
        # Above the 16 MB default on a low-RAM board: NNUE + large hash can thrash.
        if status.get("constrained") and hash_mb > engine_defaults.DEFAULT_HASH_MB:
            entries.append(
                IconMenuEntry(
                    key="hash_warn",
                    label=t(
                        "engine.defaults_hash_constrained",
                        ram=status.get("ram_mb") or 0,
                        safe=engine_defaults.DEFAULT_HASH_MB,
                    ),
                    icon_name="info",
                    enabled=True,
                    selectable=False,
                    height_ratio=1.2,
                    layout="horizontal",
                    font_size=11,
                )
            )
        entries.extend(
            [
                IconMenuEntry(
                    key="hash",
                    label=t("engine.defaults_hash", value=hash_mb),
                    icon_name="settings",
                    enabled=True,
                    selectable=True,
                    height_ratio=0.8,
                    layout="horizontal",
                    font_size=12,
                ),
                IconMenuEntry(
                    key="threads",
                    label=t("engine.defaults_threads", value=status.get("threads") or 0),
                    icon_name="settings",
                    enabled=True,
                    selectable=True,
                    height_ratio=0.8,
                    layout="horizontal",
                    font_size=12,
                ),
                IconMenuEntry(
                    key="overhead",
                    label=t(
                        "engine.defaults_overhead",
                        value=status.get("move_overhead") or 0,
                    ),
                    icon_name="settings",
                    enabled=True,
                    selectable=True,
                    height_ratio=0.8,
                    layout="horizontal",
                    font_size=12,
                ),
            ]
        )
        return entries

    def handle_selection(result: MenuSelection):
        status = read_status()
        if result.key == "hash":
            cap = int(status.get("hash_max_mb") or _HASH_STEPS[-1])
            set_values(
                {
                    "hash": _next_step(int(status.get("hash") or 0), _HASH_STEPS, cap),
                }
            )
        elif result.key == "threads":
            set_values(
                {
                    "threads": _next_step(int(status.get("threads") or 0), _THREAD_STEPS),
                }
            )
        elif result.key == "overhead":
            set_values(
                {
                    "move_overhead": _next_step(
                        int(status.get("move_overhead") or 0), _OVERHEAD_STEPS
                    ),
                }
            )

    return run_remembered_menu_loop(
        menu_manager,
        build_entries,
        handle_selection,
        memory=cursor_memory,
        menu_id=ENGINE_DEFAULTS_MENU_ID,
        initial_index=1,
    )


def tablebases_list_entry(snapshot: dict[str, Any] | None = None) -> IconMenuEntry:
    """Engine-list row for the shared tablebase folder.

    The subtitle is presence, not the toggle: whether the files are on disk is
    what a user scanning the list needs, and the detail screen holds Use /
    Download / Remove.
    """
    from universalchess.services import syzygy

    status = snapshot if snapshot is not None else syzygy.status()
    if status["ready"]:
        detail = t("engine.syzygy_ready")
    elif status["present"]:
        detail = t(
            "engine.syzygy_partial",
            present=status["present"],
            expected=status["expected"],
        )
    else:
        detail = t("engine.syzygy_missing")
    return IconMenuEntry(
        key=SYZYGY_MENU_KEY,
        label=f"{t('engine.syzygy')}\n{detail}",
        icon_name="engine",
        enabled=True,
        selectable=True,
        height_ratio=0.8,
        layout="horizontal",
        font_size=12,
    )


def handle_syzygy_menu(
    menu_manager,
    log,
    *,
    read_status: Callable[[], dict[str, Any]] | None = None,
    set_enabled: Callable[[bool], None] | None = None,
    start_download: Callable[[], tuple[bool, str]] | None = None,
    cancel_download: Callable[[], None] | None = None,
    delete_tables: Callable[[], int] | None = None,
    cursor_memory: MenuCursorMemory,
) -> MenuSelection | None:
    """Detail screen: warning, use toggle, download/remove.

    Reopens on the row the cursor was last on, kept in ``cursor_memory``.

    Download runs in this process (the web card is the other starter). Progress
    is polled from the in-process status the service already exposes.
    """
    from universalchess.services import syzygy

    read_status = read_status or syzygy.status
    set_enabled = set_enabled or syzygy.set_enabled
    start_download = start_download or syzygy.start_download
    cancel_download = cancel_download or syzygy.cancel_download
    delete_tables = delete_tables or syzygy.delete_tables

    def build_entries():
        status = read_status()
        warning = t("engine.syzygy_warning")
        if status.get("constrained"):
            warning = t("engine.syzygy_constrained", ram=status.get("ram_mb") or 0)
        use_value = t("common.enabled") if status["enabled"] else t("common.disabled")
        entries = [
            IconMenuEntry(
                key="warning",
                label=warning,
                icon_name="info",
                enabled=True,
                selectable=False,
                height_ratio=1.2,
                layout="horizontal",
                font_size=11,
            ),
            IconMenuEntry(
                key="use",
                label=t("engine.syzygy_use", value=use_value),
                icon_name="settings",
                enabled=True,
                selectable=True,
                height_ratio=0.8,
                layout="horizontal",
                font_size=12,
            ),
        ]
        if status["downloading"]:
            entries.append(
                IconMenuEntry(
                    key="stop",
                    label=t("engine.syzygy_stop"),
                    icon_name="engine",
                    enabled=True,
                    selectable=True,
                    height_ratio=0.8,
                    layout="horizontal",
                    font_size=12,
                )
            )
        elif not status["ready"]:
            entries.append(
                IconMenuEntry(
                    key="download",
                    label=t("engine.syzygy_download"),
                    icon_name="engine",
                    enabled=True,
                    selectable=True,
                    height_ratio=0.8,
                    layout="horizontal",
                    font_size=12,
                )
            )
        if status["present"] > 0 and not status["downloading"]:
            entries.append(
                IconMenuEntry(
                    key="delete",
                    label=t("engine.syzygy_delete"),
                    icon_name="engine",
                    enabled=True,
                    selectable=True,
                    height_ratio=0.8,
                    layout="horizontal",
                    font_size=12,
                )
            )
        return entries

    def handle_selection(result: MenuSelection):
        status = read_status()
        if result.key == "use":
            set_enabled(not status["enabled"])
            return
        if result.key == "download":
            accepted, message = start_download()
            if not accepted:
                log.warning("[syzygy] download refused: %s", message)
            return
        if result.key == "stop":
            cancel_download()
            return
        if result.key == "delete":
            delete_tables()
            return
        return

    return run_remembered_menu_loop(
        menu_manager,
        build_entries,
        handle_selection,
        memory=cursor_memory,
        menu_id=SYZYGY_MENU_ID,
        initial_index=1,
    )


# Teaser length for the description shown under a row.
_TEASER_CHARS = 60


def board_engine_rows() -> list[Any]:
    """Read this device's engine list through the shared view.

    Imports are deferred for the reason the resume store is: pulling the install
    stack in at module import time would load it into every menu import.

    The board shows the failure reason code as recorded. The web redacts it,
    because that endpoint is reachable unauthenticated and the underlying text
    carries absolute paths; a user standing at the board is already looking at
    the device the path describes.
    """
    from universalchess.managers.engine_manager import (
        get_current_arch,
        get_engine_manager,
        host_has_neon,
    )
    from universalchess.services.custom_engine_registry import CUSTOM_ENGINE_STORE
    from universalchess.services.engine_catalog_view import build_engine_rows
    from universalchess.services.engine_failure_record import STORE as FAILURE_STORE

    def failure_payload(engine_name):
        failure = FAILURE_STORE.get(engine_name)
        if failure is None:
            return None
        return {"reason_code": failure.reason_code, "dismissed": failure.dismissed}

    def custom_binary_installed(custom):
        from universalchess.managers.engine_manager import ENGINES_DIR
        from universalchess.utils.safe_path import safe_under_base

        binary = safe_under_base(ENGINES_DIR, custom.id)
        return binary is not None and os.path.exists(binary) and os.access(binary, os.X_OK)

    return build_engine_rows(
        engine_manager=get_engine_manager(),
        arch=get_current_arch(),
        has_neon=host_has_neon(),
        resume_store=_resume_store(),
        custom_store=CUSTOM_ENGINE_STORE,
        failure_payload=failure_payload,
        custom_binary_installed=custom_binary_installed,
    )


def build_engine_list_entries(rows) -> list[IconMenuEntry]:
    """Render the shared engine rows as board menu entries.

    Order and grouping are not decided here -- the rows arrive in the order both
    surfaces present them, and each states its own group. This function only
    turns a row into what appears on the panel, so the board and the web cannot
    disagree about which engines exist or how they rank.

    A heading is emitted whenever the group changes rather than once per tier, so
    a group with nothing in it produces no heading at all.

    Args:
        rows: Engine rows from :mod:`engine_catalog_view`, already ordered.

    Returns:
        Heading and engine entries, ready for the menu loop.

    """
    entries: list[IconMenuEntry] = []
    current_group = None

    for row in rows:
        group = CUSTOM_HEADING if row.is_custom else t(TIER_HEADING_KEYS[row.tier])
        if group != current_group:
            current_group = group
            entries.append(
                IconMenuEntry(
                    key=f"heading:{group}",
                    label=group,
                    icon_name="engine",
                    enabled=True,
                    selectable=False,
                    height_ratio=0.8,
                    layout="horizontal",
                    font_size=12,
                    bold=True,
                )
            )
        entries.append(_engine_entry(row))

    return entries


def _engine_entry(row) -> IconMenuEntry:
    """Render one engine row.

    An engine this device cannot build is shown disabled rather than hidden, so
    the catalog reads the same everywhere and the reason is answerable. It was
    previously offered as a normal Install row; the install is refused up front,
    so pressing it destroyed nothing, but the refusal was the only way to find
    out.
    """
    description = row.description or ""
    teaser = (
        description[:_TEASER_CHARS] + "..." if len(description) > _TEASER_CHARS else description
    )

    return IconMenuEntry(
        key=row.name,
        label=f"{row.display_name}{_status_suffix(row)}\n{_status_line(row)}",
        icon_name="checkbox_checked" if row.installed else "checkbox_empty",
        enabled=row.supported,
        selectable=True,
        height_ratio=2.0,
        layout="horizontal",
        font_size=11,
        description=teaser,
        description_font_size=10,
    )


def _status_suffix(row) -> str:
    """Build time, shown only when there is a build left to do."""
    if row.installed or not row.supported:
        return ""
    return f" (~{row.estimated_install_minutes}m)"


def _status_line(row) -> str:
    """The second line: whatever the user most needs to know about this engine.

    Ordered by how much it changes what they would do. A row this device cannot
    build says so first, since nothing else about it is actionable. A broken
    install outranks a paused one because it affects an engine already in use.
    Otherwise the engine's own summary, which is what the line normally carries.
    """
    if not row.supported:
        return row.unsupported_reason or t("engine.not_supported")
    if row.needs_repair:
        return t("engine.needs_repair")
    if row.resume_point is not None:
        return t("engine.paused_at", percent=row.resume_point.percent)
    return row.summary or ""


def _build_resume_store() -> install_resume.ResumePointStore:
    """Build the resume-point store over the engine build directory.

    Deferred because importing the engine manager at module import time would pull
    the whole install stack into every menu import.
    """
    from universalchess.managers.engine_manager import BUILD_TMP

    return install_resume.ResumePointStore(build_root=BUILD_TMP)


_resume_stores: Lazy[install_resume.ResumePointStore] = Lazy(_build_resume_store)


def _resume_store() -> install_resume.ResumePointStore:
    """Return the shared resume-point store, built on first use."""
    return _resume_stores.get()


def read_install_status() -> dict:
    """Read the install state the web process maintains.

    Re-read from disk each time: this process is not the writer, so a cached
    answer would freeze the board's progress at whatever the file said when the
    screen opened.
    """
    from universalchess.services.engine_install_state import STORE

    return STORE.observed_status_dict()


def _show_splash(board, message: str, what: str):
    """Take over the screen with a message, returning the splash to update.

    The wait exists only so the user sees the screen before the work behind it
    starts; the work itself does not depend on the render, so a slow panel is
    waited out and the work goes on.
    """
    board.display_manager.clear_widgets(addStatusBar=False)
    splash = SplashScreen(
        board.display_manager.update,
        message=message,
        leave_room_for_status_bar=False,
    )
    wait_for_render(
        board.display_manager.add_widget(splash),
        _SPLASH_RENDER_TIMEOUT_SECONDS,
        f"[EngineManager] {what} splash",
    )
    return splash


def show_engine_install_progress(
    engine_name: str,
    display_name: str,
    estimated_minutes: int,
    board,
    log,
    *,
    menu_manager,
    control=None,
    read_status: Callable[[], dict] | None = None,
    resume_at_ref: str | None = None,
) -> bool:
    """Ask the web process to install an engine, then watch it happen.

    A resume is sent as its own request rather than as an install carrying a ref:
    only a resume reuses the preserved build tree, and the ref comes from the
    engine's resume point at the far end.

    Args:
        engine_name: Engine to install.
        display_name: Name to show on screen.
        estimated_minutes: Rough build time, shown before progress starts.
        board: Board module.
        log: Logger instance.
        menu_manager: Used for the options and keep-or-discard menus.
        control: Install-control client; defaults to the shared one.
        read_status: Reads the shared install state; defaults to the real file.
        resume_at_ref: Set when continuing a paused install, in which case a
            resume is requested instead of a fresh install.

    Returns:
        True only if the install completed successfully while this screen was
        open. False if it failed, was stopped, was refused, or was left running.

    """
    control = control if control is not None else get_install_control()
    read_status = read_status if read_status is not None else read_install_status

    if resume_at_ref is not None:
        log.info(f"[EngineManager] Requesting resume of {engine_name} at {resume_at_ref!r}")
        result = control.resume(engine_name)
    else:
        log.info(
            f"[EngineManager] Requesting install of {engine_name} (est. {estimated_minutes} min)"
        )
        result = control.install(engine_name)

    if not result.accepted:
        # Refused by the owner of the install state -- another install running, an
        # unknown engine, a web service that is down. Watching anyway would show
        # progress for a build that was never dispatched.
        log.warning(f"[EngineManager] {engine_name} install refused: {result.message}")
        board.beep(board.SOUND_GENERAL, event_type="error")
        _show_splash(
            board,
            t("engine.cannot_install", engine=display_name, error=result.message),
            f"{display_name} refusal",
        )
        time.sleep(_MESSAGE_DWELL_SECONDS)
        return False

    return _watch_install(
        engine_name,
        display_name,
        estimated_minutes,
        board,
        log,
        menu_manager=menu_manager,
        control=control,
        read_status=read_status,
    )


def watch_engine_install_progress(
    engine_name: str,
    display_name: str,
    estimated_minutes: int,
    board,
    log,
    *,
    menu_manager,
    control=None,
    read_status: Callable[[], dict] | None = None,
) -> bool:
    """Reopen the progress screen for an install that is already running.

    The counterpart to leaving one running with BACK. Requests nothing: the
    install is in flight, and asking again would be refused as a concurrent
    install and reported over a build that is going perfectly well.
    """
    return _watch_install(
        engine_name,
        display_name,
        estimated_minutes,
        board,
        log,
        menu_manager=menu_manager,
        control=control if control is not None else get_install_control(),
        read_status=read_status if read_status is not None else read_install_status,
    )


def _watch_install(
    engine_name, display_name, estimated_minutes, board, log, *, menu_manager, control, read_status
) -> bool:
    """Render the shared install state until the install ends or the user leaves."""
    progress_splash = _show_splash(
        board,
        t("engine.installing_estimate", engine=display_name, minutes=estimated_minutes),
        f"{display_name} install",
    )

    last_rendered = None
    stop_requested = False
    status = read_status()
    while status["active"] and status["engine"] == engine_name:
        rendered = (status["percent"], status["message"])
        if rendered != last_rendered and not stop_requested:
            last_rendered = rendered
            message = (status["message"] or t("engine.working"))[:_PROGRESS_LINE_CHARS]
            progress_splash.set_message(
                t(
                    "engine.installing",
                    engine=display_name,
                    percent=status["percent"],
                    detail=message,
                )
            )

        key = board.get_controller().get_next_key(timeout=0.0)
        if key == board.Key.BACK:
            log.info(f"[EngineManager] Leaving the {engine_name} install running")
            return False
        # Only the first stop does anything: it is cooperative and the build takes
        # a moment to wind down, and asking twice would mean nothing different.
        if key == board.Key.TICK and not stop_requested:
            stop_requested = _offer_stop(
                engine_name,
                display_name,
                board,
                log,
                menu_manager=menu_manager,
                control=control,
                splash=progress_splash,
            )

        time.sleep(_PROGRESS_POLL_SECONDS)
        status = read_status()

    return _report_ending(
        engine_name,
        display_name,
        status,
        board,
        log,
        menu_manager=menu_manager,
        control=control,
        splash=progress_splash,
    )


def _offer_stop(engine_name, display_name, board, log, *, menu_manager, control, splash) -> bool:
    """Show the running-install options and act on the choice. True if stopped.

    Discard is deliberately absent: the build holds its tree open and is still
    writing to it, so deleting it here would race the compiler rather than
    reclaim finished work. It is offered once the install has actually stopped.
    """
    entries = [
        IconMenuEntry(
            key="stop",
            label=t("engine.stop_install", engine=display_name),
            icon_name="cancel",
            enabled=True,
            selectable=True,
            height_ratio=1.0,
            layout="horizontal",
            font_size=14,
        ),
        IconMenuEntry(
            key="keep",
            label=t("engine.keep_installing"),
            icon_name="undo",
            enabled=True,
            selectable=True,
            height_ratio=1.0,
            layout="horizontal",
            font_size=14,
        ),
    ]
    choice = menu_manager.show_menu(entries, initial_index=0)
    if getattr(choice, "key", choice) != "stop":
        return False

    log.info(f"[EngineManager] Stop requested for the {engine_name} install")
    board.beep(board.SOUND_GENERAL)
    splash.set_message(t("engine.stopping", engine=display_name))
    result = control.stop()
    if not result.accepted:
        log.warning(f"[EngineManager] Stop refused: {result.message}")
        splash.set_message(t("engine.could_not_stop", engine=display_name, error=result.message))
    return result.accepted


def _report_ending(
    engine_name, display_name, status, board, log, *, menu_manager, control, splash
) -> bool:
    """Say how the install ended, and offer to reclaim the tree if it stopped."""
    if status["engine"] != engine_name:
        # The shared state has moved on to another install, started while this one
        # was ending. Its record says nothing about how this install finished, and
        # an active install carries no result, so reading one out would report a
        # stranger's build as this one's failure.
        log.info(
            f"[EngineManager] {engine_name} install ended; the board is now "
            f"showing {status['engine']!r}"
        )
        return False

    if status["stopped"]:
        # A stop is not a failure. Reporting it through the error branch would tell
        # the user their own choice went wrong, and show whatever error text the
        # last failed install happened to leave behind.
        log.info(f"[EngineManager] Installation of {engine_name} stopped by the user")
        board.beep(board.SOUND_GENERAL)
        splash.set_message(
            t("engine.install_stopped", engine=display_name, percent=status["percent"])
        )
        _offer_discard(
            engine_name,
            display_name,
            log,
            menu_manager=menu_manager,
            control=control,
            splash=splash,
        )
        return False

    succeeded = bool((status["result"] or {}).get("success"))
    if succeeded:
        board.beep(board.SOUND_GENERAL)
        splash.set_message(t("engine.installed_splash", engine=display_name))
        time.sleep(1.5)
        return True

    error = (status["result"] or {}).get("error") or status["message"] or t("engine.unknown_error")
    log.error(f"[EngineManager] Installation of {engine_name} failed: {error}")
    board.beep(board.SOUND_GENERAL, event_type="error")
    splash.set_message(t("engine.install_failed", error=error[:_ERROR_LINE_CHARS]))
    time.sleep(_MESSAGE_DWELL_SECONDS)
    return False


def _offer_discard(engine_name, display_name, log, *, menu_manager, control, splash) -> None:
    """Offer to reclaim the stopped install's tree, defaulting to keeping it.

    Offered here because this is the moment the user knows whether they want the
    work back, and the only point at which they are already looking at how far it
    got; making them navigate back into the engine to reclaim the disk means most
    never will.

    The menu is itself the confirmation, with Keep focused: discard cannot be
    undone, so the destructive row is the one that takes a deliberate move to
    reach, exactly as the detail screen's prompt defaults to Cancel.
    """
    entries = [
        IconMenuEntry(
            key="keep",
            label=t("engine.keep_paused"),
            icon_name="undo",
            enabled=True,
            selectable=True,
            height_ratio=1.0,
            layout="horizontal",
            font_size=14,
        ),
        IconMenuEntry(
            key="discard",
            label=t("engine.discard_build", engine=display_name),
            icon_name="cancel",
            enabled=True,
            selectable=True,
            height_ratio=1.0,
            layout="horizontal",
            font_size=14,
        ),
    ]
    choice = menu_manager.show_menu(entries, initial_index=0)
    if getattr(choice, "key", choice) != "discard":
        return

    log.info(f"[EngineManager] Discarding the stopped {engine_name} install")
    result = control.discard(engine_name)
    splash.set_message(
        t("engine.build_discarded", engine=display_name)
        if result.accepted
        else t("engine.could_not_discard", error=result.message)
    )
    time.sleep(_MESSAGE_DWELL_SECONDS if not result.accepted else 1.5)


def confirm_discard_install(menu_manager, display_name: str = "") -> bool:
    """Show a Discard/Cancel confirmation and return True only if Discard is chosen.

    Discarding deletes a build tree that may hold an hour of compiling and cannot
    be undone, and its row sits next to Resume on a four-button device. The
    highlight defaults to Cancel so a stray confirmation press cannot destroy the
    work the user meant to continue; any non-Discard outcome is a refusal.
    """
    prompt = (
        t("engine.discard_paused_named", engine=display_name)
        if display_name
        else t("engine.discard_paused_prompt")
    )
    entries = [
        IconMenuEntry(
            key="prompt",
            label=prompt,
            icon_name="cancel",
            enabled=True,
            selectable=False,
            font_size=12,
        ),
        IconMenuEntry(key="Discard", label=t("engine.discard"), icon_name="cancel", enabled=True),
        IconMenuEntry(key="Cancel", label=t("common.cancel"), icon_name="undo", enabled=True),
    ]
    result = menu_manager.show_menu(entries, initial_index=2)
    key = getattr(result, "key", result)
    return key == "Discard"


def handle_engine_detail_menu(
    engine,
    menu_manager,
    board,
    log,
    show_install_progress: Callable,
    resume_store=None,
    control=None,
    read_status: Callable[[], dict] | None = None,
    watch_install_progress: Callable | None = None,
) -> MenuSelection | None:
    """Handle engine detail submenu.

    Shows the engine description and its install/uninstall option; the option to
    resume or discard a paused install; or, while this engine is installing, the
    way back to its progress screen.

    Args:
        engine: The engine's row from the shared catalog view -- the same value
            the list screen rendered, so the two cannot describe it differently.
        menu_manager: Menu manager instance
        board: Board module
        log: Logger instance
        show_install_progress: Callback that requests an install and watches it
        resume_store: Source of paused-install records. Defaults to the shared
            store over the real build directory; injectable for tests.
        control: Install-control client; defaults to the shared one.
        read_status: Reads the shared install state; defaults to the real file.
        watch_install_progress: Callback that watches an install already running.

    Returns:
        MenuSelection if break, None otherwise

    """
    from universalchess.managers.engine_manager import get_engine_manager

    engine_manager = get_engine_manager()
    engine_name = engine.name
    display_name = engine.display_name
    resume_store = resume_store if resume_store is not None else _resume_store()
    control = control if control is not None else get_install_control()
    read_status = read_status if read_status is not None else read_install_status
    watch_progress = (
        watch_install_progress
        if watch_install_progress is not None
        else watch_engine_install_progress
    )

    def is_installing_this_engine() -> bool:
        """Whether the one install slot is currently held by this engine.

        Checked per engine rather than as "something is installing": the shared
        state describes a single install, and another engine's build must not hide
        this one's Install row or offer to view a screen about something else.
        """
        status = read_status()
        return bool(status["active"]) and status["engine"] == engine_name

    def screen_arguments():
        return dict(menu_manager=menu_manager, control=control, read_status=read_status)

    def build_entries():
        entries = []
        # Re-read rather than trust the row: the row was built when the list was
        # drawn, and installing or uninstalling from this very screen changes the
        # answer before it is redrawn. A system package is installed by
        # definition, matching the rule the shared view applies.
        is_installed = engine.is_system_package or engine_manager.is_installed(engine_name)
        can_uninstall = engine.can_uninstall
        installing = not is_installed and is_installing_this_engine()
        # Read on every rebuild: resuming or discarding changes it, and the screen
        # is redrawn after each.
        resume_point = None if is_installed or installing else resume_store.read(engine_name)

        entries.append(
            IconMenuEntry(
                key="title",
                label=f"{engine.display_name}\n{engine.summary}",
                icon_name="engine",
                enabled=True,
                selectable=False,
                height_ratio=2.8,
                layout="horizontal",
                font_size=14,
                bold=True,
                description=engine.description,
                description_font_size=11,
            )
        )

        est_minutes = engine.estimated_install_minutes

        if is_installed:
            if can_uninstall:
                entries.append(
                    IconMenuEntry(
                        key="uninstall",
                        label=t("engine.uninstall"),
                        icon_name="cancel",
                        enabled=True,
                        selectable=True,
                        height_ratio=1.0,
                        layout="horizontal",
                        font_size=14,
                    )
                )
            else:
                entries.append(
                    IconMenuEntry(
                        key="installed_permanent",
                        label=t("engine.installed_required"),
                        icon_name="checkbox_checked",
                        enabled=True,
                        selectable=False,
                        height_ratio=1.0,
                        layout="horizontal",
                        font_size=14,
                    )
                )
        elif installing:
            # The install is running in the web process and BACK left it there.
            # Install is absent because a second one would be refused, and this
            # row is the only way back to the screen that can stop this one.
            entries.append(
                IconMenuEntry(
                    key="view",
                    label=t("engine.view_progress"),
                    icon_name="download",
                    enabled=True,
                    selectable=True,
                    height_ratio=1.0,
                    layout="horizontal",
                    font_size=14,
                )
            )
        elif resume_point is not None:
            # A paused install replaces Install rather than joining it. Starting
            # fresh would wipe the preserved tree, which is what Discard is for
            # saying out loud; offering both would make that destruction a side
            # effect of the innocuous-looking choice.
            entries.append(
                IconMenuEntry(
                    key="resume",
                    label=t("engine.resume_install", percent=resume_point.percent),
                    icon_name="download",
                    enabled=True,
                    selectable=True,
                    height_ratio=1.0,
                    layout="horizontal",
                    font_size=14,
                )
            )
            entries.append(
                IconMenuEntry(
                    key="discard",
                    label=t("engine.discard_paused"),
                    icon_name="cancel",
                    enabled=True,
                    selectable=True,
                    height_ratio=1.0,
                    layout="horizontal",
                    font_size=14,
                )
            )
        else:
            install_label = t("engine.install_estimate", minutes=est_minutes)
            entries.append(
                IconMenuEntry(
                    key="install",
                    label=install_label,
                    icon_name="download",
                    enabled=True,
                    selectable=True,
                    height_ratio=1.0,
                    layout="horizontal",
                    font_size=14,
                )
            )

        return entries

    def handle_selection(result: MenuSelection):
        est_minutes = engine.estimated_install_minutes

        if result.key == "install":
            show_install_progress(
                engine_name,
                display_name,
                est_minutes,
                board,
                log,
                **screen_arguments(),
            )
            return None

        if result.key == "view":
            watch_progress(
                engine_name,
                display_name,
                est_minutes,
                board,
                log,
                **screen_arguments(),
            )
            return None

        if result.key == "resume":
            point = resume_store.read(engine_name)
            if point is None:
                # Discarded from the web between the screen being drawn and the
                # press. Redraw rather than start a fresh build the user did not
                # ask for.
                return None
            show_install_progress(
                engine_name,
                display_name,
                est_minutes,
                board,
                log,
                resume_at_ref=point.ref,
                **screen_arguments(),
            )
            return None

        if result.key == "discard":
            if not confirm_discard_install(menu_manager, display_name):
                return None
            log.info(f"[EngineManager] Discarding the paused {engine_name} install")
            discarded = control.discard(engine_name)
            if discarded.accepted:
                board.beep(board.SOUND_GENERAL)
            else:
                # The owner refused -- most likely because that engine started
                # installing again from the web while this screen was open.
                log.warning(f"[EngineManager] Discard refused: {discarded.message}")
                board.beep(board.SOUND_GENERAL, event_type="error")
                _show_splash(
                    board,
                    t("engine.could_not_discard", error=discarded.message),
                    f"{display_name} discard",
                )
                time.sleep(_MESSAGE_DWELL_SECONDS)
            return None

        if result.key == "uninstall":
            log.info(f"[EngineManager] Uninstalling {engine_name}")
            uninstall_splash = _show_splash(
                board,
                t("engine.uninstalling", engine=display_name),
                f"{display_name} uninstall",
            )

            if engine_manager.uninstall_engine(engine_name):
                uninstall_splash.set_message(t("engine.uninstalled", engine=display_name))
                time.sleep(1)
                return MenuSelection("BACK", 0)
            # Files that could not be removed leave the engine installed, so the
            # screen stays and still offers Uninstall.
            board.beep(board.SOUND_GENERAL, event_type="error")
            uninstall_splash.set_message(t("engine.uninstall_failed", engine=display_name))
            time.sleep(_MESSAGE_DWELL_SECONDS)
            return None

        return None

    return menu_manager.run_menu_loop(build_entries, handle_selection, initial_index=2)


def handle_engine_manager_menu(
    menu_manager,
    log,
    handle_detail_menu: Callable[[Any], MenuSelection | None],
    read_rows: Callable[[], list[Any]] | None = None,
    *,
    cursor_memory: MenuCursorMemory,
) -> MenuSelection | None:
    """Show the engine list and open whichever engine is chosen.

    The list is the one the web renders: same engines, same order, same strength
    groups, same view of what this device can install. Only the drawing differs.

    Args:
        menu_manager: Menu manager instance
        log: Logger instance
        handle_detail_menu: Callback to handle engine detail menu
        read_rows: Source of the shared engine rows; defaults to reading this
            device's real state. Injectable so the screen can be tested without
            an engines directory.
        cursor_memory: Keeps the cursor row of the list and of the
            Defaults and Tablebases screens, so each reopens on it.

    Returns:
        MenuSelection if break, None otherwise

    """
    read_rows = read_rows if read_rows is not None else board_engine_rows

    def build_entries():
        return [
            engine_defaults_list_entry(),
            tablebases_list_entry(),
        ] + build_engine_list_entries(read_rows())

    def handle_selection(result: MenuSelection):
        if result.key == ENGINE_DEFAULTS_MENU_KEY:
            sub_result = handle_engine_defaults_menu(menu_manager, cursor_memory=cursor_memory)
            if is_break_result(sub_result):
                return sub_result
            return None
        if result.key == SYZYGY_MENU_KEY:
            sub_result = handle_syzygy_menu(menu_manager, log, cursor_memory=cursor_memory)
            if is_break_result(sub_result):
                return sub_result
            return None
        # Re-read rather than close over the rows the screen was drawn from: an
        # install running in the web process can finish while this list is open,
        # and the detail screen must open on what is true now.
        engine = next((r for r in read_rows() if r.name == result.key), None)
        if engine is None:
            return None

        sub_result = handle_detail_menu(engine)
        if is_break_result(sub_result):
            return sub_result

        return None

    return run_remembered_menu_loop(
        menu_manager,
        build_entries,
        handle_selection,
        memory=cursor_memory,
        menu_id=ENGINES_MENU_ID,
    )
