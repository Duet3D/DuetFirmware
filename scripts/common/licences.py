# pyright: strict
"""The licences of the files compiled into the firmware images, found by ScanCode Toolkit and kept in
sbom/licences.json, where the SBOM takes them from.

ScanCode reads each file of the built boards' images and each licence file of their components.
--update writes what it found to sbom/licences.json, which is committed: its diff shows what changed,
for review, and the SBOM can be made without ScanCode. Without --update the check fails if the file
is out of date. Either way, it fails if a file has a licence that its component's declared licence
does not cover: third-party code inside another component, or a ScanCode result that a [files]
entry of sbom/components.toml corrects.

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
from dataclasses import dataclass
from pathlib import Path
from typing import cast

from common.firmware import BUILD, ROOT
from common.sbom import (TOOLCHAIN_PREFIX, Licences, Manifest, Organisation, Scan, SbomError, assign, file_key,
                         licence_files, licensing, linked_inputs, load_licences, read_build, scanned_keys,
                         write_licences)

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


def scan(paths: dict[str, Path]) -> Licences:
    """What ScanCode finds in each file, by key, from the cache or by scanning those not in it."""
    version = scancode_version()
    cache = cast(dict[str, object], json.loads(CACHE.read_text())) if CACHE.exists() else {}
    if cache.get('scancode') != version:
        cache = {}  # Another ScanCode finds other things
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
        CACHE.parent.mkdir(exist_ok=True)
        CACHE.write_text(json.dumps({'scancode': version, 'licences': references, 'files': files}))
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


@dataclass(frozen=True)
class Result:
    problems: list[str]
    stale: list[str]  # files whose entry in sbom/licences.json is not what ScanCode finds now


def check(presets: list[str], manifest: Manifest, update: bool) -> Result:
    """Scans the files of the boards' images and their components' licence files, writes what it
    found to sbom/licences.json if update is true, and checks each file's licence is covered by its
    component's declared licence."""
    paths: dict[str, Path] = {}
    keys: dict[str, set[str]] = {}
    unread: dict[str, bool] = {}
    toolchains: set[Path] = set()
    for preset in presets:
        build = read_build(preset)
        inputs = linked_inputs(build)
        toolchains.add(build.toolchain)
        for id, files in assign(inputs, build, manifest).items():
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

    problems: list[str] = []
    for id, component_keys in sorted(keys.items()):
        c = manifest.components[id]
        result = licensing(c, sorted(component_keys), unread[id], found, manifest)
        if result.mismatches:
            problems.append(f'{c.name} ({id}) is {result.declared}, but:\n    '
                            + '\n    '.join(f'{k}: {licence}' for k, licence in result.mismatches))
    return Result(problems, stale)

