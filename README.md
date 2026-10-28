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

In VS Code, install the Dev Containers extension and run **Dev Containers: Reopen in Container**.

### 4. Build

Each board is a CMake preset, and its build tree is `build/<preset>/`. The easiest way to build is the wrapper script:

```sh
scripts/build.py --help                    # show all commands and arguments
scripts/build.py list                      # list the boards, by project
scripts/build.py build EXP3HC              # build one board
scripts/build.py build -p rrf              # build every board in a project (rrf, d3e, bootloader, iap)
scripts/build.py build --all --debug       # build every board as Debug
scripts/build.py size                      # show the memory each built board uses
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

## CI

Every push builds each target with both make and CMake and checks that the two builds produce identical images (`scripts/compare_builds.py`). It also type-checks the Python scripts with pyright. To run the comparison locally:

```sh
scripts/compare_builds.py EXP3HC --build
```
