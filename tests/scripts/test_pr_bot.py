# pyright: strict
"""pr_bot.py against real repositories and an in-memory GitHub: the commits, pins, merges and pushes are
git's own, and only GitHub's answers are made up. Submodules are gitlinks to commits that exist only as
names here, which is all that a superproject holds of them, and all that the bot needs."""

from __future__ import annotations

import datetime
import io
import os
import subprocess
import tempfile
from contextlib import redirect_stdout
from dataclasses import replace
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

import submodule
from common.github import Comment, Comparison, GitHub, GitHubError, Issue, Pull, Run
from internal import pr_bot

DUETFIRMWARE = 'Duet3D/DuetFirmware'
RRF = 'Duet3D/RepRapFirmware'
CANLIB = 'Duet3D/CANlib'
SHARED = 'Duet3D/Shared'
RRF_PATH = 'src/RepRapFirmware'
CANLIB_PATH = 'lib/CANlib'
BOT = 'pr-bot[bot]'
NOW = datetime.datetime(2026, 11, 5, 12, tzinfo=datetime.UTC)
# Like a runner, with none of the settings of the person running the tests
CLEAN = {'GIT_CONFIG_GLOBAL': os.devnull, 'GIT_CONFIG_NOSYSTEM': '1'}
ENV = {**os.environ, **CLEAN, 'GIT_AUTHOR_NAME': 'Dev', 'GIT_AUTHOR_EMAIL': 'd@e.v', 'GIT_COMMITTER_NAME': 'Dev', 'GIT_COMMITTER_EMAIL': 'd@e.v'}
GITMODULES = '\n'.join(f'[submodule "{path}"]\n\tpath = {path}\n\turl = https://github.com/{repository}.git\n\tbranch = {branch}'
                       for path, repository, branch in ((RRF_PATH, RRF, '3.7-dev'), (CANLIB_PATH, CANLIB, '3.7-dev'),
                                                        ('lib/Shared', SHARED, 'master'))) + '\n'


def sha(name: str) -> str:
    """A commit's name, made from something readable."""
    return name.encode().hex().ljust(40, '0')[:40]


def run(*args: str, cwd: Path) -> str:
    return subprocess.run(['git', *args], cwd=cwd, check=True, capture_output=True, text=True, env=ENV).stdout.strip()


