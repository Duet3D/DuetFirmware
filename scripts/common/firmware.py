# pyright: strict
"""What the scripts share: the boards (CMake presets), choosing them from the command
line, running commands and reading the ELF files the builds produce."""

from __future__ import annotations

import argparse
import bisect
import json
import struct
import subprocess
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import NamedTuple, cast

ROOT = Path(__file__).resolve().parent.parent.parent
BUILD = ROOT / 'build'
ALIASES = {
    'rrf': 'RepRapFirmware',
    'd3e': 'Duet3Expansion',
    'bootloader': 'Duet3Bootloader',
    'iap': 'DuetIAP',
    'ate': 'ATE',
}
# Boards of these groups are built only when named or asked for by group, never with --all
ON_REQUEST = {'ATE'}


# Boards


@dataclass(frozen=True)
class Board:
    """A board's Release preset."""
    preset: str
    project: str
    display: str
    mcu: str  # the preset that selects its MCU's toolchain, e.g. SAME5x
    group: str  # what --project selects it by: its project, or the ON_REQUEST group it inherits

    def variant(self, debug: bool) -> str:
        """The preset of the board's Release or Debug build."""
        return self.preset + ('-debug' if debug else '')


def load_boards() -> list[Board]:
    """The boards' Release presets, in CMakePresets.json order."""
    document = cast(dict[str, object], json.loads((ROOT / 'CMakePresets.json').read_text()))
    presets = cast(list[dict[str, object]], document['configurePresets'])

    def cache_variables(preset: dict[str, object]) -> dict[str, str]:
        return cast(dict[str, str], preset.get('cacheVariables', {}))

    projects = {str(p['name']) for p in presets if 'DUET_PROJECT' in cache_variables(p)}
    mcus = {str(p['name']) for p in presets if 'toolchainFile' in p}
    boards: list[Board] = []
    for p in presets:
        if p.get('hidden'):
            continue
        inherits = cast(list[str], p.get('inherits', []))
        project = next((i for i in inherits if i in projects), None)
        if project:
            name = str(p['name'])
            mcu = next((i for i in inherits if i in mcus), '')
            group = next((i for i in inherits if i in ON_REQUEST), project)
            boards.append(Board(name, project, str(p.get('displayName', name)), mcu, group))
    return boards


def project_name(name: str) -> str:
    return ALIASES.get(name.lower(), name)


def board_names() -> list[str]:
    return [b.preset for b in load_boards()]


def project_names() -> list[str]:
    return [*ALIASES, *ALIASES.values()]


def project_boards(project: str, boards: list[Board]) -> list[Board]:
    matches = [b for b in boards if b.group == project]
    if not matches:
        known = ', '.join(sorted({b.group for b in boards}))
        sys.exit(f'Unknown project "{project}"; projects: {known}')
    return matches


def board(name: str, boards: list[Board]) -> Board:
    found = next((b for b in boards if b.preset == name.removesuffix('-debug')), None)
    if found is None:
        sys.exit(f'Unknown board "{name}"; run "scripts/boards.py" to see them')
    return found


def complete(parser: argparse.ArgumentParser) -> None:
    """Answer a shell's completion request if argcomplete is installed, see scripts/completions/duetfirmware.fish."""
    try:
        import argcomplete
    except ImportError:
        return
    argcomplete.autocomplete(parser)


def complete_with(action: argparse.Action, values: Callable[[], list[str]]) -> None:
    """Have argcomplete offer these values for an argument."""
    def completer(**_: object) -> list[str]:
        return values()
    setattr(action, 'completer', completer)


def complete_with_prefix(action: argparse.Action, values: Callable[[str, argparse.Namespace], list[str]]) -> None:
    """Have argcomplete offer values that depend on the word being completed and the arguments before it."""
    def completer(prefix: str, parsed_args: argparse.Namespace, **_: object) -> list[str]:
        return values(prefix, parsed_args)
    setattr(action, 'completer', completer)


def add_board_arguments(parser: argparse.ArgumentParser) -> None:
    """The arguments that choose boards: names, --project, --all and --exclude."""
    complete_with(parser.add_argument('boards', nargs='*', help='board presets, e.g. EXP3HC or bootloader-SAMC21'), board_names)
    complete_with(parser.add_argument('-p', '--project', dest='projects', action='append', default=[],
                                      help='every board of a project (repeatable)'), project_names)
    parser.add_argument('-a', '--all', action='store_true', help='every board of every project')
    complete_with(parser.add_argument('-x', '--exclude', action='append', default=[], metavar='BOARD_OR_PROJECT',
                                      help='leave out a board or a whole project (repeatable)'),
                  lambda: board_names() + project_names())


def select(boards: list[Board], names: list[str], projects: list[str], all: bool,
           exclude: list[str]) -> list[Board]:
    """The boards asked for, less the excluded ones, in CMakePresets.json order, each once."""
    selected: list[Board] = []
    if all:
        selected = [b for b in boards if b.group not in ON_REQUEST]
    else:
        for project in map(project_name, projects):
            selected += project_boards(project, boards)
        selected += [board(name, boards) for name in names]
        if not selected:
            sys.exit('Name some boards, or use --project or --all')
    known = {b.group for b in boards}
    excluded: set[Board] = set()
    for name in exclude:
        if project_name(name) in known:
            excluded.update(project_boards(project_name(name), boards))
        else:
            excluded.add(board(name, boards))
    selected = [b for b in dict.fromkeys(selected) if b not in excluded]
    if not selected:
        sys.exit('Every board asked for is excluded')
    return selected


