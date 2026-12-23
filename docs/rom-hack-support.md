# ROM hack support

Supported hacks, with the header bytes at `0x014D..0x014F` that PTGB knows them by:

- Crystal Clear 2.6.0 (`CRYSTAL_EN_CC`: `27 A6 81`)
- Crystal Legacy V1.3.1 (`CRYSTAL_EN_CL`: `27 55 5A`). The 1.0 and 1.1 patches produce the same ROM, so one entry covers both.
- Shin Pokémon v1.25.0, the patches dated 260318:
  - Red, Blue and Green (`RED_EN_SHIN`: `A0 CA 35`, `BLUE_EN_SHIN`: `53 DB 45`, `GREEN_EN_SHIN`: `0A 63 C1`)
  - Red JP and Blue JP (`RED_JP_SHIN`: `A0 43 19`, `BLUE_JP_SHIN`: `53 ED B1`)
  - origback Red, Blue and Blue JP (`RED_EN_SHIN_ORIGBACK`: `A0 F8 2E`, `BLUE_EN_SHIN_ORIGBACK`: `53 09 41`, `BLUE_JP_SHIN_ORIGBACK`: `53 23 AB`)
- Yellow Legacy v1.0.10 (`YELLOW_EN_LEGACY`: `96 60 93`)
- Pokémon PureRGB v2.7.8, PureRed, PureBlue and PureGreen (`RED_EN_PURERGB`: `A0 5A EC`, `BLUE_EN_PURERGB`: `53 91 9E`, `GREEN_EN_PURERGB`: `0A 8F 3A`)

Crystal Clear and Shin keep their base game's box layout (`wCurrentBoxNum`, `wBoxDataStart`, `box_data_size`), so they map to the existing `RED`, `BLUE` and `CRYSTAL` PCCS entries and only the payloads change. The Shin JP Version builds use the US memory layout, so they're `ENGLISH` too. So does Shin Green, which has the `ENG_GREEN` PCCS entry to itself, as there's no official English Green. Yellow Legacy's bigger bag moves `wCurrentBoxNum` to `0xD5ED`, so it has its own `YELLOW_LEGACY` `Version` and `ENG_YELLOW_LEGACY` PCCS entry, and uses Yellow's box background.

## How the game is detected

Same as the official games: the universal payload sends the header checksum (`0x014E`/`0x014F`) and PTGB looks it up in `GameBoyROMChecksumTable`. Any other release of these hacks has a different checksum. Shin's version number doesn't identify the build: v1.25.0 was patched again several times under the same number, so go by the date in the patch's file name. If the universal payload still runs on it, it gets the untested version reply and `PTGB_DIA_UNTESTED_VERSION`, which says this release of a ROM hack may not be supported yet. If not (a Crystal Clear release that moves `Serial_ExchangeBytes` again, or a Shin release whose species names change), the Game Boy never answers and PTGB shows `PTGB_DIA_NO_ANSWER` after `CHECKSUM_WAIT_SECONDS`.

The catch is that the universal payload has to run on the game first.

**Crystal Clear** works with the normal Gen 2 universal payload, with two changes:

- CC moves `Serial_ExchangeBytes`, so its offset from the `Serial` vector is `0x67` instead of `0x70`. The payload checks header byte `0x014E` for `0xA6`, which no other supported Crystal has.
- The stream writes the payload address over every odd stack slot from `0xC0B9` to `0xC0ED`, except `0xC0CB`, which lines up with Gold/Silver's `0xDFCB` and has to stay `0xC5DF`. That includes `0xC0BB`, where `PlaceString` keeps its return address on CC like on vanilla Crystal.

**Crystal Legacy** keeps vanilla Crystal's `Serial_ExchangeBytes` offset (`0x70`), `PlaceString` return slot (`0xC0BB`) and save layout, so the normal Gen 2 universal payload runs on it unchanged. Its WRAM bank 1 is shifted by `0x0B` from `wTMHMMoveNameBackup` up, which moves `wCurBox` to `0xDB7D` (vanilla's `0xDB72` is inside its event flags), so it has its own `CRYSTAL_LEGACY` `Version` and `ENG_CRYSTAL_LEGACY` PCCS entry, and uses Crystal's box background.

