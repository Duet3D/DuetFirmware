#!/usr/bin/env python3
# pyright: strict
"""Build the Duet3D firmware with CMake.

Every board is a CMake preset (see CMakePresets.json) with its own build tree under build/. This
script runs those presets for one or more boards, a whole project, or everything.

    ./build.py list                         list the boards, by project
    ./build.py build EXP3HC TOOL1LC         build those boards
    ./build.py build --project bootloader   build every board of a project
    ./build.py build --all --debug          build every board, Debug
    ./build.py build --all -x iap -x EXP1XD build every board but those
    ./build.py build --clean EXP3HC         clean then build a board
    ./build.py size                         the memory every built board uses
    ./build.py size -p d3e --markdown summary.md
                                            append it as a Markdown table, e.g. for a CI job summary
    ./build.py clean EXP3HC                 clean a board's build tree
    ./build.py clean --all --purge          delete every build tree

Projects can be named in full or as rrf, d3e, bootloader or iap. --exclude takes boards or projects.
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import struct
import subprocess
import sys
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import cast

ROOT = Path(__file__).resolve().parent
BUILD = ROOT / 'build'
ALIASES = {
    'rrf': 'RepRapFirmware',
    'd3e': 'Duet3Expansion',
    'bootloader': 'Duet3Bootloader',
    'iap': 'DuetIAP',
}


@dataclass(frozen=True)
class Board:
    """A board's Release preset."""
    preset: str
    project: str
    display: str


@dataclass(frozen=True)
class Options:
    """The command line, typed."""
    command: Callable[[Options, list[Board]], int]
    boards: list[str]
    projects: list[str]
    all: bool
    exclude: list[str]
    debug: bool
    jobs: int | None
    verbose: bool
    keep_going: bool
    fresh: bool
    clean: bool
    purge: bool
    markdown: str | None


def load_boards() -> list[Board]:
    """The boards' Release presets, in CMakePresets.json order."""
    document = cast(dict[str, object], json.loads((ROOT / 'CMakePresets.json').read_text()))
    presets = cast(list[dict[str, object]], document['configurePresets'])

    def cache_variables(preset: dict[str, object]) -> dict[str, str]:
        return cast(dict[str, str], preset.get('cacheVariables', {}))

    projects = {str(p['name']) for p in presets if 'DUET_PROJECT' in cache_variables(p)}
    boards: list[Board] = []
    for p in presets:
        if p.get('hidden'):
            continue
        inherits = cast(list[str], p.get('inherits', []))
        project = next((i for i in inherits if i in projects), None)
        if project:
            name = str(p['name'])
            boards.append(Board(name, project, str(p.get('displayName', name))))
    return boards


def project_name(name: str) -> str:
    return ALIASES.get(name.lower(), name)


def project_boards(project: str, boards: list[Board]) -> list[Board]:
    matches = [b for b in boards if b.project == project]
    if not matches:
        known = ', '.join(sorted({b.project for b in boards}))
        sys.exit(f'Unknown project "{project}"; projects: {known}')
    return matches


def board(name: str, boards: list[Board]) -> Board:
    found = next((b for b in boards if b.preset == name.removesuffix('-debug')), None)
    if found is None:
        sys.exit(f'Unknown board "{name}"; run "{Path(sys.argv[0]).name} list" to see them')
    return found


def select(options: Options, boards: list[Board]) -> list[Board]:
    """The boards the options ask for, less the excluded ones, in CMakePresets.json order, each once."""
    selected: list[Board] = []
    if options.all:
        selected = boards
    else:
        for project in map(project_name, options.projects):
            selected += project_boards(project, boards)
        selected += [board(name, boards) for name in options.boards]
        if not selected:
            sys.exit('Name some boards, or use --project or --all')
    projects = {b.project for b in boards}
    excluded: set[Board] = set()
    for name in options.exclude:
        if project_name(name) in projects:
            excluded.update(project_boards(project_name(name), boards))
        else:
            excluded.add(board(name, boards))
    selected = [b for b in dict.fromkeys(selected) if b not in excluded]
    if not selected:
        sys.exit('Every board asked for is excluded')
    return selected


@dataclass(frozen=True)
class Region:
    """A MEMORY region of a linker script, and how much of it an image uses."""
    name: str
    origin: int
    length: int
    used: int = 0


