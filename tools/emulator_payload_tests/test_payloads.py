#!/usr/bin/env python3
"""Runs PTGB's GB payloads on Game Boy ROMs in PyBoy.

For each ROM: the universal payload (every Gen 1 stream for Gen 1 games), the
checksum lookup, the specific payload and the first packet exchange. Then a few
ROMs with an unknown header checksum, which must restart without touching the
save, and the Shin builds without the ROM hack pick, which must not answer.

ROMs are the files and folders given as arguments, or else the entries of
PTGB_ROM_PATH plus the .gb/.gbc files in the repository root. Build the payloads
in tools/gb-payload-generator first.
"""

from __future__ import annotations

import sys

sys.dont_write_bytecode = True

import argparse
import logging
import os
import re
import shutil
import signal
import tempfile
import time
import warnings
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pyboy import PyBoy

REPO_ROOT = Path(__file__).resolve().parents[2]
ROM_PATH_ENV = "PTGB_ROM_PATH"
PYBOY_PATH_ENV = "PYBOY_PATH"
ROM_SUFFIXES = (".gb", ".gbc")
GEN2_UNIVERSAL = (
    REPO_ROOT
    / "tools/gb-payload-generator/build/universalPayloadGen2/universalPayloadGen2.bin"
)
INCSYM_DIR = REPO_ROOT / "tools/gb-payload-generator/include/incsym"
LINK_HANDLER_H = REPO_ROOT / "include/link_handler.h"
CONTAINER_DEF = REPO_ROOT / "container/GB_Payloads.containerdef"
PCCS_ROM_VALUES_DIR = REPO_ROOT / "PCCS/tools/table-generator/src/gb_rom_values"

# The RomHack a Gen 1 variant's players pick, by variant suffix. Other variants pick ROM_HACK_NONE.
GEN1_VARIANT_ROM_HACK = {"_SHIN": "ROM_HACK_SHIN"}

# Language suffix of a GameBoyROM variant -> language prefix of its PCCS GB_ROM entry.
PCCS_LANGUAGE = {"EN": "ENG", "FR": "FRE", "DE": "GER", "IT": "ITA", "SP": "SPA"}
EUROPEAN_LANGUAGES = ("FR", "DE", "IT", "SP")
# Non-Japanese Gen 1 games use 10 characters plus the terminator for names.
INTERNATIONAL_NAME_LENGTH = 11
WRAM_START = 0xC000
WRAM_END = 0xE000
ECHO_RAM_START = 0xE000
ECHO_RAM_END = 0xFE00
SRAM_START = 0xA000
SRAM_END = 0xC000
ROM_BANK_SIZE = 0x4000


@dataclass
class Result:
    rom: str
    header: str
    expected: str
    rom_hack: str = "-"
    other_picks: str = "-"
    detected: str = "-"
    exploit_reached: bool = False
    checksum_seconds: float | None = None
    checksum_ok: bool = False
    specific_ok: bool = False
    passed: bool = False
    elapsed: float = 0.0
    diagnostics: list[str] = field(default_factory=list)

    def add_diag(self, message: str) -> None:
        self.diagnostics.append(message)


class StopTest(Exception):
    """Raised from a PyBoy hook when the run should stop."""


class TickTimeout(Exception):
    """Raised when a single PyBoy tick does not return within the time limit."""


class tick_timeout:
    """Context manager limiting one PyBoy tick with SIGALRM."""

    def __init__(self, seconds: float = 2.0) -> None:
        self.seconds = seconds
        self.old_handler = None

    def _handler(self, _signum, _frame) -> None:
        raise TickTimeout()

    def __enter__(self):
        self.old_handler = signal.getsignal(signal.SIGALRM)
        signal.signal(signal.SIGALRM, self._handler)
        signal.setitimer(signal.ITIMER_REAL, self.seconds)
        return self

    def __exit__(self, exc_type, exc, tb):
        signal.setitimer(signal.ITIMER_REAL, 0)
        if self.old_handler is not None:
            signal.signal(signal.SIGALRM, self.old_handler)
        return False


def load_incsym(stem: str) -> dict[str, int]:
    path = INCSYM_DIR / f"{stem}.inc"
    symbols: dict[str, int] = {}
    with path.open(errors="ignore") as handle:
        for line in handle:
            match = re.match(
                r"\s*DEF\s+(\w+)\s*(?:=|EQU)\s*(?:\$|0[xX])?([0-9a-fA-F]+)",
                line,
            )
            if match:
                symbols.setdefault(match.group(1), int(match.group(2), 16))
    return symbols


def array_block(text: str, name: str, path: Path) -> str:
    match = re.search(rf"\b{name}\[\][^{{]*\{{(.*?)\}};", text, re.S)
    if match is None:
        raise ValueError(f"no {name} array found in {path}")
    return match.group(1)


def load_link_tables() -> tuple[list[tuple[int, int, int, str]], dict[str, str]]:
    text = LINK_HANDLER_H.read_text()
    rows: list[tuple[int, int, int, str]] = []
    for match in re.finditer(
        r"\{\s*0x([0-9A-Fa-f]{2})\s*,\s*0x([0-9A-Fa-f]{2})\s*,\s*"
        r"0x([0-9A-Fa-f]{2})\s*,\s*(\w+)\s*\}",
        array_block(text, "GameBoyROMChecksumTable", LINK_HANDLER_H),
    ):
        rows.append(
            (
                int(match.group(1), 16),
                int(match.group(2), 16),
                int(match.group(3), 16),
                match.group(4),
            )
        )

    payload_by_variant: dict[str, str] = {}
    for match in re.finditer(
        r"GB_PayloadsFiles::(\w+)\s*,\s*//\s*(\w+)",
        array_block(text, "GameBoyROMPayloads", LINK_HANDLER_H),
    ):
        payload_by_variant[match.group(2)] = match.group(1)

    return rows, payload_by_variant


def load_rom_hack_gen1_payloads() -> dict[str, str]:
    return {
        match.group(2): match.group(1)
        for match in re.finditer(
            r"GB_PayloadsFiles::(\w+)\s*,\s*//\s*(ROM_HACK_\w+)",
            array_block(LINK_HANDLER_H.read_text(), "RomHackGen1UniversalPayloads", LINK_HANDLER_H),
        )
    }


def gen1_rom_hack(variant: str) -> str:
    return next(
        (hack for suffix, hack in GEN1_VARIANT_ROM_HACK.items() if variant.endswith(suffix)),
        "ROM_HACK_NONE",
    )


def rom_hack_label(rom_hack: str) -> str:
    return rom_hack.removeprefix("ROM_HACK_").lower()