class FakeGitHub(GitHub):
    """Pull requests into DuetFirmware take their head from the real origin, as the bot pushes there."""

    def __init__(self, origin: Path) -> None:
        super().__init__('token')
        self.origin = origin
        self.pulls: dict[tuple[str, int], Pull] = {}
        self.history: dict[str, list[str]] = {RRF: [sha('rrf')], CANLIB: [sha('can')], SHARED: [sha('shared')]}
        self.diverged: set[str] = set()
        self.unknown: set[str] = set()
        self.branch_heads: dict[tuple[str, str], list[str]] = {}
        self.runs: dict[str, Run] = {}
        self.comment_list: dict[int, list[Comment]] = {}
        self.statuses: list[tuple[str, str, str]] = []
        self.issues: list[Issue] = []
        self.closed_issues: list[int] = []
        self.approvals: set[int] = set()
        self.auto_merged: list[int] = []
        self.merged: list[int] = []
        self.updates = 0
        self.next_number = 100

    def add_pull(self, repository: str, head: str, base: str, title: str = 'fix: buzzer', body: str = 'Why', draft: bool = False,
                 head_sha: str = '', fork: bool = False) -> Pull:
        self.next_number += 1
        number = self.next_number
        pull = Pull(repository, number, f'node{number}', f'https://github.com/{repository}/pull/{number}', title, body, 'open',
                    draft, base, head, head_sha, 'someone/fork' if fork else repository, None, None, False, 'blocked')
        self.pulls[(repository, number)] = pull
        return pull

    def current(self, pull: Pull) -> Pull:
        if pull.repository != DUETFIRMWARE or pull.head_repository != DUETFIRMWARE:
            return pull
        return replace(pull, head_sha=run('rev-parse', f'refs/heads/{pull.head_ref}', cwd=self.origin))

    def open_pulls(self, repository: str) -> list[Pull]:
        return [self.current(p) for (r, _), p in self.pulls.items() if r == repository and p.state == 'open']

    def pull(self, repository: str, number: int) -> Pull:
        return self.current(self.pulls[(repository, number)])

    def pulls_of_commit(self, repository: str, sha: str) -> list[Pull]:
        if sha in self.unknown:
            raise GitHubError(422, 'No commit found')
        return [p for (r, _), p in self.pulls.items() if r == repository and p.head_sha == sha]

    def pulls_from(self, repository: str, branch: str) -> list[Pull]:
        return [p for (r, _), p in self.pulls.items() if r == repository and p.head_ref == branch and p.state == 'open']

    def create_pull(self, repository: str, title: str, body: str, head: str, base: str, draft: bool) -> Pull:
        return self.add_pull(repository, head, base, title, body, draft,
                             self.branch_heads[(repository, head)][-1] if repository != DUETFIRMWARE else '')

    def approved(self, repository: str, number: int) -> bool:
        return number in self.approvals

    def merge(self, pull: Pull) -> None:
        self.merged.append(pull.number)

    def enable_auto_merge(self, pull: Pull) -> None:
        self.auto_merged.append(pull.number)
        self.pulls[(pull.repository, pull.number)] = replace(self.pulls[(pull.repository, pull.number)], auto_merge=True)

    def comments(self, repository: str, number: int) -> list[Comment]:
        return self.comment_list.get(number, [])

    def create_comment(self, repository: str, number: int, body: str) -> None:
        self.comment_list.setdefault(number, []).append(Comment(len(self.comment_list) + 1, BOT, body))

    def update_comment(self, repository: str, id: int, body: str) -> None:
        self.updates += 1
        for number, comments in self.comment_list.items():
            self.comment_list[number] = [replace(c, body=body) if c.id == id else c for c in comments]

    def find_issue(self, repository: str, title: str) -> Issue | None:
        return next((i for i in self.issues if i.title == title), None)

    def create_issue(self, repository: str, title: str, body: str) -> None:
        self.issues.append(Issue(len(self.issues) + 1, title))

    def close_issue(self, repository: str, number: int) -> None:
        self.issues = [i for i in self.issues if i.number != number]
        self.closed_issues.append(number)

    def branch_sha(self, repository: str, branch: str) -> str:
        return self.history[repository][-1]

    def branches_at(self, repository: str, sha: str) -> list[str]:
        return [b for (r, b), shas in self.branch_heads.items() if r == repository and shas[-1:] == [sha]]

    def compare(self, repository: str, base: str, head: str) -> Comparison:
        if head in self.unknown:
            raise GitHubError(404, 'Not Found')
        history = self.history[repository]
        base_sha = history[-1] if len(base) != 40 else base
        if head in self.diverged:
            status = 'diverged'
        elif head not in history:
            status = 'ahead'
        elif base_sha not in history:
            status = 'behind'
        else:
            ahead = history.index(head) - history.index(base_sha)
            status = 'ahead' if ahead > 0 else 'behind' if ahead < 0 else 'identical'
        return Comparison(status, 'https://github.com/compare', ('fix: a thing',), 1)

    def set_status(self, repository: str, sha: str, state: str, context: str, description: str, url: str) -> None:
        self.statuses.append((repository, sha, state))

    def latest_run(self, repository: str, workflow: str, sha: str) -> Run | None:
        return self.runs.get(sha)


