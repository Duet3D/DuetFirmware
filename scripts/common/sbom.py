# pyright: strict
"""The Software Bill of Materials (SBOM) of a board's build, in CycloneDX 1.7 JSON with the fields
BSI TR-03183-2 (version 2.1) requires for the Cyber Resilience Act.

The SBOM lists what is in the image, not what the board could use: the objects the linker map shows
were linked, the sources and headers they were compiled from (from the Ninja dependency log), and the
toolchain libraries they pulled in. sbom/components.toml says which component each of those files
belongs to, and where to find its version. The licences and copyright holders are what ScanCode
Toolkit found in those files, kept in sbom/licences.json by scripts/common/licences.py."""

from __future__ import annotations

import datetime
import hashlib
import json
import os
import re
import shutil
import subprocess
import tomllib
import uuid
from collections.abc import Iterable
from dataclasses import dataclass, replace
from functools import cache
from pathlib import Path
from typing import cast

from common.firmware import BUILD, ROOT

# Not 1.6, which TR-03183-2 also allows: its components can have only one licence expression, and
# TR-03183-2 wants two, the distribution licences and the original ones
CYCLONEDX = '1.7'
MANIFEST = ROOT / 'sbom' / 'components.toml'
LICENCES = ROOT / 'sbom' / 'licences.json'
SOURCE_SUFFIXES = {'.c', '.cc', '.cpp', '.cxx', '.s', '.S', '.asm'}
TOOLCHAIN_PREFIX = '@toolchain/'
CREATOR = 'duet3d'  # the [suppliers] id of who makes the firmware, and of a component that names no supplier


class SbomError(Exception):
    pass


# The manifest


@cache
def submodules() -> tuple[str, ...]:
    """The paths of the workspace's submodules, nested ones included, from the repository root."""
    status = git(ROOT, 'submodule', 'status', '--recursive')
    return tuple(line[1:].split()[1] for line in status.splitlines())


@dataclass(frozen=True)
class Organisation:
    name: str
    url: str

    def entity(self) -> dict[str, object]:
        return {'name': self.name, 'url': [self.url]}


@dataclass(frozen=True)
class Component:
    """A component of sbom/components.toml; see there for what the fields mean."""
    id: str
    name: str
    supplier: Organisation  # who made it; its creator in the SBOM, unless Duet3D modified it
    modified: bool  # whether Duet3D changed its code, which makes Duet3D its creator
    system_library: bool  # a library of the toolchain, which GPL-3.0's System Libraries leave out of the work
    license: str | None  # its declared licence, if no licence file of its own says it
    paths: tuple[str, ...]
    archives: tuple[str, ...]
    repository: str | None
    version: str | None
    version_file: str | None
    version_regex: str | None
    parent: str | None  # not in the manifest: the component whose paths most closely contain its own
    cpe: str | None
    purl: str | None
    upstream: str | None
    notes: str | None
    description: str | None


@dataclass(frozen=True)
class Manifest:
    components: dict[str, Component]
    licenses: dict[str, Organisation]  # LicenseRef-* id ScanCode does not know: its name and the URL of its text
    file_licenses: dict[str, str]  # file or directory (ending in /): its licence, in place of what ScanCode found
    renames: dict[str, str]  # a licence ScanCode finds that is another wherever it is found here: that one
    compatible: dict[str, dict[str, Review]]  # an image's licence: licences reviewed as compatible with it
    creator: Organisation


@dataclass(frozen=True)
class Review:
    """An entry of [compatibility]: why a licence is compatible with an image's."""
    why: str
    components: tuple[str, ...] | None  # the components it is compatible in; None for any

    def covers(self, component: str) -> bool:
        return self.components is None or component in self.components


def undefined_refs(expression: str, licenses: dict[str, Organisation]) -> list[str]:
    """The LicenseRef-* ids of an expression that are neither ScanCode's nor in [licenses]."""
    return [ref for ref in re.findall(r'LicenseRef-[\w.-]+', expression)
            if not ref.startswith('LicenseRef-scancode-') and ref not in licenses]


def load_manifest(path: Path = MANIFEST) -> Manifest:
    """The manifest, checked for references to suppliers, licences and files that do not exist."""
    document = cast(dict[str, dict[str, object]], tomllib.loads(path.read_text()))
    tables = cast(dict[str, dict[str, dict[str, object]]], document)
    suppliers = {k: Organisation(str(v['name']), str(v['url'])) for k, v in tables['suppliers'].items()}
    licenses = {k: Organisation(str(v['name']), str(v['url'])) for k, v in tables.get('licenses', {}).items()}
    # TR-03183-2 names a licence neither SPDX nor ScanCode has LicenseRef-<who inventoried it>-...
    if wrong := [k for k in licenses if not k.startswith(f'LicenseRef-{CREATOR}-')]:
        raise SbomError(f'{path.name}: [licenses] ids must start with LicenseRef-{CREATOR}-: {", ".join(wrong)}')
    file_licenses = {k: str(v) for k, v in document.get('files', {}).items()}
    for key, expression in file_licenses.items():
        if not key.startswith(TOOLCHAIN_PREFIX) and not (ROOT / key).exists():
            raise SbomError(f'{path.name}: [files] has {key}, which does not exist')
        if refs := undefined_refs(expression, licenses):
            raise SbomError(f'{path.name}: [files] {key} uses {", ".join(refs)}, which [licenses] does not define')
    renames = {k: str(v) for k, v in document.get('scancode', {}).items()}
    for found, licence in renames.items():
        if refs := undefined_refs(licence, licenses):
            raise SbomError(f'{path.name}: [scancode] {found} uses {", ".join(refs)}, which [licenses] does not define')
    components: dict[str, Component] = {}
    for id, entry in tables['components'].items():
        def text(key: str) -> str | None:
            value = entry.get(key)
            return None if value is None else str(value)

        def strings(key: str) -> tuple[str, ...]:
            return tuple(str(v) for v in cast(list[object], entry.get(key, [])))

        supplier = text('supplier') or CREATOR
        if supplier not in suppliers:
            raise SbomError(f'{path.name}: component {id} has unknown supplier {supplier}')
        license = text('license')
        if license and (refs := undefined_refs(license, licenses)):
            raise SbomError(f'{path.name}: component {id} uses {", ".join(refs)}, which [licenses] does not define')
        archives = strings('archives')
        if archives and not license:
            raise SbomError(f'{path.name}: component {id} has archives, which ScanCode cannot read, so needs a license')
        repository = text('repository')
        if repository is not None and repository not in submodules():
            raise SbomError(f'{path.name}: component {id} has repository {repository}, which is not a submodule')
        name = text('name') or (Path(repository).name if repository else None)
        if name is None:
            raise SbomError(f'{path.name}: component {id} needs a name, as it has no repository to take it from')
        if (entry.get('version_file') is None) != (entry.get('version_regex') is None):
            raise SbomError(f'{path.name}: component {id} needs both version_file and version_regex, or neither')
        modified = entry.get('modified', False) is True
        system_library = entry.get('system_library', False) is True
        # Only the toolchain's own libraries: code copied out of them into a project is part of the work
        if system_library and not all(p.startswith(TOOLCHAIN_PREFIX) for p in strings('paths')):
            raise SbomError(f'{path.name}: component {id} is a system_library, so its paths must be in @toolchain/')
        upstream = text('upstream')
        if upstream and not modified:
            raise SbomError(f'{path.name}: component {id} has an upstream, which is only for a modified component')
        if upstream and '{version}' in upstream and entry.get('version') is None and entry.get('version_file') is None:
            raise SbomError(f'{path.name}: component {id} has {{version}} in its upstream, but no upstream version')
        components[id] = Component(
            id=id, name=name, supplier=suppliers[supplier], modified=modified, system_library=system_library,
            license=license,
            paths=strings('paths') or ((f'{repository}/',) if repository else ()), archives=archives,
            repository=repository,
            version=text('version'), version_file=text('version_file'), version_regex=text('version_regex'),
            parent=None, cpe=text('cpe'), purl=text('purl'), upstream=upstream,
            notes=text('notes'), description=text('description'))
    components = {id: replace(c, parent=parent_of(c, components.values(), path)) for id, c in components.items()}
    compatible: dict[str, dict[str, Review]] = {}
    for outbound, inbound in cast(dict[str, dict[str, object]], document.get('compatibility', {})).items():
        for licence, value in inbound.items():
            # "why", or { why = "why", components = [ids] } for a review that holds only for those components
            entry = cast(dict[str, object], value) if isinstance(value, dict) else {'why': value}
            ids = tuple(str(i) for i in cast(list[object], entry['components'])) if 'components' in entry else None
            if refs := undefined_refs(f'{outbound} {licence}', licenses):
                raise SbomError(f'{path.name}: [compatibility] uses {", ".join(refs)}, which [licenses] does not define')
            if unknown := [i for i in ids or () if i not in components]:
                raise SbomError(f'{path.name}: [compatibility] {licence} has unknown components {", ".join(unknown)}')
            compatible.setdefault(outbound, {})[licence] = Review(str(entry['why']), ids)
    return Manifest(components, licenses, file_licenses, renames, compatible, suppliers[CREATOR])