**Yellow Legacy** runs the official Gen 1 stream too. The patch list code looks for `PrintWaitingText` in ROM bank 1. English Yellow gets to the stream's `.skip` from the serial interrupt with bank `0x3A` loaded, so that path loads bank 1 first. It writes `hLoadedROMBank` and `rROMB0` itself because `Bankswitch`'s address is different in Yellow Legacy (`0x3E87` instead of `0x3E84`).

**Shin** can't use the official Gen 1 stream: the species names it prints are different, and the stack smash species has to be `0xC9` on Shin but `0xFC` on European Red/Blue. Nothing the Game Boy sends before the stream tells Shin apart from the official games, so there's a second stream (`universalPayloadGen1_shin.bin`, the `IF DEF(SHIN)` block in `universalPayloadGen1.asm`) and the player picks it from a hidden list:

1. Hold SELECT and press A on TRANSFER POKéMON (`rom_hack_list_requested` in `main.cpp`). Holding SELECT when closing "Let's get started!" works too.
2. `CMD_ROM_HACK_ENTRY` shows `PTGB_DIA_WHICH_ROM_HACK`, then `CMD_ROM_HACK_LIST` shows `rom_hack_options`. B goes back to the main menu.
3. On `0xD0`, `link_handler.cpp` loads `RomHackGen1UniversalPayloads[romHack]`.

The Shin builds all run the same stream, but their routines move around, so Red and Blue share a specific payload and Green, Red JP and Blue JP have their own. The origback patches shift the save code in bank `0x1C` by 3 bytes, so they have two more (`en_shin_origback`, `jp_shin_b_origback`). The LITE patches move every routine the payload calls and aren't supported. They get the untested version reply. When the patches get a new date, check these addresses against the new `.sym` files before changing the checksums.

**PureRGB** needs a stream of its own too (`universalPayloadGen1_purergb.bin`, `IF DEF(PURERGB)`), picked from the same list. Its glitch species names hold wait characters, so the official list gets stuck. Instead, row 352 prints species `0xD1`, which overwrites the list's return address with `0xC922`, in the Trade Center map buffer, and the low byte of the saved species pointer after it, which becomes `0xDA21`. The buffer is filled with `0x0E` (`ld c, n`), and row 63 printed `0xD1` into it too: as code, it returns to `0xDA21`. That's in the species list, where the fillers run into the jump to the patch list code. All of this depends on the stack pointer being `0xDFE5` at the enemy party list (`GEN1_PARTY_LIST_SP` in the harness), like in the official games. PureRGB also moves `PrintWaitingText` below `0x49ED`, so the stage 1 search starts at `0x4000`. The specific payload uses `ChangeBoxData` and `SaveGameData`, since PureRGB has no `ChangeCurrentBox`. The three games share their symbols (`pokepurergb_en.inc`) and the stream, but `PlaceStringAndDelay3` moves by a byte in each, so each has its own specific payload (`en_purered`, `en_pureblue`, `en_puregreen`). PureRGB also moves the box data (`wCurrentBoxNum` is `0xD5A8`), so each game has its own `Version` (`PURERED`, `PUREBLUE`, `PUREGREEN`) and PCCS entry (`ENG_PURERED`, `ENG_PUREBLUE`, `ENG_PUREGREEN`, which differ in `_RemovePokemon`), and uses its base game's box background.

PureRGB stores its special forms (`WINTER_DRAGONAIR`, `HARDENED_ONIX` and the rest) in species ids that are MissingNo. in the official games. PTGB marks them as invalid after reading the box from any of the three games, so they stay on the cartridge and the player gets `PTGB_DIA_SOME_INVALID_PKMN`. PureRGB's own MissingNo. (`0xB5`) is handled like the official games'.

