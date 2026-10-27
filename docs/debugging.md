# Starting a GDB server

The **Build, Flash & Debug** and **Debug Only** launch configurations connect to a GDB server. You start that server yourself, normally on the host outside the devcontainer, because that is where the probe is plugged in. The launch configurations ask for the server's address, which defaults to `host.docker.internal:2331`. The commands below all listen on port 2331, so the default works for each of them.

The launch configurations send `monitor reset` and `monitor halt`, which J-Link, OpenOCD and pyOCD all accept. When a session ends, the **Restart Firmware** task reconnects, sends `monitor reset`, then `monitor go` (J-Link, pyOCD) and `monitor resume` (OpenOCD) to let the board run, and detaches. The server rejects whichever of the two it does not know.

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

## SEGGER J-Link

Install the [J-Link Software and Documentation Pack](https://www.segger.com/downloads/jlink/), then run:

```sh
JLinkGDBServer -device ATSAME70Q20B -if SWD -speed 4000 -port 2331 -LocalhostOnly 0
```

On Windows, run `JLinkGDBServerCL.exe` with the same arguments, or use the J-Link GDB Server GUI.

## OpenOCD (ST-LINK, Atmel-ICE, J-Link, CMSIS-DAP probes)

OpenOCD supports most probes. Pick the interface file for the probe and the target file from the table:

| Probe | Interface file |
| --- | --- |
| ST-LINK V2/V3 | `interface/stlink.cfg` |
| Atmel-ICE, Microchip PICkit 4, MPLAB Snap | `interface/cmsis-dap.cfg` |
| Raspberry Pi Debug Probe, DAPLink, other CMSIS-DAP | `interface/cmsis-dap.cfg` |
| J-Link | `interface/jlink.cfg` |

```sh
openocd -f interface/cmsis-dap.cfg -c "transport select swd" -f target/atsame5x.cfg \
        -c "bindto 0.0.0.0" -c "gdb_port 2331"
```

ST-LINK firmware older than V2J24 only works with STM32 targets. Update it with STM32CubeProgrammer to debug the SAM boards. `target/stm32h5x.cfg` needs OpenOCD 0.12 or newer.

## pyOCD (CMSIS-DAP, ST-LINK, J-Link)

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
