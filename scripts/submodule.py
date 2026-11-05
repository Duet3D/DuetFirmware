#!/usr/bin/env python3
# pyright: strict
"""Work with the submodules and the branches they track in .gitmodules.

    scripts/submodule.py check [REV]    check that each submodule committed in REV (default HEAD) is on its
                                        tracked branch, and how far behind it is
    scripts/submodule.py update         pull each tracked branch and merge it into the submodule's checkout
    scripts/submodule.py checkout       switch each submodule to its tracked branch
    scripts/submodule.py attach         put each submodule on a branch ending at the commit it has checked out
        [-b BRANCH] [--pull]            preferring BRANCH; with --pull, switch to BRANCH wherever it ends and
                                        fast-forward from origin
    scripts/submodule.py pr             push the submodules' branches, commit their pins on a DuetFirmware branch
        [-b BRANCH] [--base VERSION]    of the same name, and open a PR for it, from which the bot opens the
        [--draft]                       submodules' PRs (docs/PR Workflow Plan.md)
    scripts/submodule.py branch NAME    create branch NAME at the commit each submodule has checked out, and switch
        (PATH... | --all | --modified)  to it, keeping uncommitted changes; in the submodules named, all of them, or
                                        those with uncommitted changes

update, checkout and attach take submodule paths to act on only those.

Fix a check failure by merging the submodule's PR, then "scripts/submodule.py update <path>" and committing.
"""

from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from itertools import repeat
from pathlib import Path

from common.firmware import ROOT, complete, complete_with


@dataclass(frozen=True)
class Submodule:
    path: str
    url: str
    # None if .gitmodules sets none, when "git submodule update --remote" follows the remote's HEAD
    branch: str | None

    @property
    def dir(self) -> Path:
        return ROOT / self.path


