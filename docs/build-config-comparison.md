# Comparing the make, CMake and Eclipse builds

Every project in `src/` and `lib/` can be built three ways: with its Makefile, with CMake, and in Eclipse CDT from its `.cproject`. This page lists the differences between the three, found by comparing the commands each one runs, and explains how to repeat the comparison.

The comparison was run on 27 October 2026 at DuetFirmware commit `aaaad66`, with the submodules at the commits it records. It covered all 31 boards in Release and Debug. WiFiSocketServerRTOS has no Eclipse project, and the firmware projects only use its headers, so it is not covered.

CI already checks that make and CMake produce identical Release images (`scripts/compare_builds.py`). The differences between those two below therefore either do not change the image or affect Debug builds only. Eclipse has no such check.

## Eclipse differs from make and CMake

These change the code that is built.

1. **Duet3Expansion: malloc and errno.** For every board except RP2040, Eclipse compiles `src/libc/nano-mallocr.c` and `src/libc/errno.c`, which replace newlib's `malloc` and `__errno` to avoid pulling in the reent struct. Neither make nor CMake compiles `src/libc`, so their images use newlib's versions.
2. **RepRapFirmware Duet3_CAN0.** Eclipse's C++ compiler options lack `-mno-unaligned-access`. Its C options have it, as do both C and C++ in the other SAME70 configurations.
3. **DuetIAP C++ standard.** Six of the seven Eclipse configurations compile C++ as `-std=gnu++17`; make and CMake use `-std=c++20`. Duet3Mini_SD is the exception.
4. **Duet3Bootloader Duet3_Mini5plus.** Eclipse defines `__SAME51N19A__`; make and CMake define `__SAME54P20A__`.
5. **DuetIAP SBC builds.**
   - make compiles the USB device stack into CoreN2G: `udc.c`, `udi_cdc.c`, `udi_cdc_desc.c` and `usbhs_device.c` on SAME70, and `cdcdf_acm.c`, `usbdc.c` and `usb_protocol.c` on SAME5x. Eclipse's CoreN2G `*_SDHC_USB` configurations do not compile them.
   - On SAME70, Eclipse defines `USB_DEVICE_PRODUCT_NAME=IAP`, without quotes; make defines `"IAP"`.
   - Eclipse's Duet3Mini_SBC configuration lacks the `CONF_USB_CDCD_ACM_IDPRODUCT`, `CONF_USB_CDCD_ACM_IPRODUCT_EN`, `CONF_USB_CDCD_ACM_IPRODUCT_STR`, `IAP_USB_VID` and `IAP_USB_PID` defines.
   - Eclipse's Duet3_MB6XD_SBC configuration does not define `USB_DEVICE_PRODUCT_NAME` for the IAP's own sources.
6. **DuetIAP link.** make links with `-Wl,-u,_estack`; Eclipse does not, and puts `-lm` before CoreN2G and RRFLibraries rather than after them.
7. **Duet3Bootloader link.** Eclipse lacks `-Wl,--no-warn-rwx-segment`. As it also links with `--fatal-warnings`, a linker script that produces an RWX segment fails the Eclipse link only.

## Eclipse Debug configurations

make (`DEBUG=1`) and CMake (`<board>-debug`) build every board, and every library it uses, with `-Og -g3 -DDEBUG`. Eclipse is less consistent:

- 15 boards have no Eclipse Debug configuration: Duet3_CAN0, Duet3_MB6XD, Duet3_MB6HC_no_SD, F3PTB, SZP, TOOL1RR, TOOLINDX, bootloader-SAME5x_composite and the seven IAPs.
- Some Debug configurations link Release libraries:
  - EXP1HCL-Debug, M23CL-Debug and TOOL1LC-Debug use the Release FreeRTOS and CANlib.
  - The bootloader Debug configurations use the Release RRFLibraries, and some of them the Release CANlib and CoreN2G.
- Optimisation varies between `-O0`, `-O1`, `-O2`, `-Os` and `-Og` across the Debug configurations, and the libraries' Debug configurations do not define `DEBUG`.
- EXP1XD, SAMMYC21, TOOL1LC, EXP3HC, NodeTrix and Duet3Mini5plus link their Debug builds with the linker script for running without a bootloader, where make and CMake use the same script as Release.

## make differs from CMake

- **Library Debug builds at `-O0`.** These makefiles append `-O0 -g3` under `DEBUG=1`, after the `-g3 -Og -DDEBUG` the project passes down:
  - `lib/LibTinyusb/Makefiles/SAME5x.mk`
  - `lib/LibTinyusb/Makefiles/SAME70.mk`
  - `lib/LibMbedTls/Makefiles/SAME5x.mk`
  - `lib/FreeRTOS/Makefiles/STM32H5.mk`

  The last `-O` wins, so make builds these at `-O0`, and FreeRTOS STM32H5 without `-DDEBUG`. CMake builds them at `-Og` with `-DDEBUG`.
