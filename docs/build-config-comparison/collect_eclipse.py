#!/usr/bin/env python3
# pyright: strict
"""Dry run the makefiles that eclipse.sh had Eclipse CDT generate, for each board's configuration and the
library configurations it references, and add them to commands.json as the 'eclipse' system. Also
writes eclipse_map.json: the Eclipse configuration and library configurations each board uses."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import xml.etree.ElementTree as ET

from buildcmds import EWS, OUT, ROOT, Command, load_commands, parse, save_commands

# Eclipse's Debug configurations for the RepRapFirmware boards that do not follow <board>-Debug or _Debug
RRF_DEBUG = {'Duet3_MB6HC': ['Duet3_Debug'], 'Duet3Mini5plus': ['Duet3Mini5plus_Debug']}

# A configuration's id and the (project, configuration id) of each library configuration it references
Config = tuple[str, list[tuple[str, str]]]


def configs(project: str) -> tuple[dict[str, Config], dict[str, str]]:
    """-> ({configuration name: Config}, {configuration id: name})"""
    t = ET.parse(os.path.join(EWS, project, '.cproject')).getroot()
    res: dict[str, Config] = {}
    byid: dict[str, str] = {}
    for cc in t.iter('cconfiguration'):
        cfg = next(cc.iter('configuration'))
        refs: list[tuple[str, str]] = []
        for sm in cc.iter('storageModule'):
            if sm.get('moduleId') == 'org.eclipse.cdt.core.externalSettings':
                for es in sm.iter('externalSettings'):
                    p, cid = es.get('containerId', '').split(';')
                    refs.append((p, cid))
        name, cid = cfg.get('name', ''), cfg.get('id', '')
        res[name] = (cid, refs)
        byid[cid] = name
    return res, byid


def dry(project: str, cfg: str) -> list[Command]:
    d = os.path.join(EWS, project, cfg)
    r = subprocess.run(['make', '-n', '-B', '-w', 'all'], cwd=d, capture_output=True, text=True)
    if r.returncode:
        print('eclipse make failed', project, cfg, r.stderr[-500:], file=sys.stderr)
    return parse(r.stdout.splitlines(), d)


def board_project(board: str, rrf: list[str]) -> tuple[str, str]:
    """-> (Eclipse project, configuration) of a board's Release build."""
    if board.startswith('bootloader-'):
        return 'Duet3Bootloader', board[len('bootloader-'):]
    if board.startswith('iap-'):
        return 'DuetIAP', board[len('iap-'):]
    return ('RepRapFirmware' if board in rrf else 'Duet3Expansion'), board


def main() -> None:
    cfgs = {p: configs(p) for p in os.listdir(EWS) if os.path.exists(os.path.join(EWS, p, '.cproject'))}
    rrf = subprocess.run(['sed', '-n', r's/^CONFIGS[[:space:]]*:=//p', f'{ROOT}/src/RepRapFirmware/Makefile'],
                         capture_output=True, text=True).stdout.split()
    data = load_commands()
    mapping: dict[str, dict[str, str | dict[str, str]] | None] = {}
    for board in data:
        proj, cfg = board_project(board, rrf)
        names, _ = cfgs[proj]
        for var in ('release', 'debug'):
            cands = [cfg] if var == 'release' else [cfg + '-Debug', cfg + '_Debug']
            if var == 'debug' and proj == 'RepRapFirmware':
                cands += RRF_DEBUG.get(cfg, [])
            found = next((c for c in cands if c in names), None)
            if not found:
                data[board][var]['eclipse'] = None
                mapping[f'{board}/{var}'] = None
                continue
            cmds = dry(proj, found)
            libs: dict[str, str] = {}
            for rp, rid in names[found][1]:
                if rp not in cfgs:
                    libs[rp] = f'<missing project {rp}>'
                    continue
                rname = cfgs[rp][1].get(rid)
                libs[rp] = rname or f'<unknown configuration id {rid}>'
                if rname:
                    cmds = dry(rp, rname) + cmds
            data[board][var]['eclipse'] = cmds
            mapping[f'{board}/{var}'] = {'config': f'{proj}/{found}', 'libs': libs}
            print(f'{board}/{var}: {proj}/{found} {libs}')
    save_commands(data)
    with open(os.path.join(OUT, 'eclipse_map.json'), 'w') as f:
        json.dump(mapping, f, indent=1)


if __name__ == '__main__':
    main()