def load_payload_paths() -> dict[str, Path]:
    paths: dict[str, Path] = {}
    for line in CONTAINER_DEF.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        name = Path(line).name.upper()
        enum_name = name.rsplit(".", 1)[0]
        paths[enum_name] = REPO_ROOT / line
    return paths


def load_pccs_rom_values() -> dict[str, dict[str, int]]:
    """Parse the PCCS GB_ROM tables into {"FRE_RED": {field: value}} for numeric fields."""
    tables: dict[str, dict[str, int]] = {}
    for path in sorted(PCCS_ROM_VALUES_DIR.glob("gb_rom_values_*.cpp")):
        for match in re.finditer(r"\{\s*//\s*(\w+)([^{}]*)\}", path.read_text()):
            fields = {
                name: int(value, 0)
                for name, value in re.findall(
                    r"\.(\w+)\s*=\s*(0[xX][0-9A-Fa-f]+|\d+)", match.group(2)
                )
            }
            if fields:
                tables[match.group(1)] = fields
    return tables


def pccs_entry(
    pccs: dict[str, dict[str, int]], language: str, game: str
) -> dict[str, int]:
    key = f"{PCCS_LANGUAGE[language]}_{game}"
    if key not in pccs:
        raise ValueError(f"no PCCS GB_ROM entry {key} in {PCCS_ROM_VALUES_DIR}")
    return pccs[key]


def is_wram(address: int) -> bool:
    return WRAM_START <= address < WRAM_END


def wram_address(address: int) -> int:
    """Map a 16-bit or banked WRAM address, including its echo RAM mirror, to WRAM."""
    address &= 0xFFFF
    if ECHO_RAM_START <= address < ECHO_RAM_END:
        address -= ECHO_RAM_START - WRAM_START
    return address


def translate_wram(
    name: str, reference: dict[str, int], known: dict[str, int]
) -> int:
    # Shift an English WRAM symbol by the offset of the known symbols around it.
    # Both sides have to agree, otherwise the layout changed in between.
    target = reference[name]
    anchors = sorted(
        (reference[anchor], known[anchor] - reference[anchor])
        for anchor in known
        if anchor in reference and is_wram(reference[anchor]) and is_wram(known[anchor])
    )
    below = [shift for address, shift in anchors if address <= target]
    above = [shift for address, shift in anchors if address >= target]
    if not below or not above or below[-1] != above[0]:
        raise ValueError(
            f"cannot place {name}: anchor shifts around English {target:#06x} "
            f"are {below[-1:] or 'none'} below and {above[:1] or 'none'} above"
        )
    return target + below[-1]


def find_party_list_names(rom_bytes: bytes, species_addr: int) -> int:
    # TradeCenter_DrawPartyLists calls it for the player's party, then loads HL
    # and DE for the enemy party and falls through into it.
    for address in range(0x4000, 0x8000 - 9):
        entry = address + 9
        if (
            rom_bytes[address : address + 3] == bytes([0xCD, entry & 0xFF, entry >> 8])
            and rom_bytes[address + 3] == 0x21
            and rom_bytes[address + 6 : address + 9]
            == bytes([0x11, species_addr & 0xFF, species_addr >> 8])
        ):
            return entry
    raise ValueError(
        f"no TradeCenter_PrintPartyListNames fall-through for species {species_addr:#06x}"
    )


def find_main_data_checksum(rom_bytes: bytes, bank: int, routine: int) -> int:
    """Read sMainDataCheckSum from the `ld c, a / ld a, [nn] / cp c` check in a save loader."""
    start = bank * ROM_BANK_SIZE + routine - ROM_BANK_SIZE
    match = re.compile(rb"\x4F\xFA(..)\xB9", re.S).search(
        rom_bytes, start, (bank + 1) * ROM_BANK_SIZE
    )
    if match is None:
        raise ValueError(f"no save checksum comparison after {bank:02X}:{routine:04X}")
    address = int.from_bytes(match.group(1), "little")
    if not SRAM_START <= address < SRAM_END:
        raise ValueError(f"save checksum operand {address:#06x} is not in SRAM")
    return address


def derive_gen1_symbols(
    variant: str,
    symbols: dict[str, int],
    rom_bytes: bytes,
    pccs: dict[str, dict[str, int]],
) -> dict[str, int]:
    # The European symbol files are short. WRAM comes from PCCS or the English
    # symbols, ROM and SRAM addresses are read from the code that uses them.
    game, language = variant.split("_")
    reference = load_incsym(f"poke{game.lower()}_en")
    known = {name: value & 0xFFFF for name, value in pccs_entry(pccs, language, game).items()}
    known.update(symbols)

    derived = dict(known)
    for name in GEN1_WRAM_SYMBOLS:
        if name not in derived:
            derived[name] = translate_wram(name, reference, known)

    bankswitch = known["Bankswitch"]
    if rom_bytes[bankswitch] != 0xF0:
        raise ValueError(
            f"Bankswitch at {bankswitch:#06x} does not start with ldh a, [hLoadedROMBank]"
        )
    derived["hLoadedROMBank"] = 0xFF00 | rom_bytes[bankswitch + 1]
    derived["TradeCenter_PrintPartyListNames"] = find_party_list_names(
        rom_bytes, derived["wEnemyPartySpecies"]
    )
    derived["sMainDataCheckSum"] = find_main_data_checksum(
        rom_bytes, reference["TryLoadSaveFileBank"], known["TryLoadSaveFile"]
    )
    return derived


def gen1_symbols(
    variant: str,
    stem: str,
    rom_bytes: bytes,
    pccs: dict[str, dict[str, int]],
) -> dict[str, int]:
    symbols = load_incsym(stem)
    if all(name in symbols for name in GEN1_LINK_SYMBOLS):
        return symbols
    return derive_gen1_symbols(variant, symbols, rom_bytes, pccs)


def header_triple(region_bytes: bytes) -> tuple[int, int, int]:
    return region_bytes[0x014D], region_bytes[0x014E], region_bytes[0x014F]


def find_header_variant(
    rom_bytes: bytes, rows: list[tuple[int, int, int, str]]
) -> tuple[str | None, tuple[int, int, int]]:
    triple = header_triple(rom_bytes)
    for row0, row1, row2, enum_name in rows:
        if (row0, row1, row2) == triple:
            return enum_name, triple
    return None, triple


def lookup_ptgb_checksum(
    byte0: int,
    byte1: int,
    byte2: int,
    rows: list[tuple[int, int, int, str]],
) -> str | None:
    if ((byte0 + byte1) & 0x7F) != byte2:
        return None
    for _, row1, row2, enum_name in rows:
        if byte0 == row1 and byte1 == row2:
            return enum_name
    return None


