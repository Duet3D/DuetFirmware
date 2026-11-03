#!/usr/bin/env python3
# pyright: strict
"""Write and check the Software Bill of Materials (SBOM) of built firmware images: CycloneDX 1.7 JSON
with the fields BSI TR-03183-2 requires, next to each image as build/<preset>/<image>.cdx.json.

    scripts/sbom.py                               every built board
    scripts/sbom.py EXP3HC                        one board
    scripts/sbom.py -p d3e --no-validate          a project's, without cyclonedx-cli

sbom/components.toml says which component each linked file belongs to; the licences come from
sbom/licences.json, which scripts/licences.py keeps. Boards are named as CMake presets (see
scripts/boards.py); projects in full or as rrf, d3e, bootloader or iap. --exclude takes boards or
projects.
"""

from __future__ import annotations

import argparse
import shutil
import sys
from collections.abc import Sequence
from dataclasses import dataclass

from common import sbom
from common.firmware import ROOT, add_board_arguments, built_presets, complete, load_boards


@dataclass(frozen=True)
class Options:
    """The command line, typed."""
    boards: list[str]
    projects: list[str]
    all: bool
    exclude: list[str]
    debug: bool
    validate: bool


def parse_options(argv: Sequence[str]) -> Options:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    add_board_arguments(parser)
    parser.add_argument('-d', '--debug', action='store_true', help='the Debug variants')
    parser.add_argument('--no-validate', dest='validate', action='store_false',
                        help='skip the CycloneDX schema validation, which needs cyclonedx-cli (the TR-03183-2 checks '
                             'still run)')
    complete(parser)
    return Options(**vars(parser.parse_args(argv)))


def main() -> int:
    options = parse_options(sys.argv[1:])
    presets = built_presets(load_boards(), options.boards, options.projects, options.all, options.exclude,
                            options.debug)
    if options.validate and shutil.which(sbom.VALIDATOR) is None:
        sys.exit(f'{sbom.VALIDATOR} (cyclonedx-cli) is not installed: use the devcontainer, or pass --no-validate')
    try:
        manifest = sbom.load_manifest()
    except sbom.SbomError as e:
        sys.exit(str(e))
    failed: list[str] = []
    for preset in presets:
        try:
            path, warnings = sbom.write(preset, manifest, options.validate)
        except sbom.SbomError as e:
            print(f'error: {e}', file=sys.stderr)
            failed.append(preset)
            continue
        print(f'Wrote {path.relative_to(ROOT)}')
        for warning in warnings:
            print(f'  warning: {warning}', file=sys.stderr)
    if failed:
        print('Failed: ' + ', '.join(failed))
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