The pick lasts until TRANSFER POKéMON is chosen again, so retrying after a link error keeps it. With the wrong stream the Game Boy never answers, so PTGB gives up after `CHECKSUM_WAIT_SECONDS` and shows `PTGB_DIA_NO_ANSWER`, which says how to open the list.

## Adding a hack

1. Get the header bytes at `0x014D..0x014F` and the symbols the specific payload uses from the hack's own `.sym` or disassembly. Don't copy them from vanilla.
2. Add `include/dependencies/<lang>_<variant>.asm` with its `incsym/` and `inccustom/` files, and add the variant to the version list in `tools/gb-payload-generator/Makefile`.
3. Add the `.bin` to `container/GB_Payloads.containerdef`. The `GB_PayloadsFiles` enum is generated from it, so the payload is named after the file in capitals (`specificPayloadGen1_en_shin.bin` is `SPECIFICPAYLOADGEN1_EN_SHIN`).
4. In `include/link_handler.h`: the `GameBoyROM` value and its row in `GameBoyROMPayloads`, `GameBoyROMLanguages`, `GameBoyROMVersions` and `GameBoyROMChecksumTable`.
5. Cart label and flag in `source/sprite_data.cpp`.
6. If the hack moves `wCurrentBoxNum`, `wBoxDataStart` or `box_data_size`, it needs its own `Version` (after the official ones in PCCS `typeDefs.h`, with its `*_ID` in `base_gb_rom_struct.h`), a `GB_ROM` entry at that index in its language's table, and its base game's background in `VersionBoxBackgrounds` (`source/box_menu.cpp`).
7. Gen 2: check `Serial_ExchangeBytes` against the offsets the universal payload knows, and where `PlaceString` keeps its return address when the trade screen prints `wOTPlayerName`. Measure that from a real save walking up to the Trade Center console, not a save state.
8. Gen 1: measure the stack pointer and the loaded ROM bank where the stream takes over, with a real save like above. If the official stream doesn't work on it, it needs its own stream and a `RomHack` entry, with a `GENERAL` label row in `text.xlsx` for the list.
9. Add it to the supported hacks page of the in-game tutorial (`tutorial_page_7` in `text.xlsx`, every language), with a `*` if it has to be picked from the list. The page's 8 lines are all in use, so another hack needs a second page.
10. Add it to the harness: `GEN1_META` (or `GEN2_META`), and `GEN1_PRESS_A_VARIANTS` if its party list waits for A like English Yellow's.

## Emulator harness

`tools/emulator_payload_tests/test_payloads.py` runs the universal payload, checksum lookup, specific payload and first packet exchange in PyBoy, with Python playing PTGB's side of the link. It starts where the game prints the received names, with the registers, stack pointer, ROM bank and link data the games have after walking into the Trade Center from a save. Keep it that way: a payload built for a state set up by hand passes here and crashes on hardware. Gen 1 ROMs run once per Gen 1 stream. The specific payload has to call the ROM's own routines before its first packet (`CallFunctionInTable`, `Bankswitch` and, when the ROM has it, `SetMapTextPointer` on Gen 1, `Predef`, `PlaceString` and `DelayFrames` on Gen 2). On Gen 1 it also has to jump to the ROM's own `PlaceStringAndDelay3`, which the harness finds in bank 1 when the symbol file has `PlaceString`, `hAutoBGTransferEnabled` and `Delay3`. A payload built for another game fails. It also runs a few ROMs with a changed header checksum (they must get the untested version reply and restart without touching the save) and the Shin and PureRGB builds without the pick (they must not answer or touch the save).

It needs PyBoy, from `tools/emulator_payload_tests/requirements.txt`. Build the payloads first (the payload Makefile needs GNU make 4 or newer, `gmake` on macOS). ROMs aren't included: pass files or folders, or set `PTGB_ROM_PATH` (`:`-separated like `PATH`).

```sh
pip install -r tools/emulator_payload_tests/requirements.txt
make -C tools/gb-payload-generator
python3 tools/emulator_payload_tests/test_payloads.py /path/to/roms
```

It skips the real link timing, so it doesn't replace testing on hardware.
