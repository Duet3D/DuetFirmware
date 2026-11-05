# Contributing

## Branches

`<version>-dev` is the main branch for the matching RepRapFirmware/Duet3Expansion version (ie `3.7-dev`). Never commit to it directly; work on a short-lived branch and merge through a PR.

Name branches `<type>/<short-description>`, lowercase and hyphenated, using the same types as commits:

```
feat/sbom-generation
fix/debug-session-restart
chore/standardise-build-configs
```

Keep a branch focused on one change, and merge / rebase it on `3.7-dev` often so it doesn't drift.

## Commits

Use [Conventional Commits](https://www.conventionalcommits.org/):

```
<type>(<optional scope>): <summary>

<optional body: what changed and why>
```

| Type | Use for |
| --- | --- |
| `feat` | New functionality |
| `fix` | Bug fixes |
| `docs` | Documentation only |
| `refactor` | Code changes that don't change behaviour |
| `perf` | Performance improvements |
| `test` | Adding or fixing tests |
| `build` | Build system, toolchain or dependencies |
| `ci` | CI configuration |
| `chore` | Anything else (tooling, housekeeping, submodule bumps) |

- Write the summary in the imperative mood ("add", not "added"), lowercase, with no trailing full stop, under ~72 characters.
- Use the body to explain *why* when it isn't obvious; wrap it at 72 characters.
- Mark breaking changes with `!` (`feat!: ...`) or a `BREAKING CHANGE:` footer.
- Make each commit one logical change that builds on its own. Squash "fix typo" and "wip" commits before review.

## Submodules

The firmware projects and libraries in `src/` and `lib/` are submodules, each tracking the branch set in [.gitmodules](.gitmodules). This repo only records which commit of each submodule to use.

- Open PRs here, whichever repositories they change: see [Pull requests](#pull-requests). The bot opens the submodule PRs.
- Submodules check out at a detached `HEAD`, where commits are easily lost. Before editing one, switch it to its tracked branch with the **Checkout Submodule Branches** task (`scripts/submodule.py checkout`). To stay at the checked-out commit instead, use **Attach Submodules to Branches** (`scripts/submodule.py attach`), which switches to a branch ending at that commit, preferring the tracked one. To work on a feature branch across several submodules, **Pull Submodules to Branch** (`scripts/submodule.py attach --branch <name> --pull`) switches each submodule that has it to that branch and fast-forwards it from origin.
- Make a feature branch in the submodule you are changing as per [Branches](#branches). `scripts/submodule.py branch <name>` creates it across several at once, keeping uncommitted changes: pass submodule paths, `--all`, or `--modified` for those with uncommitted changes.
- Push submodule commits **before** pushing the superproject commit that points at them, otherwise other people can't check it out. `git config push.recurseSubmodules check` (see the [README](README.md#git-config)) enforces this.
- A PR cannot merge until each submodule it pins is on its tracked branch, which the `Submodules` check enforces, so that check is red while submodule PRs are open. Check it locally with the **Check Submodules** task (`scripts/submodule.py check`).
- Check `git status` / `git diff` before committing so you don't commit an accidental submodule change.
- After pulling, run `git submodule update --init --recursive` (or set `submodule.recurse true`).
- The version branches are bumped to their tracked branches automatically. To get those changes on your own branch, use the **Update Submodules** task (`scripts/submodule.py update`, which runs `git submodule update --remote --merge`). It merges into local work rather than discarding it, so it also merges any changes to the tracked branches into your feature branch.

## Pull requests

- Open every PR in this repository against `3.7-dev`, however many repositories it changes. Keep them small and about one thing; split unrelated changes into separate PRs.
- With your changes committed on a feature branch in each submodule, the **Open Pull Request** task (`scripts/submodule.py pr`) pushes those branches, commits their pins on a branch here and opens the PR.
- The bot opens a linked PR in each submodule whose pin changed. Review and merge those by hand, in any order and with any merge method. The bot then moves the pins to the merged commits, and the PR here merges itself once its checks pass. A PR that also changes files here needs an approval first.
- The bot adds commits to your branch here, to follow the submodule PRs and to resolve conflicts over pins, so pull before pushing again.
- Without push access to a submodule, open your PR there as usual and a maintainer will open the PR here.
- Title the PR like a commit message (`fix: ...`), since it often becomes the squash-merge commit.
- In the description, say what changed, why, and how you tested it (which boards were built or run on hardware). Link related issues (`Fixes #123`). The description is copied to the submodule PRs, so name the repository of an issue that is elsewhere (`Fixes Duet3D/RepRapFirmware#123`).
- Open a draft PR for early feedback on work in progress.
- Make sure CI passes and the affected boards build (`scripts/build.py --all`) before requesting review.
- After changing the scripts, run `pyright` and their tests (`python3 -m unittest discover -s tests/scripts -t .`), which need no hardware or build.
- Address review comments with new commits during review, then tidy the history before merging. Prefer squash or rebase merges to keep `3.7-dev` linear.
- Delete the branch after merging.

## Code

- Match the style of the surrounding code; don't reformat code you aren't otherwise changing.
- Keep CMake and make in sync. CMake is the primary build.
- Don't commit build output, local config or secrets.