@dataclass(frozen=True)
class Result:
    """How one preset's build went."""
    preset: str
    status: str  # 'ok', 'failed', 'skipped' or 'not built'
    seconds: float | None = None
    regions: tuple[Region, ...] = ()


def load_segments(elf: Path) -> list[tuple[int, int, int, int]]:
    """The (virtual address, physical address, file size, memory size) of each loadable segment of a
    32-bit little-endian ELF."""
    data = elf.read_bytes()
    if data[:6] != b'\x7fELF\x01\x01':
        raise ValueError(f'{elf} is not a 32-bit little-endian ELF')
    phoff, = struct.unpack_from('<I', data, 0x1c)
    phentsize, phnum = struct.unpack_from('<HH', data, 0x2a)
    segments: list[tuple[int, int, int, int]] = []
    for i in range(phnum):
        kind, _, vaddr, paddr, filesz, memsz = struct.unpack_from('<6I', data, phoff + i * phentsize)
        if kind == 1:  # PT_LOAD
            segments.append((vaddr, paddr, filesz, memsz))
    return segments


def memory_usage(elf: Path, map_file: Path, image: Path | None) -> tuple[Region, ...]:
    """The memory regions of the map file, with what the ELF puts in them. A segment uses its memory
    size where it runs and, if it is loaded from elsewhere (initialised data), its file size where it
    is stored. The image counts against the region it starts in, as it may hold more than the ELF
    (a CRC, embedded files)."""
    text = map_file.read_text(errors='replace')
    config = text.split('Memory Configuration', 1)[-1].split('Linker script and memory map', 1)[0]
    regions = [(m[1], int(m[2], 16), int(m[3], 16))
               for m in re.finditer(r'^(\w+)\s+0x([0-9a-f]+)\s+0x([0-9a-f]+)', config, re.MULTILINE)]

    def region_of(address: int) -> int | None:
        return next((i for i, (_, origin, length) in enumerate(regions)
                     if origin <= address < origin + length), None)

    used = [0] * len(regions)
    segments = load_segments(elf)
    for vaddr, paddr, filesz, memsz in segments:
        if (run_at := region_of(vaddr)) is not None:
            used[run_at] += memsz
        if filesz and region_of(paddr) != region_of(vaddr) and (stored_at := region_of(paddr)) is not None:
            used[stored_at] += filesz
    stored = [paddr for _, paddr, filesz, _ in segments if filesz]
    if image and stored and (start := region_of(min(stored))) is not None:
        used[start] = max(used[start], image.stat().st_size)
    return tuple(Region(name, origin, length, u)
                 for (name, origin, length), u in zip(regions, used) if u)


def built(preset: str, status: str, seconds: float | None = None) -> Result:
    """The result of a build, with its image's memory usage if it succeeded."""
    tree = BUILD / preset
    elves = sorted(tree.glob('*.elf'))
    if status != 'ok' or len(elves) != 1:
        return Result(preset, status, seconds)
    elf = elves[0]
    image = elf.with_suffix('.bin')
    image = image if image.is_file() else None
    try:
        regions = memory_usage(elf, elf.with_suffix('.map'), image)
    except (OSError, ValueError, struct.error) as e:
        print(f'Cannot read the memory usage of {preset}: {e}', file=sys.stderr)
        regions = ()
    return Result(preset, status, seconds, regions)


def kib(n: int) -> str:
    return f'{n / 1024:.1f}'


NOTE = 'RAM excludes the heap and stacks allocated at run time; free RAM is what they can use.'


