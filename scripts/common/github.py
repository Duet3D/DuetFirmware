# pyright: strict
"""The parts of GitHub's REST API that scripts/internal/pr_bot.py uses. Standard library only, as the
bot runs on a plain runner, not in the devcontainer."""

from __future__ import annotations

import datetime
import json
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Any

API = 'https://api.github.com'
PAGE = 100


class GitHubError(Exception):
    """A request GitHub refused."""
    def __init__(self, status: int, message: str) -> None:
        super().__init__(f'GitHub said {status}: {message}')
        self.status = status


@dataclass(frozen=True)
class Pull:
    """A pull request. mergeable_state is only known when it was fetched alone."""
    repository: str
    number: int
    node_id: str
    url: str
    title: str
    body: str
    state: str  # open or closed; closed with merged_at set if it merged
    draft: bool
    base: str
    head_ref: str
    head_sha: str
    head_repository: str | None  # None if the fork was deleted
    merged_at: datetime.datetime | None
    merge_commit_sha: str | None
    auto_merge: bool
    mergeable_state: str | None

    @property
    def merged(self) -> bool:
        return self.merged_at is not None

    @property
    def link(self) -> str:
        return f'{self.repository}#{self.number}'


@dataclass(frozen=True)
class Comment:
    id: int
    author: str
    body: str


@dataclass(frozen=True)
class Comparison:
    """How one commit stands against another: ahead, behind, identical or diverged."""
    status: str
    url: str
    subjects: tuple[str, ...]  # of the commits the head has that the base does not, up to GitHub's limit
    total: int


@dataclass(frozen=True)
class Run:
    """A run of a workflow."""
    completed: bool
    success: bool
    url: str


@dataclass(frozen=True)
class Issue:
    number: int
    title: str


def parse_time(text: str | None) -> datetime.datetime | None:
    return datetime.datetime.fromisoformat(text) if text else None


def parse_pull(repository: str, data: dict[str, Any]) -> Pull:
    head_repository: dict[str, Any] | None = data['head'].get('repo')
    return Pull(repository, data['number'], data['node_id'], data['html_url'], data['title'], data.get('body') or '',
                data['state'], data.get('draft', False), data['base']['ref'], data['head']['ref'], data['head']['sha'],
                head_repository['full_name'] if head_repository else None, parse_time(data.get('merged_at')),
                data.get('merge_commit_sha'), bool(data.get('auto_merge')), data.get('mergeable_state'))


