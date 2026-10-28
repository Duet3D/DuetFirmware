#!/usr/bin/env python3
# pyright: strict
"""Collect every compile, archive and link command that make and CMake run for each board, Release and
Debug, into $COMPARE_DIR/commands.json. make is dry run; CMake is configured into $COMPARE_DIR/cmake."""

from __future__ import annotations

import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor

from buildcmds import OUT, ROOT, Command, Commands, parse, save_commands


def make_cmds(board: str, debug: bool) -> list[Command]:
    args = ['make', '-n', '-B', '-w', 'V=1', board] + (['DEBUG=1'] if debug else [])
    r = subprocess.run(args, cwd=ROOT, capture_output=True, text=True)
    if r.returncode:
        print('make failed', board, debug, r.stderr[-2000:], file=sys.stderr)
    return parse(r.stdout.splitlines(), ROOT)


def cmake_cmds(board: str, debug: bool) -> list[Command]:
    # Configured outside build/<preset> without ccache, so the paths are absolute and the normal build
    # trees are left alone
    preset = board + ('-debug' if debug else '')
    bdir = os.path.join(OUT, 'cmake', preset)
    if not os.path.exists(os.path.join(bdir, 'build.ninja')):
        r = subprocess.run(['cmake', '--preset', preset, '-B', bdir, '-DDUET_CCACHE=OFF'], cwd=ROOT,
                           capture_output=True, text=True)
        if r.returncode:
            print('cmake failed', preset, r.stderr[-3000:], file=sys.stderr)
            return []
    r = subprocess.run(['ninja', '-C', bdir, '-t', 'commands'], capture_output=True, text=True)
    return parse(r.stdout.splitlines(), bdir)


def job(bv: tuple[str, bool]) -> tuple[str, bool, list[Command], list[Command]]:
    b, d = bv
    return b, d, make_cmds(b, d), cmake_cmds(b, d)


def main() -> None:
    os.makedirs(OUT, exist_ok=True)
    boards = subprocess.run(['make', '-s', 'print-targets'], cwd=ROOT, capture_output=True, text=True,
                            check=True).stdout.split()
    result: Commands = {}
    with ThreadPoolExecutor(8) as ex:
        for b, d, m, c in ex.map(job, [(b, d) for b in boards for d in (False, True)]):
            result.setdefault(b, {})['debug' if d else 'release'] = {'make': m, 'cmake': c}
            print(f'{b:32} {"debug" if d else "release":8} make {len(m):4}  cmake {len(c):4}')
    save_commands(result)


if __name__ == '__main__':
    main()
