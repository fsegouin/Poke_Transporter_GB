# ROM hack support

Supported hacks:

- Crystal Clear 2.6.0 (`CRYSTAL_EN_CC`)
- Shin Pokémon Red and Blue v1.25.0, English and JP Version builds (`RED_EN_SHIN`, `BLUE_EN_SHIN`, `RED_JP_SHIN`, `BLUE_JP_SHIN`)

All of them keep their base game's box layout (`wCurrentBoxNum`, `wBoxDataStart`, `box_data_size`), so they map to the existing `RED`, `BLUE` and `CRYSTAL` PCCS entries and only the payloads change. The Shin JP Version builds use the US memory layout, so they're `ENGLISH` too.

## How the game is detected

Same as the official games: the universal payload sends the header checksum (`0x014E`/`0x014F`) and PTGB looks it up in `GameBoyROMChecksumTable`. Any other release of these hacks has a different checksum. If the universal payload still runs on it, it gets the "hasn't been tested" message. If not (a Crystal Clear release that moves `Serial_ExchangeBytes` again, or a Shin release whose species names change), the Game Boy never answers and PTGB shows `PTGB_DIA_NO_ANSWER` after `CHECKSUM_WAIT_SECONDS`.

The catch is that the universal payload has to run on the game first.

**Crystal Clear** works with the normal Gen 2 universal payload, with two changes:

- CC moves `Serial_ExchangeBytes`, so its offset from the `Serial` vector is `0x67` instead of `0x70`. The payload checks header byte `0x014E` for `0xA6`, which no other supported Crystal has.
- The `PlaceString` return address is at `0xC0C9` on CC instead of `0xC0BB`, and it moves with the outer call frames. The stream writes the payload address over every odd stack slot from `0xC0B9` to `0xC0ED`, except `0xC0CB`, which lines up with Gold/Silver's `0xDFCB` and has to stay `0xC5DF`.

**Shin** can't use the official Gen 1 stream: the species names it prints are different, and the stack smash species has to be `0xC9` on Shin but `0xFC` on European Red/Blue. Nothing the Game Boy sends before the stream tells Shin apart from the official games, so there's a second stream (`universalPayloadGen1_shin.bin`, the `IF DEF(SHIN)` block in `universalPayloadGen1.asm`) and the player picks it from a hidden list:

1. Hold SELECT and press A on TRANSFER POKéMON (`rom_hack_list_requested` in `main.cpp`). Holding SELECT when closing "Let's get started!" works too.
2. `CMD_ROM_HACK_ENTRY` shows `PTGB_DIA_WHICH_ROM_HACK`, then `CMD_ROM_HACK_LIST` shows `rom_hack_options`. B backs out to the normal transfer.
3. On `0xD0`, `link_handler.cpp` loads `RomHackGen1UniversalPayloads[romHack]`.

The pick only lasts one attempt. With the wrong stream the Game Boy never answers, so PTGB gives up after `CHECKSUM_WAIT_SECONDS` and shows `PTGB_DIA_NO_ANSWER`, which says how to open the list.

## Adding a hack

1. Get the header bytes at `0x014D..0x014F` and the symbols the specific payload uses from the hack's own `.sym` or disassembly. Don't copy them from vanilla.
2. Add `include/dependencies/<lang>_<variant>.asm` with its `incsym/` and `inccustom/` files, and add the variant to the version list in `tools/gb-payload-generator/Makefile`.
3. Add the `.bin` to `container/GB_Payloads.containerdef`. The `GB_PayloadsFiles` enum is generated from it, so the payload is named after the file in capitals (`specificPayloadGen1_en_shin.bin` is `SPECIFICPAYLOADGEN1_EN_SHIN`).
4. In `include/link_handler.h`: the `GameBoyROM` value and its row in `GameBoyROMPayloads`, `GameBoyROMLanguages`, `GameBoyROMVersions` and `GameBoyROMChecksumTable`.
5. Cart label and flag in `source/sprite_data.cpp`.
6. If the hack moves `wCurrentBoxNum`, `wBoxDataStart` or `box_data_size`, it needs its own PCCS `GB_ROM` entry and `Version`.
7. Gen 2: check `Serial_ExchangeBytes` against the offsets the universal payload knows, and where `PlaceString` keeps its return address when the trade screen prints `wOTPlayerName`. Measure that from a real save walking up to the Trade Center console, not a save state.
8. Gen 1: if the official stream doesn't work on it, it needs its own stream and a `RomHack` entry, with a `GENERAL` label row in `text.xlsx` for the list.

## Emulator harness

`tools/emulator_payload_tests/test_payloads.py` runs the universal payload, checksum lookup, specific payload and first packet exchange in PyBoy, with Python playing PTGB's side of the link. Gen 1 ROMs run once per Gen 1 stream. It also runs a few ROMs with a changed header checksum (they must get the untested version reply and restart without touching the save) and the Shin builds without the pick (they must not answer or touch the save).

It needs a pure-Python PyBoy checkout (it reads CPU state through `pyboy.mb`, which the compiled builds don't expose) and numpy. Build the payloads first (the payload Makefile needs GNU make 4 or newer, `gmake` on macOS). ROMs aren't included: pass files or folders, or set `PTGB_ROM_PATH` (`:`-separated like `PATH`).

```sh
make -C tools/gb-payload-generator
python3 tools/emulator_payload_tests/test_payloads.py --pyboy-path /path/to/PyBoy /path/to/roms
```

It skips the real link timing, so it doesn't replace testing on hardware.