def parent_of(c: Component, components: Iterable[Component], manifest: Path) -> str | None:
    """The component c is vendored in: the one with the longest directory that contains all of c's
    paths. The toolchain's libraries are installed side by side, not vendored in each other, so they
    have none."""
    paths = [p for p in c.paths if not p.startswith(TOOLCHAIN_PREFIX)]
    if not paths:
        return None
    containing = [(q, other.id) for other in components if other is not c for q in other.paths
                  if q.endswith('/') and all(p != q and p.startswith(q) for p in paths)]
    if containing:
        return max(containing, key=lambda qo: len(qo[0]))[1]
    if any(p.startswith(q) for other in components if other is not c for q in other.paths if q.endswith('/')
           for p in paths):
        raise SbomError(f'{manifest.name}: no component contains all the paths of component {c.id}')
    return None


# What the build put in the image


@dataclass(frozen=True)
class Build:
    """A board's build tree and what it made."""
    tree: Path
    preset: str
    project: str
    build_type: str
    elf: Path
    images: list[Path]  # .bin first, then other encodings of the same image (.uf2, .hex)
    compiler: Path
    toolchain: Path  # the toolchain's install directory, with its symbolic links resolved


def read_build(preset: str) -> Build:
    tree = BUILD / preset
    elves = sorted(tree.glob('*.elf'))
    if len(elves) != 1:
        raise SbomError(f'{preset} has not been built')
    elf = elves[0]
    images = [p for suffix in ('.bin', '.uf2', '.hex') if (p := elf.with_suffix(suffix)).is_file()]
    if not images:
        raise SbomError(f'{preset} has no firmware image')
    cache_vars = {m[1]: m[2] for m in re.finditer(r'^([\w-]+):\w+=(.*)$', (tree / 'CMakeCache.txt').read_text(),
                                                  re.MULTILINE)}
    commands = cast(list[dict[str, str]], json.loads((tree / 'compile_commands.json').read_text()))
    compiler = Path(commands[0]['command'].split()[0])
    return Build(tree, preset, cache_vars['DUET_PROJECT'], cache_vars['CMAKE_BUILD_TYPE'], elf, images,
                 compiler, compiler.resolve().parent.parent)


def ninja_deps(tree: Path) -> dict[str, list[str]]:
    """Each object's source and headers, from the Ninja dependency log, as paths relative to the tree
    or absolute."""
    output = subprocess.run(['ninja', '-C', str(tree), '-t', 'deps'], capture_output=True, text=True,
                            check=True).stdout
    deps: dict[str, list[str]] = {}
    current: list[str] = []
    for line in output.splitlines():
        if line.startswith('    '):
            current.append(line.strip())
        elif ': #deps' in line:
            current = deps.setdefault(line.split(': #deps', 1)[0], [])
    return deps


@dataclass(frozen=True)
class Inputs:
    files: set[Path]  # sources and headers, resolved
    toolchain_files: set[Path]  # toolchain archives and objects linked, resolved


def linked_inputs(build: Build) -> Inputs:
    """The files that make up the image: the objects in the linker map, with what they were compiled
    from, and the toolchain's archives and objects. An archive is only in the map as archive(member)
    if a member of it was linked."""
    text = build.elf.with_suffix('.map').read_text(errors='replace')
    deps = ninja_deps(build.tree)
    commands = cast(list[dict[str, str]], json.loads((build.tree / 'compile_commands.json').read_text()))
    sources = {c['output']: [c['file']] for c in commands if 'output' in c}

    objects: set[str] = set()
    toolchain_files: set[Path] = set()
    unknown: set[str] = set()

    def toolchain_file(path: str) -> bool:
        resolved = Path(os.path.realpath(path))
        if resolved.is_relative_to(build.toolchain):
            toolchain_files.add(resolved)
            return True
        return False

    # Members of the build's own archives: lib/CoreN2G/libCoreN2G.a(Cache.cpp.obj) is an object in
    # lib/CoreN2G/CMakeFiles/<target>.dir/. The archive may not be named after its target, so this
    # takes the member from every target of the directory that has one of that name.
    built = deps.keys() | sources.keys()
    for archive, member in re.findall(r'([^\s()]+\.a)\(([^\s()]+)\)', text):
        if os.path.isabs(archive):
            if not toolchain_file(archive):
                unknown.add(archive)
            continue
        directory = f'{Path(archive).parent.as_posix()}/CMakeFiles/'
        found = [o for o in built
                 if o.startswith(directory) and o[len(directory):].split('/', 1)[0].endswith('.dir')
                 and Path(o).name == member]
        if not found:
            unknown.add(f'{archive}({member})')
        objects.update(found)
    # Objects linked directly, and the toolchain's start-up objects
    for path in re.findall(r'(?:^|\s)([^\s()]+\.(?:obj|o))(?=\s|$)', text, re.MULTILINE):
        if os.path.isabs(path):
            if not toolchain_file(path):
                unknown.add(path)
        elif path in deps or path in sources:
            objects.add(path)
        else:
            unknown.add(path)
    if unknown:
        raise SbomError(f'{build.preset}: cannot tell what these linked files were built from:\n  '
                        + '\n  '.join(sorted(unknown)[:20]))

    files = {Path(os.path.realpath(build.tree / f)) for o in objects for f in deps.get(o) or sources[o]}
    return Inputs(files, toolchain_files)


