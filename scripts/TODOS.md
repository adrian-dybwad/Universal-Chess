# Build TODOs

Keep this file limited to **actionable, still-pending work**. Historical notes and “what changed” belongs in `docs/`.

## Current

- [ ] **Draw/Resign protocol (relay mode)**: resign/draw currently only updates the local database; when an app is connected, protocol-level messaging is required.
  - **Draw request flow**:
    - Investigate how Millennium/Pegasus/Chessnut protocols represent draw offers.
    - Implement offer/accept/decline messaging and UI prompts for incoming offers.
  - **Resign flow**:
    - Investigate how each protocol represents resignation.
    - Implement outgoing resign messaging and handle incoming resign events.
  - **Relevant files**:
    - `src/universalchess/universal.py`
    - `src/universalchess/managers/game/`
    - `src/universalchess/emulators/{millennium,pegasus,chessnut}.py`

- [ ] **Wire in the assistants mechanism**: `assistants/` (`Assistant`, `HintAssistant`, `HandBrainAssistant`) and `managers/assistant.py` (`AssistantManager`) are implemented and covered by `tests/test_assistants.py`, but nothing in the app creates them. No code constructs an `AssistantManager` or calls `LocalController.set_assistant_manager` / `set_white_assistant_manager` / `set_black_assistant_manager`, so every assistant branch in `controllers/local.py` and the assistant teardown in `ProtocolManager` never runs; the wiring has been absent since the reorganization. Hints and Hand+Brain reach users through other code today, so wiring the assistants in means moving that behaviour onto them, not running two implementations side by side.
  - **Hint behaviour that must carry over** (`board_app._show_move_hint`, the ? key):
    - ? while a hint is showing dismisses it.
    - The current player answers first through `Player.help_key_result`; NORMAL Hand+Brain returns a full-move tip in `show_move`.
    - Otherwise `DisplayManager.request_hint` reuses the background analysis when `game.analysis_mode` is on, holds a ? pressed before that search finishes until the result lands, and falls back to `DisplayManager.get_hint_move` when analysis is off.
    - The tip is drawn by `AlertWidget.show_hint` and followed by the coach's remark (`_show_hint_coach_async`).
    - A position's predefined hint move (positions menu, `start_from_position` in `board_app.py`) is shown on the LEDs.
  - **Hand+Brain behaviour that must carry over** (`players/hand_brain.py`, `HandBrainPlayer`):
    - NORMAL: the engine picks the piece type, shown through the cues bound by `bind_board_cues`, and the human plays the move.
    - REVERSE: the human picks the piece type by lifting a piece, the engine compares the candidate moves (`root_moves` with per-engine compatibility statistics, falling back to evaluating each candidate), an invalid selection flashes, and the human can reselect.
    - An engine failure (`ENGINE_CALL_ERRORS`) recovers the turn with a warning; a defect is logged with its traceback and also recovers the turn.
  - **Design point**: an assistant by definition never moves (`assistants/README.md`), but REVERSE Hand+Brain has the engine play the move, so that half remains a `Player`. Decide whether NORMAL's piece suggestion moves to `HandBrainAssistant` while `HandBrainPlayer` keeps REVERSE.
  - **Investigate this code's role before wiring it in**: the package and `AssistantManager` are kept, with their failure handling brought in line with the rest of the app (engine failures warn, defects carry a traceback or raise), but they were never run against the live game, so whether each piece fits the design above is unverified.
    - `HandBrainAssistant` overlaps NORMAL `HandBrainPlayer` and has none of its recovery or board cues; decide whether it absorbs that behaviour or is deleted.
    - `HintAssistant`'s analysis callback and predefined hints duplicate `DisplayManager.request_hint` and the positions-menu hint; decide whether the hint path moves onto it or it is deleted.
    - `AssistantManager` forwards `on_new_game` and `on_takeback` but not `on_player_move` or `on_opponent_move`, so wiring a manager in still leaves those hooks silent; `HintAssistant.on_player_move` is the only place a used predefined hint is cleared.
    - If neither moves, delete `assistants/`, `managers/assistant.py`, the assistant branches in `controllers/local.py` and `ProtocolManager`, and `tests/test_assistants.py` and `tests/test_assistant_failures.py`.

## Future / Backlog

- [ ] **Lichess API PGN import (replace Tampermonkey)**: send saved games to Lichess without a browser userscript.
  - Fetch PGN from board web API (e.g. `/getpgn/<id>`).
  - POST to `https://lichess.org/api/import` with `pgn=...`.
  - Open/return the imported game `url` for analysis.
  - Decide whether imports are anonymous or tied to a user token.

- [ ] **Idle screen**: after a few idle minutes on the menu, draw something worth looking at (a famous position, a puzzle) with one full refresh, then let the panel sleep again.
  - It must not animate: the scheduler sleeps the panel after `Scheduler.IDLE_SLEEP_SECONDS` (20 s) of no activity, e-paper holds its image unpowered, and every refresh draws battery.
  - Any key returns to the menu, and that waking press is swallowed rather than acted on.
  - It runs only before the inactivity power-off (`board.get_inactivity_timeout`, default 15 minutes; 24 hours on the charger) and never resets that deadline.
  - Decide whether it is a setting and which content sources it draws from; `epaper_demo.py` shows the widgets available.
