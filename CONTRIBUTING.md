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

- Change submodule code in its own repository first: branch, commit and open a PR there.
- Submodules check out at a detached `HEAD`, where commits are easily lost. Before editing one, switch it to its tracked branch with the **Checkout Submodule Branches** task (`scripts/submodule.py checkout`). To stay at the checked-out commit instead, use **Attach Submodules to Branches** (`scripts/submodule.py attach`), which switches to a branch ending at that commit, preferring the tracked one. To work on a feature branch across several submodules, **Pull Submodules to Branch** (`scripts/submodule.py attach --branch <name> --pull`) switches each submodule that has it to that branch and fast-forwards it from origin.
- Make a feature branch in the submodule you are changing as per [Branches](#branches). `scripts/submodule.py branch <name>` creates it across several at once, keeping uncommitted changes: pass submodule paths, `--all`, or `--modified` for those with uncommitted changes.
- Push submodule commits **before** pushing the superproject commit that points at them, otherwise other people can't check it out. `git config push.recurseSubmodules check` (see the [README](README.md#git-config)) enforces this.
- Before merging, point the submodule at a commit on its tracked branch, not at an unmerged feature branch. CI enforces this; check it locally with the **Check Submodules** task (`scripts/submodule.py check`).
- Check `git status` / `git diff` before committing so you don't commit an accidental submodule change.
- After pulling, run `git submodule update --init --recursive` (or set `submodule.recurse true`).
- Update submodules to their tracked branches with the **Update Submodules** task (`scripts/submodule.py update`, which runs `git submodule update --remote --merge`). It merges into local work rather than discarding it, so it also merges any changes to the tracked branches into your feature branch. Commit the new pointers.

## Pull requests

- Open PRs against `3.7-dev`. Keep them small and about one thing; split unrelated changes into separate PRs.
- Title the PR like a commit message (`fix: ...`), since it often becomes the squash-merge commit.
- In the description, say what changed, why, and how you tested it (which boards were built or run on hardware). Link related issues (`Fixes #123`) and any companion submodule PRs.
- Open a draft PR for early feedback on work in progress.
- Make sure CI passes and the affected boards build (`scripts/build.py --all`) before requesting review.
- After changing the scripts, run `pyright` and their tests (`python3 -m unittest discover -s tests/scripts -t .`), which need no hardware or build.
- Address review comments with new commits during review, then tidy the history before merging. Prefer squash or rebase merges to keep `3.7-dev` linear.
- Delete the branch after merging.

## Code

- Match the style of the surrounding code; don't reformat code you aren't otherwise changing.
- Keep CMake and make in sync. CMake is the primary build.
- Don't commit build output, local config or secrets.