def summary_rows(results: list[Result]) -> list[tuple[str, ...]]:
    """A table of the builds, heading first: their outcome, time and the memory they use. The rom
    and ram regions have columns of their own; any other region in use is listed after them. The
    time and other regions columns are left out when they would be empty."""

    def usage(region: Region | None) -> str:
        if region is None:
            return '-'
        return f'{kib(region.used)}/{kib(region.length)} KiB {100 * region.used / region.length:3.0f}%'

    rows: list[tuple[str, ...]] = [('Board', 'Result', 'Time', 'Flash (rom)', 'RAM (ram)', 'Other regions')]
    for r in results:
        regions = {region.name: region for region in r.regions}
        others = ', '.join(f'{region.name} {usage(region)}'
                           for region in r.regions if region.name not in ('rom', 'ram'))
        rows.append((
            r.preset,
            r.status,
            f'{r.seconds:.0f}s' if r.seconds is not None else '',
            usage(regions.get('rom')) if r.status == 'ok' else '',
            usage(regions.get('ram')) if r.status == 'ok' else '',
            others,
        ))
    keep = [i for i in range(len(rows[0])) if i not in (2, 5) or any(row[i] for row in rows[1:])]
    return [tuple(row[i] for i in keep) for row in rows]


def text_table(rows: list[tuple[str, ...]]) -> str:
    """The table aligned in columns, the numbers right-justified."""
    widths = [max(len(row[i]) for row in rows) for i in range(len(rows[0]))]
    right = {i for i, heading in enumerate(rows[0]) if heading in ('Time', 'Flash (rom)', 'RAM (ram)')}
    lines = ['  '.join(cell.rjust(w) if i in right else cell.ljust(w)
                       for i, (cell, w) in enumerate(zip(row, widths))).rstrip() for row in rows]
    lines.insert(1, '  '.join('-' * w for w in widths))
    return '\n'.join(lines) + f'\n\n{NOTE}\n'


def markdown_table(rows: list[tuple[str, ...]]) -> str:
    """The table in GitHub-flavoured Markdown."""
    right = {i for i, heading in enumerate(rows[0]) if heading in ('Time', 'Flash (rom)', 'RAM (ram)')}
    lines = ['| ' + ' | '.join(' '.join(cell.split()) for cell in row) + ' |' for row in rows]
    lines.insert(1, '|' + '|'.join('---:' if i in right else '---' for i in range(len(rows[0]))) + '|')
    return '### Firmware memory usage\n\n' + '\n'.join(lines) + f'\n\n_{NOTE}_\n'


def print_summary(results: list[Result], markdown: str | None) -> None:
    """Print the table of the builds, or with markdown, write it as Markdown: appended to that file,
    or printed if it is '-'."""
    rows = summary_rows(results)
    if markdown is None:
        print('\n' + text_table(rows), end='')
    elif markdown == '-':
        print('\n' + markdown_table(rows), end='')
    else:
        with open(markdown, 'a') as f:
            f.write(markdown_table(rows) + '\n')
        print(f'\nWrote the memory usage to {markdown}')


def run(command: Sequence[str]) -> bool:
    print('+', ' '.join(command), flush=True)
    return subprocess.run(command, cwd=ROOT).returncode == 0


def cmd_list(options: Options, boards: list[Board]) -> int:
    wanted = {project_name(p) for p in options.projects}
    project = None
    for board in boards:
        if wanted and board.project not in wanted:
            continue
        if board.project != project:
            print(f'\n{board.project}')
            project = board.project
        built = ' (built)' if (BUILD / board.preset).is_dir() else ''
        print(f'  {board.preset:32} {board.display}{built}')
    return 0


def cmd_build(options: Options, boards: list[Board]) -> int:
    presets = [b.preset + ('-debug' if options.debug else '') for b in select(options, boards)]
    results: list[Result] = []
    for preset in presets:
        if not options.keep_going and any(r.status == 'failed' for r in results):
            results.append(Result(preset, 'skipped'))
            continue
        configure = ['cmake', '--preset', preset] + (['--fresh'] if options.fresh else [])
        build = ['cmake', '--build', '--preset', preset]
        if options.clean:
            build.append('--clean-first')
        if options.jobs:
            build += ['--parallel', str(options.jobs)]
        if options.verbose:
            build.append('--verbose')
        start = time.monotonic()
        ok = run(configure) and run(build)
        results.append(built(preset, 'ok' if ok else 'failed', time.monotonic() - start))
    print_summary(results, options.markdown)
    print()
    failed = [r.preset for r in results if r.status == 'failed']
    if failed:
        print('Failed: ' + ', '.join(failed))
        return 1
    print('All builds succeeded; the images are in build/<preset>/')
    return 0


