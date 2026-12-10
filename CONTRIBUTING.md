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
- The version branches are kept up to date with the tracked branches automatically: see [Submodule updates](#submodule-updates). Only change a submodule's commit in a PR that needs it, as such PRs can conflict with these updates.
- Update submodules to their tracked branches on your own branch with the **Update Submodules** task (`scripts/submodule.py update`, which runs `git submodule update --remote --merge`). It merges into local work rather than discarding it, so it also merges any changes to the tracked branches into your feature branch. Commit the new pointers.

### Submodule updates

[Renovate](https://docs.renovatebot.com/) runs every 15 minutes, as set out in [.github/renovate.json5](.github/renovate.json5). When a branch tracked by a version branch's `.gitmodules` has new commits, it commits them all together to a `renovate/` branch, where the Build and Submodules workflows run. When they finish, Renovate runs again and does one of these:

- **They passed:** it pushes the commit to the version branch, without a PR.
- **They failed:** it opens a PR, and the version branch stays as it was.
- **There are newer commits:** it replaces the commit with one that includes them, and the workflows start again.

To pick up new commits without waiting, run the **Renovate** workflow by hand (Actions > Renovate > Run workflow). Its dry run option only logs what it would do.

When an update fails:

- **The problem is in a submodule:** fix it there. Renovate adds the fix to its PR, and merges the PR once it passes. Until then, no submodule of that version is updated.
- **It needs a change here**, such as [sbom/licences.json](sbom/licences.json): merge the change into the version branch in a PR of its own. Renovate rebases its PR onto it, the workflows run again, and it merges the PR once they pass. If the change only works together with the update, push it to Renovate's PR branch instead, then review and merge that PR yourself: Renovate leaves a branch alone once someone else has pushed to it, so the version's submodules are not updated until then.
- **The failure was a fluke:** re-run the failed jobs of the run that failed (**Re-run failed jobs** on its page). Renovate merges the PR once they pass. The run the PR starts does not clear the failure, as Renovate counts every failed check on the commit.

To add a version, create its `<version>-dev` branch here and set the branches it tracks in its `.gitmodules`. Nothing else needs changing, as Renovate looks for version branches. A submodule branch that several versions track, such as `master`, updates all of them.

Submodules of submodules are not updated directly: they change when the submodule they are in does.

#### Setting it up

Renovate runs as a GitHub App, so that its pushes start workflows:

1. Create the App with read and write access to **Contents** and **Pull requests**, and read access to **Checks** and **Commit statuses**. Read access to **Dependabot alerts** is optional: without it, each run logs a warning that it cannot read them. Install it on this repository.
2. Set the `RENOVATE_APP_CLIENT_ID` variable and the `RENOVATE_APP_PRIVATE_KEY` secret. Until the variable is set, the workflow does nothing.
3. Add the App's bot account (`<app-slug>[bot]`) to the allowlist in [.github/workflows/cla.yml](.github/workflows/cla.yml).
4. Give the `*-dev` branches a ruleset that requires the `build-ok` and `submodules` checks, with no bypass for the App. Renovate merges once every check it can see has passed, and cannot tell which are still to start, so this ruleset is what keeps a commit off the version branch until it has been built. If the branches also require PRs, put that in a separate ruleset that the App can bypass, as bypassing a ruleset skips all its rules.

#### Trying it locally

The devcontainer has Renovate. After changing [.github/renovate.json5](.github/renovate.json5), run `renovate-config-validator --strict` from the repository root. To see which updates Renovate would find, without committing or pushing anything:

```sh
HOME=$(mktemp -d) RENOVATE_CONFIG_FILE=.github/renovate.json5 RENOVATE_ONBOARDING=false \
  RENOVATE_REQUIRE_CONFIG=optional LOG_LEVEL=debug renovate --platform=local
```

It looks at the checked-out branch only, not at every version branch. The empty `HOME` leaves out your git config: Renovate does not pass `SSH_AUTH_SOCK` on to git, so a `url.<…>.insteadOf` that turns GitHub URLs into SSH ones makes every lookup fail.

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
