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
    ./build.py clean EXP3HC                 clean a board's build tree
    ./build.py clean --all --purge          delete every build tree

Projects can be named in full or as rrf, d3e, bootloader or iap. --exclude takes boards or projects.
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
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
    purge: bool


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
    failed: list[str] = []
    for board in select(options, boards):
        preset = board.preset + ('-debug' if options.debug else '')
        configure = ['cmake', '--preset', preset] + (['--fresh'] if options.fresh else [])
        build = ['cmake', '--build', '--preset', preset]
        if options.jobs:
            build += ['--parallel', str(options.jobs)]
        if options.verbose:
            build.append('--verbose')
        if not (run(configure) and run(build)):
            failed.append(preset)
            if not options.keep_going:
                break
    print()
    if failed:
        print('Failed: ' + ', '.join(failed))
        return 1
    print('All builds succeeded; the images are in build/<preset>/')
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
    p.set_defaults(func=cmd_build)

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
        purge=bool(ns.get('purge', False)),
    )


def main() -> int:
    options = parse_options(sys.argv[1:])
    return options.command(options, load_boards())


if __name__ == '__main__':
    sys.exit(main())