# Matching files to components


def file_key(path: Path, build: Build) -> str:
    """How the manifest names a file: from the repository root, or from the toolchain's."""
    if path.is_relative_to(build.toolchain):
        return TOOLCHAIN_PREFIX + path.relative_to(build.toolchain).as_posix()
    if path.is_relative_to(ROOT):
        return path.relative_to(ROOT).as_posix()
    return path.as_posix()


def assign(inputs: Inputs, build: Build, manifest: Manifest) -> dict[str, set[Path]]:
    """The files of each component in the image. A file belongs to the component with the longest
    path that contains it; the files the build generated belong to its project."""
    # A submodule without a component has no owner: its files are not the component's it is nested in
    owned = {c.repository for c in manifest.components.values()}
    prefixes: list[tuple[str, str | None]] = [(p, c.id) for c in manifest.components.values() for p in c.paths]
    prefixes += [(f'{s}/', None) for s in submodules() if s not in owned]
    prefixes.sort(key=lambda pc: len(pc[0]), reverse=True)
    archives = {a: c.id for c in manifest.components.values() for a in c.archives}
    project = next((c.id for c in manifest.components.values() if c.repository == f'src/{build.project}'), None)
    assigned: dict[str, set[Path]] = {}
    unassigned: list[str] = []
    for path in inputs.files:
        key = file_key(path, build)
        id = next((id for p, id in prefixes if key == p or (p.endswith('/') and key.startswith(p))), None)
        if id is None and path.is_relative_to(build.tree.resolve()):
            id = project
        if id is None:
            unassigned.append(key)
        else:
            assigned.setdefault(id, set()).add(path)
    for path in inputs.toolchain_files:
        if (id := archives.get(path.name)) is None:
            unassigned.append(file_key(path, build))
        else:
            assigned.setdefault(id, set()).add(path)
    if unassigned:
        raise SbomError(f'{build.preset}: these files are in no component of {MANIFEST.relative_to(ROOT)}:\n  '
                        + '\n  '.join(sorted(unassigned)[:20])
                        + (f'\n  and {len(unassigned) - 20} more' if len(unassigned) > 20 else ''))
    return assigned


def scanned_keys(files: set[Path], build: Build, inputs: Inputs) -> tuple[list[str], bool]:
    """The keys of a component's files that ScanCode reads, and whether it has others: toolchain
    archives and files the build generated, whose licence is the component's declared one."""
    tree = build.tree.resolve()
    readable = [f for f in files if f not in inputs.toolchain_files and not f.is_relative_to(tree)]
    return sorted(file_key(f, build) for f in readable), len(readable) < len(files)


# Licences


@dataclass(frozen=True)
class Scan:
    """What ScanCode found in a file."""
    licence: str | None  # an SPDX expression; ScanCode's own licences are LicenseRef-scancode-*
    holders: tuple[str, ...]  # its copyright holders


@dataclass(frozen=True)
class Licences:
    """sbom/licences.json: what ScanCode found in each file of the images and in each component's
    licence files, by key, and the name and URL of each of ScanCode's own licences it found."""
    scancode: str | None  # the version of ScanCode
    files: dict[str, Scan]
    references: dict[str, Organisation]


def load_licences(path: Path = LICENCES) -> Licences:
    if not path.exists():
        return Licences(None, {}, {})
    document = cast(dict[str, object], json.loads(path.read_text()))
    files = cast(dict[str, dict[str, object]], document['files'])
    references = cast(dict[str, dict[str, str]], document.get('licences', {}))
    return Licences(cast(str | None, document.get('scancode')),
                    {k: Scan(cast(str | None, v.get('licence')), tuple(cast(list[str], v.get('holders', []))))
                     for k, v in files.items()},
                    {k: Organisation(v['name'], v['url']) for k, v in references.items()})


def write_licences(licences: Licences, path: Path = LICENCES) -> None:
    """One line a file, so a change to what ScanCode finds in a file is one line of the diff."""
    def line(value: object) -> str:
        return json.dumps(value, ensure_ascii=False)

    def scan(s: Scan) -> dict[str, object]:
        entry: dict[str, object] = {'licence': s.licence} if s.licence else {}
        return entry | ({'holders': list(s.holders)} if s.holders else {})

    files = [f'    {line(k)}: {line(scan(licences.files[k]))}' for k in sorted(licences.files)]
    references = [f'    {line(k)}: {line({"name": v.name, "url": v.url})}' for k, v in sorted(licences.references.items())]
    path.write_text(f'{{\n  "scancode": {line(licences.scancode)},\n'
                    '  "licences": {\n' + ',\n'.join(references) + '\n  },\n'
                    '  "files": {\n' + ',\n'.join(files) + '\n  }\n}\n')


# What ScanCode reports that is not a licence of the file
NOT_LICENCES = {
    'LicenseRef-scancode-unknown-license-reference',  # "see the LICENSE file": the component's licence
    'LicenseRef-scancode-warranty-disclaimer',
}
# What ScanCode reports for "GPL" with no version, as in "Licence: GPL" or "the GNU GPL", which in a
# component under a version of the GPL means that version
UNVERSIONED_GPL = 'GPL-1.0-or-later'
LICENCE_FILE = re.compile(r'(LICEN[CS]E|COPYING)([.-]\w+)?', re.IGNORECASE)


def licence_ids(expression: str) -> set[str]:
    """The licences and exceptions of an SPDX expression."""
    return set(re.findall(r'[\w.+-]+', expression)) - {'AND', 'OR', 'WITH'}


def and_terms(expression: str) -> list[str]:
    """The operands of an SPDX expression's top-level ANDs, without enclosing parentheses: A AND
    (B OR C) is A and B OR C, and (A AND B) AND C is A, B and C."""
    parts: list[list[str]] = [[]]
    depth = 0
    for token in re.findall(r'[()]|[^\s()]+', expression):
        if token == 'AND' and depth == 0:
            parts.append([])
            continue
        depth += {'(': 1, ')': -1}.get(token, 0)
        parts[-1].append(token)
    terms: list[str] = []
    for part in parts:
        text = ' '.join(part).replace('( ', '(').replace(' )', ')')
        if enclosed(text):
            terms += and_terms(text[1:-1])
        elif text:
            terms.append(text)
    return terms


def enclosed(text: str) -> bool:
    """Whether text is in parentheses that match each other."""
    if not text.startswith('('):
        return False
    depth = 0
    for i, char in enumerate(text):
        depth += {'(': 1, ')': -1}.get(char, 0)
        if depth == 0:
            return i == len(text) - 1
    return False


def all_of(terms: Iterable[str]) -> str | None:
    """The SPDX expression requiring each of terms, each once and in order."""
    unique = sorted(set(terms))
    return ' AND '.join(f'({t})' if ' OR ' in t and len(unique) > 1 else t for t in unique) or None