def git(*args: str, cwd: str | os.PathLike[str] | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(['git', *args], cwd=ROOT if cwd is None else cwd, capture_output=True, text=True)


def submodules(rev: str | None = None, paths: Sequence[str] = ()) -> list[Submodule]:
    """The submodules in .gitmodules, as in the working tree or as it was in a revision, limited to some paths."""
    source = ['--blob', f'{rev}:.gitmodules'] if rev else ['-f', '.gitmodules']
    config = git('config', *source, '--get-regexp', r'^submodule\..*\.(path|url|branch)$')
    if config.returncode != 0:
        sys.exit(f'Cannot read .gitmodules{f" in {rev}" if rev else ""}: {config.stderr.strip()}')
    settings: dict[str, dict[str, str]] = {}
    for line in config.stdout.splitlines():
        key, value = line.split(' ', 1)
        name, setting = key.removeprefix('submodule.').rsplit('.', 1)
        settings.setdefault(name, {})[setting] = value
    found = [Submodule(s.get('path', name), s['url'], s.get('branch')) for name, s in settings.items()]

    if not paths:
        return found
    wanted = {os.path.normpath(p) for p in paths}
    unknown = wanted - {s.path for s in found}
    if unknown:
        sys.exit(f'Not submodules: {", ".join(sorted(unknown))}')
    return [s for s in found if s.path in wanted]


def report(found: Sequence[Submodule], statuses: Sequence[str]) -> None:
    width = max(len(s.path) for s in found)
    for s, status in zip(found, statuses):
        print(f'  {s.path.ljust(width)}  {status}')


def initialised(s: Submodule) -> bool:
    return (s.dir / '.git').exists()


# check

def committed(rev: str) -> dict[str, str]:
    """The commit each submodule path points at in a revision."""
    tree = git('ls-tree', '-r', rev)
    if tree.returncode != 0:
        sys.exit(f'Cannot list {rev}: {tree.stderr.strip()}')
    # Lines are "<mode> <type> <object>\t<path>"; submodules are commits (gitlinks)
    return {path: info.split()[2] for info, path in (line.split('\t', 1) for line in tree.stdout.splitlines())
            if info.split()[1] == 'commit'}


def check_one(s: Submodule, commit: str) -> tuple[bool, str]:
    """Whether a submodule's commit is on its tracked branch, and how far behind the branch it is or why not."""
    branch = s.branch or 'HEAD'
    with tempfile.TemporaryDirectory() as repo:
        git('init', '--bare', '--quiet', cwd=repo)
        fetch = git('fetch', '--quiet', '--filter=tree:0', s.url, branch, cwd=repo)
        if fetch.returncode != 0:
            return False, f'cannot fetch {branch} from {s.url}: {fetch.stderr.strip()}'
        # Exits 1 if the commit is not an ancestor, 128 if the fetch did not bring it at all
        if git('merge-base', '--is-ancestor', commit, 'FETCH_HEAD', cwd=repo).returncode != 0:
            return False, f'not on {branch}'
        behind = int(git('rev-list', '--count', f'{commit}..FETCH_HEAD', cwd=repo).stdout)
    return True, f'on {branch}, ' + (f'{behind} commit{"s" if behind != 1 else ""} behind' if behind else 'up to date')


def check(rev: str) -> int:
    found = submodules(rev)
    commits = committed(rev)
    for s in found:
        if s.path not in commits:
            sys.exit(f'.gitmodules lists {s.path}, but {rev} has no submodule there')
    with ThreadPoolExecutor() as pool:
        results = list(pool.map(check_one, found, (commits[s.path] for s in found)))

    report(found, [f'{commits[s.path][:12]}  {status}' for s, (_, status) in zip(found, results)])
    failed = [(s, status) for s, (ok, status) in zip(found, results) if not ok]
    if not failed:
        return 0
    if os.environ.get('GITHUB_ACTIONS') == 'true':
        for s, problem in failed:
            print(f'::error title=Submodule not on its tracked branch::{s.path} {commits[s.path][:12]} {problem}')
    print(f'\n{len(failed)} submodule(s) not on their tracked branch. Merge their PRs, then run\n'
          f'  scripts/submodule.py update {" ".join(s.path for s, _ in failed)}\n'
          'and commit the new pointers.')
    return 1


# update

def update(paths: Sequence[str]) -> int:
    """Merge each tracked branch into the checkout, so local work is kept; a detached HEAD stays detached."""
    found = submodules(paths=paths)
    return subprocess.run(['git', 'submodule', 'update', '--remote', '--merge', '--', *(s.path for s in found)],
                          cwd=ROOT).returncode


# checkout

def checkout_one(s: Submodule) -> tuple[bool, str]:
    if not initialised(s):
        return True, 'not initialised, skipped'
    if not s.branch:
        return True, 'no tracked branch in .gitmodules, skipped'
    # Fetch first, so a branch only on origin can be created to track it
    git('fetch', '--quiet', 'origin', cwd=s.dir)
    if git('symbolic-ref', '--quiet', '--short', 'HEAD', cwd=s.dir).stdout.strip() == s.branch:
        return True, f'already on {s.branch}'
    result = git('switch', '--quiet', s.branch, cwd=s.dir)
    if result.returncode != 0:
        return False, f'cannot switch to {s.branch}: {result.stderr.strip()}'
    return True, f'switched to {s.branch}'


def checkout(paths: Sequence[str]) -> int:
    found = submodules(paths=paths)
    with ThreadPoolExecutor() as pool:
        results = list(pool.map(checkout_one, found))
    report(found, [status for _, status in results])
    return 0 if all(ok for ok, _ in results) else 1


# attach

def refs_at_head(cwd: Path, namespace: str) -> list[str]:
    """Short names of the branches under a ref namespace whose tips are HEAD."""
    refs = git('for-each-ref', '--points-at', 'HEAD', '--format=%(refname)', namespace, cwd=cwd).stdout.split()
    # origin/HEAD is an alias for one of the others, not a branch
    return [r.removeprefix(namespace) for r in refs if r != f'{namespace}HEAD']


def branch_exists(cwd: Path, ref: str) -> bool:
    return git('rev-parse', '--verify', '--quiet', ref, cwd=cwd).returncode == 0


def switch(cwd: Path, branch: str) -> str | None:
    """Switch to a local branch, or create one tracking origin's; why not if that fails."""
    track = [] if branch_exists(cwd, f'refs/heads/{branch}') else ['--track', f'origin/{branch}']
    result = git('switch', '--quiet', *track, *([] if track else [branch]), cwd=cwd)
    return None if result.returncode == 0 else f'cannot switch to {branch}: {result.stderr.strip()}'


def fast_forward(cwd: Path, branch: str) -> tuple[bool, str]:
    """Fast-forward the checked-out branch to origin's, and say how far it moved."""
    upstream = f'refs/remotes/origin/{branch}'
    if not branch_exists(cwd, upstream):
        return True, 'not on origin, not pulled'
    behind = int(git('rev-list', '--count', f'HEAD..{upstream}', cwd=cwd).stdout)
    if not behind:
        return True, 'up to date with origin'
    if git('merge-base', '--is-ancestor', 'HEAD', upstream, cwd=cwd).returncode != 0:
        return False, f'has diverged from origin/{branch}, not pulled; merge or rebase it by hand'
    result = git('merge', '--ff-only', '--quiet', upstream, cwd=cwd)
    if result.returncode != 0:
        # Usually local changes that the new commits would overwrite
        return False, f'cannot fast-forward to origin/{branch}: {" ".join(result.stderr.split())}'
    return True, f'pulled {behind} commit{"s" if behind != 1 else ""}'


def attach_one(s: Submodule, branch: str | None = None, pull: bool = False) -> tuple[bool, str]:
    """Switch a submodule to the preferred branch ending at its commit, so its files are unchanged.
    The given branch wins, then the tracked branch, then the branch already checked out, then a local branch,
    then one on origin.

    With pull, the given branch is switched to wherever it ends, and the branch checked out is then
    fast-forwarded to origin's, so the commit can change."""
    if not initialised(s):
        return True, 'not initialised, skipped'
    fetch = git('fetch', '--quiet', 'origin', cwd=s.dir)
    if fetch.returncode != 0:
        return False, f'cannot fetch origin: {fetch.stderr.strip()}'

    head = git('rev-parse', '--short=12', 'HEAD', cwd=s.dir).stdout.strip()
    current = git('symbolic-ref', '--quiet', '--short', 'HEAD', cwd=s.dir).stdout.strip() or None
    local = refs_at_head(s.dir, 'refs/heads/')
    remote = refs_at_head(s.dir, 'refs/remotes/origin/')
    candidates = list(dict.fromkeys([*local, *remote]))

    if pull and branch and branch != current and (branch_exists(s.dir, f'refs/heads/{branch}')
                                                  or branch_exists(s.dir, f'refs/remotes/origin/{branch}')):
        chosen, others = branch, []
    elif candidates:
        preferred = [b for b in (branch, s.branch, current) if b in candidates]
        chosen = (preferred or candidates)[0]
        others = [b for b in candidates if b != chosen]
        if chosen not in local and chosen != current and branch_exists(s.dir, f'refs/heads/{chosen}') and not pull:
            # A local branch of that name exists but has moved on from origin's: switching would change the files
            return True, f'origin/{chosen} ends at {head}, but local {chosen} does not; skipped'
    else:
        containing = git('branch', '-r', '--contains', 'HEAD', '--format=%(refname:short)', cwd=s.dir).stdout.split()
        containing = [b for b in containing if b not in ('origin/HEAD', 'origin')]
        return True, (f'{head} is not the tip of any branch, left as it is'
                      + (f'; it is on {", ".join(containing)}' if containing else ''))

    if chosen == current:
        status = f'already on {chosen}'
    else:
        error = switch(s.dir, chosen)
        if error:
            return False, error
        status = f'switched to {chosen}'
    ok = True
    if pull:
        ok, pulled = fast_forward(s.dir, chosen)
        status += f', {pulled}'
    now = git('rev-parse', '--short=12', 'HEAD', cwd=s.dir).stdout.strip()
    status += f' at {now}' + (f', was {head}' if now != head else '')
    return ok, status + (f' (also ends here: {", ".join(others)})' if others else '')


def attach(paths: Sequence[str], branch: str | None, pull: bool) -> int:
    found = submodules(paths=paths)
    with ThreadPoolExecutor() as pool:
        results = list(pool.map(attach_one, found, repeat(branch), repeat(pull)))
    report(found, [status for _, status in results])
    return 0 if all(ok for ok, _ in results) else 1


# branch

def has_changes(s: Submodule) -> bool:
    """Whether an initialised submodule has uncommitted changes, including untracked files."""
    return bool(git('status', '--porcelain', cwd=s.dir).stdout)


def branch_one(s: Submodule, name: str) -> tuple[bool, str]:
    if not initialised(s):
        return True, 'not initialised, skipped'
    # Fetch first, so a branch only on origin is not created again from here; offline it just goes unnoticed
    git('fetch', '--quiet', 'origin', cwd=s.dir)
    if git('symbolic-ref', '--quiet', '--short', 'HEAD', cwd=s.dir).stdout.strip() == name:
        return True, f'already on {name}'
    if branch_exists(s.dir, f'refs/remotes/origin/{name}'):
        return False, f'{name} is already on origin, use "attach --branch {name} --pull"'
    result = git('switch', '--quiet', '--create', name, cwd=s.dir)
    if result.returncode != 0:
        return False, f'cannot create {name}: {result.stderr.strip()}'
    return True, f'created {name} at {git("rev-parse", "--short=12", "HEAD", cwd=s.dir).stdout.strip()}'


def branch(name: str, paths: Sequence[str], modified: bool) -> int:
    found = submodules(paths=paths)
    if modified:
        # An uninitialised submodule is an empty directory, where git status would describe the superproject
        found = [s for s in found if initialised(s) and has_changes(s)]
        if not found:
            print('No submodules have uncommitted changes')
            return 0
    with ThreadPoolExecutor() as pool:
        results = list(pool.map(branch_one, found, repeat(name)))
    report(found, [status for _, status in results])
    return 0 if all(ok for ok, _ in results) else 1


# pr

VERSION_BRANCH = re.compile(r'[0-9]+(\.[0-9]+)*-dev')
DUETFIRMWARE = 'https://github.com/Duet3D/DuetFirmware'


def head_commit(cwd: Path) -> str:
    return git('rev-parse', 'HEAD', cwd=cwd).stdout.strip()


def current_branch(cwd: Path | None = None) -> str | None:
    return git('symbolic-ref', '--quiet', '--short', 'HEAD', cwd=cwd).stdout.strip() or None


def is_feature_branch(branch: str | None, s: Submodule) -> bool:
    return branch is not None and branch != s.branch


def base_of(name: str) -> str:
    """The version branch that the superproject's HEAD is closest to."""
    if VERSION_BRANCH.fullmatch(name):
        return name
    refs = git('for-each-ref', '--format=%(refname:lstrip=3)', 'refs/remotes/origin').stdout.split()
    versions = [ref for ref in refs if VERSION_BRANCH.fullmatch(ref)]
    if not versions:
        sys.exit('Cannot tell which version this is for: use --base')
    return min(versions, key=lambda v: int(git('rev-list', '--count', f'origin/{v}..HEAD').stdout))


def changed_submodules(paths: Sequence[str]) -> tuple[list[Submodule], list[Submodule]]:
    """The submodules whose commit differs from the superproject's pin, and those of them and the
    others that are on a feature branch, which is what there is to push. Exits if one cannot be used."""
    pins = committed('HEAD')
    moved: list[Submodule] = []
    feature: list[Submodule] = []
    problems: list[str] = []
    for s in filter(initialised, submodules(paths=paths)):
        branch = current_branch(s.dir)
        changed = head_commit(s.dir) != pins.get(s.path)
        if changed:
            moved.append(s)
            if has_changes(s):
                problems.append(f'{s.path} has uncommitted changes: commit them or stash them')
            elif not is_feature_branch(branch, s):
                problems.append(f'{s.path} is on {branch or "a detached HEAD"}, not a feature branch: '
                                'use "scripts/submodule.py branch <name>"')
        if changed or is_feature_branch(branch, s):
            feature.append(s)
    if problems:
        sys.exit('\n'.join(problems))
    return moved, feature


def branch_for_pr(name: str | None, current: str, feature: Sequence[Submodule]) -> str:
    """The superproject branch to use: as given, the one it is on, or the one its submodules are on."""
    if name:
        return name
    if not VERSION_BRANCH.fullmatch(current):
        return current
    branches = {current_branch(s.dir) for s in feature}
    if len(branches) != 1:
        sys.exit('Nothing says what to call the branch: use --branch')
    found = branches.pop()
    assert found is not None
    return found


def open_pr(name: str, base: str, draft: bool) -> int:
    """Opens a PR of a pushed branch, unless it has one. Without gh, says where to open it."""
    if shutil.which('gh') is None:
        print(f'Open the PR at {DUETFIRMWARE}/compare/{base}...{name}?expand=1')
        return 0
    existing = subprocess.run(['gh', 'pr', 'view', name, '--json', 'url', '--jq', '.url'], cwd=ROOT, capture_output=True, text=True)
    if existing.returncode == 0:
        print(f'Updated {existing.stdout.strip()}')
        return 0
    return subprocess.run(['gh', 'pr', 'create', '--base', base, '--head', name, '--fill', *(['--draft'] if draft else [])],
                          cwd=ROOT).returncode


def pr(paths: Sequence[str], name: str | None, base: str | None, draft: bool) -> int:
    moved, feature = changed_submodules(paths)
    current = current_branch()
    if current is None:
        sys.exit('DuetFirmware is on a detached HEAD: switch to a branch')
    if not feature and VERSION_BRANCH.fullmatch(current):
        sys.exit('Nothing to open a PR for: no submodule is on a feature branch, and this is a version branch')
    branch = branch_for_pr(name, current, feature)
    base = base or base_of(current)

    for s in feature:
        pushed = git('push', '--quiet', '--set-upstream', 'origin', str(current_branch(s.dir)), cwd=s.dir)
        if pushed.returncode != 0:
            sys.exit(f'Cannot push {s.path}: {pushed.stderr.strip()}')
    if branch != current:
        switched = git('switch', '--quiet', '--create', branch)
        if switched.returncode != 0:
            sys.exit(f'Cannot create {branch}: {switched.stderr.strip()}')
    if moved:
        names = ', '.join(s.path.rsplit('/', 1)[-1] for s in moved)
        locations = [s.path for s in moved]
        result = git('commit', '--quiet', '-m', f'chore: update {names}', '--', *locations)
        if result.returncode != 0:
            sys.exit(f'Cannot commit the pins: {result.stderr.strip()}')
    pushed = git('push', '--quiet', '--set-upstream', 'origin', branch)
    if pushed.returncode != 0:
        sys.exit(f'Cannot push {branch}: {pushed.stderr.strip()}')
    return open_pr(branch, base, draft)


def revisions() -> list[str]:
    """The superproject's branches and tags, for check."""
    return ['HEAD', *git('for-each-ref', '--format=%(refname:short)', 'refs/heads', 'refs/remotes', 'refs/tags').stdout.split()]


def branch_names() -> list[str]:
    """The local and origin branches of the initialised submodules, for attach --branch."""
    names: set[str] = set()
    for s in filter(initialised, submodules()):
        refs = git('for-each-ref', '--format=%(refname:lstrip=2)', 'refs/heads', 'refs/remotes/origin', cwd=s.dir).stdout
        names.update(ref.removeprefix('origin/') for ref in refs.split())
    return sorted(names - {'HEAD'})


def main(argv: Sequence[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest='command', required=True)
    check_parser = commands.add_parser('check', help='check each submodule is on its tracked branch')
    complete_with(check_parser.add_argument('rev', nargs='?', default='HEAD', help='the superproject revision to check (default: HEAD)'), revisions)
    subparsers: dict[str, argparse.ArgumentParser] = {}
    for name, description in (('update', 'merge each tracked branch into the submodule'),
                              ('checkout', 'switch each submodule to its tracked branch'),
                              ('attach', 'put each submodule on a branch ending at its commit')):
        subparsers[name] = commands.add_parser(name, help=description)
        complete_with(subparsers[name].add_argument('paths', nargs='*', help='submodules to act on (default: all)'), lambda: [s.path for s in submodules()])
    complete_with(subparsers['attach'].add_argument('--branch', '-b', help='prefer this branch, above the tracked one'), branch_names)
    subparsers['attach'].add_argument('--pull', action='store_true',
                                      help='switch to --branch wherever it ends, then fast-forward the branch '
                                           'from origin; this can change the commit')
    branch_parser = commands.add_parser('branch', help='create a branch in some submodules and switch to it')
    branch_parser.add_argument('name', help='the branch to create')
    complete_with(branch_parser.add_argument('paths', nargs='*', help='submodules to act on'), lambda: [s.path for s in submodules()])
    branch_parser.add_argument('-a', '--all', action='store_true', help='every submodule')
    branch_parser.add_argument('-m', '--modified', action='store_true', help='every submodule with uncommitted changes')
    pr_parser = commands.add_parser('pr', help="push the submodules' branches and open a DuetFirmware PR of their pins")
    complete_with(pr_parser.add_argument('paths', nargs='*', help='submodules to act on (default: all)'), lambda: [s.path for s in submodules()])
    pr_parser.add_argument('--branch', '-b', help="the DuetFirmware branch (default: the one it is on, or the submodules')")
    pr_parser.add_argument('--base', help='the version branch to open it against (default: the closest)')
    pr_parser.add_argument('--draft', action='store_true', help='open it as a draft')
    complete(parser)
    args = parser.parse_args(argv)

    if args.command == 'check':
        return check(args.rev)
    if args.command == 'attach':
        return attach(args.paths, args.branch, args.pull)
    if args.command == 'pr':
        return pr(args.paths, args.branch, args.base, args.draft)
    if args.command == 'branch':
        if sum(map(bool, (args.paths, args.all, args.modified))) != 1:
            branch_parser.error('give submodule paths, --all or --modified, and only one of them')
        return branch(args.name, args.paths, args.modified)
    return {'update': update, 'checkout': checkout}[args.command](args.paths)


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
