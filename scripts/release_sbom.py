#!/usr/bin/env python3
# pyright: strict
"""Merge the SBOMs of the firmware images a release ships into the one SBOM the release carries, and
check it has the fields BSI TR-03183-2 requires.

    scripts/release_sbom.py -o Duet3Firmware-3.7.1-sbom.json --files upload \\
        --url 'https://github.com/Duet3D/RepRapFirmware/releases/download/3.7.1/{filename}' sboms/*.cdx.json
    scripts/release_sbom.py -o release.cdx.json --no-validate a.cdx.json b.cdx.json

The images must have the same version, which becomes the release's. Each image keeps its own
components under bom-refs prefixed with its name, see common.sbom.merge. With --files, each image is
described as the file of it the release ships, the .bin or, without one, its .uf2, which must be the
one its SBOM hashed.
"""

from __future__ import annotations

import argparse
import shutil
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from common import sbom
from common.firmware import complete


@dataclass(frozen=True)
class Options:
    """The command line, typed."""
    sboms: list[Path]
    output: Path
    name: str
    files: Path | None
    url: str
    validate: bool


def parse_options(argv: Sequence[str]) -> Options:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('sboms', nargs='+', type=Path, metavar='SBOM', help='the SBOMs of the images, as scripts/sbom.py writes them')
    parser.add_argument('-o', '--output', type=Path, required=True, help='the SBOM of the release to write')
    parser.add_argument('--name', default='Duet3Firmware', help='the name of the release\'s product component (default: %(default)s)')
    parser.add_argument('--files', type=Path, metavar='DIR', help='the directory of the images the release ships')
    parser.add_argument('--url', default='{filename}', help='where the release has an image, with {filename} for its name '
                                                           '(default: the file name, relative to the SBOM)')
    parser.add_argument('--no-validate', dest='validate', action='store_false',
                        help='skip the CycloneDX schema validation, which needs cyclonedx-cli (the TR-03183-2 checks '
                             'still run)')
    complete(parser)
    options = Options(**vars(parser.parse_args(argv)))
    if options.url != '{filename}' and options.files is None:
        parser.error('--url needs --files')
    return options


def main() -> int:
    options = parse_options(sys.argv[1:])
    if options.validate and shutil.which(sbom.VALIDATOR) is None:
        sys.exit(f'{sbom.VALIDATOR} (cyclonedx-cli) is not installed: use the devcontainer, or pass --no-validate')
    try:
        warnings = sbom.write_release(options.sboms, options.name, options.output, options.files, options.url, options.validate)
    except (sbom.SbomError, OSError, ValueError) as e:
        print(f'error: {e}', file=sys.stderr)
        return 1
    print(f'Wrote {options.output} from {len(options.sboms)} images')
    for warning in warnings:
        print(f'  warning: {warning}', file=sys.stderr)
    return 0


if __name__ == '__main__':
    sys.exit(main())
