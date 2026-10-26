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

### 2. Open the devcontainer

The devcontainer has everything needed to build: the ARM GNU toolchain, CMake, ccache, Python and pyright. CI builds in the same image.

In VS Code, install the Dev Containers extension and run **Dev Containers: Reopen in Container**.

### 3. Build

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

## SBOM

For the Cyber Resilience Act, every firmware image has a Software Bill of Materials (SBOM). It is in CycloneDX 1.7 JSON, with the fields that BSI TR-03183-2 (version 2.1) requires. After building a board with CMake, to write its SBOM next to the image, e.g. `build/EXP3HC/Duet3Firmware_EXP3HC.cdx.json` run:

```sh
scripts/build.py sbom EXP3HC     # one board
scripts/build.py sbom            # every built board
```

The command checks each SBOM before it counts as written. It must have every field that TR-03183-2 requires, and it must validate against the CycloneDX 1.7 schema with `cyclonedx` (cyclonedx-cli, which the devcontainer has). If either check fails, the SBOM is kept as `<image>.cdx.invalid.json` for you to inspect. A component with no known licence only gets a warning, since the SBOM can only report that gap. Outside the devcontainer, `--no-validate` skips the schema check, but the TR-03183-2 checks still run.

The SBOM lists what is linked into the image, not everything the board could use. That covers the Duet3D libraries, the third-party libraries (including those vendored inside other repositories), and the toolchain's newlib, libgcc and libstdc++. Each component has its version, licences, copyright holders, supplier, source code link and, where they exist, CPE and purl identifiers for vulnerability matching. Its licences are TR-03183-2's distribution licences (the licences of its files, as CycloneDX's concluded licence) and original licences (that of its LICENSE file, as the declared licence). CycloneDX 1.6 can only hold one of these, so the SBOM is 1.7.

[sbom/components.toml](sbom/components.toml) says which component each source file belongs to, who supplies it, and where to find its version. The command fails, naming the files, if linked code comes from a repository or toolchain library that no component covers. **If you vendor a new library inside an existing repository, add it to `components.toml` too**. Otherwise the SBOM attributes it to that repository.

Set `SOURCE_DATE_EPOCH` (CI does) for a reproducible SBOM: the same build then gives the same file.

### Licences

The licences and copyright holders in the SBOM aren't written by hand. [ScanCode Toolkit](https://github.com/aboutcode-org/scancode-toolkit), which the devcontainer has, finds them in each file compiled into the images and in each component's licence file. What it found is committed in [sbom/licences.json](sbom/licences.json), one line per file, so `sbom` doesn't need ScanCode. After changing code or submodules, update that file and review its diff:

```sh
scripts/build.py licences --update   # scan every built board and write sbom/licences.json
scripts/build.py licences EXP3HC     # check sbom/licences.json is up to date for one board (CI does this)
```

Both fail if a file's licence isn't covered by the declared licence of its component (that of the component's LICENSE or COPYING file). That usually means third-party code is inside another component and needs a component of its own. If ScanCode has got a file's licence wrong, give the right one in `[files]` in `components.toml`, with a comment saying why. Some ScanCode results are never a file's licence, such as "see the LICENSE file" or a warranty disclaimer, and in a GPL component, "GPL" with no version. These are ignored.

Scanning every board takes several minutes. Results are cached in `build/licence-scan.json` by file hash, so later runs only scan files that changed.

## Debugging

The **Build, Flash & Debug** launch configuration builds the Debug preset for the board you pick, flashes it through a GDB server, and starts debugging. The default server address is `host.docker.internal:2331`, which reaches a GDB server running on the host outside the container. **Debug Only** attaches without rebuilding.

## CI

Every push builds each target with both make and CMake and checks that the two builds produce identical images (`scripts/compare_builds.py`). It generates and validates each image's SBOM and uploads it as the `sbom-<target>` artifact. It also type-checks the Python scripts with pyright. To run the comparison locally:

```sh
scripts/compare_builds.py EXP3HC --build
```
