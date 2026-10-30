# DuetFirmware

A single workspace for building Duet3D firmware. It includes the firmware projects and their shared libraries as submodules and builds them with one toolchain, using either CMake or make.

| Project | Path | Builds |
| --- | --- | --- |
| RepRapFirmware | `src/RepRapFirmware` | Main boards (MB6HC, MB6XD, Mini 5+, …) |
| Duet3Expansion | `src/Duet3Expansion` | Expansion and tool boards (EXP3HC, EXP1HCL, TOOL1LC, …) |
| Duet3Bootloader | `src/Duet3Bootloader` | Bootloaders and CAN IAPs (`bootloader-*`) |
| DuetIAP | `src/DuetIAP` | Firmware update IAPs (`iap-*`) |

The shared libraries (CoreN2G, CANlib, FreeRTOS, RRFLibraries, …) live in `lib/`.

## Getting started

### 1. Clone

```sh
git clone --recurse-submodules git@github.com:Duet3D/DuetFirmware.git
```

For an existing clone, run `git submodule update --init --recursive`.

### 2. Install prerequisities

#### 2.1 Install Docker

| Operating System | Method |
| - | - |
| Windows | https://docs.docker.com/desktop/setup/install/windows-install/ |
| Linux | https://docs.docker.com/engine/install/ |
| MacOS | https://docs.docker.com/desktop/setup/install/mac-install/ |

#### 2.2 Install VSCode

https://code.visualstudio.com/download

### 3. Open the devcontainer

The devcontainer has everything needed to build: the ARM GNU toolchain, CMake, ccache, Python and pyright. CI builds in the same image.

In VS Code, install the [Remote Development](https://marketplace.visualstudio.com/items?itemName=ms-vscode-remote.vscode-remote-extensionpack) extension and run **Dev Containers: Reopen in Container**.

### 4. Build

Each board is a CMake preset, and its build tree is `build/<preset>/`. The easiest way to build is with the wrapper scripts (each takes `--help`):

```sh
scripts/boards.py                          # list the boards, by project
scripts/build.py EXP3HC                    # build one board
scripts/build.py -p rrf                    # build every board in a project (rrf, d3e, bootloader, iap)
scripts/build.py --all --debug             # build every board as Debug
scripts/size.py                            # show the memory each built board uses
scripts/clean.py EXP3HC                    # clean a board's build trees (--purge deletes them)
```

Or call CMake directly. Add `-debug` to a preset name for the Debug variant:

```sh
cmake --preset Duet3_MB6HC
cmake --build --preset Duet3_MB6HC
```

`-DDUET_DISASSEMBLY=ON` will also generate the disassembly for the target at `build/<preset>/<target>.lst`. This is enabled by default for `RepRapFirmware` and `Duet3Expansion`. The branch targets within each function are labelled (`.L1`, `.L2`...); `-DDUET_DISASSEMBLY_LABELS=OFF` disables this.

In VS Code, the CMake Tools extension reads the presets: pick a board as the configure preset, then build.

![Configuring CMake](docs/images/cmake_configure.png)

#### make

The root Makefile builds the same targets. Its output goes in `src/<project>/<config>/`:

```sh
make                          # list targets and options
make -j16 EXP1HCL             # build one board
make -j16 Duet3_MB6HC DEBUG=1 # build with debug symbols
make -j16 bootloader-SAME5x   # build a bootloader
make -j16 all                 # build everything
```

## Deploying to hardware

`scripts/deploy.py` uploads the built firmware to a standalone (non-SBC) Duet 3 main board over HTTP. It then updates the main board and every connected CAN board that has a matching build:

```sh
scripts/deploy.py duet3.local                 # update every board
scripts/deploy.py duet3.local --build         # build what the boards need first
scripts/deploy.py duet3.local -t EXP1HCL      # only update boards of one type
scripts/deploy.py duet3.local --dry-run       # show what would happen
```

The VS Code tasks **Deploy Release Firmware** and **Deploy Debug Firmware** run the same script.

## Debugging

The **Build, Flash & Debug** launch configuration builds the Debug preset for the board you pick, flashes it through a GDB server, and starts debugging. The default server address is `host.docker.internal:2331`, which reaches a GDB server running on the host outside the container. **Debug Only** attaches without rebuilding. When either session ends, the board is reset and left running. See [docs/debugging.md](docs/debugging.md) to start a GDB server for your probe.

## Emulation

`scripts/emulate.py` runs the firmware images in the [Renode](https://renode.io) emulator: a main board and expansion boards on one CAN bus, each running the image its build ships. Tests send G-code and check the replies, the object model, the CAN messages between the boards and the step pulses each driver receives:

```sh
scripts/emulate.py test --build                  # build the images the tests use, then run them
scripts/emulate.py run Duet3_MB6HC EXP3HC@1 --can   # boot a system and type G-code at it
```

See [emulation/README.md](emulation/README.md) for the boards it supports, how to write tests and how to add a board.

## CI

Every push builds each target with both make and CMake and checks that the two builds produce identical images (`scripts/compare_builds.py`). It also type-checks the Python scripts with pyright and runs the emulator tests. To run the comparison locally:

```sh
scripts/compare_builds.py EXP3HC --build
```

PRs (and pushes to the default branch) also check that every submodule points at a commit on the branch it tracks in [.gitmodules](.gitmodules) (`scripts/check_submodules.py`). A PR can point submodules at their unmerged PRs while they are tested together, but this check fails until they are merged and the pointers updated.

## Quality of Life Recommendations

The following are not mandatory but are settings, configs, extensions, etc that we have found to be useful in interacting with the code. Many of these recommentations apply to code beyond this project.

### Git config

This repo uses [git submodules](https://git-scm.com/book/en/v2/Git-Tools-Submodules). The following config options can improve the developer experience. The commands can be run outside of the devcontainer on your host machine if you want them to persist for other projects and across container rebuilds, or remove the `--global` just to set the options for this repo.

```sh
# Refuse to push if a submodule commit referenced by the superproject hasn't been pushed to its remote
git config --global push.recurseSubmodules check
# Automatically set the upstream on the first push of a new branch (no need for `git push -u origin <branch>`)
git config --global push.autoSetupRemote true
# Make commands like checkout, switch, pull and reset also update submodules to match the superproject
git config --global submodule.recurse true
# Fetch submodule commits when the superproject fetches a commit that references new submodule commits
git config --global fetch.recurseSubmodules on-demand
# Show a summary of submodule commit changes in `git status`
git config --global status.submoduleSummary true
# Show submodule changes in `git diff` as a list of commits instead of just the changed hash
git config --global diff.submodule log
```

### Useful VSCode extensions

- Git Graph
    - Very useful for visualising the commit history, checking out branches/commits, merging branches, cherry-picking, stashing, etc.
    - Multiple variants that largely exist because of licencing reasons with the original. They are largely the same but with some feature differences. Choose whichever you prefer the visual style of or has the features you like
        - [mhutchie.git-graph](https://marketplace.visualstudio.com/items?itemName=mhutchie.git-graph)
        - [neophack.git-graph-rs](https://marketplace.visualstudio.com/items?itemName=neophack.git-graph-rs)
        - [the0807.git-graph-plus](https://marketplace.visualstudio.com/items?itemName=the0807.git-graph-plus)
        - ...
- [Gitlens](https://marketplace.visualstudio.com/items?itemName=eamodio.gitlens) (eamodio.gitlens)
    - Provides useful tools for comparing branches, seeing file/line history, and much more

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md) for branch, commit, submodule and PR conventions.
