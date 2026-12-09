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

#### 1.1 Install Git

| Operating System | Method |
| - | - |
| Windows | https://git-scm.com/install/windows (includes Git Bash) |
| Linux | https://git-scm.com/install/linux |
| MacOS | https://git-scm.com/install/mac |

#### 1.2 Clone the repository

Clone into a short path in your home directory, such as `~/Projects` (`C:\Users\<you>\Projects` on Windows). Avoid folders synced by OneDrive, iCloud, etc. On Windows, run these commands in Git Bash:

```sh
mkdir -p ~/Projects
cd ~/Projects
git clone --recurse-submodules https://github.com/Duet3D/DuetFirmware.git
```

Or clone over SSH (preferred), if you have [added an SSH key to your GitHub account](https://docs.github.com/en/authentication/connecting-to-github-with-ssh):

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

With [argcomplete](https://github.com/kislyuk/argcomplete) installed, the scripts tab-complete their options and the board and project names. Source the file for your shell from its startup file: `scripts/completions/duetfirmware.fish` from `config.fish`, `scripts/completions/duetfirmware.zsh` from `.zshrc` after `compinit`, or `scripts/completions/duetfirmware.bash` from `.bashrc`. The devcontainer does this for all three.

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

`scripts/deploy.py` uploads the built firmware to a Duet 3 main board over HTTP, standalone or with an SBC. It then updates the main board and every connected CAN board that has a matching build:

```sh
scripts/deploy.py duet3.local                 # update every board
scripts/deploy.py duet3.local --build         # build what the boards need first
scripts/deploy.py duet3.local -t EXP1HCL      # only update boards of one type
scripts/deploy.py duet3.local --dry-run       # show what would happen
```

The VS Code tasks **Deploy Release Firmware** and **Deploy Debug Firmware** run the same script.

`scripts/remote_control.py` runs codes and handles files on a board by hand, also standalone or with an SBC. It tab-completes the board's files and object model keys:

```sh
scripts/remote_control.py -H duet3.local info            # board, firmware and connection summary
scripts/remote_control.py -H duet3.local code M122       # run a code and print its reply
scripts/remote_control.py -H duet3.local model boards    # query the object model
scripts/remote_control.py -H duet3.local put test.gcode  # upload a file to /gcodes
```

### Bootloaders

The expansion and tool boards' bootloaders can be deployed two ways:

**Over CAN**, for a board that already has a working bootloader and is running Release firmware. `--bootloader` uploads the bootloader each expansion board asks for and updates it with `M997 B<address> S3`. The board's firmware and the main board are left alone:

```sh
scripts/deploy.py duet3.local --bootloader              # every expansion board
scripts/deploy.py duet3.local --bootloader -t EXP3HC    # only the 3HCs
scripts/deploy.py duet3.local --bootloader --build      # build the bootloaders they need first
```

The STM32 boards (NodeTrix) cannot update their bootloader over CAN yet. A main board running as an expansion board has no bootloader. Its firmware is updated by its CAN IAP (`Duet3_CANiap32_<board>.bin`, built by the `bootloader-Duet3_*` presets), which it loads from its own SD card, so copy that file to its `/firmware` directory yourself.

**Over SWD**, for a new or broken board, or an STM32 one. `scripts/flash_bootloader.py` flashes a bootloader through OpenOCD's GDB server (see [docs/debugging.md](docs/debugging.md)). It checks that the board has the right MCU, has OpenOCD clear the BOOTPROT protection the firmware puts on the bootloader, writes the bootloader with GDB, reads it back to check it, and restarts the board. GDB prints each command as it runs it:

```sh
scripts/flash_bootloader.py --help                                         # display all options
scripts/flash_bootloader.py bootloader-SAME5x --build                      # EXP3HC, EXP1HCL, TOOL1RR, M23CL, …
scripts/flash_bootloader.py bootloader-SAMC21 -s host.docker.internal:3333 # TOOL1LC, EXP1XD, SZP on another port
```

A board with a bootloader but no firmware fetches its firmware from the main board over CAN when it starts, so `scripts/deploy.py` can then update it as usual.

The VS Code tasks **Deploy Bootloaders (CAN)** and **Flash Bootloader (SWD)** run these.

## SBOM

Every firmware image has a Software Bill of Materials (SBOM) for the Cyber Resilience Act: CycloneDX 1.7 JSON with the fields BSI TR-03183-2 requires. It lists what is linked into the image, including vendored code and the toolchain's libraries. After building with CMake, use the following command to generate the SBOM next to the image, e.g. `build/EXP3HC/Duet3Firmware_EXP3HC.cdx.json`:

```sh
scripts/sbom.py EXP3HC   # one board
scripts/sbom.py          # every built board
```

[sbom/components.toml](sbom/components.toml) describes which component each file belongs to, who supplies it and where to find its version. **This file must be updated manually when adding a new library or vendored code.**

A release carries one SBOM for all the images it ships, merged from theirs by `scripts/release_sbom.py`. It describes each image as the file the release ships and checks that file is the one the image's SBOM hashed.

## Releases

The **Build and deploy firmware** workflow ([deploy.yml](.github/workflows/deploy.yml)), run by hand on a branch, builds every target at the version given (or the one in `Version.h`) from the submodule commits of that branch. It attaches `Duet3Firmware.zip`, `Duet3Firmware-symbols.zip` and `Duet3Firmware-<version>-sbom.json` to the run and uploads the images of the boards `make print-release-targets` lists to `/var/www/reprapfirmware/testing/<branch>` on pkg.duet3d.com, and optionally to the dev package feed. It needs the `PKG_DEPLOY_KEY` secret.

### Licences

Licences and copyright holders come from [ScanCode Toolkit](https://github.com/aboutcode-org/scancode-toolkit), which scans the files compiled into each image. The results are committed in [sbom/licences.json](sbom/licences.json). After changing code or submodules, update it and review the diff:

```sh
scripts/licences.py --update  # scan every built board and update sbom/licences.json
scripts/licences.py EXP3HC    # check it is up to date for one board (CI does this)
```

If ScanCode got the licence wrong, correct it in `[files]` in `components.toml`, with a comment saying why. Results are cached in `build/licence-scan.json`, so only changed files are rescanned.

Licence incompatibilities are verified using [licomp-toolkit](https://github.com/hesa/licomp-toolkit). Record reviewed exceptions in `[compatibility]` in [components.toml](./sbom/components.toml).

## Debugging

The **Build, Flash & Debug** launch configuration builds the Debug preset for the board you pick, flashes it through a GDB server, and starts debugging. The default server address is `host.docker.internal:2331`, which reaches a GDB server running on the host outside the container. You also pick which server it is (OpenOCD, J-Link, or pyOCD), see [docs/debugging.md](docs/debugging.md). **Debug Only** attaches without rebuilding. When either session ends, the board is reset and left running.

**Flash & Debug Bootloader** does the same for a bootloader, and like `scripts/flash_bootloader.py` it needs **OpenOCD** as the GDB server. See [docs/debugging.md](docs/debugging.md) to start a GDB server for your probe.

## CI

Every PR, and every push to a version branch or of a release tag, builds each target with both make and CMake and checks that the two builds produce identical images (`scripts/compare_builds.py`). There is one job for RepRapFirmware, one for Duet3Expansion and one for everything else. It checks each image's licences, then generates and validates its SBOM; each job uploads its boards' SBOMs as the `sbom-<group>` artifact, in `sbom-<target>/` folders. It also type-checks the Python scripts with pyright. To run the comparison locally:

```sh
scripts/compare_builds.py EXP3HC --build
```

PRs (and pushes to the version branches) also check that every submodule points at a commit on the branch it tracks in [.gitmodules](.gitmodules) (`scripts/submodule.py check`). A PR can point submodules at their unmerged PRs while they are tested together, but this check fails until they are merged and the pointers updated.

Renovate keeps the submodules of the version branches up to date, and CI runs on each update before it lands: see [CONTRIBUTING.md](CONTRIBUTING.md#submodule-updates).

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
