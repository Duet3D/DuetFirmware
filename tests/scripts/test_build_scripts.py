# pyright: strict
"""The scripts that act on the boards' build trees: boards, build, clean, size, licences, sbom, release_sbom and
compare_builds."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
from pathlib import Path
from typing import cast
from unittest.mock import MagicMock, patch

import boards
import build
import clean
import compare_builds
import licences as licences_script
import release_sbom
import sbom as sbom_script
import size
from common import firmware, licences, sbom
from common.firmware import Elf, Section, load_boards, select

from .support import ScriptTest, run_main


class BoardSelectionTest(ScriptTest):
    """The board names, --project, --all and --exclude that every board script takes."""

    def selected(self, *argv: str) -> list[str]:
        options = build.parse_options(argv)
        return [b.preset for b in select(load_boards(), options.boards, options.projects, options.all, options.exclude)]

    def test_names_projects_all_and_exclude(self) -> None:
        all_boards = [b for b in load_boards() if b.group != 'ATE']
        d3e = [b.preset for b in all_boards if b.project == 'Duet3Expansion']
        self.assertEqual(self.selected('EXP3HC', 'TOOL1LC', 'EXP3HC-debug'), ['EXP3HC', 'TOOL1LC'])
        self.assertEqual(self.selected('-p', 'd3e'), d3e)
        self.assertEqual(self.selected('--project', 'Duet3Expansion', 'EXP3HC'), d3e)
        self.assertEqual(self.selected('--all'), [b.preset for b in all_boards])
        everything_else = self.selected('-a', '-x', 'iap', '--exclude', 'EXP1XD')
        self.assertEqual(everything_else, [b.preset for b in all_boards
                                           if b.project != 'DuetIAP' and b.preset != 'EXP1XD'])
        self.assertEqual(self.selected('-p', 'rrf', '-p', 'bootloader', '-x', 'Duet3_CAN0'),
                         [b.preset for b in all_boards if b.project in ('RepRapFirmware', 'Duet3Bootloader')
                          and b.preset != 'Duet3_CAN0'])

    def test_ate_boards_only_on_request(self) -> None:
        ate = ['Duet3Mini5plus_ATE', 'ATECM', 'ATEIO']
        self.assertEqual(self.selected('-p', 'ate'), ate)
        self.assertEqual(self.selected('ATECM-debug'), ['ATECM'])
        for argv in (['--all'], ['-p', 'rrf', '-p', 'd3e']):
            with self.subTest(argv=argv):
                self.assertFalse(set(ate) & set(self.selected(*argv)))
        self.assertEqual(self.selected('-p', 'ate', '-x', 'Duet3Mini5plus_ATE'), ['ATECM', 'ATEIO'])

    def test_bad_selections(self) -> None:
        for argv, error in ((['NOPE'], 'Unknown board "NOPE"'), (['-p', 'nope'], 'Unknown project "nope"'),
                            ([], 'Name some boards'), (['EXP3HC', '-x', 'd3e'], 'Every board asked for is excluded')):
            with self.subTest(argv=argv), self.assertRaisesRegex(SystemExit, error):
                self.selected(*argv)


class BoardsTest(ScriptTest):
    def test_lists_a_project_marking_the_built_boards(self) -> None:
        self.built('EXP3HC')
        status, out = run_main(boards.main, '-p', 'd3e')
        self.assertEqual(status, 0)
        self.assertIn('Duet3Expansion', out)
        self.assertNotIn('RepRapFirmware', out)
        self.assertRegex(out, r'EXP3HC .*\(built\)')
        self.assertNotRegex(out, r'TOOL1LC .*\(built\)')


class BuildTest(ScriptTest):
    def setUp(self) -> None:
        super().setUp()
        self.commands: list[list[str]] = []
        self.failing: set[str] = set()

        def run(command: list[str], env: dict[str, str] | None = None) -> bool:
            self.commands.append(command)
            return command[-1] not in self.failing

        self.enterContext(patch.object(firmware, 'run', run))

    def test_options_reach_cmake(self) -> None:
        self.assertEqual(run_main(build.main, 'EXP3HC')[0], 0)
        self.assertEqual(self.commands, [['cmake', '--preset', 'EXP3HC'], ['cmake', '--build', '--preset', 'EXP3HC']])
        self.commands.clear()
        self.assertEqual(run_main(build.main, 'EXP3HC', '-d', '-j', '4', '-v', '-f', '-c')[0], 0)
        self.assertEqual(self.commands, [
            ['cmake', '--preset', 'EXP3HC-debug', '--fresh'],
            ['cmake', '--build', '--preset', 'EXP3HC-debug', '--clean-first', '--parallel', '4', '--verbose'],
        ])

    def test_long_options(self) -> None:
        run_main(build.main, 'EXP3HC', '--debug', '--jobs', '2', '--verbose', '--fresh', '--clean')
        self.assertEqual(self.commands[-1], ['cmake', '--build', '--preset', 'EXP3HC-debug', '--clean-first',
                                             '--parallel', '2', '--verbose'])

    def test_stops_at_a_failure_unless_keep_going(self) -> None:
        self.failing = {'EXP3HC'}
        status, out = run_main(build.main, 'EXP3HC', 'TOOL1LC')
        self.assertEqual(status, 1)
        self.assertNotIn(['cmake', '--preset', 'TOOL1LC'], self.commands)
        self.assertRegex(out, r'TOOL1LC\s+skipped')
        self.assertIn('Failed: EXP3HC', out)
        self.commands.clear()
        status, _ = run_main(build.main, 'EXP3HC', 'TOOL1LC', '--keep-going')
        self.assertEqual(status, 1)
        self.assertIn(['cmake', '--preset', 'TOOL1LC'], self.commands)
        self.assertEqual(run_main(build.main, 'EXP3HC', 'TOOL1LC', '-k')[0], 1)

    def test_markdown_summary(self) -> None:
        summary = self.root / 'summary.md'
        run_main(build.main, 'EXP3HC', '--markdown', str(summary))
        self.assertIn('| EXP3HC | ok |', summary.read_text())
        self.assertIn('| EXP3HC | ok |', run_main(build.main, 'EXP3HC', '--markdown', '-')[1])


class CleanTest(ScriptTest):
    def setUp(self) -> None:
        super().setUp()
        self.runs: MagicMock = self.enterContext(patch.object(clean, 'run', return_value=True))
        self.enterContext(patch.object(clean, 'ROOT', self.root))
        self.built('EXP3HC')
        self.built('EXP3HC-debug')

    def test_cleans_the_built_trees_of_both_variants(self) -> None:
        self.assertEqual(run_main(clean.main, 'EXP3HC', 'TOOL1LC')[0], 0)
        self.assertEqual([c.args[0] for c in self.runs.call_args_list], [
            ['cmake', '--build', '--preset', 'EXP3HC', '--target', 'clean'],
            ['cmake', '--build', '--preset', 'EXP3HC-debug', '--target', 'clean'],
        ])

    def test_purge_deletes_the_trees(self) -> None:
        self.assertEqual(run_main(clean.main, '-p', 'd3e', '--purge')[0], 0)
        self.runs.assert_not_called()
        self.assertEqual(list(self.build.iterdir()), [])


class SizeTest(ScriptTest):
    def test_every_built_board_by_default(self) -> None:
        self.built('EXP3HC', 'EXP3HC.elf')
        status, out = run_main(size.main)
        self.assertEqual(status, 0)
        self.assertRegex(out, r'EXP3HC\s+ok')
        self.assertNotIn('TOOL1LC', out)

    def test_named_boards_debug_and_markdown(self) -> None:
        self.built('EXP3HC-debug', 'EXP3HC.elf')
        status, out = run_main(size.main, 'EXP3HC', 'TOOL1LC', '-d', '--markdown', '-')
        self.assertEqual(status, 0)
        self.assertIn('| EXP3HC-debug | ok |', out)
        self.assertIn('| TOOL1LC-debug | not built |', out)

    def test_nothing_built(self) -> None:
        self.assertEqual(run_main(size.main), (1, 'No board has been built\n'))


def image_sbom(name: str, version: str, uf2: bool = False) -> dict[str, object]:
    """A board's SBOM as sbom.generate writes it, with one component compiled into the image, whose
    .bin holds its name and .uf2, with uf2, its name in lower case."""
    duet3d = {'name': 'Duet3D Ltd', 'url': ['https://www.duet3d.com']}
    bsi = [('bsi:component:executable', 'executable'), ('bsi:component:archive', 'no archive'),
           ('bsi:component:structured', 'unstructured')]
    hashes = [{'alg': 'SHA-512', 'content': hashlib.sha512(name.encode()).hexdigest()}]
    other = [('duet3d:sbom:other-image', f'{name}.uf2 sha512:{hashlib.sha512(name.lower().encode()).hexdigest()}')] if uf2 else []
    return {
        'bomFormat': 'CycloneDX', 'specVersion': '1.7', 'version': 1,
        'metadata': {
            'timestamp': '2026-12-04T00:00:00Z',
            'tools': {'components': [{'type': 'application', 'name': 'DuetFirmware scripts/sbom.py', 'version': '1'}]},
            'manufacturer': duet3d, 'supplier': duet3d,
            'component': {'type': 'firmware', 'bom-ref': 'firmware', 'manufacturer': duet3d, 'name': name, 'version': version,
                          'licenses': sbom.licenses('GPL-3.0-only', 'GPL-3.0-only'), 'hashes': hashes,
                          'externalReferences': [{'type': 'distribution', 'url': f'{name}.bin', 'hashes': hashes},
                                                 {'type': 'vcs', 'url': 'https://github.com/Duet3D/DuetFirmware'}],
                          'properties': sbom.properties(bsi + [('bsi:component:filename', f'{name}.bin')] + other)},
        },
        'components': [{'type': 'library', 'bom-ref': 'freertos', 'manufacturer': duet3d, 'name': 'FreeRTOS-Kernel',
                        'version': '11.3.0', 'licenses': sbom.licenses('MIT', 'MIT'), 'properties': sbom.properties(bsi)}],
        'dependencies': [{'ref': 'firmware', 'dependsOn': ['freertos']}, {'ref': 'freertos', 'dependsOn': []}],
        'compositions': [{'aggregate': 'complete', 'assemblies': ['firmware'], 'dependencies': ['firmware', 'freertos']}],
    }


class ReleaseSbomTest(ScriptTest):
    def sboms(self, *images: tuple[str, str]) -> list[str]:
        paths: list[str] = []
        for name, version in images:
            path = self.root / f'{name}.cdx.json'
            path.write_text(json.dumps(image_sbom(name, version, uf2=name.endswith('Mini5plus'))))
            paths.append(str(path))
        return paths

    def shipped(self, **files: bytes) -> Path:
        directory = self.root / 'upload'
        directory.mkdir()
        for name, data in files.items():
            (directory / name).write_bytes(data)
        return directory

    def test_describes_the_shipped_files(self) -> None:
        files = self.shipped(**{'Duet3Firmware_MB6HC.bin': b'Duet3Firmware_MB6HC',
                                'Duet3Firmware_Mini5plus.uf2': b'duet3firmware_mini5plus'})
        output = self.root / 'release.json'
        status, out = run_main(release_sbom.main, '--no-validate', '-o', str(output), '--files', str(files),
                               '--url', 'https://example.com/3.7.1/{filename}',
                               *self.sboms(('Duet3Firmware_MB6HC', '3.7.1'), ('Duet3Firmware_Mini5plus', '3.7.1')))
        self.assertEqual(status, 0, out)
        bom = json.loads(output.read_text())
        mini = next(c for c in bom['components'] if c['bom-ref'] == 'Duet3Firmware_Mini5plus:firmware')
        self.assertEqual(mini['externalReferences'][0]['url'], 'https://example.com/3.7.1/Duet3Firmware_Mini5plus.uf2')
        self.assertEqual(mini['externalReferences'][0]['hashes'][0]['content'],
                         hashlib.sha512(b'duet3firmware_mini5plus').hexdigest())
        self.assertEqual(mini['externalReferences'][1]['type'], 'vcs')
        props = {p['name']: p['value'] for p in mini['properties']}
        self.assertEqual(props['bsi:component:filename'], 'Duet3Firmware_Mini5plus.uf2')
        self.assertEqual(props['duet3d:sbom:other-image'],
                         f'Duet3Firmware_Mini5plus.bin sha512:{hashlib.sha512(b"Duet3Firmware_Mini5plus").hexdigest()}')
        self.assertEqual(sbom.tr03183_check(bom)[0], [])

    def test_fails_a_file_the_sbom_does_not_describe(self) -> None:
        files = self.shipped(**{'Duet3Firmware_MB6HC.bin': b'rebuilt'})
        output = self.root / 'release.json'
        status, out = run_main(release_sbom.main, '--no-validate', '-o', str(output), '--files', str(files),
                               *self.sboms(('Duet3Firmware_MB6HC', '3.7.1')))
        self.assertEqual(status, 1)
        self.assertIn('is not the image the SBOM of Duet3Firmware_MB6HC describes', out)
        status, out = run_main(release_sbom.main, '--no-validate', '-o', str(output), '--files', str(files),
                               *self.sboms(('Duet3Firmware_EXP3HC', '3.7.1')))
        self.assertIn('has no file of Duet3Firmware_EXP3HC', out)
        self.assertFalse(output.exists())

    def test_url_needs_files(self) -> None:
        status, out = run_main(release_sbom.main, '-o', 'release.json', '--url', 'https://example.com/{filename}', 'a.cdx.json')
        self.assertEqual(status, 2)
        self.assertIn('--url needs --files', out)

    def test_merges_the_images_under_their_names(self) -> None:
        output = self.root / 'release.json'
        status, out = run_main(release_sbom.main, '--no-validate', '-o', str(output),
                               *self.sboms(('Duet3Firmware_MB6HC', '3.7.1'), ('Duet3Firmware_EXP3HC', '3.7.1')))
        self.assertEqual(status, 0, out)
        bom = json.loads(output.read_text())
        self.assertEqual(bom['metadata']['component']['version'], '3.7.1')
        self.assertEqual(bom['dependencies'][0], {'ref': 'Duet3Firmware', 'dependsOn': [
            'Duet3Firmware_MB6HC:firmware', 'Duet3Firmware_EXP3HC:firmware']})
        self.assertIn({'ref': 'Duet3Firmware_EXP3HC:firmware', 'dependsOn': ['Duet3Firmware_EXP3HC:freertos']},
                      bom['dependencies'])
        self.assertEqual([c['bom-ref'] for c in bom['components']], [
            'Duet3Firmware_MB6HC:firmware', 'Duet3Firmware_MB6HC:freertos',
            'Duet3Firmware_EXP3HC:firmware', 'Duet3Firmware_EXP3HC:freertos'])
        self.assertEqual(sbom.tr03183_check(bom)[0], [])

    def test_fails_images_of_different_versions(self) -> None:
        output = self.root / 'release.json'
        status, out = run_main(release_sbom.main, '--no-validate', '-o', str(output),
                               *self.sboms(('Duet3Firmware_MB6HC', '3.7.1'), ('Duet3Firmware_EXP3HC', '3.7.0')))
        self.assertEqual(status, 1)
        self.assertIn('must have one version, not 3.7.0, 3.7.1', out)
        self.assertFalse(output.exists())

    def test_fails_an_sbom_without_creator(self) -> None:
        path = self.root / 'image.cdx.json'
        bom = image_sbom('Duet3Firmware_MB6HC', '3.7.1')
        del cast(dict[str, object], bom['metadata'])['manufacturer']
        path.write_text(json.dumps(bom))
        output = self.root / 'release.json'
        status, out = run_main(release_sbom.main, '--no-validate', '-o', str(output), str(path))
        self.assertEqual(status, 1)
        self.assertIn('the SBOM has no creator', out)
        self.assertFalse(output.exists())


class LicencesTest(ScriptTest):
    def setUp(self) -> None:
        super().setUp()
        self.enterContext(patch.object(sbom, 'load_manifest', return_value='manifest'))
        self.check = self.enterContext(patch.object(licences, 'check', return_value=licences.Result([], [], [])))

    def test_checks_the_boards_asked_for(self) -> None:
        self.assertEqual(run_main(licences_script.main, 'EXP3HC', '--debug')[0], 0)
        self.check.assert_called_once_with(['EXP3HC-debug'], 'manifest', False)

    def test_update_every_built_board(self) -> None:
        self.built('TOOL1LC', 'TOOL1LC.elf')
        status, out = run_main(licences_script.main, '-u')
        self.assertEqual(status, 0)
        self.check.assert_called_once_with(['TOOL1LC'], 'manifest', True)
        self.assertIn('is updated for 1 boards', out)

    def test_fails_on_problems(self) -> None:
        self.check.return_value = licences.Result(['bad component'], [], [])
        status, out = run_main(licences_script.main, 'EXP3HC', '-d', '--update')
        self.assertEqual(status, 1)
        self.assertIn('error: bad component', out)


class SbomTest(ScriptTest):
    def setUp(self) -> None:
        super().setUp()
        self.enterContext(patch.object(sbom, 'load_manifest', return_value='manifest'))
        written = sbom_script.ROOT / 'build' / 'EXP3HC' / 'EXP3HC.cdx.json'
        self.write = self.enterContext(patch.object(sbom, 'write', return_value=(written, ['a warning'])))

    def test_validates_unless_told_not_to(self) -> None:
        with patch.object(shutil, 'which', return_value='/usr/bin/cyclonedx'):
            status, out = run_main(sbom_script.main, 'EXP3HC')
        self.assertEqual(status, 0)
        self.write.assert_called_once_with('EXP3HC', 'manifest', True)
        self.assertIn('Wrote build/EXP3HC/EXP3HC.cdx.json', out)
        self.assertIn('warning: a warning', out)
        self.write.reset_mock()
        with patch.object(shutil, 'which', return_value=None):
            self.assertIn('pass --no-validate', run_main(sbom_script.main, 'EXP3HC')[1])
            self.write.assert_not_called()
            self.assertEqual(run_main(sbom_script.main, 'EXP3HC', '-d', '--no-validate')[0], 0)
        self.write.assert_called_once_with('EXP3HC-debug', 'manifest', False)

    def test_fails_a_board_whose_sbom_cannot_be_written(self) -> None:
        self.write.side_effect = sbom.SbomError('no component')
        status, out = run_main(sbom_script.main, '-p', 'bootloader', '-x', 'bootloader-SAMC21', '--no-validate')
        self.assertEqual(status, 1)
        self.assertIn('Failed: bootloader-', out)
        self.assertNotIn('bootloader-SAMC21', out)


def elf_with_strings(*strings: str) -> Elf:
    data = b''.join(s.encode() + b'\0' for s in strings)
    return Elf([Section('.rodata', 0, len(data), data)], [], [])


class CompareBuildsTest(ScriptTest):
    def setUp(self) -> None:
        super().setUp()
        self.enterContext(patch.object(compare_builds, 'ROOT', self.root))
        self.runs: MagicMock = self.enterContext(patch.object(compare_builds, 'run', return_value=True))
        self.make = self.root / 'src' / 'Duet3Expansion' / 'EXP3HC'
        self.make.mkdir(parents=True)

    def images(self, make: bytes, cmake: bytes, preset: str = 'EXP3HC') -> None:
        (self.make / 'EXP3HC.bin').write_bytes(make)
        self.built(preset, 'EXP3HC.bin', data=cmake)

    def test_identical_images(self) -> None:
        self.images(b'same', b'same')
        status, out = run_main(compare_builds.main)
        self.assertEqual(status, 0)
        self.assertRegex(out, r'EXP3HC\s+identical')
        self.assertNotIn('TOOL1LC', out)  # with no boards named, only those both have built

    def test_ranges_and_limit(self) -> None:
        self.images(b'a' * 64, b'b' + b'a' * 15 + b'b' + b'a' * 15 + b'b' + b'a' * 31)
        (self.make / 'EXP3HC.elf').touch()
        self.built('EXP3HC', 'EXP3HC.elf')
        loads = {self.make / 'EXP3HC.elf': elf_with_strings('make one', 'make two', 'make six'),
                 self.build / 'EXP3HC' / 'EXP3HC.elf': elf_with_strings('cmake one')}

        def load(path: Path | None) -> Elf | None:
            return loads[path] if path else None

        self.enterContext(patch.object(compare_builds, 'load', load))
        status, out = run_main(compare_builds.main, 'EXP3HC', '--ranges', '1', '--limit', '1')
        self.assertEqual(status, 1)
        self.assertIn('3 bytes differ, in 3 ranges', out)
        self.assertIn('... and 2 more ranges (see --ranges)', out)
        self.assertIn('Strings only in the make build (3)', out)
        self.assertIn('... and 2 more (see --limit)', out)
        self.assertEqual(out.count(' make:  '), 1)  # the bytes of only the first range
        out = run_main(compare_builds.main, 'EXP3HC', '--limit', '0')[1]
        self.assertNotIn('... and', out)  # the default --ranges is 8
        self.assertNotIn('Strings only', out)

    def test_build_options(self) -> None:
        self.images(b'same', b'same', 'EXP3HC-debug')
        with patch.dict(os.environ, {'SOURCE_DATE_EPOCH': '1234'}):
            status, out = run_main(compare_builds.main, 'EXP3HC', '-d', '-b', '-c', '-j', '3')
        self.assertEqual(status, 0)
        self.assertIn('SOURCE_DATE_EPOCH=1234', out)
        self.assertEqual([c.args[0] for c in self.runs.call_args_list], [
            ['make', 'clean-all'],
            ['make', '-j', '3', 'EXP3HC', 'DEBUG=1'],
            ['cmake', '--preset', 'EXP3HC-debug'],
            ['cmake', '--build', '--preset', 'EXP3HC-debug', '--parallel', '3', '--clean-first'],
        ])
        self.assertEqual(self.runs.call_args.args[1]['SOURCE_DATE_EPOCH'], '1234')

    def test_keep_going(self) -> None:
        def run(command: list[str], env: dict[str, str]) -> bool:
            return 'EXP3HC' not in command

        self.runs.side_effect = run
        for argv, built in ((['--build'], ['EXP3HC']), (['--build', '--keep-going'], ['EXP3HC', 'TOOL1LC']),
                            (['-b', '-k'], ['EXP3HC', 'TOOL1LC'])):
            with self.subTest(argv=argv):
                self.runs.reset_mock()
                status, out = run_main(compare_builds.main, 'EXP3HC', 'TOOL1LC', *argv)
                self.assertEqual(status, 1)
                self.assertEqual([c.args[0][-1] for c in self.runs.call_args_list if c.args[0][0] == 'make'], built)
                self.assertRegex(out, r'EXP3HC\s+build failed')

    def test_clean_needs_build(self) -> None:
        status, out = run_main(compare_builds.main, 'EXP3HC', '--clean')
        self.assertEqual(status, 2)
        self.assertIn('--clean needs --build', out)

    def test_nothing_built_by_both(self) -> None:
        self.assertIn('No board has been built with both', run_main(compare_builds.main)[1])

