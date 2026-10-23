# pyright: strict
"""The Software Bill of Materials (SBOM) of a board's build, in CycloneDX 1.6 JSON with the fields
BSI TR-03183-2 requires for the Cyber Resilience Act.

The SBOM lists what is in the image, not what the board could use: the objects the linker map shows
were linked, the sources and headers they were compiled from (from the Ninja dependency log), and the
toolchain libraries they pulled in. sbom/components.toml says which component each of those files
belongs to, and where to find its version and licence."""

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

MANIFEST = ROOT / 'sbom' / 'components.toml'
SOURCE_SUFFIXES = {'.c', '.cc', '.cpp', '.cxx', '.s', '.S', '.asm'}
TOOLCHAIN_PREFIX = '@toolchain/'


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
    supplier: Organisation
    license: str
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
    licenses: dict[str, Organisation]  # LicenseRef-* id: its name and the URL of its text
    creator: Organisation


def load_manifest(path: Path = MANIFEST) -> Manifest:
    """The manifest, checked for references to suppliers and licences it does not define."""
    document = cast(dict[str, dict[str, dict[str, object]]], tomllib.loads(path.read_text()))
    suppliers = {k: Organisation(str(v['name']), str(v['url'])) for k, v in document['suppliers'].items()}
    licenses = {k: Organisation(str(v['name']), str(v['url'])) for k, v in document.get('licenses', {}).items()}
    components: dict[str, Component] = {}
    for id, entry in document['components'].items():
        def text(key: str) -> str | None:
            value = entry.get(key)
            return None if value is None else str(value)

        def strings(key: str) -> tuple[str, ...]:
            return tuple(str(v) for v in cast(list[object], entry.get(key, [])))

        supplier = str(entry['supplier'])
        if supplier not in suppliers:
            raise SbomError(f'{path.name}: component {id} has unknown supplier {supplier}')
        license = str(entry['license'])
        for ref in re.findall(r'LicenseRef-[\w.-]+', license):
            if ref not in licenses:
                raise SbomError(f'{path.name}: component {id} uses {ref}, which [licenses] does not define')
        repository = text('repository')
        if repository is not None and repository not in submodules():
            raise SbomError(f'{path.name}: component {id} has repository {repository}, which is not a submodule')
        if (entry.get('version_file') is None) != (entry.get('version_regex') is None):
            raise SbomError(f'{path.name}: component {id} needs both version_file and version_regex, or neither')
        components[id] = Component(
            id=id, name=str(entry['name']), supplier=suppliers[supplier], license=license,
            paths=strings('paths') or ((f'{repository}/',) if repository else ()), archives=strings('archives'),
            repository=repository,
            version=text('version'), version_file=text('version_file'), version_regex=text('version_regex'),
            parent=None, cpe=text('cpe'), purl=text('purl'), upstream=text('upstream'),
            notes=text('notes'), description=text('description'))
    components = {id: replace(c, parent=parent_of(c, components.values(), path)) for id, c in components.items()}
    return Manifest(components, licenses, suppliers['duet3d'])


def parent_of(c: Component, components: Iterable[Component], manifest: Path) -> str | None:
    """The component c is vendored in: the one with the longest directory that contains c's paths. The
    toolchain's libraries are installed side by side, not vendored in each other, so they have none."""
    parents: set[str] = set()
    for p in c.paths:
        if p.startswith(TOOLCHAIN_PREFIX):
            continue
        containing = [(q, other.id) for other in components if other is not c
                      for q in other.paths if q.endswith('/') and p != q and p.startswith(q)]
        if containing:
            parents.add(max(containing, key=lambda qo: len(qo[0]))[1])
    if len(parents) > 1:
        raise SbomError(f'{manifest.name}: component {c.id} has paths in more than one component: '
                        + ', '.join(sorted(parents)))
    return next(iter(parents), None)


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
    # Not git describe: CI's shallow clones have no tags, and the SBOM should not depend on them
    dirty = git(directory, 'status', '--porcelain', '--untracked-files=no', '--ignore-submodules=untracked')
    version = commit[:12] + ('-dirty' if dirty else '')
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
    if c.repository:
        return repository(c.repository).version
    # Not the parent's version: that is a release of the parent, which vulnerability databases would
    # take for a release of this component. The commit names exactly the copy that was compiled.
    if (owner := vendored_in(c, manifest)) and owner.repository:
        return repository(owner.repository).version
    raise SbomError(f'{c.name} has no version, repository or parent in {MANIFEST.relative_to(ROOT)}')


# The CycloneDX document


def sha512(path: Path) -> str:
    return hashlib.sha512(path.read_bytes()).hexdigest()



def licenses(expression: str) -> list[dict[str, object]]:
    if expression == 'NOASSERTION':
        return []
    if re.fullmatch(r'[\w.+-]+', expression) and not expression.startswith('LicenseRef-'):
        return [{'license': {'id': expression, 'acknowledgement': 'concluded'}}]
    return [{'expression': expression, 'acknowledgement': 'concluded'}]