def format_header(triple: tuple[int, int, int]) -> str:
    return " ".join(f"{value:02X}" for value in triple)


def format_bytes(data: bytes) -> str:
    return " ".join(f"{value:02X}" for value in data)


def find_party_list_dest(
    rom_bytes: bytes, plist: int, species_addr: int
) -> int | None:
    pattern = bytes([0xCD, plist & 0xFF, plist >> 8, 0x21])
    for address in range(0x4000, 0x8000 - 9):
        if (
            rom_bytes[address : address + 4] == pattern
            and rom_bytes[address + 6] == 0x11
        ):
            hl_value = rom_bytes[address + 4] | (rom_bytes[address + 5] << 8)
            de_value = rom_bytes[address + 7] | (rom_bytes[address + 8] << 8)
            if de_value == species_addr:
                return hl_value
    return None


def emulated_exchange_return(
    pyboy: PyBoy,
    rf,
    ret: int,
    hl: int,
    de: int,
    count: int,
    receive: bytes | None = None,
) -> None:
    if receive is not None:
        for offset, value in enumerate(receive):
            pyboy.memory[(de + offset) & 0xFFFF] = value
    else:
        for offset in range(count):
            pyboy.memory[(de + offset) & 0xFFFF] = 0
    rf.HL = (hl + count) & 0xFFFF
    rf.D = ((de + count) >> 8) & 0xFF
    rf.E = (de + count) & 0xFF
    rf.B = 0
    rf.C = 0
    rf.SP = (rf.SP + 2) & 0xFFFF
    rf.PC = ret


RESET_SETTLE_FRAMES = 60
GB_FRAMES_PER_SECOND = 59.7275
# A supported ROM must send its checksum packet within this fraction of PTGB's time limit.
CHECKSUM_WAIT_MARGIN = 4
LINK_NORMAL = "normal"
# A copy of the ROM with a header checksum PTGB doesn't know, like a new release would have.
LINK_UNTESTED = "untested"
# Shin without the pick: stage 1 never runs, so PTGB's time limit has to end the link.
LINK_NO_ANSWER = "no answer"
# Extra runs after the normal ones: (GameBoyROM variant, mode, RomHack picked).
LINK_CASES = (
    ("RED_EN", LINK_UNTESTED, "ROM_HACK_NONE"),
    ("RED_EN_SHIN", LINK_UNTESTED, "ROM_HACK_SHIN"),
    ("YELLOW_EN", LINK_UNTESTED, "ROM_HACK_NONE"),
    ("GOLD_EN", LINK_UNTESTED, None),
    ("CRYSTAL_EN_v1", LINK_UNTESTED, None),
    ("RED_EN_SHIN", LINK_NO_ANSWER, "ROM_HACK_NONE"),
    ("RED_JP_SHIN", LINK_NO_ANSWER, "ROM_HACK_NONE"),
)
LINK_CASE_LABELS = {
    LINK_UNTESTED: "with an unknown header checksum",
    LINK_NO_ANSWER: "without the ROM hack pick",
}
# Cartridge RAM banks by header byte 0x0149.
SRAM_BANKS = {0x00: 0, 0x01: 1, 0x02: 1, 0x03: 4, 0x04: 16, 0x05: 8}


@dataclass
class LinkLimits:
    """The untested version replies and checksum wait from link_handler.h."""

    untested_reply: dict[int, bytes]
    checksum_wait_seconds: int


def load_link_limits() -> LinkLimits:
    text = LINK_HANDLER_H.read_text()
    replies = {}
    for gen in (1, 2):
        name = f"UNTESTED_VERSION_REPLY_GEN{gen}"
        match = re.search(rf"#define {name} \{{([^}}]*)\}}", text)
        if match is None:
            raise ValueError(f"{LINK_HANDLER_H} does not define {name}")
        reply = bytes(int(value, 16) for value in match.group(1).split(","))
        # Framed like LinkConnection::loadUntestedVersionReply: the preamble byte, the reply, zeros.
        replies[gen] = bytes([0xFD]) + reply + bytes(255 - len(reply))
    match = re.search(r"#define CHECKSUM_WAIT_SECONDS (\d+)", text)
    if match is None:
        raise ValueError(f"{LINK_HANDLER_H} does not define CHECKSUM_WAIT_SECONDS")
    return LinkLimits(replies, int(match.group(1)))


def with_untested_checksum(
    rom_bytes: bytes, rows: list[tuple[int, int, int, str]]
) -> bytes:
    # 0xFD and 0xFE can't go through the checksum packet.
    known = {(row1, row2) for _, row1, row2, _ in rows}
    value = (rom_bytes[0x014E] << 8) | rom_bytes[0x014F]
    while True:
        value = (value + 1) & 0xFFFF
        pair = (value >> 8, value & 0xFF)
        if pair not in known and not {0xFD, 0xFE} & set(pair):
            break
    copy = bytearray(rom_bytes)
    copy[0x014E], copy[0x014F] = pair
    return bytes(copy)


def header_entry_target(rom_bytes: bytes) -> int:
    if rom_bytes[0x0101] != 0xC3:
        raise ValueError(
            f"header entry point is not a jump: {format_bytes(rom_bytes[0x0100:0x0104])}"
        )
    return rom_bytes[0x0102] | (rom_bytes[0x0103] << 8)


def cgb_flag_address(rom_bytes: bytes) -> int | None:
    # Games that keep a GBC flag in HRAM start with cp $11; jr z; xor a; jr; ld a, n; ldh [n], a
    start = header_entry_target(rom_bytes)
    code = rom_bytes[start:start + 11]
    if code[:3] == b"\xFE\x11\x28" and code[9] == 0xE0:
        return 0xFF00 | code[10]
    return None


def read_sram(pyboy: PyBoy, rom_bytes: bytes) -> bytes:
    return b"".join(
        bytes(pyboy.memory[bank, address] for address in range(SRAM_START, SRAM_END))
        for bank in range(SRAM_BANKS.get(rom_bytes[0x0149], 0))
    )


