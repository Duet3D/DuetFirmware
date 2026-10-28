#!/usr/bin/env python3
# pyright: strict
"""Compare make against CMake, and make against Eclipse, from commands.json: the sources each compiles, each
source's compile flags (classified by what they affect), the library configurations each board links and
the link commands. Prints each difference once, with the board/variant builds it occurs in, and writes
them to findings.json. Eclipse is left out if collect_eclipse.py has not been run."""

from __future__ import annotations

import json
import os
import re
from collections import defaultdict
from typing import cast

from buildcmds import (OUT, ROOT, Command, Roots, eclipse_roots, load_commands, normalise_compile,
                       normalise_link, repo_of)

# Options that do not change the code generated
BENIGN = ('-nostdlib', '-fstack-usage', '-fdump-rtl', '-fmacro-prefix-map', '-ffile-prefix-map',
          '-Wa,-a<listing>', '-fmessage-length', '-v')
# Link options that only matter when compiling, which CMake passes to the link as well
COMPILE_ONLY = ('-O', '-g', '-D', '-I', '-ffunction-sections', '-fdata-sections', '-mfp16-format', '-o<', '-L',
                '-std', '-W')
# Options where the last one given takes effect
EFFECTIVE = {'-O': r'-O.?', '-std': r'-std=.*', '-g': r'-g\d?|-ggdb\d?'}

# (section, repo, detail) -> the board/variant builds the difference occurs in
Findings = defaultdict[tuple[str, str, str], set[str]]
# The libraries a board's Eclipse configuration references, as collect_eclipse.py records them
EclipseMap = dict[str, dict[str, dict[str, str]] | None]


def classify(f: str) -> str:
    if f.startswith(BENIGN):
        return 'benign'
    if f.startswith(('-D', '-U')):
        return 'define'
    if f.startswith('-include'):
        return 'forced-include'
    if f.startswith(('-I', '-isystem')):
        return 'include-dir'
    if (f.startswith('-W') and not f.startswith(('-Wa,', '-Wl,', '-Wp,'))) or f == '-w':
        return 'warning'
    return 'codegen'


def last(flags: list[str], pattern: str) -> str:
    vals = [f for f in flags if re.fullmatch(pattern, f)]
    return vals[-1] if vals else '(none)'


def per_source(cmds: list[Command] | None, roots: Roots | None) -> dict[str, tuple[str, list[str]]]:
    """{source: (compiler, flags)}"""
    res: dict[str, tuple[str, list[str]]] = {}
    for c in cmds or []:
        if (c['tool'] in ('gcc', 'g++') and '-c' in c['args']) or c['tool'] == 'as':
            src, flags = normalise_compile(c['args'], c['cwd'], roots)
            if src:
                res[src] = (c['tool'], flags)
    return res


def links(cmds: list[Command] | None, roots: Roots | None) -> list[tuple[list[str], list[str]]]:
    return [normalise_link(c['args'], c['cwd'], roots) for c in cmds or []
            if c['tool'] in ('gcc', 'g++') and '-c' not in c['args'] and any(a.endswith('.elf') for a in c['args'])]


def make_lib_configs(cmds: list[Command]) -> dict[str, str]:
    """{library: the configuration directory make builds it in}"""
    res: dict[str, str] = {}
    for c in cmds:
        if c['tool'] == 'ar':
            lib = [a for a in c['args'] if a.endswith('.a')][0]
            p = os.path.normpath(os.path.join(c['cwd'], lib))
            r = repo_of(p)
            res[r.split('/')[1]] = os.path.relpath(os.path.dirname(p), os.path.join(ROOT, r))
    return res


def link_flags(fl: list[str]) -> set[str]:
    """The link options that matter to the link, without the libraries."""
    kept = {'-Wl,-Map,<map>' if f.startswith('-Wl,-Map') else f for f in fl
            if not (f.startswith(COMPILE_ONLY) and not f.startswith('-Wl')) and not f.startswith(('lib:', '-l'))}
    return kept - {'-Wl,--cref'}


def link_libs(fl: list[str]) -> list[str]:
    return [re.sub(r'^(lib:lib|-l)|\.a$', '', x) for x in fl if x.startswith(('lib:', '-l'))]


