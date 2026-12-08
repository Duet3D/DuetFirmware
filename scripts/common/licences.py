# pyright: strict
"""The licences of the files compiled into the firmware images, found by ScanCode Toolkit and kept in
sbom/licences.json, where the SBOM takes them from.

ScanCode reads each file of the built boards' images and each licence file of their components.
--update writes what it found to sbom/licences.json, which is committed: its diff shows what changed,
for review, and the SBOM can be made without ScanCode. Without --update the check fails if the file
is out of date. Either way, it fails if a file has a licence that its component's declared licence
does not cover: third-party code inside another component, or a ScanCode result that a [files]
entry of sbom/components.toml corrects.

It also fails if an image has code whose licence is not compatible with the image's, which is its
project's: GPL-2.0-only code in a GPL-3.0-only image, say. licomp-toolkit judges that, from the
compatibility data of OSADL and others; for a licence it cannot judge, or wrongly, a review is
written in [compatibility] of sbom/components.toml.

Scanning takes minutes, so what ScanCode found is cached in build/licence-scan.json by the hash of
each file, and only new or changed files are scanned again."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import cast

from common.firmware import BUILD, ROOT
from common.sbom import (TOOLCHAIN_PREFIX, Licences, Licensing, Manifest, Organisation, Scan, SbomError, all_of,
                         assign, file_key, licence_files, licensing, linked_inputs, load_licences, project_of,
                         read_build, scanned_keys, write_licences)

CACHE = BUILD / 'licence-scan.json'
COMMAND = 'scancode'


def scancode_version() -> str:
    if shutil.which(COMMAND) is None:
        raise SbomError(f'{COMMAND} (ScanCode Toolkit) is not installed: use the devcontainer')
    output = subprocess.run([COMMAND, '--version'], capture_output=True, text=True, check=True).stdout
    m = re.search(r'ScanCode version: (\S+)', output)
    if not m:
        raise SbomError(f'Cannot read the version of ScanCode from:\n{output}')
    return m[1]


def read_cache(version: str) -> dict[str, object]:
    """The cached scan, empty if it is absent, damaged or from another ScanCode"""
    try:
        cache = cast(dict[str, object], json.loads(CACHE.read_text()))
    except (OSError, ValueError):
        return {}
    return cache if cache.get('scancode') == version else {}  # Another ScanCode finds other things


def write_cache(version: str, references: dict[str, dict[str, str]], files: dict[str, dict[str, object]]) -> None:
    """Put in place as a whole: a cache half-written when a run dies would fail every run after it"""
    CACHE.parent.mkdir(exist_ok=True)
    temporary = CACHE.with_suffix('.tmp')
    temporary.write_text(json.dumps({'scancode': version, 'licences': references, 'files': files}))
    temporary.replace(CACHE)


def scan(paths: dict[str, Path]) -> Licences:
    """What ScanCode finds in each file, by key, from the cache or by scanning those not in it."""
    version = scancode_version()
    cache = read_cache(version)
    files = cast(dict[str, dict[str, object]], cache.get('files', {}))
    references = cast(dict[str, dict[str, str]], cache.get('licences', {}))
    hashes = {k: hashlib.sha256(p.read_bytes()).hexdigest() for k, p in paths.items()}
    missing = {h: paths[k] for k, h in hashes.items() if h not in files}
    if missing:
        print(f'Scanning {len(missing)} of {len(paths)} files with ScanCode', flush=True)
        found = run_scancode(missing)
        for path in cast(list[dict[str, object]], found['files']):
            if path['type'] != 'file':
                continue
            holders = cast(list[dict[str, str]], path.get('holders', []))
            files[str(path['path']).split('/', 1)[0]] = {
                'licence': path.get('detected_license_expression_spdx'),
                'holders': list(dict.fromkeys(' '.join(h['holder'].split()) for h in holders))}
        for ref in cast(list[dict[str, str]], found.get('license_references', [])):
            if ref['spdx_license_key'].startswith('LicenseRef-'):
                references[ref['spdx_license_key']] = {'name': ref['name'], 'url': ref['licensedb_url']}
        write_cache(version, references, files)
    scans = {k: Scan(cast(str | None, files[h].get('licence')), tuple(cast(list[str], files[h]['holders'])))
             for k, h in hashes.items()}
    return Licences(version, scans, {k: Organisation(v['name'], v['url']) for k, v in references.items()})


def run_scancode(files: dict[str, Path]) -> dict[str, object]:
    """ScanCode's JSON output for files, by hash. Each is copied into a directory of its own, named
    by its hash and keeping its name, which ScanCode uses to tell a licence file; given the files
    themselves, ScanCode would walk the whole of the directory they share."""
    with tempfile.TemporaryDirectory() as directory:
        stage = Path(directory) / 'files'
        for h, path in files.items():
            (stage / h).mkdir(parents=True)
            shutil.copyfile(path, stage / h / path.name)
        output = Path(directory) / 'scan.json'
        result = subprocess.run([COMMAND, '--license', '--copyright', '--license-references', '--strip-root',
                                 '--quiet', '--processes', str(os.cpu_count() or 1), '--json', str(output), str(stage)],
                                capture_output=True, text=True, env=os.environ | {'PYTHONWARNINGS': 'ignore'})
        if result.returncode:
            raise SbomError(f'ScanCode failed:\n{result.stderr}')
        return cast(dict[str, object], json.loads(output.read_text()))


LICOMP = 'licomp-toolkit'
# Reclicense judges code linked as a library and OSADL code combined into one work: an image is both
USECASES = ('library', 'snippet')
LICOMP_ERRORS = 20  # licomp-toolkit's exit codes from this are errors; below it, they are its answer


@dataclass(frozen=True)
class Verdict:
    compatible: bool | None  # None if licomp-toolkit cannot tell
    reasons: tuple[str, ...]  # why not, if not


def without_exceptions(expression: str) -> str:
    """An SPDX expression without its exceptions, which licomp-toolkit does not know. An exception
    only adds permissions, so code under a licence compatible with another is under it with one."""
    return re.sub(r'\s+WITH\s+[\w.+-]+', '', expression)


def tokens(expression: str) -> tuple[str, ...]:
    """An SPDX expression's licences and operators, to match it however licomp-toolkit orders them."""
    return tuple(sorted(re.findall(r'[\w.+-]+', expression)))