class PtgbLinkSide:
    """PTGB's side of the link from the checksum packet on, hooked on Serial_ExchangeBytes."""

    def __init__(
        self,
        pyboy: PyBoy,
        result: Result,
        rows: list[tuple[int, int, int, str]],
        rom_bytes: bytes,
        variant: str,
        payload_paths: dict[str, Path],
        limits: LinkLimits,
        mode: str,
        gen: int,
        checksum_hl: int,
        packet_de: int,
    ) -> None:
        self.pyboy = pyboy
        self.result = result
        self.rows = rows
        self.rom_bytes = rom_bytes
        self.variant = variant
        self.payload_paths = payload_paths
        self.limits = limits
        self.mode = mode
        self.gen = gen
        self.checksum_hl = checksum_hl
        self.packet_de = packet_de
        self.frame = 0
        self.checksum_frame: int | None = None
        self.serial_calls = 0
        self.checksum_packets = 0
        self.reply: bytes | None = None
        self.reply_kind: str | None = None
        self.specific_sent = False
        self.untested_reply_sent = False
        # Untested mode snapshots it right before the reply
        self.sram_before = read_sram(pyboy, rom_bytes) if mode == LINK_NO_ANSWER else None
        self.cgb_flag_address = cgb_flag_address(rom_bytes)
        self.cgb_flag_before: int | None = None
        self.restarted = False
        self.restart_frame: int | None = None

    def goal(self) -> str:
        if self.mode == LINK_UNTESTED:
            return "the game's restart after the untested version reply"
        if self.mode == LINK_NO_ANSWER:
            return "the end of PTGB's time limit without a checksum packet"
        return "the specific payload packet exchange"

    def checksum_seconds(self) -> float | None:
        if self.checksum_frame is None:
            return None
        return self.checksum_frame / GB_FRAMES_PER_SECOND

    def fail(self, message: str) -> None:
        self.result.add_diag(message)
        raise StopTest()

    def on_serial(self, _context) -> None:
        rf = self.pyboy.register_file
        memory = self.pyboy.memory
        hl = rf.HL & 0xFFFF
        de = (rf.D << 8) | rf.E
        count = (rf.B << 8) | rf.C
        ret = memory[rf.SP] | (memory[rf.SP + 1] << 8)
        self.serial_calls += 1
        registers = f"HL={hl:#06x} DE={de:#06x} BC={count:#06x}"
        if self.untested_reply_sent:
            self.fail(f"the Game Boy kept exchanging bytes after the untested version reply ({registers})")
        if self.mode == LINK_NO_ANSWER:
            self.fail(f"the Game Boy answered at frame {self.frame} ({registers})")
        if count == 4 and hl == self.checksum_hl and de == 0xC900:
            self.on_checksum_packet(hl)
            emulated_exchange_return(self.pyboy, rf, ret, hl, de, count)
        elif count == 0xFF and hl == self.checksum_hl + 4 and de == 0xC900 and self.reply is not None:
            reply = self.reply
            self.reply = None
            if self.reply_kind == "untested":
                self.sram_before = read_sram(self.pyboy, self.rom_bytes)
                if self.cgb_flag_address is not None:
                    self.cgb_flag_before = memory[self.cgb_flag_address]
                self.untested_reply_sent = True
            self.specific_sent = self.reply_kind == "specific"
            emulated_exchange_return(self.pyboy, rf, ret, hl, de, count, reply[1:256])
        elif count == 0x0C and hl == self.checksum_hl and de == self.packet_de and self.specific_sent:
            self.result.specific_ok = True
            limit = self.limits.checksum_wait_seconds / CHECKSUM_WAIT_MARGIN
            if self.checksum_seconds() > limit:
                self.fail(
                    f"checksum packet after {self.checksum_seconds():.2f} s, over 1/{CHECKSUM_WAIT_MARGIN} "
                    f"of PTGB's {self.limits.checksum_wait_seconds} s limit"
                )
            self.result.passed = True
            raise StopTest()
        else:
            self.fail(
                f"unexpected serial exchange {registers} after "
                f"{self.checksum_packets} checksum packet(s)"
            )

    def on_checksum_packet(self, hl: int) -> None:
        memory = self.pyboy.memory
        preamble, byte0, byte1, sum_byte = (memory[(hl + index) & 0xFFFF] for index in range(4))
        self.checksum_packets += 1
        self.checksum_frame = self.frame
        self.result.exploit_reached = True
        problems = []
        if preamble != 0xFD:
            problems.append(f"checksum packet prefix was {preamble:#04x}, expected 0xFD")
        if (byte0, byte1) != tuple(self.rom_bytes[0x014E:0x0150]):
            problems.append(
                f"checksum bytes {byte0:02X} {byte1:02X} do not match ROM header "
                f"0x014E..0x014F {format_bytes(self.rom_bytes[0x014E:0x0150])}"
            )
        if sum_byte != (byte0 + byte1) & 0x7F:
            problems.append(f"checksum safety byte {sum_byte:02X} invalid for {byte0:02X} {byte1:02X}")

        # Same order as LinkConnection::loadCurrGameFromChecksum. A damaged packet ends the link
        # with no reply.
        if sum_byte != (byte0 + byte1) & 0x7F:
            detected = "DAMAGED"
        else:
            detected = lookup_ptgb_checksum(byte0, byte1, sum_byte, self.rows)
            if detected is None:
                detected, self.reply_kind = "UNTESTED", "untested"
                self.reply = self.limits.untested_reply[self.gen]
            else:
                self.reply_kind = "specific"
                specific_path = self.payload_paths.get(detected)
                if specific_path is None:
                    problems.append(f"no specific payload path for detected variant {detected}")
                else:
                    self.reply = specific_path.read_bytes()
                    if len(self.reply) != 256:
                        problems.append(
                            f"specific payload {specific_path.name} is {len(self.reply)} bytes, expected 256"
                        )

        expected = "UNTESTED" if self.mode == LINK_UNTESTED else self.variant
        if detected != expected:
            problems.append(f"PTGB checksum lookup returned {detected}, expected {expected}")
        self.result.detected = detected
        self.result.checksum_ok = not problems
        if problems:
            for problem in problems:
                self.result.add_diag(problem)
            raise StopTest()

    def on_restart(self, _context) -> None:
        if not self.untested_reply_sent:
            self.fail("the game restarted before any untested version reply")
        self.restarted = True

    def check_no_answer(self) -> None:
        self.result.detected = "NO ANSWER"
        if read_sram(self.pyboy, self.rom_bytes) != self.sram_before:
            self.fail("the save RAM changed while the Game Boy wasn't answering")
        self.result.passed = True

    def check_restart(self) -> None:
        if read_sram(self.pyboy, self.rom_bytes) != self.sram_before:
            self.fail("the save RAM changed after the untested version reply")
        if self.cgb_flag_address is not None:
            flag = self.pyboy.memory[self.cgb_flag_address]
            if bool(flag) != bool(self.cgb_flag_before):
                self.fail(
                    f"the Game Boy Color flag at {self.cgb_flag_address:#06x} went from "
                    f"{self.cgb_flag_before:#04x} to {flag:#04x} across the restart"
                )
        self.result.passed = True