def file_licence(key: str, licences: Licences, manifest: Manifest, declared: str | None) -> str | None:
    """A file's licence: its [files] entry, or what ScanCode found in it less what is not a licence;
    None if neither says."""
    overrides = [p for p in manifest.file_licenses if key == p or (p.endswith('/') and key.startswith(p))]
    if overrides:
        return manifest.file_licenses[max(overrides, key=len)]
    found = licences.files[key].licence
    if found is None:
        return None
    found = re.sub(r'[\w.+-]+', lambda m: manifest.renames.get(m[0], m[0]), found)
    ignore = set(NOT_LICENCES)
    if declared and any(i.startswith('GPL-') for i in licence_ids(declared)):
        ignore.add(UNVERSIONED_GPL)
    return all_of(t for t in and_terms(found) if not licence_ids(t) <= ignore)


def licence_files(c: Component) -> list[str]:
    """The keys of the licence files at the top of a component's directories, or of its repository's
    src/ if the top of the repository has none, as where a fork keeps the upstream tree in src/."""
    def found(directory: str) -> list[str]:
        if directory.startswith(TOOLCHAIN_PREFIX) or not (ROOT / directory).is_dir():
            return []
        return [f'{directory}{f.name}' for f in (ROOT / directory).iterdir()
                if f.is_file() and LICENCE_FILE.fullmatch(f.name)]

    files = [k for p in c.paths if p.endswith('/') for k in found(p)]
    if not files and c.repository:
        files = found(f'{c.repository}/src/')
    return sorted(files)


@dataclass(frozen=True)
class Licensing:
    declared: str | None  # its licence file's licence, or the manifest's
    concluded: str  # the licences of its files, or NOASSERTION if nothing says
    holders: tuple[str, ...]  # the copyright holders in its files
    mismatches: tuple[tuple[str, str], ...]  # its files the declared licence does not cover, with their licence
    sources: dict[str, tuple[str, ...]]  # each AND term of concluded: the files with it; none if only declared


def licensing(c: Component, keys: list[str], unread: bool, licences: Licences, manifest: Manifest) -> Licensing:
    """A component's licences, from the keys of its files that ScanCode reads; unread is whether it
    has others, whose licence is the declared one. A file is not a mismatch if its licence is in
    [files], which says it was reviewed, or it is the toolchain's, which is installed whole, so has no
    other code inside it."""
    missing = [k for k in keys + licence_files(c) if k not in licences.files]
    if missing:
        raise SbomError(f'{LICENCES.relative_to(ROOT)} does not have these files of {c.name}: run '
                        'scripts/licences.py --update\n  ' + '\n  '.join(missing[:20])
                        + (f'\n  and {len(missing) - 20} more' if len(missing) > 20 else ''))
    declared = c.license or all_of(t for k in licence_files(c) if (found := file_licence(k, licences, manifest, None))
                                   for t in and_terms(found))
    sources: dict[str, list[str]] = {}
    mismatches: list[tuple[str, str]] = []
    for key in keys:
        found = file_licence(key, licences, manifest, declared)
        if found is None:
            unread = True
            continue
        for term in and_terms(found):
            sources.setdefault(term, []).append(key)
        reviewed = key.startswith(TOOLCHAIN_PREFIX) or any(
            key == p or (p.endswith('/') and key.startswith(p)) for p in manifest.file_licenses)
        if declared and not reviewed and not licence_ids(found) <= licence_ids(declared):
            mismatches.append((key, found))
    if unread and declared:
        for term in and_terms(declared):
            sources.setdefault(term, [])
    holders = sorted({h for k in keys for h in licences.files[k].holders})
    return Licensing(declared, all_of(sources) or 'NOASSERTION', tuple(holders), tuple(mismatches),
                     {t: tuple(k) for t, k in sources.items()})


# Versions and repositories


def git(repository: Path, *args: str) -> str:
    return subprocess.run(['git', '-C', str(repository), *args], capture_output=True, text=True,
                          check=True).stdout.strip()


@dataclass(frozen=True)
class Repository:
    commit: str
    version: str  # the abbreviated commit, with -dirty if there are uncommitted changes
    url: str | None  # https URL of the repository, if known

    def purl(self) -> str | None:
        """The package URL of the commit, for a GitHub repository."""
        m = re.fullmatch(r'https://github\.com/([^/]+)/([^/]+)', self.url or '')
        return f'pkg:github/{m[1].lower()}/{m[2].lower()}@{self.commit}' if m else None


@cache
def repository(path: str) -> Repository:
    """A git repository: the workspace or a submodule, whose URL is in its superproject's .gitmodules
    (its own remote may be a developer's fork)."""
    directory = ROOT / path
    commit = git(directory, 'rev-parse', 'HEAD')
    version = describe(directory, '--exclude=*')  # no tag, so only the commit
    url = None
    superproject = git(directory, 'rev-parse', '--show-superproject-working-tree')
    if superproject:
        relative = os.path.relpath(directory, superproject)
        entries = subprocess.run(['git', '-C', superproject, 'config', '-f', '.gitmodules', '--get-regexp', r'\.path$'],
                                 capture_output=True, text=True).stdout
        name = next((key.removesuffix('.path') for key, value in (line.split(' ', 1) for line in entries.splitlines())
                     if value == relative), None)
        if name:
            url = git(Path(superproject), 'config', '-f', '.gitmodules', f'{name}.url')
    else:
        url = subprocess.run(['git', '-C', str(directory), 'remote', 'get-url', 'origin'],
                             capture_output=True, text=True).stdout.strip() or None
    if url:
        url = re.sub(r'^git@([^:]+):', r'https://\1/', url).removesuffix('.git')
    return Repository(commit, version, url)


def describe(directory: Path, *tags: str) -> str:
    """git describe of a repository's commit from the tags chosen, or its abbreviated commit if none
    is an ancestor, with -dirty if it has uncommitted changes to its tracked files, or a submodule has
    them or a commit other than the one the repository records. Untracked files do not count."""
    return git(directory, 'describe', '--tags', '--always', '--dirty', '--abbrev=12', *tags)


# Duet3D's release tags: 3.7.0, 3.7.0-rc.2, v2.4.1
RELEASE_TAGS = ('[0-9]*', 'v[0-9]*')


@cache
def release(path: str) -> str:
    """A repository's version from its latest release tag, as git describe gives it (3.7.0, or
    3.7.0-18-gb63a2bfd38ee 18 commits after it), with -dirty if it has uncommitted changes; its
    abbreviated commit if it has no release tag. Only for Duet3D's repositories: the tags of Duet3D's
    forks of third-party projects are Duet3D's releases, not the project's."""
    directory = ROOT / path
    if git(directory, 'rev-parse', '--is-shallow-repository') == 'true':
        raise SbomError(f'{path} is a shallow clone, so git describe cannot find its release: fetch its history '
                        'and tags, e.g. with git fetch --unshallow --filter=blob:none --tags')
    return describe(directory, *(f'--match={t}' for t in RELEASE_TAGS))


@cache
def compiler_version(compiler: Path) -> str:
    return subprocess.run([str(compiler), '--version'], capture_output=True, text=True, check=True).stdout


