# pyright: strict
"""submodule.py's command line, with the git work of each command mocked, and branch against real repositories."""

from __future__ import annotations

import io
import subprocess
import tempfile
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

import submodule


class SubmoduleTest(TestCase):
    def test_commands_and_their_arguments(self) -> None:
        cases: list[tuple[list[str], str, tuple[object, ...]]] = [
            (['check'], 'check', ('HEAD',)),
            (['check', 'v3.6.0'], 'check', ('v3.6.0',)),
            (['update'], 'update', ([],)),
            (['update', 'lib/CANlib', 'src/RepRapFirmware'], 'update', (['lib/CANlib', 'src/RepRapFirmware'],)),
            (['checkout', 'lib/CANlib'], 'checkout', (['lib/CANlib'],)),
            (['attach'], 'attach', ([], None, False)),
            (['attach', '-b', 'dev', 'lib/CANlib'], 'attach', (['lib/CANlib'], 'dev', False)),
            (['attach', '--branch', 'dev', '--pull'], 'attach', ([], 'dev', True)),
            (['branch', 'feat/x', 'lib/CANlib', 'src/RepRapFirmware'], 'branch', ('feat/x', ['lib/CANlib', 'src/RepRapFirmware'], False)),
            (['branch', 'feat/x', '--all'], 'branch', ('feat/x', [], False)),
            (['branch', 'feat/x', '-a'], 'branch', ('feat/x', [], False)),
            (['branch', 'feat/x', '--modified'], 'branch', ('feat/x', [], True)),
            (['branch', 'feat/x', '-m'], 'branch', ('feat/x', [], True)),
        ]
        for argv, command, args in cases:
            with self.subTest(argv=argv), patch.object(submodule, command, return_value=3) as mocked:
                self.assertEqual(submodule.main(argv), 3)
                mocked.assert_called_once_with(*args)

    def test_bad_command_lines(self) -> None:
        for argv in ([], ['pull'], ['update', '--pull'], ['checkout', '-b', 'dev'], ['check', 'a', 'b'],
                     ['branch'], ['branch', '--all'], ['branch', 'feat/x'], ['branch', 'feat/x', '--all', '--modified'],
                     ['branch', 'feat/x', 'lib/CANlib', '--all'], ['branch', 'feat/x', 'lib/CANlib', '--modified']):
            with self.subTest(argv=argv), redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as raised:
                submodule.main(argv)
            self.assertEqual(raised.exception.code, 2)

    def test_paths_must_be_submodules(self) -> None:
        self.assertEqual([s.path for s in submodule.submodules(paths=['lib/CANlib/'])], ['lib/CANlib'])
        with self.assertRaisesRegex(SystemExit, 'Not submodules: not/a/submodule'):
            submodule.submodules(paths=['lib/CANlib', 'not/a/submodule'])


def run(*args: str, cwd: Path) -> str:
    return subprocess.run(['git', *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


class BranchTest(TestCase):
    """Repositories under a temporary directory stand in for the submodules, as a, b and so on."""

    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        patcher = patch.object(submodule, 'ROOT', self.root)
        patcher.start()
        self.addCleanup(patcher.stop)

    def repository(self, name: str) -> submodule.Submodule:
        path = self.root / name
        path.mkdir()
        run('init', '--quiet', '--initial-branch', 'dev', cwd=path)
        for setting in ('user.name', 'user.email'):
            run('config', setting, 'test', cwd=path)
        (path / 'file').write_text('committed')
        run('add', 'file', cwd=path)
        run('commit', '--quiet', '-m', 'first', cwd=path)
        return submodule.Submodule(name, 'unused', 'dev')

    def current(self, s: submodule.Submodule) -> str:
        return run('branch', '--show-current', cwd=s.dir)

    def test_creates_the_branch_and_keeps_changes(self) -> None:
        s = self.repository('a')
        (s.dir / 'file').write_text('changed')
        ok, status = submodule.branch_one(s, 'feat/x')
        self.assertTrue(ok)
        self.assertIn('created feat/x at', status)
        self.assertEqual(self.current(s), 'feat/x')
        self.assertEqual((s.dir / 'file').read_text(), 'changed')

    def test_creates_the_branch_from_a_detached_head(self) -> None:
        s = self.repository('a')
        run('switch', '--quiet', '--detach', cwd=s.dir)
        self.assertTrue(submodule.branch_one(s, 'feat/x')[0])
        self.assertEqual(self.current(s), 'feat/x')

    def test_already_on_the_branch(self) -> None:
        s = self.repository('a')
        submodule.branch_one(s, 'feat/x')
        self.assertEqual(submodule.branch_one(s, 'feat/x'), (True, 'already on feat/x'))

    def test_fails_if_the_branch_exists_elsewhere(self) -> None:
        s = self.repository('a')
        run('branch', 'feat/x', cwd=s.dir)
        ok, status = submodule.branch_one(s, 'feat/x')
        self.assertFalse(ok)
        self.assertIn('cannot create feat/x', status)
        self.assertEqual(self.current(s), 'dev')

    def test_fails_if_the_branch_is_on_origin(self) -> None:
        origin = self.repository('origin')
        run('branch', 'feat/x', cwd=origin.dir)
        run('clone', '--quiet', str(origin.dir), 'a', cwd=self.root)
        s = submodule.Submodule('a', 'unused', 'dev')
        ok, status = submodule.branch_one(s, 'feat/x')
        self.assertFalse(ok)
        self.assertIn('already on origin', status)
        self.assertEqual(self.current(s), 'dev')

    def test_skips_an_uninitialised_submodule(self) -> None:
        s = submodule.Submodule('a', 'unused', 'dev')
        (self.root / 'a').mkdir()
        self.assertEqual(submodule.branch_one(s, 'feat/x'), (True, 'not initialised, skipped'))

    def test_modified_acts_only_on_submodules_with_changes(self) -> None:
        edited, untracked, clean = self.repository('a'), self.repository('b'), self.repository('c')
        (edited.dir / 'file').write_text('changed')
        (untracked.dir / 'new').write_text('new')
        uninitialised = submodule.Submodule('d', 'unused', 'dev')
        (self.root / 'd').mkdir()
        everything = [edited, untracked, clean, uninitialised]
        with patch.object(submodule, 'submodules', return_value=everything), redirect_stdout(io.StringIO()) as output:
            self.assertEqual(submodule.branch('feat/x', [], True), 0)
        self.assertEqual([self.current(s) for s in (edited, untracked, clean)], ['feat/x', 'feat/x', 'dev'])
        self.assertNotIn('  c  ', output.getvalue())
        self.assertNotIn('  d  ', output.getvalue())

    def test_modified_with_nothing_to_do(self) -> None:
        s = self.repository('a')
        with patch.object(submodule, 'submodules', return_value=[s]), redirect_stdout(io.StringIO()) as output:
            self.assertEqual(submodule.branch('feat/x', [], True), 0)
        self.assertIn('No submodules have uncommitted changes', output.getvalue())
        self.assertEqual(self.current(s), 'dev')

    def test_all_includes_clean_submodules_and_reports_failure(self) -> None:
        clean, taken = self.repository('a'), self.repository('b')
        run('branch', 'feat/x', cwd=taken.dir)
        with patch.object(submodule, 'submodules', return_value=[clean, taken]), redirect_stdout(io.StringIO()):
            self.assertEqual(submodule.branch('feat/x', [], False), 1)
        self.assertEqual(self.current(clean), 'feat/x')