def run_link(
    pyboy: PyBoy, result: Result, side: PtgbLinkSide, frames: int, press_a: bool = False
) -> int:
    rf = pyboy.register_file
    if side.mode == LINK_UNTESTED:
        frames += RESET_SETTLE_FRAMES
    elif side.mode == LINK_NO_ANSWER:
        frames = round(side.limits.checksum_wait_seconds * GB_FRAMES_PER_SECOND)
    frame_count = 0
    try:
        for frame_count in range(frames):
            side.frame = frame_count
            if press_a:
                if frame_count % 2 == 0:
                    pyboy.button_press("a")
                else:
                    pyboy.button_release("a")
            try:
                with tick_timeout():
                    pyboy.tick(1, False)
            except TickTimeout:
                result.add_diag(
                    f"emulator tick timed out at frame {frame_count} "
                    f"(PC={rf.PC:#06x}); execution likely entered invalid or hung code"
                )
                break
            if side.restarted and side.restart_frame is None:
                side.restart_frame = frame_count
            if side.restart_frame is not None and frame_count - side.restart_frame >= RESET_SETTLE_FRAMES:
                side.check_restart()
                break
            if result.passed:
                break
        else:
            if side.mode == LINK_NO_ANSWER:
                side.check_no_answer()
    except StopTest:
        pass
    finally:
        if press_a:
            pyboy.button_release("a")
    return frame_count


GEN1_META = {
    "RED_JP_v0": ("pokered_jp", 6),
    "RED_JP_v1": ("pokered11_jp", 6),
    "GREEN_JP_v0": ("pokegreen_jp", 6),
    "GREEN_JP_v1": ("pokegreen11_jp", 6),
    "BLUE_JP": ("pokeblue_jp", 6),
    "YELLOW_JP_v0": ("pokeyellow_jp", 6),
    "YELLOW_JP_v1": ("pokeyellow11_jp", 6),
    "YELLOW_JP_v2": ("pokeyellow12_jp", 6),
    "YELLOW_JP_v3": ("pokeyellow13_jp", 6),
    "RED_EN": ("pokered_en", 11),
    "BLUE_EN": ("pokeblue_en", 11),
    "YELLOW_EN": ("pokeyellow_en", 11),
    "RED_EN_SHIN": ("pokered_shin_en", 11),
    "BLUE_EN_SHIN": ("pokered_shin_en", 11),
    "RED_JP_SHIN": ("pokered_shin_jp", 11),
    "BLUE_JP_SHIN": ("pokeblue_shin_jp", 11),
    **{
        f"{game}_{language}": (
            f"poke{game.lower()}_{language.lower()}",
            INTERNATIONAL_NAME_LENGTH,
        )
        for game in ("RED", "BLUE", "YELLOW")
        for language in EUROPEAN_LANGUAGES
    },
}

GEN1_WRAM_SYMBOLS = (
    "wLinkEnemyTrainerName",
    "wSerialEnemyDataBlock",
    "wEnemyPartyCount",
    "wEnemyPartySpecies",
    "wTrainerHeaderPtr",
    "wLinkState",
    "wSerialOtherGameboyRandomNumberListBlock",
)
GEN1_LINK_SYMBOLS = GEN1_WRAM_SYMBOLS + (
    "TradeCenter_PrintPartyListNames",
    "Serial_ExchangeBytes",
    "sMainDataCheckSum",
    "hLoadedROMBank",
)

GEN2_META = {
    "GOLD_EN": {
        "stem": "pokegold_en",
        "serial_offset": 0x66,
        "patch_addr": 0xC5D0,
        "stack": 0xDFCB,
    },
    "SILVER_EN": {
        "stem": "pokesilver_en",
        "serial_offset": 0x66,
        "patch_addr": 0xC5D0,
        "stack": 0xDFCB,
    },
    "GOLD_JP_v1": {
        "stem": "pokegold11_jp",
        "serial_offset": 0x66,
        "patch_addr": 0xC5D0,
        "stack": 0xDFCB,
    },
    "SILVER_JP_v1": {
        "stem": "pokesilver11_jp",
        "serial_offset": 0x66,
        "patch_addr": 0xC5D0,
        "stack": 0xDFCB,
    },
    "CRYSTAL_EN_v0": {
        "stem": "pokecrystal_en",
        "serial_offset": 0x70,
        "patch_addr": 0xC6D0,
        "stack": 0xC0BB,
    },
    "CRYSTAL_EN_v1": {
        "stem": "pokecrystal11_en",
        "serial_offset": 0x70,
        "patch_addr": 0xC6D0,
        "stack": 0xC0BB,
    },
    "CRYSTAL_JP": {
        "stem": "pokecrystal_jp",
        "serial_offset": 0x70,
        "patch_addr": 0xC6D0,
        "stack": 0xC0BB,
    },
    "CRYSTAL_EN_CC": {
        "stem": "pokecrystalcc_en",
        "serial_offset": 0x67,
        "patch_addr": 0xC6D0,
        "stack": 0xC0C9,
    },
    # Entries with a "pccs" (language, game) key take the serial hook, patch
    # list and stack from that PCCS GB_ROM entry instead of hand-typed values.
    **{
        f"{game}_{language}": {
            "stem": f"poke{game.lower()}_{language.lower()}",
            "pccs": (language, game),
        }
        for game in ("GOLD", "SILVER", "CRYSTAL")
        for language in EUROPEAN_LANGUAGES
    },
    "CRYSTAL_EN_vA": {"stem": "pokecrystalAU_en", "pccs": ("EN", "CRYSTAL")},
}


def discover_roms(cli_paths: list[str]) -> list[Path]:
    """Expand ROM files and directories, defaulting to PTGB_ROM_PATH plus the repo root."""
    if cli_paths:
        sources = [Path(raw).expanduser() for raw in cli_paths]
    else:
        env_value = os.environ.get(ROM_PATH_ENV, "")
        sources = [
            Path(raw).expanduser() for raw in env_value.split(os.pathsep) if raw
        ]
        sources.append(REPO_ROOT)

    found: list[Path] = []
    for source in sources:
        if source.is_dir():
            candidates = [
                candidate
                for candidate in sorted(source.iterdir())
                if candidate.is_file() and candidate.suffix.lower() in ROM_SUFFIXES
            ]
        elif source.is_file():
            candidates = [source]
        else:
            print(f"Warning: ROM path {source} does not exist, skipping.")
            continue
        for candidate in candidates:
            if candidate not in found:
                found.append(candidate)
    return found