def vendored_in(c: Component, manifest: Manifest) -> Component | None:
    """The nearest component c is vendored in that has a repository of its own."""
    parent = c.parent
    while parent is not None and manifest.components[parent].repository is None:
        parent = manifest.components[parent].parent
    return None if parent is None else manifest.components[parent]


def read_version(c: Component, build: Build, manifest: Manifest) -> str:
    if c.version:
        return c.version
    if c.version_file and c.version_regex:
        if c.version_file == '@compiler':
            text = compiler_version(build.compiler)
        elif c.version_file.startswith(TOOLCHAIN_PREFIX):
            text = (build.toolchain / c.version_file.removeprefix(TOOLCHAIN_PREFIX)).read_text(errors='replace')
        else:
            text = (ROOT / c.version_file).read_text(errors='replace')
        m = re.search(c.version_regex, text, re.DOTALL)
        if not m:
            raise SbomError(f'Cannot find the version of {c.name} in {c.version_file}')

        def number(part: str) -> str:
            if re.fullmatch(r'0x[0-9a-fA-F]+', part):
                return str(int(part, 16))
            return str(int(part)) if part.isdigit() else part
        return '.'.join(number(g) for g in m.groups() if g is not None)
    if c.repository and c.supplier == manifest.creator:
        return release(c.repository)
    # No version of its own, so TR-03183-2 (section 5.2.2) wants the date its files were last changed.
    # Not the parent's version: that is a release of the parent, which vulnerability databases would
    # take for a release of this component.
    owner = c if c.repository else vendored_in(c, manifest)
    if owner and owner.repository:
        return last_changed(owner.repository, code_pathspecs(c, owner.repository, manifest))
    raise SbomError(f'{c.name} has no version, repository or parent in {MANIFEST.relative_to(ROOT)}')


CODE_SUFFIXES = SOURCE_SUFFIXES | {'.h', '.hh', '.hpp', '.hxx', '.inc'}


def code_pathspecs(c: Component, path: str, manifest: Manifest) -> tuple[str, ...]:
    """The pathspecs, in repository path, of a component's code: its paths, less those of the components
    vendored in them."""
    root = f'{path}/'
    own = [p for p in c.paths if p.startswith(root)]
    nested = [q for other in manifest.components.values() if other is not c for q in other.paths
              if any(q != p and p.endswith('/') and q.startswith(p) for p in own)]
    return (tuple(p.removeprefix(root) or '.' for p in own)
            + tuple(f':(exclude){q.removeprefix(root)}' for q in nested))


@cache
def last_changed(path: str, pathspecs: tuple[str, ...]) -> str:
    """When the sources and headers of pathspecs in a repository last changed, as an RFC 3339 date-time
    in UTC: the newest modification time of those with uncommitted changes, or else the date of the
    last commit to them. Not the files' own times otherwise: they are when the files were checked out.
    Only code counts: a commit that changes only how it is built does not change the component."""
    directory = ROOT / path
    if git(directory, 'rev-parse', '--is-shallow-repository') == 'true':
        raise SbomError(f'{path} is a shallow clone, so git cannot say when its files last changed: fetch its '
                        'history, e.g. with git fetch --unshallow --filter=blob:none --tags')
    files = [f for f in git(directory, 'ls-files', '--', *pathspecs).splitlines() if Path(f).suffix in CODE_SUFFIXES]
    if not files:
        raise SbomError(f'{path} has no sources or headers in {", ".join(pathspecs)}')
    changed = [directory / f for f in git(directory, 'diff', 'HEAD', '--name-only', '--', *files).splitlines()
               if (directory / f).exists()]
    if changed:
        seconds = max(f.stat().st_mtime for f in changed)
    else:
        seconds = float(git(directory, 'log', '-1', '--format=%ct', '--', *files))
    return datetime.datetime.fromtimestamp(int(seconds), datetime.UTC).strftime('%Y-%m-%dT%H:%M:%SZ')


# The CycloneDX document


def sha512(path: Path) -> str:
    return hashlib.sha512(path.read_bytes()).hexdigest()



def licenses(concluded: str, declared: str | None) -> list[dict[str, object]]:
    """A component's licences as TR-03183-2 maps them to CycloneDX: its distribution licences, under
    which it can be used, are the concluded licence, and its original licences, which its creator
    assigned, the declared one. A licence that is not known is left out. Both as expressions needs
    CycloneDX 1.7: 1.6 allows only one."""
    def entry(expression: str, acknowledgement: str) -> dict[str, object]:
        if re.fullmatch(r'[\w.+-]+', expression) and not expression.startswith('LicenseRef-'):
            return {'license': {'id': expression, 'acknowledgement': acknowledgement}}
        return {'expression': expression, 'acknowledgement': acknowledgement}
    return [entry(e, a) for e, a in ((concluded, 'concluded'), (declared, 'declared')) if e and e != 'NOASSERTION']


def properties(pairs: Iterable[tuple[str, str]]) -> list[dict[str, str]]:
    return [{'name': name, 'value': value} for name, value in pairs]


def bsi_properties(executable: bool, filename: str | None) -> list[tuple[str, str]]:
    """The properties TR-03183-2 requires of every component. The components are compiled into the
    image, so none is an archive or keeps its own structure. Only the image has a filename: a
    component compiled into it has none, which TR-03183-2 (section 3.2.1) says to leave out."""
    return ([('bsi:component:executable', 'executable' if executable else 'non-executable'),
             ('bsi:component:archive', 'no archive'),
             ('bsi:component:structured', 'unstructured')]
            + ([('bsi:component:filename', filename)] if filename else []))


def source_reference(url: str | None, commit: str, path: str = '') -> list[dict[str, str]]:
    """TR-03183-2's source code URI: the code of the commit used, in a GitHub repository, or else the
    repository itself."""
    if url is None:
        return []
    if re.fullmatch(r'https://github\.com/[^/]+/[^/]+', url):
        url = f'{url}/tree/{commit}' + (f'/{path}' if path else '')
    return [{'type': 'source-distribution', 'url': url, 'comment': f'commit {commit}'}]


def licence_references(expression: str, licences: Licences, manifest: Manifest) -> list[dict[str, str]]:
    """Links to the texts of the LicenseRef-* licences of an expression: ScanCode's are in its
    LicenseDB, under the key the id ends with."""
    known = manifest.licenses | licences.references

    def text(ref: str) -> Organisation:
        key = ref.removeprefix('LicenseRef-scancode-')
        return known.get(ref) or Organisation(key, f'https://scancode-licensedb.aboutcode.org/{key}')
    return [{'type': 'license', 'url': text(ref).url, 'comment': text(ref).name}
            for ref in dict.fromkeys(re.findall(r'LicenseRef-[\w.-]+', expression))
            if ref in known or ref.startswith('LicenseRef-scancode-')]