- **`RTOS` in LibMbedTls and LibTinyusb.** CMake defines `RTOS` for them; make does not.
- **Per-board libraries.** CMake builds each library for the board's exact part, for example `__SAME51G19A__` for EXP1HCL and `__SAME54P20A__` for Duet3Mini5plus. make builds one library configuration per MCU family, with `__SAME51N19A__`. CMake also passes the include directories of a library's dependencies on to it (CoreN2G's to CANlib, for example), where make lists a shorter set.
- **CANlib for SAME51.** make, and Eclipse, include the FreeRTOS `ARM_CM7/r0p1` port headers for this Cortex-M4 configuration. CMake uses `ARM_CM4F`.
- **CoreN2G for SAMC21.** CMake defines `SUPPORT_SDHC=0` and `SUPPORT_USB=0`; make does not.
- **Bootloader Duet3_MB6HC and Duet3_MB6XD.** make also compiles the four SAME70 USB device sources into CoreN2G. They are not linked into the image.
- **Options that do not change the code:**

  | Option | Where |
  | --- | --- |
  | Warning sets | Differ for CANlib, FreeRTOS, RRFLibraries and DuetIAP |
  | `-fstack-usage`, `-fmacro-prefix-map` | CMake only |
  | `-fdump-rtl-expand`, `-nostdlib` on compiles | make only |
  | `-mfp16-format=ieee` on FreeRTOS and Qfplib's assembler | CMake only |
  | `-static`, `--start-group`/`--end-group` when linking | CMake only |

## Differences with little effect

- Eclipse compiles every directory that its source exclusions leave in. This includes other MCUs' `src/Hardware/*` directories in Duet3Expansion and Duet3Bootloader, all of mbedTLS `library/` plus `drivers/pukcc_hardware.cpp`, and CoreN2G's `trng.c` on SAME70. These are preprocessed to nothing or are not linked.
- Eclipse leaves out `src/Networking/ESP8266WiFi` for Duet3_MB6XD, which has no WiFi (`HAS_WIFI_NETWORKING` is 0).
- Release optimisation levels agree in all three for every board.

## Reproducing the comparison

The scripts are in [build-config-comparison/](build-config-comparison/). Run them in the devcontainer. They need the ARM toolchain on `PATH`, CMake and Ninja, and Java 17 or later for Eclipse; the devcontainer has all of these. They write everything to `build/config-comparison/`, or to `$COMPARE_DIR` if it is set, and they change nothing else in the checkout:

```sh
cd docs/build-config-comparison
./collect.py                          # make and CMake commands for every board, Release and Debug
./eclipse.sh                          # Eclipse's generated makefiles for every configuration
./collect_eclipse.py                  # Eclipse commands for every board, Release and Debug
./compare.py > ../../build/config-comparison/report.txt
```

The whole run takes a few minutes, plus downloading Eclipse the first time. To compare only make and CMake, skip `eclipse.sh` and `collect_eclipse.py`.

`report.txt` lists each difference once, followed by the number of board/variant builds it occurs in and the first few of them. `findings.json` holds the same differences with every build listed. Each difference is labelled `[<systems> <category>] <repo>`. The categories are:

| Category | Meaning |
| --- | --- |
| `source-only-in-…` | A source file that one system compiles and the other does not |
| `effective -O`, `-std`, `-g` | The option that takes effect, which is the last one given |
| `define`, `codegen`, `forced-include` | Options that can change the generated code |
| `include-dir` | Include directories |
| `warning` | Warning options |
| `benign` | Options that do not change the generated code, such as `-fstack-usage` |
| `link flags`, `link library order`, `link object order` | Differences in the link command |
| `library-variant` | A board's Eclipse configuration references different library configurations from the ones make builds |
| `eclipse-missing-config` | A board with no Eclipse configuration for that variant |

### How the commands are collected

- **make.** `make -n -B -w V=1 <board> [DEBUG=1]` at the top level prints every command, including those of the library builds, without running them.
- **CMake.** Each `<board>` and `<board>-debug` preset is configured into `build/config-comparison/cmake/`, with ccache off so the paths are absolute. `ninja -t commands` then lists the commands.
- **Eclipse.**
  - `eclipse.sh` downloads the Eclipse IDE for C/C++ Developers. Set `ECLIPSE_RELEASE` to use a release other than 2026-03.
  - It copies the files git tracks in each project to `build/config-comparison/eclipse/projects/`.
  - It runs CDT's headless build on every configuration, with a `make` on `PATH` that only dry runs. CDT generates its makefiles but nothing is compiled.
  - `collect_eclipse.py` takes each board's configuration (the one with the board's name, or for Debug the `-Debug`/`_Debug` one) and the library configurations it references in its `externalSettings`. It then dry runs their generated makefiles.

Before the commands are compared, paths are made absolute, with the Eclipse copies mapped back to the checkout, and dependency-file and output options are removed. Sources are matched by path.