def make_pyboy_importable(checkout: str | None) -> str | None:
    """Put an optional PyBoy checkout on sys.path. Return an error message on failure."""
    if checkout:
        path = Path(checkout).expanduser()
        if not path.is_dir():
            return f"PyBoy checkout {path} is not a directory."
        sys.path.insert(0, str(path))
    try:
        import pyboy  # noqa: F401
    except ImportError as exc:
        return (
            f"Cannot import PyBoy ({exc}). Point --pyboy-path or {PYBOY_PATH_ENV} at a "
            "pure-Python PyBoy checkout: the harness reads CPU state through pyboy.mb, "
            "which the pip builds don't expose."
        )
    return None


def boot_pyboy(rom_path: Path, boot_frames: int = 150) -> tuple[PyBoy, str]:
    from pyboy import PyBoy

    temp_dir = tempfile.mkdtemp(prefix="ptgb_payload_test_")
    try:
        copied_rom = Path(temp_dir) / rom_path.name
        shutil.copyfile(rom_path, copied_rom)
        pyboy = PyBoy(str(copied_rom), window="null", sound_emulated=False)
        pyboy.set_emulation_speed(0)
        for _ in range(boot_frames):
            pyboy.tick(1, False)
    except BaseException:
        shutil.rmtree(temp_dir, ignore_errors=True)
        raise
    return pyboy, temp_dir


def cleanup_pyboy(pyboy: PyBoy, temp_dir: str) -> None:
    try:
        pyboy.stop(save=False)
    except Exception:
        pass
    shutil.rmtree(temp_dir, ignore_errors=True)


def run_gen1(
    variant: str,
    rom_path: Path,
    rom_bytes: bytes,
    result: Result,
    rows: list[tuple[int, int, int, str]],
    payload_paths: dict[str, Path],
    universal_bytes: bytes,
    pccs: dict[str, dict[str, int]],
    limits: LinkLimits,
    mode: str = LINK_NORMAL,
) -> None:
    stem, name_len = GEN1_META[variant]
    try:
        symbols = gen1_symbols(variant, stem, rom_bytes, pccs)
    except (KeyError, ValueError) as exc:
        result.add_diag(f"cannot resolve link symbols for {variant}: {exc}")
        return

    plist = symbols["TradeCenter_PrintPartyListNames"]
    name_addr = symbols["wLinkEnemyTrainerName"]
    serial_buffer = symbols["wSerialEnemyDataBlock"]
    count_addr = symbols["wEnemyPartyCount"]
    species_addr = symbols["wEnemyPartySpecies"]
    hdr_ptr = symbols["wTrainerHeaderPtr"]
    link_state = symbols["wLinkState"]
    rng_block = symbols["wSerialOtherGameboyRandomNumberListBlock"]
    serial_entry = symbols["Serial_ExchangeBytes"]
    serial_hook_addr = serial_entry + 4
    sram_checksum_addr = symbols["sMainDataCheckSum"]
    loaded_bank_addr = symbols["hLoadedROMBank"]

    dest_hl = find_party_list_dest(rom_bytes, plist, species_addr)
    if dest_hl is None:
        result.add_diag(
            f"could not locate TradeCenter_PrintPartyListNames call site in bank 1 "
            f"(plist={plist:#06x}, species={species_addr:#06x})"
        )
        return

    if len(universal_bytes) != 636:
        result.add_diag(
            f"unexpected Gen 1 universal payload size {len(universal_bytes)} (expected 636)"
        )
        return

    pyboy = None
    temp_dir = None
    try:
        pyboy, temp_dir = boot_pyboy(rom_path)
        rf = pyboy.register_file

        # Make the empty SRAM pass LoadMainData checksums (sum of zero bytes is 0,
        # complemented checksum is 0xFF) so ReloadCurrentBox returns to the payload.
        try:
            pyboy.memory[1, sram_checksum_addr] = 0xFF
        except Exception as exc:
            result.add_diag(f"failed to set SRAM checksum byte: {exc}")

        pyboy.memory[0x2000] = 1
        pyboy.memory[loaded_bank_addr] = 1
        pyboy.memory[0xFFFF] = 0x0D
        pyboy.mb.cpu.interrupt_master_enable = True

        for address in range(0xC3A0, 0xC507):
            pyboy.memory[address] = 0xAA
        pyboy.memory[0xC507] = 0x7F

        for offset in range(7):
            pyboy.memory[rng_block + offset] = 0xFD
        for offset in range(10):
            pyboy.memory[rng_block + 7 + offset] = universal_bytes[offset]

        for offset in range(424):
            pyboy.memory[serial_buffer + offset] = universal_bytes[10 + offset]
        for offset in range(200):
            pyboy.memory[0xC5D0 + offset] = universal_bytes[436 + offset]

        # Simulate the game's copy from the received stream into wLinkEnemyTrainerName
        # and the enemy party area.
        cursor = serial_buffer + 3
        while True:
            value = pyboy.memory[cursor]
            cursor += 1
            if value not in (0x00, 0xFD, 0xFE):
                break
        cursor -= 1

        destination = name_addr
        remaining = name_len
        while remaining > 0:
            value = pyboy.memory[cursor]
            cursor += 1
            if value == 0xFE:
                continue
            pyboy.memory[destination] = value
            destination += 1
            remaining -= 1

        destination = count_addr
        remaining = hdr_ptr - count_addr
        while remaining > 0:
            value = pyboy.memory[cursor]
            cursor += 1
            if value == 0xFE:
                continue
            pyboy.memory[destination] = value
            destination += 1
            remaining -= 1

        for address in range(0xC6E8, 0xC6E8 + 1300):
            pyboy.memory[address] = 0x0E
        block20 = [
            0x1B, 0x1E, 0x13, 0x1E, 0x17, 0x0A, 0x10, 0x1F, 0x12, 0x0A,
            0x20, 0x21, 0x1C, 0x22, 0x23, 0x0A, 0x18, 0x19, 0x1A, 0x0A,
        ]
        for row in range(4):
            for col in range(5):
                pyboy.memory[0xC6E8 + 36 + row * 11 + col] = block20[row * 5 + col]

        pyboy.memory[link_state] = 0x32
        rf.SP = 0xDFE5
        rf.PC = plist
        rf.HL = dest_hl
        rf.D = species_addr >> 8
        rf.E = species_addr & 0xFF
        rf.B = 0
        rf.C = 0

        side = PtgbLinkSide(
            pyboy,
            result,
            rows,
            rom_bytes,
            variant,
            payload_paths,
            limits,
            mode,
            gen=1,
            checksum_hl=0xC6D0,
            packet_de=0xC6DC,
        )
        pyboy.hook_register(0, serial_hook_addr, side.on_serial, None)
        pyboy.hook_register(0, header_entry_target(rom_bytes), side.on_restart, None)
        frame_count = run_link(pyboy, result, side, 220, press_a=variant == "YELLOW_EN")
        result.checksum_seconds = side.checksum_seconds()

        if not result.passed:
            try:
                marker = pyboy.memory[0xC607]
            except Exception:
                marker = -1
            result.add_diag(
                f"did not reach {side.goal()} after {frame_count} frames; "
                f"serial calls={side.serial_calls}, final PC={rf.PC:#06x} "
                f"SP={rf.SP:#06x}, C607={marker:#04x}"
            )
    except Exception as exc:
        result.add_diag(f"harness exception: {type(exc).__name__}: {exc}")
    finally:
        if pyboy is not None and temp_dir is not None:
            cleanup_pyboy(pyboy, temp_dir)