class GitHub:
    def __init__(self, token: str) -> None:
        self.token = token

    def request(self, method: str, path: str, body: object = None) -> Any:
        """The JSON GitHub answers with, None if it answers with nothing."""
        request = urllib.request.Request(f'{API}{path}', method=method,
                                         data=None if body is None else json.dumps(body).encode(),
                                         headers={'Accept': 'application/vnd.github+json',
                                                  'Authorization': f'Bearer {self.token}',
                                                  'Content-Type': 'application/json',
                                                  'User-Agent': 'DuetFirmware-pr-bot',
                                                  'X-GitHub-Api-Version': '2022-11-28'})
        try:
            with urllib.request.urlopen(request, timeout=60) as response:
                text = response.read().decode()
        except urllib.error.HTTPError as e:
            raise GitHubError(e.code, e.read().decode(errors='replace')) from None
        return json.loads(text) if text else None

    def pages(self, path: str) -> list[Any]:
        """Every item of a list that GitHub splits into pages."""
        items: list[Any] = []
        separator = '&' if '?' in path else '?'
        while True:
            page: list[Any] = self.request('GET', f'{path}{separator}per_page={PAGE}&page={len(items) // PAGE + 1}')
            items += page
            if len(page) < PAGE:
                return items

    # Pull requests

    def open_pulls(self, repository: str) -> list[Pull]:
        return [parse_pull(repository, p) for p in self.pages(f'/repos/{repository}/pulls?state=open')]

    def pull(self, repository: str, number: int) -> Pull:
        return parse_pull(repository, self.request('GET', f'/repos/{repository}/pulls/{number}'))

    def pulls_of_commit(self, repository: str, sha: str) -> list[Pull]:
        return [parse_pull(repository, p) for p in self.pages(f'/repos/{repository}/commits/{sha}/pulls')]

    def pulls_from(self, repository: str, branch: str) -> list[Pull]:
        """The open pull requests from a branch of this repository."""
        owner = repository.split('/')[0]
        head = urllib.parse.quote(f'{owner}:{branch}')
        return [parse_pull(repository, p) for p in self.pages(f'/repos/{repository}/pulls?state=open&head={head}')]

    def create_pull(self, repository: str, title: str, body: str, head: str, base: str, draft: bool) -> Pull:
        return parse_pull(repository, self.request('POST', f'/repos/{repository}/pulls', {
            'title': title, 'body': body, 'head': head, 'base': base, 'draft': draft}))

    def approved(self, repository: str, number: int) -> bool:
        return any(r['state'] == 'APPROVED' for r in self.pages(f'/repos/{repository}/pulls/{number}/reviews'))

    def merge(self, pull: Pull) -> None:
        self.request('PUT', f'/repos/{pull.repository}/pulls/{pull.number}/merge',
                     {'merge_method': 'squash', 'sha': pull.head_sha})

    def enable_auto_merge(self, pull: Pull) -> None:
        answer = self.request('POST', '/graphql', {
            'query': 'mutation($id: ID!) { enablePullRequestAutoMerge(input: {pullRequestId: $id, mergeMethod: SQUASH})'
                     ' { clientMutationId } }',
            'variables': {'id': pull.node_id}})
        if answer.get('errors'):
            raise GitHubError(200, str(answer['errors']))

    # Comments, which belong to the issue that every pull request is

    def comments(self, repository: str, number: int) -> list[Comment]:
        return [Comment(c['id'], c['user']['login'], c['body'])
                for c in self.pages(f'/repos/{repository}/issues/{number}/comments')]

    def create_comment(self, repository: str, number: int, body: str) -> None:
        self.request('POST', f'/repos/{repository}/issues/{number}/comments', {'body': body})

    def update_comment(self, repository: str, id: int, body: str) -> None:
        self.request('PATCH', f'/repos/{repository}/issues/comments/{id}', {'body': body})

    # Issues

    def find_issue(self, repository: str, title: str) -> Issue | None:
        """The open issue with this title. Pull requests are listed as issues too."""
        return next((Issue(i['number'], i['title']) for i in self.pages(f'/repos/{repository}/issues?state=open')
                     if i['title'] == title and 'pull_request' not in i), None)

    def create_issue(self, repository: str, title: str, body: str) -> None:
        self.request('POST', f'/repos/{repository}/issues', {'title': title, 'body': body})

    def close_issue(self, repository: str, number: int) -> None:
        self.request('PATCH', f'/repos/{repository}/issues/{number}', {'state': 'closed'})

    # Commits and branches

    def branch_sha(self, repository: str, branch: str) -> str:
        name = urllib.parse.quote(branch, safe='')
        return self.request('GET', f'/repos/{repository}/branches/{name}')['commit']['sha']

    def branches_at(self, repository: str, sha: str) -> list[str]:
        """The branches whose latest commit is this one."""
        return [b['name'] for b in self.request('GET', f'/repos/{repository}/commits/{sha}/branches-where-head')]

    def compare(self, repository: str, base: str, head: str) -> Comparison:
        names = '...'.join(urllib.parse.quote(ref, safe='') for ref in (base, head))
        data = self.request('GET', f'/repos/{repository}/compare/{names}')
        return Comparison(data['status'], data['html_url'], tuple(c['commit']['message'].split('\n', 1)[0] for c in data['commits']),
                          data['total_commits'])

    def set_status(self, repository: str, sha: str, state: str, context: str, description: str, url: str) -> None:
        self.request('POST', f'/repos/{repository}/statuses/{sha}', {
            'state': state, 'context': context, 'description': description, 'target_url': url})

    def latest_run(self, repository: str, workflow: str, sha: str) -> Run | None:
        """The newest run of a workflow on a commit, None if it has not started."""
        data = self.request('GET', f'/repos/{repository}/actions/workflows/{workflow}/runs?head_sha={sha}&per_page=1')
        runs: list[dict[str, Any]] = data['workflow_runs']
        if not runs:
            return None
        return Run(runs[0]['status'] == 'completed', runs[0]['conclusion'] == 'success', runs[0]['html_url'])
