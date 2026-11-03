# Starting a GDB server

The **Build, Flash & Debug** and **Debug Only** launch configurations connect to a GDB server through the [Cortex-Debug](https://marketplace.visualstudio.com/items?itemName=marus25.cortex-debug) extension. You start that server yourself, normally on the host outside the devcontainer, because that is where the probe is plugged in. The launch configurations ask for the server's address, which defaults to `host.docker.internal:2331`, and which server it is: `jlink`, `openocd` or `pyocd`. The commands below all listen on port 2331, so the default works for each of them.

The launch configurations stop the board at its reset vector. Each server resets differently, so they run the commands in the server's script in [.vscode/gdb](../.vscode/gdb). After the debug session ends, the firmware is restarted.

The **XPERIPHERALS** view shows the MCU's registers, from the SVD file that configuring a board links as `vscode/device.svd` in its build tree. If CoreN2G doesn't have a SVD file for the MCU then this will not be populated.

## Accepting connections from the devcontainer

On Linux, a connection from the container to `host.docker.internal` comes from the Docker bridge, not from localhost, so the server must listen on all interfaces. This is the purpose of `-LocalhostOnly 0`, `bindto 0.0.0.0` and `--allow-remote` below. Docker Desktop on Windows and macOS delivers the connection to localhost, so those options are not needed there.

## Target names

Each tool names the MCU differently:

| Board | MCU | J-Link `-device` | OpenOCD target | pyOCD `-t` |
| --- | --- | --- | --- | --- |
| Duet3_MB6HC | SAME70Q20B | `ATSAME70Q20B` | `target/atsamv.cfg` | `atsame70q20b` |
| Duet3_MB6XD | SAME70Q20B | `ATSAME70Q20B` | `target/atsamv.cfg` | `atsame70q20b` |
| Duet3_CAN0 | SAME70Q20B | `ATSAME70Q20B` | `target/atsamv.cfg` | `atsame70q20b` |
| Duet3_MB6HC_no_SD | SAME70Q20B | `ATSAME70Q20B` | `target/atsamv.cfg` | `atsame70q20b` |
| Duet3Mini5plus | SAME54P20A | `ATSAME54P20A` | `target/atsame5x.cfg` | `atsame54p20a` |
| EXP3HC | SAME51N19A | `ATSAME51N19A` | `target/atsame5x.cfg` | `atsame51n19a` |
| EXP1HCL | SAME51G19A | `ATSAME51G19A` | `target/atsame5x.cfg` | `atsame51g19a` |
| M23CL | SAME51G19A | `ATSAME51G19A` | `target/atsame5x.cfg` | `atsame51g19a` |
| F3PTB | SAME51G19A | `ATSAME51G19A` | `target/atsame5x.cfg` | `atsame51g19a` |
| TOOL1RR | SAME51G19A | `ATSAME51G19A` | `target/atsame5x.cfg` | `atsame51g19a` |
| TOOLINDX | SAME51J19A | `ATSAME51J19A` | `target/atsame5x.cfg` | `atsame51j19a` |
| EXP1XD | SAMC21G18A | `ATSAMC21G18A` | `target/at91samdXX.cfg` | `atsamc21g18a` |
| TOOL1LC | SAMC21G18A | `ATSAMC21G18A` | `target/at91samdXX.cfg` | `atsamc21g18a` |
| SAMMYC21 | SAMC21G18A | `ATSAMC21G18A` | `target/at91samdXX.cfg` | `atsamc21g18a` |
| SZP | SAMC21G18A | `ATSAMC21G18A` | `target/at91samdXX.cfg` | `atsamc21g18a` |
| NodeTrix | STM32H523RE | `STM32H523RE` | `target/stm32h5x.cfg` | `stm32h523retx` |

The boards are named by their presets. A board's bootloader and IAP builds run on the same MCU as its firmware.

`scripts/flash_bootloader.py` and the **Flash & Debug Bootloader** launch configuration flash a bootloader over SWD through the same GDB server, but only through OpenOCD, which clears the BOOTPROT protection the firmware puts on it. Use OpenOCD for them whatever the probe, a J-Link included.

## OpenOCD (ST-LINK, Atmel-ICE, J-Link, CMSIS-DAP probes) - Recommended

OpenOCD supports most probes. Pick the interface file for the probe and the target file from the table:

| Probe | Interface file |
| --- | --- |
| ST-LINK V2/V3 | `interface/stlink-dap.cfg` |
| Atmel-ICE, Microchip PICkit 4, MPLAB Snap | `interface/cmsis-dap.cfg` |
| Raspberry Pi Debug Probe, DAPLink, other CMSIS-DAP | `interface/cmsis-dap.cfg` |
| J-Link | `interface/jlink.cfg` |

```sh
openocd -f <interface_file> -c "transport select swd" -f <target_file> -c "bindto 0.0.0.0" -c "gdb_port 2331"
```

An example for using an Atmel-ICE to debug an EXP1HCL would be:
```sh
openocd -f interface/cmsis-dap.cfg -c "transport select swd" -f target/atsame5x.cfg \
        -c "bindto 0.0.0.0" -c "gdb_port 2331"
```

`interface/stlink-dap.cfg` drives the ST-LINK as a plain debug probe, which needs ST-LINK firmware V2J24 or newer. Update older firmware with STM32CubeProgrammer. `interface/stlink.cfg` selects the ST-LINK's older high-level mode instead, which fails on `target/stm32h5x.cfg` with "The selected transport doesn't support this target". `target/stm32h5x.cfg` needs OpenOCD 0.12 or newer.

If OpenOCD stops at `Error connecting DP: cannot read IDR` although the probe sees the board, the code running on it may block a normal connection, for example by driving LEDs from the SWD pins (see below). Connect while holding the board in reset instead, which needs the probe's reset line connected to the board. OpenOCD releases the reset once it is ready, so the code runs again before GDB connects; make OpenOCD halt the board at its reset vector when GDB connects, or it rejects the connection. Add this after the target file:

```sh
-c "reset_config srst_only srst_nogate connect_assert_srst" -c "[target current] configure -event gdb-attach { reset halt }"
```

### Boards with LEDs on the SWD pins

Most Duet 3 boards drive their status LEDs from the SWD pins, and a Release build of the firmware takes those pins over as soon as it runs, which locks a debugger out:

- Main boards: Duet3_MB6HC, Duet3_MB6XD, Duet3Mini5plus
- Expansion and tool boards: EXP1HCL, F3PTB, TOOL1RR, TOOLINDX, SZP, NodeTrix, and EXP3HC from v1.03 and TOOL1LC from v1.1 unless a debugger is attached when they start

Debug builds leave the SWD pins alone. So:

- **Build, Flash & Debug** and **Flash & Debug Bootloader** need the connect under reset above whenever the board may be running a Release build.
- **Debug Only** reaches a running Debug build without it.

Expansion and tool boards start their bootloader after every reset, before the firmware. A current bootloader leaves the SWD pins alone in a Debug build or, on the SAME5x and SAMC21, when a debugger is attached as the board starts, and on the STM32H5 it gives them back before starting the firmware. Older bootloaders keep the LEDs on the SWD pins, so the firmware cannot be debugged behind them: update the bootloader first, with the **Flash Bootloader (SWD)** task or `scripts/deploy.py --bootloader`. The latter goes over CAN, which a Debug build of the firmware ignores, so the board must be running a Release build for it. A Release bootloader on the NodeTrix still drives its LEDs until it starts the firmware, so the debugger loses the board for that moment after each reset.

### STM32H5

The `target/stm32h5x.cfg` in STMicroelectronics' OpenOCD (tested with 0.12.0+dev-00664) reads registers with `mem2array`, which that OpenOCD rejects on the target it uses, so its setup after connecting fails with `Error executing event examine-end`. The setup is what keeps the debugger working while the MCU is in a low-power mode and stops the watchdogs while it is halted. Add this after the target file to replace the failing command:

```sh
-c 'proc stm32h5x_mrw {used_target reg} { return [$used_target read_memory $reg 32 1] }'
```

> [!NOTE]
> Depending on your version of `openocd`, you may need to use `gdb port` instead of `gdb_port`

## SEGGER J-Link

Install the [J-Link Software and Documentation Pack](https://www.segger.com/downloads/jlink/), then run:

```sh
JLinkGDBServer -device ATSAME70Q20B -if SWD -speed 4000 -port 2331 -LocalhostOnly 0
```

On Windows, run `JLinkGDBServerCL.exe` with the same arguments, or use the J-Link GDB Server GUI.

## pyOCD (CMSIS-DAP, ST-LINK, J-Link)

> [!NOTE]
> This is currently untested.

pyOCD needs the device's CMSIS pack, which it installs once:

```sh
pip install pyocd
pyocd pack install atsame70q20b
pyocd gdbserver -t atsame70q20b --port 2331 --allow-remote
```

`pyocd list` shows the connected probes. Add `-u <unique id>` to choose one when there are several.

## Checking the connection

To check the server without VS Code, connect from a terminal in the devcontainer:

```sh
arm-none-eabi-gdb build/EXP3HC-debug/vscode/firmware.elf \
    -ex "target extended-remote host.docker.internal:2331" -ex "monitor halt" -ex "bt"
```
