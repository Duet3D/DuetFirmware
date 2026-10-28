# pyright: strict
"""Shared by the comparison scripts: where things are, parsing build tool output into commands, and
normalising command lines so that make, CMake and Eclipse can be compared."""

from __future__ import annotations

import json
import os
import re
import shlex
from typing import TypedDict, cast

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..'))
# Everything the comparison writes goes here (build/ is ignored by git)
OUT = os.environ.get('COMPARE_DIR', os.path.join(ROOT, 'build', 'config-comparison'))
# The copies of the Eclipse projects that headless Eclipse generates its makefiles in
EWS = os.path.join(OUT, 'eclipse', 'projects')
SRC_PROJECTS = ('Duet3Bootloader', 'Duet3Expansion', 'DuetIAP', 'RepRapFirmware')

TOOLS = re.compile(r'arm-none-eabi-(gcc|g\+\+|ar|as|ld|objcopy)$')
SRC_EXT = ('.c', '.cpp', '.cc', '.cxx', '.S', '.s')
DROP1 = {'-c', '-MMD', '-MP', '-MD'}
DROP2 = {'-o', '-MF', '-MT', '-MQ'}

Roots = list[tuple[str, str]]


class Command(TypedDict):
    """A toolchain command: the tool (gcc, g++, ar, ...), its arguments and the directory it runs in."""
    tool: str
    args: list[str]
    cwd: str


# Each board's commands, by board, then 'release' or 'debug', then 'make', 'cmake' or 'eclipse'. Eclipse's
# are None when the board has no Eclipse configuration for that variant.
Commands = dict[str, dict[str, dict[str, list[Command] | None]]]


def load_commands() -> Commands:
    with open(os.path.join(OUT, 'commands.json')) as f:
        return cast(Commands, json.load(f))


def save_commands(data: Commands) -> None:
    with open(os.path.join(OUT, 'commands.json'), 'w') as f:
        json.dump(data, f)


def parse(lines: list[str], cwd0: str) -> list[Command]:
    """The toolchain commands in make -n -w or ninja -t commands output, with the directory each runs in."""
    cmds: list[Command] = []
    cwd = cwd0
    stack: list[str] = []
    for line in lines:
        m = re.search(r"Entering directory '([^']+)'", line)
        if m:
            stack.append(cwd)
            cwd = m.group(1)
            continue
        if re.search(r"Leaving directory '([^']+)'", line):
            cwd = stack.pop() if stack else cwd0
            continue
        for part in re.split(r'\s(?:&&|;)\s', line):
            try:
                toks = shlex.split(part)
            except ValueError:
                continue
            while toks and toks[0].endswith('ccache'):
                toks = [t for t in toks[1:] if not t.startswith('base_dir=')]
            if len(toks) > 1 and toks[0] == 'cd':
                cwd = os.path.join(cwd, toks[1])
                continue
            tool = TOOLS.search(toks[0]) if toks else None
            if tool:
                cmds.append({'tool': tool.group(1), 'args': toks[1:], 'cwd': cwd})
    return cmds


def eclipse_roots() -> Roots:
    """Map the Eclipse project copies back to the repo, so their paths compare equal."""
    if not os.path.isdir(EWS):
        return []
    return [(os.path.join(EWS, p), os.path.join(ROOT, 'src' if p in SRC_PROJECTS else 'lib', p))
            for p in os.listdir(EWS)]


def repo_of(path: str) -> str:
    rel = os.path.relpath(path, ROOT)
    parts = rel.split('/')
    return '/'.join(parts[:2]) if parts[0] in ('lib', 'src') else rel


def absify(p: str, cwd: str, roots: Roots | None = None) -> str:
    p = os.path.normpath(os.path.join(cwd, p))
    for a, b in roots or []:
        if p == a or p.startswith(a + '/'):
            p = b + p[len(a):]
    return p


def normalise_compile(args: list[str], cwd: str, roots: Roots | None = None) -> tuple[str | None, list[str]]:
    """-> (source, flags). Paths made absolute in the repo; dependency and output options dropped."""
    out: list[str] = []
    src: str | None = None
    i = 0
    while i < len(args):
        a = args[i]
        if a in DROP1:
            i += 1
            continue
        if a in DROP2:
            i += 2
            continue
        if a.startswith(('-MF', '-MT', '-MQ')):
            i += 1
            continue
        if a.startswith('-Wa,-a'):
            out.append('-Wa,-a<listing>')
            i += 1
            continue
        if a in ('-I', '-include', '-isystem', '-T'):
            out.append(a + absify(args[i + 1], cwd, roots))
            i += 2
            continue
        if a.startswith(('-I', '-isystem')):
            k = 2 if a.startswith('-I') else 8
            out.append(a[:k] + absify(a[k:], cwd, roots))
            i += 1
            continue
        if a.startswith(('-fmacro-prefix-map=', '-ffile-prefix-map=')):
            k, v = a.split('=', 1)
            old, new = v.rsplit('=', 1)
            out.append(f'{k}={absify(old, cwd, roots) if "/" in old else old}={new}')
            i += 1
            continue
        if not a.startswith('-') and a.endswith(SRC_EXT):
            src = absify(a, cwd, roots)
            i += 1
            continue
        out.append(a)
        i += 1
    return src, out


def normalise_link(args: list[str], cwd: str, roots: Roots | None = None) -> tuple[list[str], list[str]]:
    """-> (flags, object names in link order)."""
    out: list[str] = []
    objs: list[str] = []
    i = 0
    while i < len(args):
        a = args[i]
        if a == '-o':
            out.append('-o<' + os.path.basename(args[i + 1]) + '>')
            i += 2
            continue
        if a.startswith('-T') and len(a) > 2:
            out.append('-T' + absify(a[2:], cwd, roots))
        elif a.startswith('-L'):
            out.append('-L' + absify(a[2:], cwd, roots))
        elif a.startswith(('-Wl,-Map', '-Wl,--Map')):
            out.append('-Wl,-Map,<map>' + (',--cref' if '--cref' in a else ''))
        elif a.endswith(('.o', '.obj')):
            objs.append(objname(a))
        elif a.endswith('.a'):
            out.append('lib:' + os.path.basename(a))
        else:
            out.append(a)
        i += 1
    return out, objs


def objname(p: str) -> str:
    """An object's name without its extensions: CMake names them src.cpp.obj, make and Eclipse src.o."""
    b = os.path.basename(p)
    for e in ('.obj', '.o'):
        if b.endswith(e):
            b = b[:-len(e)]
            break
    for e in SRC_EXT:
        if b.endswith(e):
            b = b[:-len(e)]
            break
    return b
