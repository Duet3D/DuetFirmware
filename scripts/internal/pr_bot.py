#!/usr/bin/env python3
# pyright: strict
"""The bot behind docs/PR Workflow Plan.md: run by .github/workflows/pr-bot.yml, not by people.

Each run looks at how things stand and does what is due, so it does not matter how often it runs or
what started it, and a run that fails is made good by the next. It keeps

    each open DuetFirmware PR that changes a pin: a linked PR in that submodule, the pin on what that
    PR holds, then on the commit it merged as, the PR free of conflicts over its pins, the build's
    result on the submodule PR, and auto-merge on once every submodule PR has merged
    each version branch (3.7-dev): its pins on the branches its .gitmodules tracks, through a commit
    on bump/<version> that lands when it builds, and which fails as a PR

What the bot knows of a PR's links is in a comment of its own on the PR, the only state it keeps.

This runs with write access to every Duet3D repository, so it treats what is in a PR as data: it uses
only git's plumbing, which needs no checkout, and never runs anything from a branch.

Needs GH_TOKEN, the GitHub App's token, and GITHUB_REPOSITORY, and is run from a clone with full
history. PR_BOT_NAME is the App's login, as in the comments it writes (my-app[bot]).
"""

from __future__ import annotations

import datetime
import json
import os
import re
import subprocess
import sys
import tempfile
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path

import submodule
from common.github import Comment, GitHub, GitHubError, Pull
from submodule import Submodule

BUILD_WORKFLOW = 'build.yml'
BUILD_STATUS = 'DuetFirmware build'
BUMP_PREFIX = 'bump/'
BUMP_SUBJECT = 'chore(bump): update'
MARKER = '<!-- pr-bot '
MARKER_END = ' -->'
MAX_SUBJECTS = 20
PAUSE_LIMIT = datetime.timedelta(days=1)
VERSION = re.compile(r'[0-9]+(\.[0-9]+)*-dev')
GITHUB_URL = re.compile(r'github\.com[:/](?P<repository>[^/]+/[^/]+?)(\.git)?/?$')
Clock = Callable[[], datetime.datetime]


class BotError(Exception):
    """Something the bot cannot do, for the log."""


def log(message: str) -> None:
    print(message, flush=True)


def git(*args: str, env: Mapping[str, str] | None = None, check: bool = True) -> str:
    result = subprocess.run(['git', *args], cwd=submodule.ROOT, capture_output=True, text=True,
                            env={**os.environ, **(env or {})})
    if check and result.returncode != 0:
        raise BotError(f'git {" ".join(args)}: {result.stderr.strip()}')
    return result.stdout.strip()


def succeeds(*args: str) -> bool:
    return subprocess.run(['git', *args], cwd=submodule.ROOT, capture_output=True).returncode == 0


def rev(name: str) -> str | None:
    """The commit a name is at, None if it does not exist."""
    return git('rev-parse', '--verify', '--quiet', f'{name}^{{commit}}', check=False) or None


def is_ancestor(commit: str, of: str) -> bool:
    return succeeds('merge-base', '--is-ancestor', commit, of)


def repository_of(s: Submodule) -> str:
    match = GITHUB_URL.search(s.url)
    if match is None:
        raise BotError(f'{s.path} is not on GitHub: {s.url}')
    return match['repository']


def name_of(path: str) -> str:
    return path.rsplit('/', 1)[-1]


def with_pins(tree: str, pins: Mapping[str, str]) -> str:
    """A tree with these submodules at these commits. A temporary index needs no checkout, which also
    means nothing from the branches is ever written to disk."""
    with tempfile.TemporaryDirectory() as directory:
        env = {'GIT_INDEX_FILE': str(Path(directory) / 'index')}
        git('read-tree', tree, env=env)
        for path, sha in pins.items():
            git('update-index', '--add', '--cacheinfo', f'160000,{sha},{path}', env=env)
        return git('write-tree', env=env)


