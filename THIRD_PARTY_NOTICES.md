# Third-Party Notices

This project includes third-party components. Each component is governed by its own license terms.

## Fonts

### WenQuanYi Micro Hei (`Font.ttc`)

- **Files**:
  - `src/universalchess/resources/Font.ttc`
- **What it is**:
  - A TrueType Collection (`.ttc`) containing:
    - WenQuanYi Micro Hei
    - WenQuanYi Micro Hei Mono
- **Copyright (as embedded in the font metadata)**:
  - “Digitized data copyright © 2007, Google Corporation. Copyright © 2008-2009 WenQuanYi Board of Trustees (`http://wenq.org/`) and Qianqian Fang”
- **License (as embedded in the font metadata)**:
  - Apache License, Version 2.0
  - License URL: `http://www.apache.org/licenses/LICENSE-2.0`
- **License text**:
  - See `licenses/Apache-2.0.txt`

## Artwork

### Chess Pieces 16x16 One-bit (`chesssprites_onebit.png`)

- **Files**:
  - `src/universalchess/resources/chesssprites_onebit.png`
- **What it is**:
  - One-bit 16x16 pixel-art chess piece sprites (the six pieces in black and white colorways) used by the "onebit" board sprite style.
- **Author**:
  - BerryArray (`https://berryarray.itch.io/chess-pieces-16x16-one-bit`)
- **License**:
  - Creative Commons Zero v1.0 Universal (CC0 1.0) — public domain dedication
  - License URL: `https://creativecommons.org/publicdomain/zero/1.0/`
- **License text**:
  - See `licenses/CC0-1.0.txt`
- **Note**:
  - CC0 places the work in the public domain and does not require attribution; this notice is provided as a courtesy.

### Cburnett chess pieces (`chesssprites_default.png`)

- **Files**:
  - `src/universalchess/resources/chesssprites_default.png` (16x16 sprite sheet; the default board sprite style, shown as "Default")
  - `src/universalchess/epaper/icon_button.py` (the knight outline in `_draw_knight_icon`, drawn on the board's Original Centaur menu row)
- **What it is**:
  - The classic Cburnett/Wikimedia vector chess set, widely used across chess software. `chesssprites_default.png` is a downsampled 16x16 COLORWAY sheet produced from the upstream SVG via `scripts/make-svg-sprite-sheet.py`. It is the default sprite style; the previous DGTCentaur Mods artwork now ships as `chesssprites_original_mods.bmp` ("Original Mods"). The source SVG is not shipped; see the converter for regeneration.
  - `_draw_knight_icon` in `icon_button.py` draws a polygon whose points are sampled from the body path of the knight (`Chess_ndt45.svg`, the same path python-chess ships in `chess.svg`).
- **Author**:
  - Colin M.L. Burnett (Wikimedia Commons user "Cburnett"), `https://commons.wikimedia.org/wiki/Category:SVG_chess_pieces`
- **License**:
  - Multi-licensed by the author under GNU GPL v2 or later, GNU FDL, and a BSD-style license. This project relies on the BSD-style option.
  - License text: See `licenses/BSD-Cburnett.txt`

## Code

### BlueZ example scripts (`example-gatt-server`, `example-advertisement`)

- **Files**:
  - `src/universalchess/managers/ble.py`
  - `src/universalchess/simulators/chessnut.py`
  - `src/universalchess/simulators/millennium.py`
  - `src/universalchess/simulators/pegasus.py`
- **What it is**:
  - The D-Bus scaffolding for a BLE peripheral: the BlueZ interface constants, `find_adapter`, the `Application`, `Service`, `Characteristic` and `Advertisement` classes, and their registration with BlueZ. It follows BlueZ's sample scripts `test/example-gatt-server` and `test/example-advertisement`; the chess protocols built on it are this project's own.
- **Author**:
  - The BlueZ project (`https://github.com/bluez/bluez/tree/master/test`)
- **License**:
  - GNU LGPL v2.1 or later (`SPDX-License-Identifier: LGPL-2.1-or-later` in both scripts).
  - Used under the GNU GPL v3 or later, as section 3 of the LGPL v2.1 permits for a copy of the code; the project's `LICENSE.md` applies.