def operands(report: dict[str, object]) -> Iterator[tuple[str, str, tuple[str, ...]]]:
    """The licence of each operand of the top-level ANDs of a licomp-toolkit report, with its
    compatibility and the reasons of the resources that say it is not compatible."""
    if report.get('operator') == 'AND':
        for operand in cast(list[dict[str, dict[str, object]]], report['operands']):
            yield from operands(operand['compatibility_object'])
        return
    details = cast(dict[str, list[dict[str, object]]] | None, report.get('compatibility_details')) or {}
    reasons = tuple(f'{d["resource_name"]}: {" ".join(cast(list[str], d["explanation"]))}'
                    for d in details.get('compatibilities', []) if d.get('compatibility_status') == 'no')
    yield str(report['inbound_license']), str(report['compatibility']), reasons


def verify(outbound: str, inbound: list[str]) -> dict[str, Verdict]:
    """Whether code under each of the inbound licences can be in an image under the outbound one:
    not if a resource of licomp-toolkit says it cannot for either use, and if one says it can and
    the others that know both licences agree."""
    if not inbound:
        return {}
    if shutil.which(LICOMP) is None:
        raise SbomError(f'{LICOMP} is not installed: use the devcontainer')
    bases = {licence: without_exceptions(licence) for licence in inbound}
    # It simplifies what it is asked, so A AND (A OR B) would be A: each OR is asked on its own
    choices = sorted({b for b in bases.values() if ' OR ' in b})
    expressions = [e for e in [all_of(b for b in bases.values() if b not in choices)] if e] + choices
    answers: dict[tuple[str, ...], list[tuple[str, tuple[str, ...]]]] = {}
    for usecase in USECASES:
        for expression in expressions:
            result = subprocess.run([LICOMP, '--usecase', usecase, '--provisioning', 'binary-distribution', 'verify',
                                     '--outbound-license', outbound, '--inbound-license', expression],
                                    capture_output=True, text=True)
            if result.returncode >= LICOMP_ERRORS:
                raise SbomError(f'{LICOMP} failed:\n{result.stderr}')
            report = cast(dict[str, dict[str, object]], json.loads(result.stdout))['compatibility_report']
            for licence, status, reasons in operands(report):
                answers.setdefault(tokens(licence), []).append((status, reasons))
    verdicts: dict[str, Verdict] = {}
    for licence, base in bases.items():
        if (found := answers.get(tokens(base))) is None:
            raise SbomError(f'{LICOMP} did not answer for {base}')
        statuses = {status for status, _ in found} - {'unsupported'}
        compatible = False if 'no' in statuses else True if statuses == {'yes'} else None
        verdicts[licence] = Verdict(compatible, tuple(dict.fromkeys(r for _, reasons in found for r in reasons)))
    return verdicts