def compare_sources(findings: Findings, tag: str, a: str, b: str,
                    srcs_a: dict[str, tuple[str, list[str]]], srcs_b: dict[str, tuple[str, list[str]]]) -> None:
    effective = '|'.join(EFFECTIVE.values())
    for s in sorted(set(srcs_a) | set(srcs_b)):
        r = repo_of(s)
        rel = os.path.relpath(s, os.path.join(ROOT, r))
        if s not in srcs_b:
            findings[(f'source-only-in-{a} (vs {b})', r, rel)].add(tag)
            continue
        if s not in srcs_a:
            findings[(f'source-only-in-{b} (vs {a})', r, rel)].add(tag)
            continue
        (ta, fa), (tb, fb) = srcs_a[s], srcs_b[s]
        ext = os.path.splitext(s)[1]
        if ta != tb:
            findings[(f'{a}-vs-{b} driver', r, f'{ext}: {ta} vs {tb}')].add(tag)
        for name, pattern in EFFECTIVE.items():
            va, vb = last(fa, pattern), last(fb, pattern)
            if va != vb:
                findings[(f'{a}-vs-{b} effective {name}', r, f'{ext}: {a} {va}  {b} {vb}')].add(tag)
        byc: defaultdict[str, tuple[list[str], list[str]]] = defaultdict(lambda: ([], []))
        for f in sorted(set(fa) - set(fb)):
            if not re.fullmatch(effective, f):
                byc[classify(f)][0].append(f)
        for f in sorted(set(fb) - set(fa)):
            if not re.fullmatch(effective, f):
                byc[classify(f)][1].append(f)
        for cat, (oa, ob) in byc.items():
            if cat == 'include-dir':
                oa = [x.replace('-I' + ROOT + '/', '-I') for x in oa]
                ob = [x.replace('-I' + ROOT + '/', '-I') for x in ob]
            findings[(f'{a}-vs-{b} {cat}', r, f'{ext}: {a}-only {oa}  {b}-only {ob}')].add(tag)


def compare_links(findings: Findings, tag: str, a: str, b: str,
                  la: list[tuple[list[str], list[str]]], lb: list[tuple[list[str], list[str]]]) -> None:
    for (fa, oa), (fb, ob) in zip(la, lb):
        xa, xb = link_flags(fa), link_flags(fb)
        if xa != xb:
            findings[(f'{a}-vs-{b} link flags', 'LINK', f'{a}-only {sorted(xa - xb)}  {b}-only {sorted(xb - xa)}')].add(tag)
        if link_libs(fa) != link_libs(fb):
            findings[(f'{a}-vs-{b} link library order', 'LINK', f'{a} {link_libs(fa)}  {b} {link_libs(fb)}')].add(tag)
        if oa != ob:
            findings[(f'{a}-vs-{b} link object order', 'LINK',
                      f'same set={sorted(oa) == sorted(ob)} ({len(oa)} vs {len(ob)})')].add(tag)
    if len(la) != len(lb):
        findings[(f'{a}-vs-{b} link count', 'LINK', f'{len(la)} vs {len(lb)}')].add(tag)


def main() -> None:
    data = load_commands()
    emap: EclipseMap = {}
    emap_path = os.path.join(OUT, 'eclipse_map.json')
    if os.path.exists(emap_path):
        with open(emap_path) as f:
            emap = cast(EclipseMap, json.load(f))
    roots: dict[str, Roots | None] = {'make': None, 'cmake': None, 'eclipse': eclipse_roots()}
    findings: Findings = defaultdict(set)

    for board, variants in data.items():
        for var, sysd in variants.items():
            tag = f'{board}/{var}'
            if 'eclipse' in sysd and sysd['eclipse'] is None:
                findings[('eclipse-missing-config', '-', f'no Eclipse {var} configuration')].add(tag)
            srcs = {s: per_source(sysd.get(s), roots[s]) for s in roots}

            # A board's Debug build in Eclipse references the _Debug/-Debug library configurations
            entry = emap.get(tag)
            make_cmds = sysd['make'] or []
            if sysd.get('eclipse') is not None and entry is not None:
                ml, el = make_lib_configs(make_cmds), entry['libs']
                for lib in sorted(set(ml) | set(el)):
                    m, e = ml.get(lib), el.get(lib)
                    if e != m and not (var == 'debug' and e in (f'{m}_Debug', f'{m}-Debug')):
                        findings[('library-variant', 'lib/' + lib, f'make={m} eclipse={e}')].add(tag)

            for a, b in (('make', 'cmake'), ('make', 'eclipse')):
                if b == 'eclipse' and not sysd.get('eclipse'):
                    continue
                compare_sources(findings, tag, a, b, srcs[a], srcs[b])
                compare_links(findings, tag, a, b, links(sysd.get(a), roots[a]), links(sysd.get(b), roots[b]))

    with open(os.path.join(OUT, 'findings.json'), 'w') as f:
        json.dump({' | '.join(k): sorted(v) for k, v in sorted(findings.items())}, f, indent=1)
    for k in sorted(findings):
        tags = sorted(findings[k])
        shown = ', '.join(tags) if len(tags) <= 6 else ', '.join(tags[:6]) + ', …'
        print(f'[{k[0]}] {k[1]}: {k[2]}\n      ({len(tags)}) {shown}')


if __name__ == '__main__':
    main()