def properties(pairs: Iterable[tuple[str, str]]) -> list[dict[str, str]]:
    return [{'name': name, 'value': value} for name, value in pairs]


def bsi_properties(executable: bool, filename: str) -> list[tuple[str, str]]:
    """The properties TR-03183-2 requires of every component. The components are compiled into the
    image, so none is an archive or keeps its own structure, and the file each is delivered in is the
    image."""
    return [('bsi:component:executable', 'executable' if executable else 'non-executable'),
            ('bsi:component:archive', 'no archive'),
            ('bsi:component:structured', 'unstructured'),
            ('bsi:component:filename', filename)]


def component_entry(c: Component, files: set[Path], build: Build, manifest: Manifest) -> dict[str, object]:
    version = read_version(c, build, manifest)
    executable = any(f.suffix in SOURCE_SUFFIXES or f.suffix in ('.a', '.o') for f in files)
    entry: dict[str, object] = {
        'type': 'application' if c.repository == f'src/{build.project}' else 'library',
        'bom-ref': c.id,
        'supplier': c.supplier.entity(),
        'manufacturer': c.supplier.entity(),
        'name': c.name,
        'version': version,
    }
    if c.description:
        entry['description'] = c.description
    if found := licenses(c.license):
        entry['licenses'] = found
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
        references.append({'type': 'vcs', 'url': repo.url, 'comment': f'commit {repo.commit}'})
    references += [{'type': 'license', 'url': manifest.licenses[ref].url, 'comment': manifest.licenses[ref].name}
                   for ref in dict.fromkeys(re.findall(r'LicenseRef-[\w.-]+', c.license))]
    if references:
        entry['externalReferences'] = references
    if c.upstream or c.notes:
        pedigree: dict[str, object] = {}
        if c.upstream:
            pedigree['ancestors'] = [{'type': 'library', 'name': c.name, 'version': version,
                                      'purl': c.upstream.format(version=version)}]
        if c.notes:
            pedigree['notes'] = c.notes
        entry['pedigree'] = pedigree
    pairs = bsi_properties(executable, build.images[0].name)
    pairs.append(('duet3d:sbom:hash', 'none: compiled into the firmware image, whose hash is on the firmware component'))
    if repo:
        pairs.append(('duet3d:sbom:commit', repo.commit))
    if c.version is None and c.version_file is None and c.repository is None and (owner := vendored_in(c, manifest)):
        pairs.append(('duet3d:sbom:version-source', f'commit of {owner.name} it is vendored in, '
                                                    'as the upstream version is not known'))
    entry['properties'] = properties(pairs)
    return entry


def generate(preset: str, manifest: Manifest | None = None) -> tuple[dict[str, object], list[str]]:
    """The SBOM of a board's build, and warnings about uncommitted changes."""
    manifest = manifest or load_manifest()
    build = read_build(preset)
    assigned = assign(linked_inputs(build), build, manifest)
    present = [c for c in manifest.components.values() if c.id in assigned]
    project = next(c for c in present if c.repository == f'src/{build.project}')
    warnings = [f'{path} has uncommitted changes' for path in dict.fromkeys(c.repository for c in present)
                if path and repository(path).version.endswith('-dirty')]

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
        'licenses': licenses(project.license),
        'hashes': [{'alg': 'SHA-512', 'content': sha512(image)},
                   {'alg': 'SHA-256', 'content': hashlib.sha256(image.read_bytes()).hexdigest()}],
        'properties': properties(
            bsi_properties(True, image.name)
            + [('duet3d:sbom:preset', build.preset), ('duet3d:sbom:build-type', build.build_type),
               ('duet3d:sbom:workspace-commit', workspace.version)]
            + [('duet3d:sbom:other-image', f'{p.name} sha512:{sha512(p)}') for p in build.images[1:]]),
    }
    if workspace.url:
        firmware['externalReferences'] = [{'type': 'vcs', 'url': workspace.url, 'comment': f'commit {workspace.commit}'}]

    epoch = os.environ.get('SOURCE_DATE_EPOCH')
    timestamp = (datetime.datetime.fromtimestamp(int(epoch), datetime.UTC) if epoch
                 else datetime.datetime.now(datetime.UTC)).strftime('%Y-%m-%dT%H:%M:%SZ')
    bom: dict[str, object] = {
        '$schema': 'http://cyclonedx.org/schema/bom-1.6.schema.json',
        'bomFormat': 'CycloneDX',
        'specVersion': '1.6',
        'version': 1,
        'metadata': {
            'timestamp': timestamp,
            'lifecycles': [{'phase': 'build'}],
            'tools': {'components': [
                {'type': 'application', 'name': 'DuetFirmware scripts/build.py sbom', 'supplier': manifest.creator.entity(),
                 'version': workspace.version},
                {'type': 'application', 'name': tool[1] if tool else build.compiler.name,
                 'supplier': {'name': 'Arm Limited', 'url': ['https://developer.arm.com']},
                 'version': tool[2] if tool else compiler_version(build.compiler).splitlines()[0]},
            ]},
            'manufacturer': manifest.creator.entity(),
            'supplier': manifest.creator.entity(),
            'component': firmware,
        },
        'components': [component_entry(c, assigned[c.id], build, manifest) for c in present],
        'dependencies': [{'ref': ref, 'dependsOn': refs} for ref, refs in depends.items()],
        # Every file in the image belongs to a component, so the list is complete
        'compositions': [{'aggregate': 'complete', 'assemblies': ['firmware'], 'dependencies': ['firmware']}],
    }
    # The same build gives the same serial number, as it does the same SBOM
    content = json.dumps(bom, sort_keys=True).encode()
    bom = {'$schema': bom.pop('$schema'), 'bomFormat': bom.pop('bomFormat'), 'specVersion': bom.pop('specVersion'),
           'serialNumber': f'urn:uuid:{uuid.uuid5(uuid.NAMESPACE_URL, hashlib.sha256(content).hexdigest())}'} | bom
    return bom, warnings