def component_entry(c: Component, files: set[Path], licence: Licensing, build: Build, manifest: Manifest,
                    licences: Licences) -> dict[str, object]:
    version = read_version(c, build, manifest)
    executable = any(f.suffix in SOURCE_SUFFIXES or f.suffix in ('.a', '.o') for f in files)
    # TR-03183-2 (section 8.1.8): whoever changes a component's code becomes its creator. Who made the
    # code it was changed from is its ancestor in the pedigree.
    creator = manifest.creator if c.modified else c.supplier
    entry: dict[str, object] = {
        'type': 'application' if c.repository == f'src/{build.project}' else 'library',
        'bom-ref': c.id,
        'supplier': creator.entity(),
        'manufacturer': creator.entity(),
        'name': c.name,
        'version': version,
    }
    if c.description:
        entry['description'] = c.description
    # Without a licence file, the licences its creator assigned are those in its files' headers
    if found := licenses(licence.concluded, licence.declared or licence.concluded):
        entry['licenses'] = found
    # Not for the creator's own code, whose files have no copyright notices: its holders would be only
    # those of the third-party portions some of its files have
    if licence.holders and c.supplier != manifest.creator:
        entry['copyright'] = '; '.join(licence.holders)
    # No hashes: the component is compiled into the image, not delivered as a file whose hash could be
    # checked, and a hash of its sources would differ between boards that compile different files of
    # the same commit. The image's hash is on the firmware component.
    if c.cpe:
        entry['cpe'] = c.cpe.format(version=version).lower()
    repo = repository(c.repository) if c.repository else None
    if purl := (c.purl.format(version=version) if c.purl else repo.purl() if repo else None):
        entry['purl'] = purl
    references: list[dict[str, str]] = []
    if repo and repo.url:
        references.append({'type': 'vcs', 'url': repo.url})
        references += source_reference(repo.url, repo.commit)
    elif (owner := vendored_in(c, manifest)) and owner.repository:
        # The directory of the owner's repository that has all its files
        root = f'{owner.repository}/'
        directories = [p.removeprefix(root).rstrip('/') if p.endswith('/') else os.path.dirname(p.removeprefix(root))
                       for p in c.paths if p.startswith(root)]
        owner_repo = repository(owner.repository)
        references += source_reference(owner_repo.url, owner_repo.commit, os.path.commonpath(directories or ['']))
    references += licence_references(f'{licence.concluded} {licence.declared or ""}', licences, manifest)
    if references:
        entry['externalReferences'] = references
    if c.modified or c.notes:
        pedigree: dict[str, object] = {}
        if c.modified:
            ancestor: dict[str, object] = {'type': 'library', 'name': c.name,
                                           'supplier': c.supplier.entity(), 'manufacturer': c.supplier.entity()}
            # Only a version read from the code is the upstream's: a commit is the copy's
            if c.version or c.version_file:
                ancestor['version'] = version
            if c.upstream:
                ancestor['purl'] = c.upstream.format(version=version)
            pedigree['ancestors'] = [ancestor]
        if c.notes:
            pedigree['notes'] = c.notes
        entry['pedigree'] = pedigree
    pairs = bsi_properties(executable, None)
    if repo:
        pairs.append(('duet3d:sbom:commit', repo.commit))
    if (c.version is None and c.version_file is None and not (c.repository and c.supplier == manifest.creator)
            and (owner := c if c.repository else vendored_in(c, manifest))):
        pairs.append(('duet3d:sbom:version-source', f'date its code last changed in {owner.name}, '
                                                    'as it has no version of its own'))
    entry['properties'] = properties(pairs)
    return entry


def generate(preset: str, manifest: Manifest | None = None) -> tuple[dict[str, object], list[str]]:
    """The SBOM of a board's build, and warnings about uncommitted changes."""
    manifest = manifest or load_manifest()
    licences = load_licences()
    build = read_build(preset)
    inputs = linked_inputs(build)
    assigned = assign(inputs, build, manifest)
    present = [c for c in manifest.components.values() if c.id in assigned]
    licensings = {c.id: licensing(c, *scanned_keys(assigned[c.id], build, inputs), licences, manifest) for c in present}
    project = project_of(build, manifest)
    warnings = [f'{path} has uncommitted changes' for path in dict.fromkeys(c.repository for c in present)
                if path and repository(path).version.endswith('-dirty')]
    warnings += [f'{c.name} has {len(licensings[c.id].mismatches)} files with licences its own does not cover: '
                 'see scripts/licences.py' for c in present if licensings[c.id].mismatches]

    # A vendored component depends on the nearest component it is vendored in that is in the image
    def owner(c: Component) -> str:
        parent = c.parent
        while parent is not None and parent not in assigned:
            parent = manifest.components[parent].parent
        return parent or 'firmware'

    depends: dict[str, list[str]] = {'firmware': []} | {c.id: [] for c in present}
    for c in present:
        depends[owner(c)].append(c.id)

    image = build.images[0]
    hashes = [{'alg': 'SHA-512', 'content': sha512(image)},
              {'alg': 'SHA-256', 'content': hashlib.sha256(image.read_bytes()).hexdigest()}]
    workspace = repository('.')
    # arm-none-eabi-gcc (Arm GNU Toolchain 15.2.Rel1 (Build arm-15.86)) 15.2.1 20251203
    tool = re.search(r'\((.*?) (\S+) \(Build', compiler_version(build.compiler))
    firmware: dict[str, object] = {
        'type': 'firmware',
        'bom-ref': 'firmware',
        'supplier': manifest.creator.entity(),
        'manufacturer': manifest.creator.entity(),
        'name': image.stem,
        'version': read_version(project, build, manifest),
        'description': f'{build.project} firmware built from preset {build.preset}',
        # Duet3D distributes the image under the project's licence, which it assigned
        'licenses': licenses(licensings[project.id].declared or 'NOASSERTION', licensings[project.id].declared),
        # Also here, where CycloneDX tools look for them; TR-03183-2 looks in the distribution reference
        'hashes': hashes,
        'properties': properties(
            bsi_properties(True, image.name)
            + [('duet3d:sbom:preset', build.preset), ('duet3d:sbom:build-type', build.build_type),
               ('duet3d:sbom:workspace-commit', workspace.version)]
            + [('duet3d:sbom:other-image', f'{p.name} sha512:{sha512(p)}') for p in build.images[1:]]),
    }
    # TR-03183-2's hash of the deployable component is on its distribution reference. Where the image
    # will be published is not known when it is built, so the URL is its name, relative to the SBOM
    # beside it.
    firmware['externalReferences'] = [{'type': 'distribution', 'url': image.name, 'hashes': hashes}]
    if workspace.url:
        firmware['externalReferences'] += ([{'type': 'vcs', 'url': workspace.url}]
                                           + source_reference(workspace.url, workspace.commit))

    epoch = os.environ.get('SOURCE_DATE_EPOCH')
    timestamp = (datetime.datetime.fromtimestamp(int(epoch), datetime.UTC) if epoch
                 else datetime.datetime.now(datetime.UTC)).strftime('%Y-%m-%dT%H:%M:%SZ')
    bom: dict[str, object] = {
        '$schema': f'http://cyclonedx.org/schema/bom-{CYCLONEDX}.schema.json',
        'bomFormat': 'CycloneDX',
        'specVersion': CYCLONEDX,
        'version': 1,
        'metadata': {
            'timestamp': timestamp,
            'lifecycles': [{'phase': 'build'}],
            'tools': {'components': [
                {'type': 'application', 'name': 'DuetFirmware scripts/sbom.py', 'supplier': manifest.creator.entity(),
                 'version': release('.')},
                {'type': 'application', 'name': tool[1] if tool else build.compiler.name,
                 'supplier': {'name': 'Arm Limited', 'url': ['https://developer.arm.com']},
                 'version': tool[2] if tool else compiler_version(build.compiler).splitlines()[0]},
            ]},
            'manufacturer': manifest.creator.entity(),
            'supplier': manifest.creator.entity(),
            'component': firmware,
        },
        'components': [component_entry(c, assigned[c.id], licensings[c.id], build, manifest, licences)
                       for c in present],
        'dependencies': [{'ref': ref, 'dependsOn': refs} for ref, refs in depends.items()],
        # Every file in the image belongs to a component, so each component's dependencies are complete
        'compositions': [{'aggregate': 'complete', 'assemblies': ['firmware'], 'dependencies': list(depends)}],
    }
    # The same build gives the same serial number, as it does the same SBOM
    content = json.dumps(bom, sort_keys=True).encode()
    bom = {'$schema': bom.pop('$schema'), 'bomFormat': bom.pop('bomFormat'), 'specVersion': bom.pop('specVersion'),
           'serialNumber': f'urn:uuid:{uuid.uuid5(uuid.NAMESPACE_URL, hashlib.sha256(content).hexdigest())}'} | bom
    return bom, warnings