class BotTest(TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        settings = patch.dict(os.environ, CLEAN)
        settings.start()
        self.addCleanup(settings.stop)
        root = Path(directory.name)
        self.origin = root / 'origin.git'
        self.work = root / 'work'
        self.origin.mkdir()
        self.work.mkdir()
        run('init', '--quiet', '--bare', '--initial-branch=3.7-dev', cwd=self.origin)
        run('init', '--quiet', '--initial-branch=3.7-dev', cwd=self.work)
        run('remote', 'add', 'origin', str(self.origin), cwd=self.work)
        (self.work / '.gitmodules').write_text(GITMODULES)
        (self.work / 'build.txt').write_text('build\n')
        run('add', '.', cwd=self.work)
        self.pin({RRF_PATH: sha('rrf'), CANLIB_PATH: sha('can'), 'lib/Shared': sha('shared')})
        run('commit', '--quiet', '-m', 'first', cwd=self.work)
        run('push', '--quiet', 'origin', '3.7-dev', cwd=self.work)
        self.hub = FakeGitHub(self.origin)
        patcher = patch.object(submodule, 'ROOT', self.work)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.now = NOW

    def pin(self, pins: dict[str, str]) -> None:
        for path, commit in pins.items():
            run('update-index', '--add', '--cacheinfo', f'160000,{commit},{path}', cwd=self.work)

    def branch(self, name: str, pins: dict[str, str] | None = None, files: dict[str, str] | None = None, start: str = 'origin/3.7-dev') -> None:
        """Pushes a branch of DuetFirmware with these changes."""
        run('fetch', '--quiet', '--no-recurse-submodules', 'origin', cwd=self.work)
        run('checkout', '--quiet', '-B', name, start, cwd=self.work)
        self.pin(pins or {})
        for file, text in (files or {}).items():
            (self.work / file).write_text(text)
            run('add', file, cwd=self.work)
        run('commit', '--quiet', '--allow-empty', '-m', f'change {name}', cwd=self.work)
        run('push', '--quiet', '--force', 'origin', name, cwd=self.work)

    def remote(self, ref: str) -> str:
        return run('rev-parse', '--verify', '--quiet', f'refs/heads/{ref}', cwd=self.origin)

    def pins(self, ref: str) -> dict[str, str]:
        lines = run('ls-tree', '-r', f'refs/heads/{ref}', cwd=self.origin).splitlines()
        return {line.split('\t')[1]: line.split()[2] for line in lines if line.split()[1] == 'commit'}

    def has_branch(self, ref: str) -> bool:
        return subprocess.run(['git', 'rev-parse', '--verify', '--quiet', f'refs/heads/{ref}'], cwd=self.origin, capture_output=True).returncode == 0

    def tick(self) -> tuple[int, str]:
        out = io.StringIO()
        with redirect_stdout(out):
            status = pr_bot.Bot(self.hub, DUETFIRMWARE, BOT, lambda: self.now).run()
        return status, out.getvalue()

    def feature(self, commit: str = 'feat', repository: str = RRF, branch: str = 'fix/buzzer') -> str:
        self.hub.branch_heads[(repository, branch)] = [sha(commit)]
        return sha(commit)

    def open_df_pull(self, name: str = 'fix/buzzer', pins: dict[str, str] | None = None, files: dict[str, str] | None = None,
                     draft: bool = False) -> Pull:
        self.branch(name, pins if pins is not None else {RRF_PATH: self.feature()}, files)
        return self.hub.add_pull(DUETFIRMWARE, name, '3.7-dev', draft=draft)

    def linked(self) -> Pull:
        return next(p for (r, _), p in self.hub.pulls.items() if r == RRF)

    def merge_link(self, pull: Pull, merged_as: str = 'squashed', at: datetime.datetime = NOW) -> None:
        self.hub.history[pull.repository].append(sha(merged_as))
        self.hub.pulls[(pull.repository, pull.number)] = replace(pull, state='closed', merged_at=at, merge_commit_sha=sha(merged_as))

    def comment(self, pull: Pull) -> str:
        return self.hub.comments(DUETFIRMWARE, pull.number)[0].body


class PullTest(BotTest):
    def test_opens_a_linked_pull_with_the_same_title_and_description(self) -> None:
        pull = self.open_df_pull()
        self.assertEqual(self.tick()[0], 0)
        linked = self.linked()
        self.assertEqual((linked.title, linked.base, linked.head_ref, linked.head_sha), (pull.title, '3.7-dev', 'fix/buzzer', sha('feat')))
        self.assertIn('Why', linked.body)
        self.assertIn(pull.link, linked.body)
        self.assertIn(linked.url, self.comment(pull))

    def test_a_pull_of_no_pins_is_left_alone(self) -> None:
        pull = self.open_df_pull(pins={}, files={'build.txt': 'changed\n'})
        self.tick()
        self.assertEqual(self.hub.comments(DUETFIRMWARE, pull.number), [])
        self.assertEqual([p for (r, _), p in self.hub.pulls.items() if r != DUETFIRMWARE], [])

    def test_running_again_changes_nothing(self) -> None:
        pull = self.open_df_pull()
        self.tick()
        head = self.remote('fix/buzzer')
        pulls = len(self.hub.pulls)
        self.tick()
        self.assertEqual(self.remote('fix/buzzer'), head)
        self.assertEqual(len(self.hub.pulls), pulls)
        self.assertEqual(len(self.hub.comments(DUETFIRMWARE, pull.number)), 1)
        self.assertEqual(self.hub.updates, 0)

    def test_links_the_pull_that_already_holds_the_commit(self) -> None:
        pull = self.hub.add_pull(RRF, 'contributor', '3.7-dev', head_sha=sha('theirs'), fork=True)
        self.open_df_pull(pins={RRF_PATH: sha('theirs')})
        self.tick()
        self.assertEqual(self.linked().number, pull.number)
        self.assertEqual(len([r for r, _ in self.hub.pulls if r == RRF]), 1)

    def test_pin_follows_the_linked_pull(self) -> None:
        self.open_df_pull()
        self.tick()
        pull = self.linked()
        self.hub.pulls[(RRF, pull.number)] = replace(pull, head_sha=sha('feat2'))
        self.tick()
        self.assertEqual(self.pins('fix/buzzer')[RRF_PATH], sha('feat2'))

    def test_merged_pull_moves_the_pin_then_auto_merge_is_enabled(self) -> None:
        pull = self.open_df_pull()
        self.tick()
        self.merge_link(self.linked())
        self.tick()
        self.assertEqual(self.pins('fix/buzzer')[RRF_PATH], sha('squashed'))
        self.assertEqual(self.hub.auto_merged, [], 'the build of the moved pin comes first')
        self.tick()
        self.assertEqual(self.hub.auto_merged, [pull.number])
        self.tick()
        self.assertEqual(self.hub.auto_merged, [pull.number])

    def test_a_pull_whose_checks_have_passed_is_merged(self) -> None:
        pull = self.open_df_pull()
        self.tick()
        self.merge_link(self.linked())
        self.tick()
        self.hub.pulls[(DUETFIRMWARE, pull.number)] = replace(pull, mergeable_state='clean')
        self.tick()
        self.assertEqual((self.hub.merged, self.hub.auto_merged), ([pull.number], []))

    def test_waits_for_every_linked_pull(self) -> None:
        can = self.feature('canfeat', CANLIB, 'fix/buzzer')
        pull = self.open_df_pull(pins={RRF_PATH: self.feature(), CANLIB_PATH: can})
        self.tick()
        self.merge_link(self.linked())
        self.tick()
        self.tick()
        self.assertEqual(self.hub.auto_merged, [])
        canlib = next(p for (r, _), p in self.hub.pulls.items() if r == CANLIB)
        self.merge_link(canlib, 'cansquash')
        self.tick()
        self.tick()
        self.assertEqual(self.hub.auto_merged, [pull.number])
        self.assertEqual(self.pins('fix/buzzer')[CANLIB_PATH], sha('cansquash'))

    def test_changes_to_duetfirmware_need_an_approval_to_merge(self) -> None:
        pull = self.open_df_pull(files={'build.txt': 'changed\n'})
        self.tick()
        self.merge_link(self.linked())
        self.tick()
        self.tick()
        self.assertEqual(self.hub.auto_merged, [])
        self.hub.approvals.add(pull.number)
        self.tick()
        self.assertEqual(self.hub.auto_merged, [pull.number])

    def test_a_draft_is_not_merged(self) -> None:
        self.open_df_pull(draft=True)
        self.tick()
        self.assertTrue(self.linked().draft)
        self.merge_link(self.linked())
        self.tick()
        self.tick()
        self.assertEqual(self.hub.auto_merged, [])

    def test_a_pull_closed_without_merging_is_reported(self) -> None:
        pull = self.open_df_pull()
        self.tick()
        linked = self.linked()
        self.hub.pulls[(RRF, linked.number)] = replace(linked, state='closed')
        self.tick()
        self.assertIn('closed without merging', self.comment(pull))

    def test_pinning_a_new_branch_after_a_merge_opens_another_pull(self) -> None:
        self.open_df_pull()
        self.tick()
        first = self.linked()
        self.merge_link(first)
        self.tick()
        self.hub.branch_heads[(RRF, 'fix/more')] = [sha('more')]
        self.branch('fix/buzzer', {RRF_PATH: sha('more')}, start='origin/fix/buzzer')
        self.tick()
        self.assertEqual([p.head_ref for (r, _), p in self.hub.pulls.items() if r == RRF and p.state == 'open'], ['fix/more'])

    def test_a_pin_already_on_the_tracked_branch_needs_no_pull(self) -> None:
        self.hub.history[RRF].append(sha('later'))
        pull = self.open_df_pull(pins={RRF_PATH: sha('later')})
        self.tick()
        self.assertEqual([r for r, _ in self.hub.pulls if r == RRF], [])
        self.assertIn('None are needed', self.comment(pull))

    def test_prefers_the_branch_of_the_same_name_but_does_not_need_it(self) -> None:
        self.hub.branch_heads[(RRF, 'another')] = [sha('feat')]
        self.open_df_pull(name='unrelated', pins={RRF_PATH: sha('feat')})
        self.tick()
        self.assertEqual(self.linked().head_ref, 'another')

    def test_a_commit_on_no_branch_is_reported(self) -> None:
        pull = self.open_df_pull(pins={RRF_PATH: sha('nowhere')})
        self.assertEqual(self.tick()[0], 0)
        self.assertIn('not the latest commit of any branch', self.comment(pull))

    def test_a_commit_github_does_not_have_is_reported_and_holds_nothing_up(self) -> None:
        self.hub.unknown.add(sha('unpushed'))
        pull = self.open_df_pull(pins={RRF_PATH: sha('unpushed')})
        self.hub.history[CANLIB].append(sha('can2'))
        self.assertEqual(self.tick()[0], 0)
        self.assertIn('does not have', self.comment(pull))
        self.assertTrue(self.has_branch('bump/3.7-dev'))

    def test_a_conflict_over_its_pins_is_merged_keeping_them(self) -> None:
        self.open_df_pull()
        self.tick()
        self.branch('3.7-dev', {RRF_PATH: sha('bumped')})
        before = self.remote('fix/buzzer')
        self.tick()
        self.assertEqual(self.pins('fix/buzzer')[RRF_PATH], sha('feat'))
        parents = run('log', '-1', '--format=%P', 'refs/heads/fix/buzzer', cwd=self.origin).split()
        self.assertEqual(parents, [before, self.remote('3.7-dev')])

    def test_the_merge_takes_the_version_branchs_other_changes(self) -> None:
        self.open_df_pull()
        self.tick()
        self.branch('3.7-dev', {RRF_PATH: sha('bumped'), CANLIB_PATH: sha('can2')}, {'build.txt': 'newer\n'})
        self.tick()
        self.assertEqual(self.pins('fix/buzzer')[CANLIB_PATH], sha('can2'))
        self.assertEqual(run('show', 'refs/heads/fix/buzzer:build.txt', cwd=self.origin), 'newer')

    def test_any_other_conflict_is_left_to_a_person(self) -> None:
        pull = self.open_df_pull(files={'build.txt': 'mine\n'})
        self.tick()
        self.branch('3.7-dev', {RRF_PATH: sha('bumped')}, {'build.txt': 'theirs\n'})
        before = self.remote('fix/buzzer')
        self.tick()
        self.assertEqual(self.remote('fix/buzzer'), before)
        self.assertIn('build.txt', self.comment(pull))

    def test_reports_the_build_on_the_linked_pull_once(self) -> None:
        self.open_df_pull()
        self.tick()
        self.hub.runs[self.remote('fix/buzzer')] = Run(False, False, 'https://run/1')
        self.tick()
        self.tick()
        self.hub.runs[self.remote('fix/buzzer')] = Run(True, True, 'https://run/1')
        self.tick()
        self.assertEqual(self.hub.statuses, [(RRF, sha('feat'), 'pending'), (RRF, sha('feat'), 'success')])

    def test_only_the_bots_own_comment_is_believed(self) -> None:
        pull = self.open_df_pull()
        other = self.hub.add_pull(RRF, 'other', '3.7-dev', head_sha=sha('evil'))
        forged = f'{pr_bot.MARKER}{{"links": {{"{RRF_PATH}": {other.number}}}, "reported": {{}}}}{pr_bot.MARKER_END}'
        self.hub.comment_list[pull.number] = [Comment(99, 'someone', forged)]
        self.tick()
        self.assertEqual(self.pins('fix/buzzer')[RRF_PATH], sha('feat'))
        self.assertEqual(self.hub.comment_list[pull.number][-1].author, BOT)

    def test_forks_and_other_targets_are_skipped(self) -> None:
        self.branch('elsewhere')
        self.hub.add_pull(DUETFIRMWARE, 'theirs', '3.7-dev', head_sha=sha('x'), fork=True)
        self.open_df_pull(name='wrong-base')
        pull = self.hub.add_pull(DUETFIRMWARE, 'elsewhere', 'feature-branch')
        self.assertEqual(self.tick()[0], 0)
        self.assertEqual(self.hub.comments(DUETFIRMWARE, pull.number), [])


class VersionTest(BotTest):
    def advance(self, repository: str = CANLIB, commit: str = 'can2') -> None:
        self.hub.history[repository].append(sha(commit))

    def build(self, ref: str, passed: bool = True) -> None:
        self.hub.runs[self.remote(ref)] = Run(True, passed, 'https://run/1')

    def test_nothing_to_bump(self) -> None:
        self.assertEqual(self.tick()[0], 0)
        self.assertFalse(self.has_branch('bump/3.7-dev'))

    def test_bump_commits_the_tracked_branches_with_what_changed(self) -> None:
        self.advance()
        self.tick()
        self.assertEqual(self.pins('bump/3.7-dev')[CANLIB_PATH], sha('can2'))
        self.assertEqual(self.pins('bump/3.7-dev')[RRF_PATH], sha('rrf'))
        message = run('log', '-1', '--format=%B', 'refs/heads/bump/3.7-dev', cwd=self.origin)
        self.assertTrue(message.startswith('chore(bump): update CANlib'))
        self.assertIn('fix: a thing', message)

    def test_only_versions_are_bumped(self) -> None:
        self.branch('feature-dev-x')
        self.branch('fix/thing-dev')
        self.advance()
        self.tick()
        self.assertFalse(self.has_branch('bump/fix/thing-dev'))

    def test_a_shared_branch_bumps_each_version_that_tracks_it(self) -> None:
        self.branch('3.8-dev')
        self.advance(SHARED, 'shared2')
        self.tick()
        self.assertEqual(self.pins('bump/3.7-dev')['lib/Shared'], sha('shared2'))
        self.assertEqual(self.pins('bump/3.8-dev')['lib/Shared'], sha('shared2'))

    def test_a_rewritten_branch_is_not_followed(self) -> None:
        self.advance()
        self.hub.diverged.add(sha('can2'))
        self.assertIn('diverged', self.tick()[1])
        self.assertFalse(self.has_branch('bump/3.7-dev'))

    def test_one_bump_at_a_time(self) -> None:
        self.advance()
        self.tick()
        bump = self.remote('bump/3.7-dev')
        self.advance(RRF, 'rrf2')
        self.tick()
        self.hub.runs[bump] = Run(False, False, 'https://run/1')
        self.tick()
        self.assertEqual(self.remote('bump/3.7-dev'), bump)

    def test_a_passing_bump_lands_then_the_next_starts(self) -> None:
        self.advance()
        self.tick()
        bump = self.remote('bump/3.7-dev')
        self.advance(RRF, 'rrf2')
        self.build('bump/3.7-dev')
        self.tick()
        self.assertEqual(self.remote('3.7-dev'), bump)
        self.assertFalse(self.has_branch('bump/3.7-dev'))
        self.tick()
        self.assertEqual(self.pins('bump/3.7-dev')[RRF_PATH], sha('rrf2'))

    def test_a_refused_fast_forward_rebases_and_builds_again(self) -> None:
        self.advance()
        self.tick()
        self.build('bump/3.7-dev')
        self.branch('3.7-dev', files={'build.txt': 'a PR merged\n'})
        self.tick()
        base = self.remote('3.7-dev')
        self.assertEqual(run('log', '-1', '--format=%P', 'refs/heads/bump/3.7-dev', cwd=self.origin), base)
        self.assertEqual(self.pins('bump/3.7-dev')[CANLIB_PATH], sha('can2'))
        self.assertEqual(self.pins('3.7-dev')[CANLIB_PATH], sha('can'), 'it needs its own build')

    def test_a_version_that_moves_at_the_last_moment_is_not_overwritten(self) -> None:
        self.advance()
        self.tick()
        passed = Run(True, True, 'https://run/1')

        def merged_just_now(*_: str) -> Run:
            # On the origin itself, as the bot has fetched and must not hear of this
            commit = run('commit-tree', 'refs/heads/3.7-dev^{tree}', '-p', 'refs/heads/3.7-dev', '-m', 'a PR merged', cwd=self.origin)
            run('update-ref', 'refs/heads/3.7-dev', commit, cwd=self.origin)
            return passed
        with patch.object(self.hub, 'latest_run', side_effect=merged_just_now):
            output = self.tick()[1]
        self.assertEqual(run('log', '-1', '--format=%s', 'refs/heads/3.7-dev', cwd=self.origin), 'a PR merged')
        self.assertIn('fast-forward refused', output)
        self.assertTrue(self.has_branch('bump/3.7-dev'))

    def test_a_rebase_with_nothing_left_deletes_the_bump(self) -> None:
        self.advance()
        self.tick()
        self.build('bump/3.7-dev')
        self.branch('3.7-dev', {CANLIB_PATH: sha('can2')})
        self.tick()
        self.assertFalse(self.has_branch('bump/3.7-dev'))

    def test_a_failed_bump_opens_one_pull_and_stays_off_the_version(self) -> None:
        self.advance()
        self.tick()
        base = self.remote('3.7-dev')
        self.build('bump/3.7-dev', False)
        self.tick()
        self.tick()
        pulls = [p for p in self.hub.pulls.values() if p.head_ref == 'bump/3.7-dev']
        self.assertEqual(len(pulls), 1)
        self.assertIn('failed', pulls[0].title)
        self.assertEqual(self.remote('3.7-dev'), base)

    def test_a_failed_bump_picks_up_a_fix_in_a_submodule_and_lands(self) -> None:
        self.advance()
        self.tick()
        self.build('bump/3.7-dev', False)
        self.tick()
        self.advance(CANLIB, 'canfix')
        self.tick()
        self.assertEqual(self.pins('bump/3.7-dev')[CANLIB_PATH], sha('canfix'))
        self.build('bump/3.7-dev')
        self.tick()
        self.assertEqual(self.pins('3.7-dev')[CANLIB_PATH], sha('canfix'))

    def test_a_bump_with_someone_elses_commit_waits_for_review(self) -> None:
        self.advance()
        self.tick()
        self.build('bump/3.7-dev', False)
        self.tick()
        self.branch('bump/3.7-dev', files={'build.txt': 'licence data\n'}, start='origin/bump/3.7-dev')
        base = self.remote('3.7-dev')
        self.build('bump/3.7-dev')
        self.tick()
        self.tick()
        self.assertEqual(self.remote('3.7-dev'), base)

    def test_a_bump_merged_through_its_pull_is_cleaned_up(self) -> None:
        self.advance()
        self.tick()
        self.build('bump/3.7-dev', False)
        self.tick()
        self.branch('bump/3.7-dev', files={'build.txt': 'licence data\n'}, start='origin/bump/3.7-dev')
        run('fetch', '--quiet', '--no-recurse-submodules', 'origin', cwd=self.work)
        run('checkout', '--quiet', '-B', '3.7-dev', 'origin/3.7-dev', cwd=self.work)
        run('merge', '--quiet', '--squash', 'origin/bump/3.7-dev', cwd=self.work)
        run('commit', '--quiet', '-m', 'squashed', cwd=self.work)
        run('push', '--quiet', 'origin', '3.7-dev', cwd=self.work)
        self.tick()
        self.assertFalse(self.has_branch('bump/3.7-dev'))

    def test_a_partly_merged_pull_pauses_bumps_until_it_merges(self) -> None:
        pull = self.open_df_pull()
        self.tick()
        self.merge_link(self.linked())
        self.advance()
        self.tick()
        self.tick()
        self.assertFalse(self.has_branch('bump/3.7-dev'))
        self.hub.pulls[(DUETFIRMWARE, pull.number)] = replace(self.hub.pulls[(DUETFIRMWARE, pull.number)], state='closed')
        self.tick()
        self.assertTrue(self.has_branch('bump/3.7-dev'))

    def test_a_pause_does_not_reach_other_versions(self) -> None:
        self.branch('3.8-dev')
        self.open_df_pull()
        self.tick()
        self.merge_link(self.linked())
        self.advance()
        self.tick()
        self.assertFalse(self.has_branch('bump/3.7-dev'))
        self.assertTrue(self.has_branch('bump/3.8-dev'))

    def test_an_open_link_does_not_pause(self) -> None:
        self.open_df_pull()
        self.advance()
        self.tick()
        self.assertTrue(self.has_branch('bump/3.7-dev'))

    def test_a_long_pause_opens_an_issue_and_ending_closes_it(self) -> None:
        pull = self.open_df_pull()
        self.tick()
        self.merge_link(self.linked(), at=NOW)
        self.tick()
        self.assertEqual(self.hub.issues, [])
        self.now = NOW + datetime.timedelta(hours=25)
        self.tick()
        self.tick()
        self.assertEqual([i.title for i in self.hub.issues], ['Bumps of 3.7-dev are paused'])
        self.hub.pulls[(DUETFIRMWARE, pull.number)] = replace(self.hub.pulls[(DUETFIRMWARE, pull.number)], state='closed')
        self.tick()
        self.assertEqual((self.hub.issues, self.hub.closed_issues), ([], [1]))

    def pause_during_a_bump(self) -> None:
        """A bump of CANlib to can2 passes after a PR's submodule PR merges, which pauses the version."""
        self.advance()
        self.tick()
        self.open_df_pull()
        self.tick()
        self.merge_link(self.linked())
        self.build('bump/3.7-dev')

    def test_a_rebase_while_paused_keeps_its_pins_without_taking_new_commits(self) -> None:
        self.pause_during_a_bump()
        self.advance(CANLIB, 'can3')
        self.branch('3.7-dev', files={'build.txt': 'a PR merged\n'})
        self.tick()
        self.assertEqual(run('log', '-1', '--format=%P', 'refs/heads/bump/3.7-dev', cwd=self.origin), self.remote('3.7-dev'))
        self.assertEqual(self.pins('bump/3.7-dev')[CANLIB_PATH], sha('can2'))

    def test_a_rebase_while_paused_never_moves_a_pin_back(self) -> None:
        self.pause_during_a_bump()
        self.advance(CANLIB, 'can3')
        self.branch('3.7-dev', {CANLIB_PATH: sha('can3')})
        self.tick()
        self.assertFalse(self.has_branch('bump/3.7-dev'), 'the version is already past the bump')

    def test_a_pull_that_cannot_be_updated_holds_back_its_version(self) -> None:
        self.open_df_pull()
        self.advance()
        with patch.object(self.hub, 'comments', side_effect=GitHubError(500, 'down')):
            status, output = self.tick()
        self.assertEqual(status, 1)
        self.assertIn('::error::', output)
        self.assertFalse(self.has_branch('bump/3.7-dev'))
