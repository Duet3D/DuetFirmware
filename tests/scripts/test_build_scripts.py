# pyright: strict
"""The scripts that act on the boards' build trees: boards, build, clean, size, licences, sbom and compare_builds."""

from __future__ import annotations

import os
import shutil
from pathlib import Path
from unittest.mock import MagicMock, patch

import boards
import build
import clean
import compare_builds
import licences as licences_script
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
        all_boards = load_boards()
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

