#!/usr/bin/env python3
# pyright: strict
"""Check the licences of the code compiled into built firmware images: scan it with ScanCode Toolkit,
check sbom/licences.json has what ScanCode found, that each file is under its component's licence,
and that each licence is compatible with the image's (with licomp-toolkit).

    scripts/licences.py                           check every built board
    scripts/licences.py EXP3HC                    check one board (CI does this)
    scripts/licences.py --update                  scan every built board and update sbom/licences.json

After --update, review the diff of sbom/licences.json. Boards are named as CMake presets (see
scripts/boards.py); projects in full or as rrf, d3e, bootloader or iap. --exclude takes boards or
projects.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from dataclasses import dataclass

from common import licences, sbom
from common.firmware import ROOT, add_board_arguments, built_presets, complete, load_boards


@dataclass(frozen=True)
class Options:
    """The command line, typed."""
    boards: list[str]
    projects: list[str]
    all: bool
    exclude: list[str]
    debug: bool
    update: bool


def parse_options(argv: Sequence[str]) -> Options:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    add_board_arguments(parser)
    parser.add_argument('-d', '--debug', action='store_true', help='the Debug variants')
    parser.add_argument('-u', '--update', action='store_true', help='write what ScanCode found to sbom/licences.json')
    complete(parser)
    return Options(**vars(parser.parse_args(argv)))


def main() -> int:
    options = parse_options(sys.argv[1:])
    presets = built_presets(load_boards(), options.boards, options.projects, options.all, options.exclude,
                            options.debug)
    try:
        result = licences.check(presets, sbom.load_manifest(), options.update)
    except sbom.SbomError as e:
        sys.exit(str(e))
    lock = sbom.LICENCES.relative_to(ROOT)
    if result.stale:
        print(f'error: {lock} is out of date for {len(result.stale)} files; run scripts/licences.py --update '
              'and review its diff:\n  ' + '\n  '.join(result.stale[:20]), file=sys.stderr)
    for problem in result.problems:
        print(f'error: {problem}', file=sys.stderr)
    if result.problems:
        print(f'{len(result.problems)} components have files with licences their own does not cover: give them a '
              f'component of their own, or correct the licence in [files] of {sbom.MANIFEST.relative_to(ROOT)}')
    for conflict in result.conflicts:
        print(f'error: {conflict}', file=sys.stderr)
    if result.conflicts:
        print(f'{len(result.conflicts)} licences are not known to be compatible with the images they are in: replace '
              'the code, get it under another licence, or, if a review finds it compatible, say why in '
              f'[compatibility] of {sbom.MANIFEST.relative_to(ROOT)}')
    if result.stale or result.problems or result.conflicts:
        return 1
    print(f'{lock} is {"updated" if options.update else "up to date"} for {len(presets)} boards, and their licences '
          'match their components and are compatible with their images')
    return 0


if __name__ == '__main__':
    sys.exit(main())