def build_gen2_stream(universal_bytes: bytes) -> tuple[bytes, bytes]:
    raw_party = universal_bytes[10:460]
    patch_list = universal_bytes[460:660]

    skip = 0
    while skip < len(raw_party) and raw_party[skip] in (0x00, 0xFD, 0xFE):
        skip += 1
    copied: list[int] = []
    for value in raw_party[skip:]:
        if value == 0xFE:
            continue
        copied.append(value)
        if len(copied) == 441:
            break
    if len(copied) != 441:
        raise ValueError(f"Gen 2 party stream decoded to {len(copied)} bytes, expected 441")

    # The game's final copied wOT memory starts with 29 bytes of <NEXT>
    # (21 from the link stream plus the 8-byte gap bytes) before byte 0x01.
    stream = bytes(copied[:21]) + b"\x4E" * 8 + bytes(copied[21:])
    return stream, patch_list


def run_gen2(
    variant: str,
    rom_path: Path,
    rom_bytes: bytes,
    result: Result,
    rows: list[tuple[int, int, int, str]],
    payload_paths: dict[str, Path],
    universal_bytes: bytes,
    stream: bytes,
    patch_list: bytes,
    pccs: dict[str, dict[str, int]],
    limits: LinkLimits,
    mode: str = LINK_NORMAL,
) -> None:
    meta = GEN2_META[variant]
    if "pccs" in meta:
        try:
            values = pccs_entry(pccs, *meta["pccs"])
        except ValueError as exc:
            result.add_diag(str(exc))
            return
        serial_target = values["Serial_ExchangeBytes"] & 0xFFFF
        patch_addr = wram_address(values["wSerialEnemyMonsPatchList"])
        stack = wram_address(values["stack_overwrite_location"])
    else:
        serial_pointer = rom_bytes[0x59] | (rom_bytes[0x5A] << 8)
        serial_target = serial_pointer + meta["serial_offset"]
        patch_addr = meta["patch_addr"]
        stack = meta["stack"]
    symbols = load_incsym(meta["stem"])
    place_string = symbols["PlaceString"]
    options_addr = symbols["wOptions"]
    w_tilemap = symbols["wTilemap"]

    if len(universal_bytes) != 660:
        result.add_diag(
            f"unexpected Gen 2 universal payload size {len(universal_bytes)} (expected 660)"
        )
        return

    pyboy = None
    temp_dir = None
    try:
        pyboy, temp_dir = boot_pyboy(rom_path)
        rf = pyboy.register_file

        pyboy.memory[0xFFFF] = 0x1D
        pyboy.mb.cpu.interrupt_master_enable = True

        pyboy.memory[options_addr] = (pyboy.memory[options_addr] | 0x10) & 0xFF

        scratch = 0xCA00
        for offset, value in enumerate(stream):
            pyboy.memory[scratch + offset] = value
        for offset, value in enumerate(patch_list):
            pyboy.memory[patch_addr + offset] = value

        side = PtgbLinkSide(
            pyboy,
            result,
            rows,
            rom_bytes,
            variant,
            payload_paths,
            limits,
            mode,
            gen=2,
            checksum_hl=0xC8D0,
            packet_de=0xC8DC,
        )
        pyboy.hook_register(0, serial_target, side.on_serial, None)
        pyboy.hook_register(0, header_entry_target(rom_bytes), side.on_restart, None)

        hl_start = (w_tilemap + 8 * 20 + 4) & 0xFFFF
        rf.HL = hl_start
        rf.D = scratch >> 8
        rf.E = scratch & 0xFF
        rf.SP = stack
        rf.PC = place_string

        frame_count = run_link(pyboy, result, side, 160)
        result.checksum_seconds = side.checksum_seconds()

        if not result.passed:
            result.add_diag(
                f"did not reach {side.goal()} after {frame_count} frames; "
                f"serial calls={side.serial_calls}, final PC={rf.PC:#06x} "
                f"SP={rf.SP:#06x}"
            )
    except Exception as exc:
        result.add_diag(f"harness exception: {type(exc).__name__}: {exc}")
    finally:
        if pyboy is not None and temp_dir is not None:
            cleanup_pyboy(pyboy, temp_dir)


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument(
        "paths",
        nargs="*",
        help=(
            f"ROM files or directories to test. Defaults to the entries of "
            f"{ROM_PATH_ENV} plus the ROMs in the repository root."
        ),
    )
    parser.add_argument(
        "--pyboy-path",
        default=os.environ.get(PYBOY_PATH_ENV),
        help=(
            f"Pure-Python PyBoy checkout to import (default: ${PYBOY_PATH_ENV})."
        ),
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="Print progress for each ROM before running it.",
    )
    args = parser.parse_args()
    warnings.filterwarnings("ignore")
    logging.disable(logging.CRITICAL)

    pyboy_error = make_pyboy_importable(args.pyboy_path)
    if pyboy_error:
        print(pyboy_error)
        return 2

    rows, variant_to_payload_enum = load_link_tables()
    payload_paths_by_enum = load_payload_paths()
    payload_path_by_variant = {
        variant: payload_paths_by_enum[payload_enum]
        for variant, payload_enum in variant_to_payload_enum.items()
        if payload_enum in payload_paths_by_enum
    }
    pccs = load_pccs_rom_values()

    try:
        gen1_payload_by_rom_hack = load_rom_hack_gen1_payloads()
        gen1_universal = {
            payload_enum: payload_paths_by_enum[payload_enum].read_bytes()
            for payload_enum in gen1_payload_by_rom_hack.values()
        }
        gen2_universal = GEN2_UNIVERSAL.read_bytes()
        gen2_stream, gen2_patch = build_gen2_stream(gen2_universal)
        limits = load_link_limits()
    except Exception as exc:
        print(f"Failed to load the PTGB tables or payload build artifacts: {exc}")
        return 2

    rom_paths = discover_roms(args.paths)
    if not rom_paths:
        print(
            f"No .gb/.gbc ROMs found. Pass ROM files or directories, or set "
            f"{ROM_PATH_ENV}."
        )
        return 2

    results: list[Result] = []
    rom_by_variant: dict[str, tuple[Path, bytes]] = {}
    total_start = time.time()

    for rom_path in rom_paths:
        try:
            rom_bytes = rom_path.read_bytes()
        except Exception as exc:
            result = Result(rom_path.name, "-", "UNREADABLE")
            result.add_diag(f"cannot read ROM: {exc}")
            results.append(result)
            continue

        variant, triple = find_header_variant(rom_bytes, rows)
        header_text = format_header(triple)
        if variant is None:
            result = Result(rom_path.name, header_text, "UNSUPPORTED")
            result.add_diag("header bytes not present in GameBoyROMChecksumTable")
            results.append(result)
            continue

        rom_by_variant.setdefault(variant, (rom_path, rom_bytes))
        result = Result(rom_path.name, header_text, variant)
        start = time.time()
        if args.verbose:
            print(f"Testing {rom_path.name} ({variant})...", flush=True)

        if variant in GEN1_META:
            # Run the link once per Gen 1 universal payload the player's pick can select.
            runs = {}
            for payload_enum, universal_bytes in gen1_universal.items():
                runs[payload_enum] = Result(rom_path.name, header_text, variant)
                run_gen1(
                    variant,
                    rom_path,
                    rom_bytes,
                    runs[payload_enum],
                    rows,
                    payload_path_by_variant,
                    universal_bytes,
                    pccs,
                    limits,
                )
            rom_hack = gen1_rom_hack(variant)
            picked_payload = gen1_payload_by_rom_hack[rom_hack]
            result = runs[picked_payload]
            result.rom_hack = rom_hack_label(rom_hack)
            other_picks: dict[str, list[str]] = {}
            for hack, payload_enum in gen1_payload_by_rom_hack.items():
                if payload_enum != picked_payload:
                    other_picks.setdefault(payload_enum, []).append(rom_hack_label(hack))
            result.other_picks = ", ".join(
                f"{'/'.join(labels)}: {'PASS' if runs[payload_enum].passed else 'FAIL'}"
                for payload_enum, labels in other_picks.items()
            )
        elif variant in GEN2_META:
            run_gen2(
                variant,
                rom_path,
                rom_bytes,
                result,
                rows,
                payload_path_by_variant,
                gen2_universal,
                gen2_stream,
                gen2_patch,
                pccs,
                limits,
            )
        else:
            result.add_diag(f"no emulator harness configured for variant {variant}")

        result.elapsed = time.time() - start
        results.append(result)

    skipped_cases = []
    for variant, mode, rom_hack in LINK_CASES:
        if variant not in rom_by_variant:
            skipped_cases.append(f"{variant} {LINK_CASE_LABELS[mode]}")
            continue
        rom_path, rom_bytes = rom_by_variant[variant]
        if mode == LINK_UNTESTED:
            rom_bytes = with_untested_checksum(rom_bytes, rows)
        result = Result(
            f"{variant} {LINK_CASE_LABELS[mode]}",
            format_header(header_triple(rom_bytes)),
            variant,
        )
        if args.verbose:
            print(f"Testing {result.rom}...", flush=True)
        start = time.time()
        case_dir = tempfile.mkdtemp(prefix="ptgb_link_case_")
        try:
            case_rom = Path(case_dir) / rom_path.name
            case_rom.write_bytes(rom_bytes)
            if variant in GEN1_META:
                result.rom_hack = rom_hack_label(rom_hack)
                run_gen1(
                    variant,
                    case_rom,
                    rom_bytes,
                    result,
                    rows,
                    payload_path_by_variant,
                    gen1_universal[gen1_payload_by_rom_hack[rom_hack]],
                    pccs,
                    limits,
                    mode,
                )
            else:
                run_gen2(
                    variant,
                    case_rom,
                    rom_bytes,
                    result,
                    rows,
                    payload_path_by_variant,
                    gen2_universal,
                    gen2_stream,
                    gen2_patch,
                    pccs,
                    limits,
                    mode,
                )
        finally:
            shutil.rmtree(case_dir, ignore_errors=True)
        result.elapsed = time.time() - start
        results.append(result)

    headers = [
        "ROM",
        "Header",
        "Expected",
        "ROM hack",
        "Other picks",
        "Detected",
        "Exploit",
        "Checksum",
        "Specific",
        "To checksum",
        "Result",
    ]
    display_rows = []
    for result in results:
        display_rows.append(
            [
                result.rom,
                result.header,
                result.expected,
                result.rom_hack,
                result.other_picks,
                result.detected,
                "yes" if result.exploit_reached else "no",
                "yes" if result.checksum_ok else "no",
                "yes" if result.specific_ok else "no",
                "-" if result.checksum_seconds is None else f"{result.checksum_seconds:.2f} s",
                "PASS" if result.passed else "FAIL",
            ]
        )

    widths = [len(header) for header in headers]
    for row in display_rows:
        for index, value in enumerate(row):
            widths[index] = max(widths[index], len(value))

    def print_row(row: list[str]) -> None:
        print(
            "  ".join(value.ljust(widths[index]) for index, value in enumerate(row))
        )

    print()
    print_row(headers)
    print_row(["-" * width for width in widths])
    for row in display_rows:
        print_row(row)

    failures = [result for result in results if not result.passed]
    if failures:
        print()
        print("Failure diagnostics:")
        for result in failures:
            print(f"- {result.rom} ({result.expected})")
            for diagnostic in result.diagnostics:
                print(f"    {diagnostic}")

    if skipped_cases:
        print()
        print("Skipped, no ROM given for: " + "; ".join(skipped_cases))

    timed = [result for result in results if result.checksum_seconds is not None and result.passed]
    if timed:
        slowest = max(timed, key=lambda result: result.checksum_seconds)
        print()
        print(
            f"Slowest checksum packet: {slowest.checksum_seconds:.2f} s ({slowest.rom}), "
            f"PTGB waits {limits.checksum_wait_seconds} s"
        )

    passed = sum(1 for result in results if result.passed)
    print()
    print(
        f"{passed}/{len(results)} ROMs passed in {time.time() - total_start:.1f}s"
    )
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