def concluded_licence(component: dict[str, object]) -> str | None:
    """A component's concluded licence, as licenses() writes it: an expression, or a single licence id
    that carries its acknowledgement itself."""
    for entry in cast(list[dict[str, object]], component.get('licenses', [])):
        licence = cast(dict[str, object], entry.get('license', entry))
        if licence.get('acknowledgement') == 'concluded':
            return cast(str, entry.get('expression') or licence['id'])
    return None


def shipped_image(image: dict[str, object], files: Path, url: str) -> dict[str, object]:
    """An image as a release ships it: the encoding of it that files has, the .bin unless only another
    one is shipped, which must be the file the image's SBOM hashed. url is where the release has it,
    with {filename} for its name."""
    props = cast(list[dict[str, str]], image['properties'])
    filename = next(p['value'] for p in props if p['name'] == 'bsi:component:filename')
    hashes = cast(list[dict[str, str]], image['hashes'])
    encodings = {filename: next(h['content'] for h in hashes if h['alg'] == 'SHA-512')}
    encodings |= dict(cast(tuple[str, str], tuple(p['value'].split(' sha512:'))) for p in props
                      if p['name'] == 'duet3d:sbom:other-image')
    shipped = next((n for n in encodings if (files / n).is_file()), None)
    if shipped is None:
        raise SbomError(f'{files} has no file of {image["name"]} ({", ".join(encodings)})')
    if sha512(files / shipped) != encodings[shipped]:
        raise SbomError(f'{files / shipped} is not the image the SBOM of {image["name"]} describes')
    hashes = [{'alg': 'SHA-512', 'content': encodings[shipped]},
              {'alg': 'SHA-256', 'content': hashlib.sha256((files / shipped).read_bytes()).hexdigest()}]
    others = [('duet3d:sbom:other-image', f'{n} sha512:{h}') for n, h in encodings.items() if n != shipped]
    references = cast(list[dict[str, object]], image.get('externalReferences', []))
    return {**image, 'hashes': hashes,
            'externalReferences': [{'type': 'distribution', 'url': url.format(filename=shipped), 'hashes': hashes}]
                                  + [r for r in references if r.get('type') != 'distribution'],
            'properties': [p for p in props if p['name'] not in ('bsi:component:filename', 'duet3d:sbom:other-image')]
                          + properties([('bsi:component:filename', shipped)] + others)}


def merge(boms: list[dict[str, object]], name: str, files: Path | None = None, url: str = '{filename}') -> dict[str, object]:
    """The SBOM of a release from the SBOMs of the images it ships: a product component of their
    version that depends on the images, and each image's components, dependencies and compositions
    under bom-refs prefixed with the image's name, as boards that share a component can have it in
    different versions or with different files. With files, the directory of what the release
    ships, each image is described as the file of it there, see shipped_image."""
    versions = {cast(dict[str, object], cast(dict[str, object], b['metadata'])['component'])['version'] for b in boms}
    if len(versions) != 1:
        raise SbomError(f'the images of a release must have one version, not {", ".join(sorted(map(str, versions)))}')
    version = cast(str, versions.pop())
    first = cast(dict[str, object], boms[0]['metadata'])
    images: list[str] = []
    licences: list[str] = []
    tools: dict[str, dict[str, object]] = {}
    components: list[dict[str, object]] = []
    dependencies: list[dict[str, object]] = []
    compositions: list[dict[str, object]] = []
    for bom in boms:
        metadata = cast(dict[str, object], bom['metadata'])
        image = cast(dict[str, object], metadata['component'])
        if files is not None:
            image = shipped_image(image, files, url)
        prefix = f'{image["name"]}:'

        def prefixed(refs: object) -> list[str]:
            return [prefix + ref for ref in cast(list[str], refs)]

        components += [{**c, 'bom-ref': prefix + cast(str, c['bom-ref'])}
                       for c in [image] + cast(list[dict[str, object]], bom['components'])]
        dependencies.extend({'ref': prefix + cast(str, d['ref']), 'dependsOn': prefixed(d.get('dependsOn', []))}
                            for d in cast(list[dict[str, object]], bom['dependencies']))
        compositions += [{**c, 'assemblies': prefixed(c.get('assemblies', [])), 'dependencies': prefixed(c.get('dependencies', []))}
                         for c in cast(list[dict[str, object]], bom['compositions'])]
        for tool in cast(list[dict[str, object]], cast(dict[str, object], metadata['tools'])['components']):
            tools.setdefault(f'{tool["name"]}@{tool.get("version")}', tool)
        images.append(prefix + cast(str, image['bom-ref']))
        if licence := concluded_licence(image):
            licences.append(licence)

    creator = {k: first[k] for k in ('supplier', 'manufacturer') if k in first}
    product: dict[str, object] = {
        'type': 'application',
        'bom-ref': name,
        **creator,
        'name': name,
        'version': version,
        'description': f'The {len(images)} firmware images of {name} {version}',
        'licenses': licenses(all_of(licences) or 'NOASSERTION', None),
        'properties': properties([('duet3d:sbom:image', i.split(':', 1)[0]) for i in images]),
    }
    epoch = os.environ.get('SOURCE_DATE_EPOCH')
    timestamp = (datetime.datetime.fromtimestamp(int(epoch), datetime.UTC) if epoch
                 else datetime.datetime.now(datetime.UTC)).strftime('%Y-%m-%dT%H:%M:%SZ')
    bom: dict[str, object] = {
        '$schema': f'http://cyclonedx.org/schema/bom-{CYCLONEDX}.schema.json',
        'bomFormat': 'CycloneDX',
        'specVersion': CYCLONEDX,
        'version': 1,
        'metadata': {
            'timestamp': timestamp,
            'lifecycles': [{'phase': 'build'}],
            'tools': {'components': list(tools.values())},
            **creator,
            'component': product,
        },
        'components': components,
        'dependencies': [{'ref': name, 'dependsOn': images}] + dependencies,
        # The images are all the release ships, and each image's composition says how complete it is
        'compositions': [{'aggregate': 'complete', 'assemblies': [name], 'dependencies': [name]}] + compositions,
    }
    content = json.dumps(bom, sort_keys=True).encode()
    return {'$schema': bom.pop('$schema'), 'bomFormat': bom.pop('bomFormat'), 'specVersion': bom.pop('specVersion'),
            'serialNumber': f'urn:uuid:{uuid.uuid5(uuid.NAMESPACE_URL, hashlib.sha256(content).hexdigest())}'} | bom


