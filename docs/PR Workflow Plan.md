# PR Workflow Plan

Open every PR in DuetFirmware, however many repos it touches. A bot opens and links the submodule PRs it needs, and the DuetFirmware PR cannot merge until they have merged. When a tracked submodule branch moves, the DuetFirmware branches that track it are bumped automatically.

The bot, automatic bumps and `scripts/submodule.py pr` are written but do nothing until the GitHub App exists: see [Setting it up](#setting-it-up). This assumes DuetFirmware is public, so that anyone can open a PR there. Branch names below are made up.

## Every change follows this path

1. Open a PR in DuetFirmware
2. The bot opens a linked PR in each submodule whose pin changed
3. PR build: all 31 targets, licences and SBOM at the PR's pins
4. Review and merge the submodule PRs by hand
5. The `Submodules` check passes and the DuetFirmware PR merges last
6. Later commits to the tracked branches reach DuetFirmware through bumps

The PR build and the `Submodules` check are both required on version branches. `Submodules` fails until every pinned commit is on its tracked branch, so it is expected to be red while submodule PRs are open.

## Changing one submodule

A fix to RepRapFirmware.

1. **You:** Push `fix/buzzer` to RepRapFirmware, commit the new pin on a DuetFirmware branch of the same name, and open a PR into `3.7-dev` in DuetFirmware. `scripts/submodule.py pr` will do all of this.
2. **Automatic:** The bot opens a PR in RepRapFirmware with the same title and description, and links the two PRs.
3. **Automatic:** The DuetFirmware PR builds, and the bot posts the result as a status on the RepRapFirmware PR.
4. **Reviewer:** Review and merge the RepRapFirmware PR. Any merge method works.
5. **Automatic:** The bot moves the pin to the merged commit, so the final build tests what will land. `Submodules` then passes and the DuetFirmware PR merges itself.

You open 1 PR. The bot opens the other.

## Changing several submodules together

A CAN change that needs CANlib and RepRapFirmware to move together. The pins say which commits belong together.

1. **You:** Push `feat/can-timeout` to both submodules, commit both pins on a DuetFirmware branch, and open one PR there.
2. **Automatic:** The bot opens a PR in CANlib and in RepRapFirmware, and comments on the DuetFirmware PR with links to both.
3. **Automatic:** The PR builds at the pinned commits. If you push to a submodule branch, the bot updates the pin and the build runs again.
4. **Reviewer:** Review and merge both submodule PRs, in any order. Bumps for `3.7-dev` pause from the first merge, because the tracked branches are out of step until the second.
5. **Automatic:** The bot moves both pins to the merged commits, the build runs, and the DuetFirmware PR merges itself. Bumps then resume.

You open 1 PR. The bot opens the other 2.

## Changing DuetFirmware

A change to the build scripts in DuetFirmware only.

1. **You:** Push `chore/build-script` and open a PR into `3.7-dev` in DuetFirmware.
2. **Automatic:** The PR builds with the current pins. No pins changed, so the bot opens no PRs.
3. **Reviewer:** Review and merge as normal.

**If it also needs a submodule change:** add the new pins to the same PR and follow the examples above. This covers licence data too: a submodule change that adds a compiled file updates `sbom/licences.json` in the same DuetFirmware PR.

## Keeping an open PR up to date

Every PR that changes a pin conflicts with any bump of that submodule, and GitHub does not run PR builds on a conflicted PR. After each bump, the bot merges the version branch into those PRs and keeps their pins. This adds a commit to the PR branch, so pull before pushing again.

If you pushed the pinned commit to a submodule without updating DuetFirmware, the bot does it within about 15 minutes.

## Automatic bumps

A scheduled workflow in DuetFirmware runs about every 15 minutes, so the submodule repos need no workflows or secrets.

1. **Find the versions:** It reads `.gitmodules` on each `*-dev` branch to see which tracked branches each version follows.
2. **Compare:** If any tracked branch is ahead of a version's pins, it commits the new pins to `bump/<version>`.
3. **Build:** All 31 targets, licences and SBOM.
4. **Land:** If the build passes, the version branch fast-forwards. Passing bumps have no PR.

Each version runs one bump at a time and never cancels it. Commits that arrive during a build wait for the next bump. If a DuetFirmware PR merges during a build, the fast-forward is refused, so the bump rebases and builds again.

Bumps for a version pause while one of its DuetFirmware PRs has a merged submodule PR but has not merged itself. If a pause lasts over a day, the bot opens an issue.

## When something fails

- **PR build:** the PR cannot merge. Push a fix to the submodule or DuetFirmware branch. If the submodule PR has already merged, pin a new branch in the same DuetFirmware PR and the bot opens another linked PR.
- **Submodule PR closed without merging:** the bot comments on the DuetFirmware PR, and `Submodules` stays red.
- **Bump build:** the version branch stays on its last good pins and the bot opens one PR from `bump/3.7-dev`. Fix it in the submodule, and the bump picks that up. A DuetFirmware fix such as licence data goes on that PR, so it is reviewed.
- **Direct push to a submodule:** this skips the PR build, but the bump build still protects the version branch.

## Other versions

The flow is the same on every version. A DuetFirmware PR's target branch picks the version, and that branch's `.gitmodules` picks each submodule PR's target. A PR into DuetFirmware `3.8-dev` opens submodule PRs into the branches `3.8-dev` tracks.

Repos tracking `dev` or `master` can be shared by several versions. A PR builds only on its own version, and a merge bumps every version that tracks the branch, so the other versions rely on their bump build. Porting fixes between versions stays manual.

## External contributors

Contributors without push access can open a PR in a submodule as they do today. A maintainer then opens the DuetFirmware PR pinning that commit, and the bot links the existing PR instead of opening a new one.

## Setting it up

These need an organisation owner, in this order.

1. **Make DuetFirmware public**, and make its `devcontainer` package public.
2. **Merge this work to the default branch.** Scheduled workflows only run from there.
3. **Create a GitHub App** with these repository permissions, and install it on DuetFirmware and the 12 submodule repos. It does not need webhooks.

   | Permission | Access | Used for |
   | --- | --- | --- |
   | Contents | Read and write | Pushing pins and bumps |
   | Pull requests | Read and write | Opening and linking PRs, and merging DuetFirmware PRs |
   | Issues | Read and write | The issue for a long pause |
   | Commit statuses | Read and write | Build results on submodule PRs |
   | Actions | Read | Reading build results |
   | Workflows | Read and write | Merging a version branch that changed `.github` into a PR branch |

4. **Add the App to DuetFirmware:** its ID as the variable `PR_BOT_APP_ID`, and its private key as the secret `PR_BOT_PRIVATE_KEY`. The bot starts on its next scheduled run, so bumps begin here.
5. **In DuetFirmware's settings**, allow auto-merge and squash merging.
6. **Add a branch rule on `*-dev`** requiring the `build-ok` and `submodules` checks, with the App as the only bypass. Do not require approvals there: the bot asks for an approval itself when a PR changes more than pins.

## Delivery order

1. Make DuetFirmware public, and stop the build running twice on PRs. Cache ccache and ScanCode results, because every PR now builds here. The CMake build uses ccache, and the make build does not.
2. Add the GitHub App and automatic bumps. These cover every commit, including direct pushes, and change nobody's workflow.
3. Require the PR build and `Submodules` on version branches, with the bot as the only bypass.
4. Add the bot that opens and links submodule PRs, posts build results, moves and updates pins, resolves pin conflicts and pauses bumps. Add `scripts/submodule.py pr`.
5. Later, add `/merge` so the bot merges the submodule PRs. It should check that every PR can merge before merging any of them.

