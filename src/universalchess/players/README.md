# Players Module

This module provides the player abstraction for chess games. Every game has
two players: one for White and one for Black. `PlayerType` is how a move is
sourced (`HUMAN`, `ENGINE`, `REMOTE`), not a catalog of providers.

- **HumanPlayer**: Moves come from the physical board
- **EnginePlayer**: Moves come from a UCI chess engine
- **HandBrainPlayer**: Catalog type that reports HUMAN or ENGINE by mode
- **LichessPlayer**: REMOTE provider plugin; moves come from a Lichess host

## Key Concepts

### Unified Move Flow

A move reaches the game in one of two ways, by who decides it:

- **HumanPlayer** forms a move from the lift/place events it receives via
  `on_piece_event()` and submits it via `move_callback`. The move may be legal
  or illegal - GameManager validates it, or enters correction mode.

- **EnginePlayer**, **LichessPlayer** and a Hand+Brain REVERSE seat decide a
  move off the board and indicate it via `indicated_move_callback`. The game
  plays it at once, so the e-paper, the web board, the record and the clock
  show it, then guides the pieces to it in correction mode. The callback
  returns False when the game refuses the move (game over, a previous move
  still being shown, the wrong side to move, or illegal).

### Indicated Move Callback

`PlayerManager` passes each indicated move with the indicating seat's colour
to `indicated_move_callback` (wired to `GameManager.apply_indicated_move`).
Players call it through `Player._submit_indicated_move()`.

### Resignation

Any player can be resigned via the board interface if `can_resign()` returns True.
When a king is held off the board for 3 seconds, the resign menu appears for
that color (if that player can resign).

### Player Lifecycle

1. Create player(s)
2. Create `PlayerManager` with white and black players
3. Set callbacks: `move_callback`, `indicated_move_callback`, `status_callback`
4. Call `player_manager.start()` to initialize all players
5. During game:
   - `request_move(board)` when it's a player's turn
   - `on_piece_event(type, square, board)` for each piece lift/place
6. Call `player_manager.stop()` when done

## Usage Examples

### Two-Player Mode (Human vs Human)

```python
from universalchess.players import HumanPlayer, PlayerManager

white = HumanPlayer()
black = HumanPlayer()
manager = PlayerManager(white, black, move_callback=on_move)
manager.start()

# On each turn
manager.request_move(board)

# Route piece events
manager.on_piece_event("lift", square, board)
manager.on_piece_event("place", square, board)
# Player submits move via callback
```

### Human vs Engine

```python
from universalchess.players import HumanPlayer, EnginePlayer, EnginePlayerConfig
import chess

# Human plays white
white = HumanPlayer()

# Engine plays black
config = EnginePlayerConfig(
    name="Stockfish",
    color=chess.BLACK,
    engine_name="stockfish",
    elo_section="1500",
    time_limit_seconds=5.0
)
black = EnginePlayer(config)

manager = PlayerManager(
    white, black,
    move_callback=on_move,
    indicated_move_callback=game_manager.apply_indicated_move,
)
manager.start()

# When it's the engine's turn, it computes a move and indicates it;
# the game plays it at once and guides the pieces to it
```

### Lichess Online Game

```python
from universalchess.players import HumanPlayer
from universalchess.players.lichess import LichessPlayer, LichessPlayerConfig, LichessGameMode

# Create Lichess player for the remote opponent
lichess_config = LichessPlayerConfig(
    name="Lichess",
    mode=LichessGameMode.NEW,
    time_minutes=10,
    increment_seconds=5
)
lichess = LichessPlayer(lichess_config)
human = HumanPlayer()

manager = PlayerManager(
    human, lichess,
    move_callback=on_move,
    indicated_move_callback=game_manager.apply_indicated_move,
)
manager.start()

# The opponent's move arrives via the stream and is indicated;
# the game plays it at once and guides the pieces to it
```

## Module Structure

- `base.py` - `Player` base class, `PlayerConfig`, `PlayerState`, `PlayerType` (`HUMAN` / `ENGINE` / `REMOTE`)
- `human.py` - `HumanPlayer` for physical board moves
- `engine.py` - `EnginePlayer` for UCI engine moves
- `hand_brain.py` - `HandBrainPlayer` (catalog type; HUMAN or ENGINE by mode)
- `lichess/` - Lichess provider plugin (`player`, `hosts`, `accounts`, `match`, `lobby`, `session`)
- `lichess/tests/` - plugin tests; host-socket tests stay in `src/universalchess/tests/`
- `manager.py` - `PlayerManager` to coordinate both players

## Design Notes

This module replaces the old `opponents/` module with a unified player
abstraction. Key design principles:

1. **All players are equal**: Every player receives piece events; a move
   decided on the board is submitted, one decided off it is indicated.

2. **Move validation is centralized**: GameManager validates all moves,
   regardless of source. Players just submit moves.

3. **Indicated moves are played at once**: the game holds the move as soon as
   it is decided; correction mode shows it on the pieces.

4. **Board-level concerns stay in GameManager**: Correction mode, resign
   detection, castling tracking are board features, not player features.