def write_release(paths: list[Path], name: str, output: Path, files: Path | None = None, url: str = '{filename}',
                  schema: bool = True) -> list[str]:
    """Writes the SBOM of a release from the SBOMs of its images, see merge, checks it has what
    TR-03183-2 requires and, unless schema is false, validates it against the CycloneDX schema.
    Returns the warnings of the check."""
    bom = merge([cast(dict[str, object], json.loads(p.read_text())) for p in paths], name, files, url)
    output.write_text(json.dumps(bom, indent=2) + '\n')
    errors, warnings = tr03183_check(bom)
    if errors:
        output.unlink()
        raise SbomError(f'{output.name} does not meet BSI TR-03183-2:\n  ' + '\n  '.join(errors))
    if schema:
        try:
            validate(output)
        except SbomError:
            output.unlink()
            raise
    return warnings


def project_of(build: Build, manifest: Manifest) -> Component:
    """The component of the firmware project a board's build is of, whose licence its image is under."""
    return next(c for c in manifest.components.values() if c.repository == f'src/{build.project}')


def sbom_path(preset: str) -> Path:
    """Where a board's SBOM goes: beside its image, named after it."""
    elves = sorted((BUILD / preset).glob('*.elf'))
    return elves[0].with_suffix('.cdx.json') if elves else BUILD / preset / 'sbom.cdx.json'


BSI_VALUES = {'bsi:component:executable': {'executable', 'non-executable'},
              'bsi:component:archive': {'archive', 'no archive'},
              'bsi:component:structured': {'structured', 'unstructured'}}


def tr03183_check(bom: dict[str, object]) -> tuple[list[str], list[str]]:
    """Errors and warnings for the fields BSI TR-03183-2 (version 2.1) requires, which the CycloneDX
    schema leaves optional. A missing licence is a warning: it is a gap in what is known about the
    code, which the SBOM can only report, not one in the SBOM. A component compiled into an image
    has no filename or hash of its own, so only the firmware images need them. The SBOM describes one
    image, or a release whose product component stands for its images and is no file itself."""
    errors: list[str] = []
    warnings: list[str] = []
    metadata = cast(dict[str, object], bom.get('metadata', {}))
    product = cast(dict[str, object], metadata.get('component', {}))
    components = [product] + cast(list[dict[str, object]], bom.get('components', []))

    def has_contact(entity: object) -> bool:
        e = cast(dict[str, object], entity or {})
        contacts = cast(list[dict[str, object]], e.get('contact', []))
        return bool(e.get('url')) or any(c.get('email') for c in contacts)

    if not metadata.get('timestamp'):
        errors.append('the SBOM has no timestamp')
    if not has_contact(metadata.get('manufacturer')):
        errors.append('the SBOM has no creator with a URL or email address (metadata.manufacturer)')
    dependencies = {cast(str, d.get('ref')) for d in cast(list[dict[str, object]], bom.get('dependencies', []))}
    # The completeness of each component's dependencies is what a composition says of it
    stated = {ref for composition in cast(list[dict[str, object]], bom.get('compositions', []))
              if composition.get('aggregate') in ('complete', 'incomplete', 'unknown')
              for ref in cast(list[str], composition.get('dependencies', []))}
    for c in components:
        ref = cast(str, c.get('bom-ref', c.get('name', '?')))
        missing = [field for field in ('name', 'version') if not c.get(field)]
        if not has_contact(c.get('manufacturer')):
            missing.append('creator with a URL or email address (manufacturer)')
        props = {cast(str, p['name']): cast(str, p['value']) for p in cast(list[dict[str, object]], c.get('properties', []))}
        image = c.get('type') == 'firmware'
        if not props.get('bsi:component:filename') and image:
            missing.append('bsi:component:filename')
        if image or c is not product:
            for name, allowed in BSI_VALUES.items():
                if props.get(name) not in allowed:
                    missing.append(f'{name} ({" or ".join(sorted(allowed))})')
        references = cast(list[dict[str, object]], c.get('externalReferences', []))
        hashes = [h for r in references if r.get('type') == 'distribution'
                  for h in cast(list[dict[str, object]], r.get('hashes', []))]
        if not any(h.get('alg') == 'SHA-512' for h in hashes) and image:
            missing.append('SHA-512 hash on a distribution reference')
        if ref not in dependencies:
            missing.append('entry in dependencies')
        if ref not in stated:
            missing.append('composition saying whether its dependencies are complete')
        if missing:
            errors.append(f'{ref} has no ' + ', '.join(missing))
        if not c.get('licenses'):
            warnings.append(f'{c.get("name")} has no known licence')
    return errors, warnings


VALIDATOR = 'cyclonedx'


def validate(path: Path) -> None:
    """Checks an SBOM against the CycloneDX schema with cyclonedx-cli, which the devcontainer has."""
    if shutil.which(VALIDATOR) is None:
        raise SbomError(f'{VALIDATOR} (cyclonedx-cli) is not installed: use the devcontainer, or pass --no-validate')
    result = subprocess.run([VALIDATOR, 'validate', '--input-file', str(path), '--input-format', 'json',
                             '--input-version', f'v{CYCLONEDX.replace(".", "_")}', '--fail-on-errors'],
                            capture_output=True, text=True)
    if result.returncode != 0:
        raise SbomError(f'{path.name} is not valid CycloneDX {CYCLONEDX}:\n' + (result.stdout + result.stderr).strip())


def write(preset: str, manifest: Manifest | None = None, schema: bool = True) -> tuple[Path, list[str]]:
    """Writes a board's SBOM, checks it has what TR-03183-2 requires and, unless schema is false,
    validates it against the CycloneDX schema. An SBOM that fails is kept as <image>.cdx.invalid.json,
    to look at, where nothing that takes *.cdx.json picks it up."""
    bom, warnings = generate(preset, manifest)
    path = sbom_path(preset)
    invalid = path.with_suffix('.invalid.json')
    invalid.unlink(missing_ok=True)
    path.write_text(json.dumps(bom, indent=2) + '\n')
    errors, tr_warnings = tr03183_check(bom)
    try:
        if errors:
            raise SbomError(f'{path.name} does not meet BSI TR-03183-2:\n  ' + '\n  '.join(errors))
        if schema:
            validate(path)
    except SbomError:
        path.replace(invalid)
        raise
    return path, warnings + tr_warnings