def cmd_size(options: Options, boards: list[Board]) -> int:
    named = options.all or options.boards or options.projects
    selected = select(options if named else replace(options, all=True), boards)
    results: list[Result] = []
    for board in selected:
        preset = board.preset + ('-debug' if options.debug else '')
        if any((BUILD / preset).glob('*.elf')):
            results.append(built(preset, 'ok'))
        elif named:
            results.append(Result(preset, 'not built'))
    if not results:
        sys.exit('No board has been built')
    print_summary(results, options.markdown)
    return 0


def cmd_clean(options: Options, boards: list[Board]) -> int:
    ok = True
    for board in select(options, boards):
        for preset in (board.preset, board.preset + '-debug'):
            tree = BUILD / preset
            if not tree.is_dir():
                continue
            if options.purge:
                print(f'Deleting {tree.relative_to(ROOT)}')
                shutil.rmtree(tree)
            else:
                ok = run(['cmake', '--build', '--preset', preset, '--target', 'clean']) and ok
    return 0 if ok else 1


def parse_options(argv: Sequence[str]) -> Options:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest='command', required=True)

    def targets(p: argparse.ArgumentParser) -> None:
        p.add_argument('boards', nargs='*', help='board presets, e.g. EXP3HC or bootloader-SAMC21')
        p.add_argument('-p', '--project', dest='projects', action='append', default=[],
                       help='every board of a project (repeatable)')
        p.add_argument('-a', '--all', action='store_true', help='every board of every project')
        p.add_argument('-x', '--exclude', action='append', default=[], metavar='BOARD_OR_PROJECT',
                       help='leave out a board or a whole project (repeatable)')

    def markdown(p: argparse.ArgumentParser) -> None:
        p.add_argument('--markdown', metavar='FILE',
                       help='write the memory usage as a Markdown table, appended to FILE '
                            '(e.g. $GITHUB_STEP_SUMMARY), or printed instead of the plain table if FILE is -')

    p = sub.add_parser('list', help='list the boards, by project')
    p.add_argument('-p', '--project', dest='projects', action='append', default=[],
                   help='only this project (repeatable)')
    p.set_defaults(func=cmd_list)

    p = sub.add_parser('build', help='configure and build boards')
    targets(p)
    p.add_argument('-d', '--debug', action='store_true', help='build the Debug variants')
    p.add_argument('-j', '--jobs', type=int, help='parallel jobs for each build (default: all cores)')
    p.add_argument('-v', '--verbose', action='store_true', help='show the compiler command lines')
    p.add_argument('-k', '--keep-going', action='store_true', help='carry on with the other boards after a failure')
    p.add_argument('--fresh', action='store_true', help='reconfigure from scratch')
    p.add_argument('-c', '--clean', action='store_true', help='clean each build tree before building it')
    markdown(p)
    p.set_defaults(func=cmd_build)

    p = sub.add_parser('size', help='the memory built boards use (every built board if none are named)')
    targets(p)
    p.add_argument('-d', '--debug', action='store_true', help='the Debug variants')
    markdown(p)
    p.set_defaults(func=cmd_size)

    p = sub.add_parser('clean', help="clean boards' build trees (Release and Debug)")
    targets(p)
    p.add_argument('--purge', action='store_true', help='delete the build trees instead of cleaning them')
    p.set_defaults(func=cmd_clean)

    # argparse leaves out the arguments a subcommand does not define, so read them with defaults
    ns = vars(parser.parse_args(argv))
    return Options(
        command=cast(Callable[[Options, list[Board]], int], ns['func']),
        boards=cast(list[str], ns.get('boards', [])),
        projects=cast(list[str], ns.get('projects', [])),
        all=bool(ns.get('all', False)),
        exclude=cast(list[str], ns.get('exclude', [])),
        debug=bool(ns.get('debug', False)),
        jobs=cast(int | None, ns.get('jobs')),
        verbose=bool(ns.get('verbose', False)),
        keep_going=bool(ns.get('keep_going', False)),
        fresh=bool(ns.get('fresh', False)),
        clean=bool(ns.get('clean', False)),
        purge=bool(ns.get('purge', False)),
        markdown=cast(str | None, ns.get('markdown')),
    )


def main() -> int:
    options = parse_options(sys.argv[1:])
    return options.command(options, load_boards())


if __name__ == '__main__':
    sys.exit(main())