def sbom_path(preset: str) -> Path:
    """Where a board's SBOM goes: beside its image, named after it."""
    elves = sorted((BUILD / preset).glob('*.elf'))
    return elves[0].with_suffix('.cdx.json') if elves else BUILD / preset / 'sbom.cdx.json'


BSI_VALUES = {'bsi:component:executable': {'executable', 'non-executable'},
              'bsi:component:archive': {'archive', 'no archive'},
              'bsi:component:structured': {'structured', 'unstructured'}}


def tr03183_check(bom: dict[str, object]) -> tuple[list[str], list[str]]:
    """Errors and warnings for the fields BSI TR-03183-2 (version 2) requires, which the CycloneDX
    schema leaves optional. A missing licence is a warning: it is a gap in what is known about the
    code, which the SBOM can only report, not one in the SBOM."""
    errors: list[str] = []
    warnings: list[str] = []
    metadata = cast(dict[str, object], bom.get('metadata', {}))
    firmware = cast(dict[str, object], metadata.get('component', {}))
    components = [firmware] + cast(list[dict[str, object]], bom.get('components', []))

    def has_contact(entity: object) -> bool:
        e = cast(dict[str, object], entity or {})
        contacts = cast(list[dict[str, object]], e.get('contact', []))
        return bool(e.get('url')) or any(c.get('email') for c in contacts)

    if not metadata.get('timestamp'):
        errors.append('the SBOM has no timestamp')
    if not has_contact(metadata.get('manufacturer')):
        errors.append('the SBOM has no creator with a URL or email address (metadata.manufacturer)')
    dependencies = {cast(str, d.get('ref')) for d in cast(list[dict[str, object]], bom.get('dependencies', []))}
    for c in components:
        ref = cast(str, c.get('bom-ref', c.get('name', '?')))
        missing = [field for field in ('name', 'version') if not c.get(field)]
        if not has_contact(c.get('manufacturer')):
            missing.append('creator with a URL or email address (manufacturer)')
        props = {cast(str, p['name']): cast(str, p['value']) for p in cast(list[dict[str, object]], c.get('properties', []))}
        if not props.get('bsi:component:filename'):
            missing.append('bsi:component:filename')
        for name, allowed in BSI_VALUES.items():
            if props.get(name) not in allowed:
                missing.append(f'{name} ({" or ".join(sorted(allowed))})')
        hashes = cast(list[dict[str, object]], c.get('hashes', []))
        if not any(h.get('alg') == 'SHA-512' for h in hashes) and (c is firmware or 'duet3d:sbom:hash' not in props):
            missing.append('SHA-512 hash, or a duet3d:sbom:hash property saying why there is none')
        if ref not in dependencies:
            missing.append('entry in dependencies')
        if missing:
            errors.append(f'{ref} has no ' + ', '.join(missing))
        if not c.get('licenses'):
            warnings.append(f'{c.get("name")} has no known licence')
    return errors, warnings


VALIDATOR = 'cyclonedx'


def validate(path: Path) -> None:
    """Checks an SBOM against the CycloneDX 1.6 schema with cyclonedx-cli, which the devcontainer has."""
    if shutil.which(VALIDATOR) is None:
        raise SbomError(f'{VALIDATOR} (cyclonedx-cli) is not installed: use the devcontainer, or pass --no-validate')
    result = subprocess.run([VALIDATOR, 'validate', '--input-file', str(path), '--input-format', 'json',
                             '--input-version', 'v1_6', '--fail-on-errors'], capture_output=True, text=True)
    if result.returncode != 0:
        raise SbomError(f'{path.name} is not valid CycloneDX 1.6:\n' + (result.stdout + result.stderr).strip())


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