def built_presets(boards: list[Board], names: list[str], projects: list[str], all: bool, exclude: list[str],
                  debug: bool) -> list[str]:
    """The presets of the boards asked for, or of every built board if none are."""
    named = all or names or projects
    presets = [b.variant(debug) for b in select(boards, names, projects, all or not named, exclude)]
    if not named:
        presets = [p for p in presets if any((BUILD / p).glob('*.elf'))]
        if not presets:
            sys.exit('No board has been built')
    return presets


def run(command: Sequence[str], env: dict[str, str] | None = None) -> bool:
    print('+', ' '.join(command), flush=True)
    return subprocess.run(command, cwd=ROOT, env=env).returncode == 0


def build(preset: str, clean: bool = False, fresh: bool = False, jobs: int | None = None,
          verbose: bool = False) -> bool:
    """Configure and build a preset, after cleaning its build tree if clean is set."""
    configure = ['cmake', '--preset', preset] + (['--fresh'] if fresh else [])
    command = ['cmake', '--build', '--preset', preset]
    if clean:
        command.append('--clean-first')
    if jobs:
        command += ['--parallel', str(jobs)]
    if verbose:
        command.append('--verbose')
    return run(configure) and run(command)


# ELF files

SHT_SYMTAB = 2
SHT_NOBITS = 8
SHF_ALLOC = 2
STT_OBJECT = 1
STT_FUNC = 2


class Segment(NamedTuple):
    """A loaded segment: where it runs, where it is stored, and its size in the file and in memory."""
    vaddr: int
    paddr: int
    filesz: int
    memsz: int


@dataclass(frozen=True)
class Section:
    """An allocated section: one that occupies memory on the target."""
    name: str
    address: int
    size: int
    data: bytes | None  # None if it takes no space in the file (.bss)


@dataclass(frozen=True)
class Symbol:
    name: str
    address: int
    size: int
    function: bool


@dataclass(frozen=True)
class Elf:
    sections: list[Section]
    symbols: list[Symbol]  # functions and objects, by address
    segments: list[Segment]

    def load_address(self) -> int | None:
        """Where the image starts: the lowest address a segment is loaded from."""
        stored = [s.paddr for s in self.segments if s.filesz]
        return min(stored) if stored else None

    def run_address(self, address: int) -> int:
        """The address the bytes stored at an address run from (they differ for initialised data)."""
        for s in self.segments:
            if s.paddr <= address < s.paddr + s.filesz:
                return s.vaddr + address - s.paddr
        return address

    def section_at(self, address: int) -> Section | None:
        return next((s for s in self.sections if s.address <= address < s.address + s.size), None)

    def symbol_at(self, address: int) -> Symbol | None:
        """The symbol spanning an address; the nearest before it may be a short one nested in another."""
        i = bisect.bisect_right([s.address for s in self.symbols], address)
        return next((s for s in reversed(self.symbols[max(0, i - 16):i])
                     if address < s.address + max(s.size, 1)), None)

    def symbol_bytes(self, symbol: Symbol) -> bytes | None:
        section = self.section_at(symbol.address)
        if section is None or section.data is None:
            return None
        start = symbol.address - section.address
        return section.data[start:start + symbol.size]


def read_elf(path: Path) -> Elf:
    """The allocated sections, symbols and loaded segments of a 32-bit little-endian ELF."""
    data = path.read_bytes()
    if data[:6] != b'\x7fELF\x01\x01':
        raise ValueError(f'{path} is not a 32-bit little-endian ELF')
    phoff, shoff = struct.unpack_from('<II', data, 0x1c)
    phentsize, phnum, shentsize, shnum, shstrndx = struct.unpack_from('<5H', data, 0x2a)

    segments: list[Segment] = []
    for i in range(phnum):
        kind, _, vaddr, paddr, filesz, memsz = struct.unpack_from('<6I', data, phoff + i * phentsize)
        if kind == 1:  # PT_LOAD
            segments.append(Segment(vaddr, paddr, filesz, memsz))

    headers = [struct.unpack_from('<10I', data, shoff + i * shentsize) for i in range(shnum)]

    def string(table: int, offset: int) -> str:
        start = headers[table][4] + offset
        return data[start:data.index(b'\0', start)].decode(errors='replace')

    sections: list[Section] = []
    symbols: list[Symbol] = []
    for name, kind, flags, addr, offset, size, link, _, _, entsize in headers:
        if flags & SHF_ALLOC and size:
            contents = None if kind == SHT_NOBITS else data[offset:offset + size]
            sections.append(Section(string(shstrndx, name), addr, size, contents))
        elif kind == SHT_SYMTAB:
            for at in range(offset, offset + size, entsize):
                sym_name, value, sym_size, info = struct.unpack_from('<IIIB', data, at)
                if info & 0xf in (STT_OBJECT, STT_FUNC) and sym_name:
                    # Thumb functions have the low bit of their address set
                    address = value & ~1 if info & 0xf == STT_FUNC else value
                    symbols.append(Symbol(string(link, sym_name), address, sym_size, info & 0xf == STT_FUNC))
    symbols.sort(key=lambda s: (s.address, -s.size))
    return Elf(sections, symbols, segments)