def conflicts(outbound: str, licensings: dict[str, Licensing], manifest: Manifest) -> list[str]:
    """The licences of the components of images under outbound that are not compatible with it, or
    that licomp-toolkit cannot tell are, and not reviewed in [compatibility], with where they are."""
    reviewed = manifest.compatible.get(outbound, {})
    users: dict[str, list[str]] = {}
    for id, licence in sorted(licensings.items()):
        c = manifest.components[id]
        for term, keys in licence.sources.items():
            if term not in reviewed or not reviewed[term].covers(id):
                files = ', '.join(keys[:3]) + (f' and {len(keys) - 3} more' if len(keys) > 3 else '')
                users.setdefault(term, []).append(f'{c.name} ({id}): {files or "its declared licence"}')
    verdicts = verify(outbound, sorted(users))
    problems: list[str] = []
    for term, places in sorted(users.items()):
        verdict = verdicts[term]
        if verdict.compatible:
            continue
        if verdict.compatible is False:
            problem = f'{term} is not compatible with {outbound}, the licence of the images it is in'
            problem += ''.join(f'\n    {reason}' for reason in verdict.reasons)
        else:
            problem = (f'{LICOMP} cannot tell whether {term} is compatible with {outbound}, the licence of the '
                       'images it is in')
        problems.append(problem + '\n  in:\n    ' + '\n    '.join(places))
    return problems


@dataclass(frozen=True)
class Result:
    problems: list[str]  # components with files their declared licence does not cover
    conflicts: list[str]  # licences not compatible with the images they are in, or not known to be
    stale: list[str]  # files whose entry in sbom/licences.json is not what ScanCode finds now


def check(presets: list[str], manifest: Manifest, update: bool) -> Result:
    """Scans the files of the boards' images and their components' licence files, writes what it
    found to sbom/licences.json if update is true, and checks each file's licence is covered by its
    component's declared licence and is compatible with the licence of the images it is in."""
    paths: dict[str, Path] = {}
    keys: dict[str, set[str]] = {}
    projects: dict[str, set[str]] = {}  # the components in the images of each project
    unread: dict[str, bool] = {}
    toolchains: set[Path] = set()
    for preset in presets:
        build = read_build(preset)
        inputs = linked_inputs(build)
        toolchains.add(build.toolchain)
        assigned = assign(inputs, build, manifest)
        projects.setdefault(project_of(build, manifest).id, set()).update(assigned)
        for id, files in assigned.items():
            component_keys, has_unread = scanned_keys(files, build, inputs)
            readable = set(component_keys)
            paths |= {k: f for f in files if (k := file_key(f, build)) in readable}
            keys.setdefault(id, set()).update(component_keys)
            unread[id] = unread.get(id, False) or has_unread
    for id in keys:
        paths |= {k: ROOT / k for k in licence_files(manifest.components[id])}
    found = scan(paths)

    committed = load_licences()
    stale = sorted(k for k in paths if committed.files.get(k) != found.files[k])
    if update:
        # Keep what other boards' files had, unless the file is gone
        def exists(key: str) -> bool:
            if key.startswith(TOOLCHAIN_PREFIX):
                return any((t / key.removeprefix(TOOLCHAIN_PREFIX)).exists() for t in toolchains) or not toolchains
            return (ROOT / key).exists()
        files = {k: s for k, s in committed.files.items() if exists(k)} | found.files
        used = {ref for s in files.values() if s.licence for ref in re.findall(r'LicenseRef-[\w.-]+', s.licence)}
        references = {k: v for k, v in (committed.references | found.references).items() if k in used}
        write_licences(Licences(found.scancode, files, references))
        stale = []

    licensings = {id: licensing(manifest.components[id], sorted(k), unread[id], found, manifest)
                  for id, k in sorted(keys.items())}
    problems = [f'{manifest.components[id].name} ({id}) is {result.declared}, but:\n    '
                + '\n    '.join(f'{k}: {licence}' for k, licence in result.mismatches)
                for id, result in licensings.items() if result.mismatches]

    # Images are under their project's licence, which each component in them must be compatible with,
    # except the toolchain's libraries
    outbounds: dict[str, set[str]] = {}
    for project, ids in projects.items():
        if (outbound := licensings[project].declared) is None:
            raise SbomError(f'{manifest.components[project].name} has no licence file, so its images have no licence')
        outbounds.setdefault(outbound, set()).update(i for i in ids if not manifest.components[i].system_library)
    found_conflicts = [problem for outbound, ids in sorted(outbounds.items())
                       for problem in conflicts(outbound, {id: licensings[id] for id in ids}, manifest)]
    return Result(problems, found_conflicts, stale)