@dataclass(frozen=True)
class Move:
    """A submodule's pin moving forward."""
    path: str
    old: str
    new: str
    subjects: tuple[str, ...]
    total: int


@dataclass
class State:
    """The links of a PR: the PR of each submodule path, and the last build result given to each."""
    links: dict[str, int] = field(default_factory=lambda: dict[str, int]())
    reported: dict[str, str] = field(default_factory=lambda: dict[str, str]())


@dataclass(frozen=True)
class Link:
    path: str
    pull: Pull


@dataclass
class PullWork:
    """What updating a PR found to do."""
    pins: dict[str, str] = field(default_factory=lambda: dict[str, str]())
    links: list[Link] = field(default_factory=lambda: list[Link]())
    problems: list[str] = field(default_factory=lambda: list[str]())


class Bot:
    def __init__(self, hub: GitHub, repository: str, name: str, now: Clock) -> None:
        self.hub = hub
        self.repository = repository
        self.name = name
        self.now = now
        self.identity = {'GIT_AUTHOR_NAME': name, 'GIT_AUTHOR_EMAIL': f'{name}@users.noreply.github.com',
                         'GIT_COMMITTER_NAME': name, 'GIT_COMMITTER_EMAIL': f'{name}@users.noreply.github.com'}

    def run(self) -> int:
        # Recursing would look for every submodule commit in the history, and the submodules are not cloned
        git('fetch', '--quiet', '--prune', '--no-recurse-submodules', 'origin', '+refs/heads/*:refs/remotes/origin/*')
        versions = [b.removeprefix('origin/') for b in git('for-each-ref', '--format=%(refname:lstrip=2)', 'refs/remotes/origin').split()]
        versions = sorted(b for b in versions if VERSION.fullmatch(b))
        paused: dict[str, datetime.datetime] = {}
        unsure: set[str] = set()  # A PR that failed could be pausing its version
        failed = False
        for pull in self.hub.open_pulls(self.repository):
            if not self.manages(pull, versions):
                continue
            try:
                since = self.update_pull(pull)
            except (BotError, GitHubError) as e:
                log(f'::error::{pull.link}: {e}')
                failed = True
                unsure.add(pull.base)
                continue
            if since is not None:
                paused[pull.base] = min(since, paused.get(pull.base, since))
        for version in versions:
            if version in unsure:
                log(f'{version}: not bumping, as a PR could not be updated')
                continue
            try:
                self.update_version(version, paused.get(version))
            except (BotError, GitHubError) as e:
                log(f'::error::{version}: {e}')
                failed = True
        return 1 if failed else 0

    def manages(self, pull: Pull, versions: Iterable[str]) -> bool:
        """Only PRs from branches here: the bot cannot push to a fork's, and bumps look after themselves."""
        if pull.base not in versions or pull.head_ref.startswith(BUMP_PREFIX):
            return False
        if pull.head_repository != self.repository:
            log(f'{pull.link}: from a fork, skipped')
            return False
        return True

    # Pull requests

    def update_pull(self, pull: Pull) -> datetime.datetime | None:
        """Brings a PR up to date, and returns when its first submodule PR merged, which is when it
        began to pause bumps of its version, None if none has."""
        base = f'origin/{pull.base}'
        fork_point = git('merge-base', base, pull.head_sha)
        tracked = {s.path: s for s in submodule.submodules(base)}
        pins = submodule.committed(pull.head_sha)
        before = submodule.committed(fork_point)
        changed = {path: sha for path, sha in pins.items() if before.get(path) != sha and path in tracked}
        comment, state = self.load_state(pull)
        if not changed and comment is None:
            return None

        work = PullWork()
        for path, pin in sorted(changed.items()):
            self.update_link(pull, tracked[path], pin, state, work)
        state.links = {link.path: link.pull.number for link in work.links}
        moved = self.commit_changes(pull, base, changed, work)
        self.report_build(pull, work, state, changed)
        self.save_state(pull, comment, state, work)

        merged = [link.pull.merged_at for link in work.links if link.pull.merged_at is not None]
        if work.links and len(merged) == len(work.links) and not moved and not work.problems and not pull.draft:
            self.merge_when_ready(pull, fork_point, changed)
        return min(merged, default=None)

    def update_link(self, pull: Pull, s: Submodule, pin: str, state: State, work: PullWork) -> None:
        """Keeps one changed pin and its submodule PR in step, opening the PR if it has none."""
        repository = repository_of(s)
        number = state.links.get(s.path)
        if number is not None:
            linked = self.hub.pull(repository, number)
            if linked.state == 'open':
                work.links.append(Link(s.path, linked))
                if pin != linked.head_sha:
                    work.pins[s.path] = linked.head_sha
                return
            if linked.merged and pin == linked.head_sha:
                # Squash and rebase merges leave the PR's own commits off the tracked branch
                work.links.append(Link(s.path, linked))
                if linked.merge_commit_sha is not None and linked.merge_commit_sha != pin:
                    work.pins[s.path] = linked.merge_commit_sha
                return
            if linked.merged and (pin == linked.merge_commit_sha or self.on_tracked(repository, s, pin)):
                work.links.append(Link(s.path, linked))
                return
            if not linked.merged and pin == linked.head_sha:
                work.links.append(Link(s.path, linked))
                work.problems.append(f'{linked.link} was closed without merging, so `{s.path}` cannot land at this pin.')
                return
            # The pin has moved on to a commit that link does not hold, so needs a PR of its own
        if not self.on_tracked(repository, s, pin):
            self.open_link(pull, s, pin, work)

    def on_tracked(self, repository: str, s: Submodule, sha: str) -> bool:
        if s.branch is None:
            raise BotError(f'{s.path} has no tracked branch in .gitmodules')
        try:
            return self.hub.compare(repository, s.branch, sha).status in ('behind', 'identical')
        except GitHubError as e:
            if e.status != 404:
                raise
            return False  # GitHub does not have the commit, which open_link will say

    def open_link(self, pull: Pull, s: Submodule, pin: str, work: PullWork) -> None:
        """Links the PR that already holds this commit, or opens one from the branch that ends at it."""
        repository = repository_of(s)
        try:
            existing = next((p for p in self.hub.pulls_of_commit(repository, pin)
                             if p.state == 'open' and p.base == s.branch and p.head_sha == pin), None)
            branches = [b for b in self.hub.branches_at(repository, pin) if b != s.branch]
        except GitHubError as e:
            if e.status not in (404, 422):
                raise
            work.problems.append(f'`{s.path}` is pinned to `{pin[:12]}`, which {repository} does not have. Push it to a branch.')
            return
        if existing is not None:
            work.links.append(Link(s.path, existing))
            return
        if not branches:
            work.problems.append(f'`{s.path}` is pinned to `{pin[:12]}`, which is not the latest commit of any branch in '
                                 f'{repository}, so no PR can be opened for it. Push it to a branch.')
            return
        branch = pull.head_ref if pull.head_ref in branches else branches[0]
        body = f'{pull.body}\n\n---\nPart of {pull.link}, which lands this change in DuetFirmware.'
        assert s.branch is not None
        linked = self.hub.create_pull(repository, pull.title, body.strip(), branch, s.branch, pull.draft)
        log(f'{pull.link}: opened {linked.link}')
        work.links.append(Link(s.path, linked))

    def commit_changes(self, pull: Pull, base: str, changed: Mapping[str, str], work: PullWork) -> bool:
        """Pushes the pins that have to move, and merges the version branch if the PR conflicts with
        it over its own pins, as GitHub does not build a conflicted PR. Returns whether it pushed."""
        tree, conflicts = self.merge_preview(pull.head_sha, base)
        parents = [pull.head_sha]
        message = f'chore: update pins of {", ".join(name_of(p) for p in sorted(work.pins))}'
        if conflicts - changed.keys():
            work.problems.append(f'Conflicts with `{pull.base}` in {", ".join(f"`{p}`" for p in sorted(conflicts))}: '
                                 f'merge `{pull.base}` into this branch to resolve them.')
            conflicts = set[str]()
        if conflicts:
            parents.append(git('rev-parse', base))
            pins = {**{p: changed[p] for p in conflicts}, **work.pins}
            message = f"chore: merge {pull.base}, keeping this PR's pins"
        elif work.pins:
            tree = git('rev-parse', f'{pull.head_sha}^{{tree}}')
            pins = work.pins
        else:
            return False
        commit = git('commit-tree', with_pins(tree, pins), *[a for p in parents for a in ('-p', p)], '-m', message,
                     env=self.identity)
        if not self.push(commit, pull.head_ref):
            # It may have moved since this run began, or the App lacks the workflows permission
            work.problems.append(f'Could not push to `{pull.head_ref}`. The bot will try again.')
            return False
        log(f'{pull.link}: {message}')
        return True

    def merge_preview(self, head: str, base: str) -> tuple[str, set[str]]:
        """The tree of merging base into head, and the paths that conflict."""
        result = subprocess.run(['git', 'merge-tree', '--write-tree', '--name-only', '--no-messages', head, base],
                                cwd=submodule.ROOT, capture_output=True, text=True)
        if result.returncode > 1:
            raise BotError(f'git merge-tree: {result.stderr.strip()}')
        lines = result.stdout.splitlines()
        return lines[0], {line for line in lines[1:] if line}

    def report_build(self, pull: Pull, work: PullWork, state: State, changed: Mapping[str, str]) -> None:
        """Gives each open submodule PR the result of the build of the pins that match it."""
        run = self.hub.latest_run(self.repository, BUILD_WORKFLOW, pull.head_sha)
        if run is None:
            return
        result = 'pending' if not run.completed else 'success' if run.success else 'failure'
        for link in work.links:
            sha = link.pull.head_sha
            report = f'{sha} {result} {run.url}'
            if link.pull.state != 'open' or changed.get(link.path) != sha or state.reported.get(link.path) == report:
                continue
            self.hub.set_status(link.pull.repository, sha, result, BUILD_STATUS, f'Build of {pull.link}', run.url)
            state.reported[link.path] = report

    def merge_when_ready(self, pull: Pull, fork_point: str, changed: Mapping[str, str]) -> None:
        """Merges a PR whose submodule PRs have all merged, once its checks pass. The code in a PR of
        only pins was reviewed in the submodules; any other change needs a review here. Failing here
        holds nothing else up, and the next run tries again."""
        files = git('diff', '--name-only', fork_point, pull.head_sha).split('\n')
        try:
            if not set(files) <= changed.keys() and not self.hub.approved(self.repository, pull.number):
                return
            current = self.hub.pull(self.repository, pull.number)
            if current.head_sha != pull.head_sha or current.auto_merge:
                return
            if current.mergeable_state == 'clean':
                self.hub.merge(current)
                log(f'{pull.link}: merged')
            else:
                self.hub.enable_auto_merge(current)
                log(f'{pull.link}: auto-merge enabled')
        except GitHubError as e:
            log(f'::warning::{pull.link}: cannot merge yet: {e}')

    def load_state(self, pull: Pull) -> tuple[Comment | None, State]:
        """The bot's comment on a PR and what it holds. Anyone can write a comment that looks like it,
        and links decide which commits the bot pins, so only the bot's own are believed."""
        for comment in self.hub.comments(self.repository, pull.number):
            if comment.author == self.name and comment.body.startswith(MARKER):
                data = json.loads(comment.body[len(MARKER):comment.body.index(MARKER_END)])
                return comment, State(data['links'], data['reported'])
        return None, State()

    def save_state(self, pull: Pull, comment: Comment | None, state: State, work: PullWork) -> None:
        data = json.dumps({'links': state.links, 'reported': state.reported})
        lines = [f'{MARKER}{data}{MARKER_END}', '**Submodule PRs**', '']
        for link in work.links:
            status = 'merged' if link.pull.merged else link.pull.state
            lines.append(f'- `{link.path}`: {link.pull.url} ({status})')
        if not work.links:
            lines.append('None are needed.')
        if work.problems:
            lines += ['', '**Needs attention**', '', *(f'- {problem}' for problem in work.problems)]
        body = '\n'.join(lines)
        if comment is None:
            self.hub.create_comment(self.repository, pull.number, body)
        elif comment.body != body:
            self.hub.update_comment(self.repository, comment.id, body)

    # Version branches

    def update_version(self, version: str, paused: datetime.datetime | None) -> None:
        """Takes one step of bumping a version: start a bump, wait for its build, or act on the result."""
        self.report_pause(version, paused)
        base = f'origin/{version}'
        branch = f'{BUMP_PREFIX}{version}'
        bump = rev(f'origin/{branch}')
        if bump is not None and (is_ancestor(bump, base) or not git('diff', '--name-only', base, bump)):
            # It landed, by fast-forward or through its PR
            self.delete(branch)
            bump = None
        if bump is None:
            if paused is None:
                self.commit_bump(version, branch, git('rev-parse', base), submodule.committed(base))
            return

        run = self.hub.latest_run(self.repository, BUILD_WORKFLOW, bump)
        if run is None or not run.completed:
            log(f'{version}: {branch} is building')
            return
        current = is_ancestor(base, bump)
        unreviewed = self.needs_review(base, bump)
        if run.success and unreviewed:
            self.open_bump_pull(version, branch, 'needs a review, as it has commits that are not the bot\'s', run.url)
        elif run.success and not current:
            self.rebuild(version, branch, bump, paused)
        elif run.success:
            if self.push(bump, version):
                log(f'{version}: landed {bump[:12]}')
                self.delete(branch)
            else:
                log(f'{version}: fast-forward refused, the next run will rebase')
        else:
            self.open_bump_pull(version, branch, 'failed to build', run.url)
            if not current and not unreviewed:
                self.rebuild(version, branch, bump, paused)
            elif paused is None:
                self.commit_bump(version, branch, bump, submodule.committed(bump))

    def needs_review(self, base: str, bump: str) -> bool:
        """Whether a bump has commits made by someone else, which must not land without a review."""
        return any(author != self.name for author in git('log', '--format=%an', f'{base}..{bump}').splitlines())

    def rebuild(self, version: str, branch: str, bump: str, paused: datetime.datetime | None) -> None:
        """Remakes a bump on the version branch, which has moved. While paused it can only keep the
        pins it had, unless a PR has since taken one further."""
        base = f'origin/{version}'
        moves = self.moves(version, submodule.committed(base), submodule.committed(bump) if paused is not None else None)
        if not moves:
            self.delete(branch)
            return
        commit = self.bump_commit(git('rev-parse', base), moves)
        self.push(commit, branch, force=True)
        log(f'{version}: rebased {branch}')

    def commit_bump(self, version: str, branch: str, parent: str, pins: Mapping[str, str]) -> None:
        """Commits the tracked branches' latest commits on parent, if any moved, starting a build."""
        moves = self.moves(version, pins)
        if moves:
            self.push(self.bump_commit(parent, moves), branch)
            log(f'{version}: bumping {", ".join(name_of(p) for p in sorted(moves))}')

    def moves(self, version: str, pins: Mapping[str, str], targets: Mapping[str, str] | None = None) -> dict[str, Move]:
        """The submodules whose targets, by default their tracked branches, are ahead of pins, so a
        pin never moves back. A branch that is neither ahead nor behind was rewritten: that is for a
        person to look at."""
        found: dict[str, Move] = {}
        for s in submodule.submodules(f'origin/{version}'):
            if s.branch is None or s.path not in pins:
                continue
            repository = repository_of(s)
            target = self.hub.branch_sha(repository, s.branch) if targets is None else targets[s.path]
            if target == pins[s.path]:
                continue
            comparison = self.hub.compare(repository, pins[s.path], target)
            if comparison.status == 'ahead':
                found[s.path] = Move(s.path, pins[s.path], target, comparison.subjects, comparison.total)
            elif comparison.status == 'diverged':
                log(f'::warning::{version}: {s.branch} of {repository} has diverged from the pin of {s.path}')
        return found

    def bump_commit(self, parent: str, moves: Mapping[str, Move]) -> str:
        names = ', '.join(name_of(p) for p in sorted(moves))
        lines = [f'{BUMP_SUBJECT} {names}', '']
        for move in (moves[p] for p in sorted(moves)):
            lines.append(f'{name_of(move.path)} {move.old[:12]}..{move.new[:12]}')
            lines += [f'  {subject}' for subject in move.subjects[-MAX_SUBJECTS:]]
            if move.total > MAX_SUBJECTS:
                lines.append(f'  and {move.total - MAX_SUBJECTS} earlier commits')
        tree = with_pins(f'{parent}^{{tree}}', {move.path: move.new for move in moves.values()})
        return git('commit-tree', tree, '-p', parent, '-m', '\n'.join(lines), env=self.identity)

    def open_bump_pull(self, version: str, branch: str, reason: str, url: str) -> None:
        """A bump that cannot land becomes a PR, which is where a person can fix and review it."""
        if self.hub.pulls_from(self.repository, branch):
            return
        body = (f'The bump of `{version}` {reason}: {url}\n\n`{version}` stays on its last good pins. Fix a submodule on its '
                'tracked branch and the bot adds it here. A fix in DuetFirmware, such as licence data, goes on this branch.')
        pull = self.hub.create_pull(self.repository, f'Bump of {version} {reason}', body, branch, version, False)
        log(f'{version}: opened {pull.link}')

    def report_pause(self, version: str, paused: datetime.datetime | None) -> None:
        title = f'Bumps of {version} are paused'
        limit = paused is not None and self.now() - paused > PAUSE_LIMIT
        issue = self.hub.find_issue(self.repository, title) if paused is None or limit else None
        if limit and issue is None:
            body = (f'A DuetFirmware PR into `{version}` has a merged submodule PR but has not merged itself, and has not '
                    'for over a day. Bumps resume when it does: see the open PRs that pin submodules.')
            self.hub.create_issue(self.repository, title, body)
        elif paused is None and issue is not None:
            self.hub.close_issue(self.repository, issue.number)

    # Git

    def push(self, commit: str, branch: str, force: bool = False) -> bool:
        """Pushes to a branch, which fails rather than overwrites if it has moved, unless forced."""
        return succeeds('push', '--no-recurse-submodules', *(['--force'] if force else []), 'origin', f'{commit}:refs/heads/{branch}')

    def delete(self, branch: str) -> None:
        if not succeeds('push', '--no-recurse-submodules', 'origin', f':refs/heads/{branch}'):
            raise BotError(f'cannot delete {branch}')


def main() -> int:
    token = os.environ.get('GH_TOKEN')
    repository = os.environ.get('GITHUB_REPOSITORY')
    name = os.environ.get('PR_BOT_NAME')
    if not token or not repository or not name:
        sys.exit('GH_TOKEN, GITHUB_REPOSITORY and PR_BOT_NAME must be set: this runs in .github/workflows/pr-bot.yml')
    return Bot(GitHub(token), repository, name, lambda: datetime.datetime.now(datetime.UTC)).run()


if __name__ == '__main__':
    sys.exit(main())
