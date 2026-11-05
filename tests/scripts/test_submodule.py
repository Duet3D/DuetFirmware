# pyright: strict
"""submodule.py's command line, with the git work of each command mocked, and branch against real repositories."""

from __future__ import annotations

import io
import os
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
            (['pr'], 'pr', ([], None, None, False)),
            (['pr', 'lib/CANlib', '-b', 'fix/x', '--base', '3.8-dev', '--draft'], 'pr', (['lib/CANlib'], 'fix/x', '3.8-dev', True)),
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


class PrTest(TestCase):
    """A real superproject with two submodule repositories in it, each with an origin, and a stand-in for gh."""

    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.top = Path(directory.name)
        self.bin = self.top / 'bin'
        self.bin.mkdir()
        settings = patch.dict(os.environ, {
            'GIT_CONFIG_GLOBAL': os.devnull, 'GIT_CONFIG_NOSYSTEM': '1', 'GIT_AUTHOR_NAME': 'Dev', 'GIT_AUTHOR_EMAIL': 'd@e.v',
            'GIT_COMMITTER_NAME': 'Dev', 'GIT_COMMITTER_EMAIL': 'd@e.v', 'PATH': f'{self.bin}{os.pathsep}{os.environ["PATH"]}'})
        settings.start()
        self.addCleanup(settings.stop)
        self.root = self.repository('work', 'DuetFirmware')
        self.can = self.repository('work/lib/CANlib', 'CANlib')
        self.rrf = self.repository('work/src/RepRapFirmware', 'RepRapFirmware')
        (self.root / '.gitmodules').write_text(''.join(
            f'[submodule "{path}"]\n\tpath = {path}\n\turl = https://github.com/Duet3D/{path.split("/")[1]}.git\n\tbranch = 3.7-dev\n'
            for path in ('lib/CANlib', 'src/RepRapFirmware')))
        run('add', '.gitmodules', cwd=self.root)
        for path, repository in (('lib/CANlib', self.can), ('src/RepRapFirmware', self.rrf)):
            run('update-index', '--add', '--cacheinfo', f'160000,{run("rev-parse", "HEAD", cwd=repository)},{path}', cwd=self.root)
        run('commit', '--quiet', '-m', 'pins', cwd=self.root)
        run('push', '--quiet', 'origin', '3.7-dev', cwd=self.root)
        patcher = patch.object(submodule, 'ROOT', self.root)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.gh('exit 1')

    def repository(self, location: str, name: str) -> Path:
        origin = self.top / f'{name}.git'
        origin.mkdir()
        run('init', '--quiet', '--bare', '--initial-branch=3.7-dev', cwd=origin)
        path = self.top / location
        path.mkdir(parents=True)
        run('init', '--quiet', '--initial-branch=3.7-dev', cwd=path)
        run('remote', 'add', 'origin', str(origin), cwd=path)
        run('commit', '--quiet', '--allow-empty', '-m', 'first', cwd=path)
        run('push', '--quiet', 'origin', '3.7-dev', cwd=path)
        return path

    def gh(self, view: str) -> None:
        """Stands in for gh, which writes its arguments to a file and does this for gh pr view."""
        path = self.bin / 'gh'
        path.write_text(f'#!/bin/sh\necho "$@" >> {self.top / "gh.log"}\nif [ "$2" = view ]; then {view}; fi\n')
        path.chmod(0o755)

    def gh_calls(self) -> list[str]:
        log = self.top / 'gh.log'
        return log.read_text().splitlines() if log.exists() else []

    def commit_on(self, repository: Path, branch: str = 'fix/buzzer') -> str:
        run('switch', '--quiet', '--create', branch, cwd=repository)
        run('commit', '--quiet', '--allow-empty', '-m', 'fix', cwd=repository)
        return run('rev-parse', 'HEAD', cwd=repository)

    def pr(self, *argv: str) -> int:
        with redirect_stdout(io.StringIO()):
            return submodule.main(['pr', *argv])

    def test_pushes_the_submodule_commits_the_pin_and_opens_the_pr(self) -> None:
        commit = self.commit_on(self.rrf)
        self.assertEqual(self.pr(), 0)
        self.assertEqual(run('rev-parse', 'origin/fix/buzzer', cwd=self.rrf), commit)
        self.assertEqual(run('branch', '--show-current', cwd=self.root), 'fix/buzzer')
        self.assertEqual(run('ls-tree', 'origin/fix/buzzer', 'src/RepRapFirmware', cwd=self.root).split()[2], commit)
        self.assertEqual(run('log', '-1', '--format=%s', cwd=self.root), 'chore: update RepRapFirmware')
        self.assertEqual(self.gh_calls()[-1], 'pr create --base 3.7-dev --head fix/buzzer --fill')

    def test_commits_the_pins_of_several_submodules_together(self) -> None:
        pins = {'lib/CANlib': self.commit_on(self.can), 'src/RepRapFirmware': self.commit_on(self.rrf)}
        self.assertEqual(self.pr(), 0)
        for path, commit in pins.items():
            self.assertEqual(run('ls-tree', 'HEAD', path, cwd=self.root).split()[2], commit)
        self.assertEqual(run('rev-list', '--count', 'origin/3.7-dev..HEAD', cwd=self.root), '1')

    def test_commits_only_the_pins(self) -> None:
        self.commit_on(self.rrf)
        (self.root / 'staged.txt').write_text('not part of this\n')
        run('add', 'staged.txt', cwd=self.root)
        self.assertEqual(self.pr(), 0)
        self.assertEqual(run('show', '--name-only', '--format=', 'HEAD', cwd=self.root), 'src/RepRapFirmware')

    def test_running_again_updates_the_pr(self) -> None:
        self.commit_on(self.rrf)
        self.pr()
        self.gh('echo https://example.com/pr/1')
        run('commit', '--quiet', '--allow-empty', '-m', 'more', cwd=self.rrf)
        self.assertEqual(self.pr(), 0)
        self.assertEqual(run('rev-parse', 'origin/fix/buzzer', cwd=self.rrf), run('rev-parse', 'HEAD', cwd=self.rrf))
        self.assertEqual(run('ls-tree', 'origin/fix/buzzer', 'src/RepRapFirmware', cwd=self.root).split()[2], run('rev-parse', 'HEAD', cwd=self.rrf))
        self.assertEqual(len([c for c in self.gh_calls() if c.startswith('pr create')]), 1)

    def test_a_change_only_to_duetfirmware_needs_only_its_branch(self) -> None:
        run('switch', '--quiet', '--create', 'chore/build-script', cwd=self.root)
        run('commit', '--quiet', '--allow-empty', '-m', 'change', cwd=self.root)
        self.assertEqual(self.pr(), 0)
        self.assertEqual(self.gh_calls()[-1], 'pr create --base 3.7-dev --head chore/build-script --fill')

    def test_options(self) -> None:
        self.commit_on(self.rrf)
        self.assertEqual(self.pr('-b', 'other', '--base', '3.8-dev', '--draft'), 0)
        self.assertEqual(self.gh_calls()[-1], 'pr create --base 3.8-dev --head other --fill --draft')

    def test_without_gh_says_where_to_open_it(self) -> None:
        self.commit_on(self.rrf)
        out = io.StringIO()
        with patch.object(submodule.shutil, 'which', return_value=None), redirect_stdout(out):
            self.assertEqual(submodule.main(['pr']), 0)
        self.assertIn('/compare/3.7-dev...fix/buzzer?expand=1', out.getvalue())

    def test_what_stops_it(self) -> None:
        def on_tracked() -> None:
            run('commit', '--quiet', '--allow-empty', '-m', 'on the tracked branch', cwd=self.rrf)

        def detached() -> None:
            on_tracked()
            run('switch', '--quiet', '--detach', cwd=self.rrf)

        def uncommitted() -> None:
            self.commit_on(self.rrf)
            (self.rrf / 'new.txt').write_text('new\n')

        def different_branches() -> None:
            self.commit_on(self.rrf, 'fix/a')
            self.commit_on(self.can, 'fix/b')

        for setup, error in ((on_tracked, 'on 3.7-dev, not a feature branch'), (detached, 'a detached HEAD'), (uncommitted, 'uncommitted changes'),
                             (different_branches, 'use --branch'), (lambda: None, 'Nothing to open a PR for')):
            with self.subTest(error=error):
                self.setUp()
                setup()
                head = run('rev-parse', 'HEAD', cwd=self.root)
                with self.assertRaisesRegex(SystemExit, error):
                    self.pr()
                self.assertEqual(run('rev-parse', 'HEAD', cwd=self.root), head)
                self.assertEqual(run('branch', '--show-current', cwd=self.root), '3.7-dev')
                self.assertEqual(self.gh_calls(), [])

    def test_a_refused_push_stops_before_the_pin_is_committed(self) -> None:
        self.commit_on(self.rrf)
        run('remote', 'set-url', 'origin', str(self.top / 'missing.git'), cwd=self.rrf)
        head = run('rev-parse', 'HEAD', cwd=self.root)
        with self.assertRaisesRegex(SystemExit, 'Cannot push src/RepRapFirmware'):
            self.pr()
        self.assertEqual(run('rev-parse', 'HEAD', cwd=self.root), head)
