# Emulation

Runs the firmware images this workspace builds, unmodified, in the [Renode](https://renode.io) emulator: a main board and any number of expansion boards, each its own emulated MCU, on one emulated CAN bus. Tests send G-code to the main board and check its replies, its object model, the CAN messages between the boards and the step pulses each driver receives.

| Board | Preset | MCU | Notes |
| --- | --- | --- | --- |
| Duet 3 MB6HC | `Duet3_MB6HC` | SAME70Q20B | Console on Aux2 (USART2); SD card; CAN |
| Duet 3 Expansion 3HC | `EXP3HC` | SAME51N19A | Boots through `bootloader-SAME5x`; address from its switches |

## Quick start

```sh
scripts/emulate.py test --build                  # build the images the tests use, then run them
scripts/emulate.py test -k expansion -v          # some of the tests (arguments go to pytest)
scripts/emulate.py run Duet3_MB6HC EXP3HC@1 --can
```

`run` boots a system and gives a prompt for G-code. With `--can` it prints the CAN traffic each command causes, decoded:

```
[   3.660s] > M569 P1.0
Driver 1.0 runs forwards, active low enable, mode spreadCycle, ...
    3.660200   0 -> 1   m569 (request) 0110000000
      {'requestId': 1, 'paramMap': 1, 'params': {'P': 0}}
    3.660400   1 -> 0   standardReply (reply) 01108000447269...
      {'requestId': 1, 'resultCode': 1, 'fragmentNumber': 0, ..., 'text': 'Driver 1.0 runs forwards, ...'}
```

Lines starting with `:` are commands: `:run 2` lets 2 seconds of emulated time pass, `:steps 1` shows the step pulses board 1's drivers have had, `:thermistor 1 temp0 200` makes a thermistor read 200°C, `:monitor <command>` runs a Renode command. `--config` gives a `config.g`, `--sd` a directory to put on the SD card. Logs, the SD card image and the CAN trace go in `build/emulation/run/`.

Everything needed is in the devcontainer: Renode (`/opt/renode`), `dosfstools` and `mtools` for SD card images, pytest and pyelftools. CI runs the tests on every push (the `emulation` job).

## Writing tests

Tests are in `tests/`. Booting takes tens of seconds of host time, so each module boots one system and its tests share it:

```python
@pytest.fixture(scope='module')
def _system(boot_system: SystemFactory) -> System:
    return boot_system('Duet3_MB6HC', expansion={1: 'EXP3HC'}, config='M584 X1.0\nM92 X80\n')

@pytest.fixture
def duet(_system: System) -> System:
    _system.can.set_mark()                  # each test sees only the frames sent after it starts
    return _system

def test_m569_configures_the_remote_driver(duet: System) -> None:
    assert duet.gcode('M569 P1.0 S0') == ''
    request = duet.wait_for_frame('m569', src=0, dst=1, response=False)
    assert request.params == {'P': 0, 'S': 0}
    assert duet.expect_reply(request).result == 'ok'
    assert duet.model('boards[1].drivers[0].config.direction') is False
```

`boot_system` puts the config on the SD card after the line that opens the console (`M575 P3 S2`), and `boot()` returns once the main board answers, every expansion board is running in its object model, and their clocks are synchronised so that they will execute moves.

| `System` | |
| --- | --- |
| `gcode(line)` | Send G-code to the main board and return its reply |
| `model(key)` | The main board's object model at `key`, as Python values (`M409`) |
| `run_for(seconds)`, `run_until(condition, timeout)` | Let emulated time pass |
| `can.find(type, src, dst, response, where)` | The frames since the mark that match |
| `wait_for_frame(...)` | Run until such a frame is sent, and return it |
| `expect_reply(request)`, `reply_text(request)` | The standard reply to a request, and its whole text |
| `step_count(address, driver)` | Step pulses a driver has received (rising edges on its STEP pin) |
| `set_thermistor(address, pin, celsius)`, `set_analog_input(address, pin, fraction)` | What an expansion board's input reads |
| `execute(command, board)` | A Renode monitor command |

A `Frame` has its `type_name`, `src`, `dst`, `is_response` and `time` (emulated seconds when it was sent), and its payload decoded by name in `fields`. Generic messages (M308, M950, M569...) also have their G-code parameters in `params`, and standard replies their `result` (`'ok'`, `'error'`...).

Emulated time passes only when a test lets it, and the boards take turns to run, so tests are deterministic: they do the same thing at the same emulated time on every run, and a timeout is in emulated seconds however slow the host is.

Set `DUET_EMU_DEBUG=1` (or `scripts/emulate.py test --debug`) to test the Debug builds instead.

## How it works

`duet_emu/` drives a headless Renode through its monitor socket. Each board is a Renode machine, made from its platform description (`platforms/<board>.repl`) and the peripheral models it needs (`peripherals/`), with the board's image loaded where the real board has it: the application `.bin` with its CRC, after its bootloader if it has one. The machines' CAN controllers are connected to one CAN hub, and the hub's traffic is written to a file (`peripherals/Common/CANBusLogger.cs`) that `duet_emu/can.py` reads.

The CAN messages are decoded with CANlib's own definitions (`duet_emu/canmessages.py`). The message structs are compiled with the ARM toolchain and their layouts read from the debug information; CANlib's parameter tables are dumped by a small host program; the message types come from `CanId.h`. So the decoder always matches the firmware being tested, with nothing to keep up to date by hand. The results are cached in `build/emulation/`.

Two things matter for running several boards together:

- **Clock sync.** Expansion boards synchronise their step clocks to the main board's with CAN timestamps, and will not move until they have. Renode's M_CAN model has no timestamps, so `peripherals/Common/DuetMCAN.cs` is Renode's model with them added (and a fix to the event type of transmit events, which CoreN2G checks). A frame takes the time on the bus that its length and the bit timing (NBTP, DBTP) give, and both the sender and the receivers stamp it with the moment it finished, by the sender's clock, so the sync has no jitter from the emulator: the boards report peak jitter of a few step clocks.
- **Determinism.** The machines take turns, a quantum (1ms) at a time, so a run is repeatable: the same test sends the same frames at the same emulated times, and the consoles print the same text, on every run. A frame reaches the other boards at the next turn, so the bus latency is up to a quantum, but its timestamps are those of its time on the bus, so the latency does not disturb the clock sync. `DUET_EMU_SERIAL=0` runs the machines in parallel instead (with a 100µs quantum, `DUET_EMU_QUANTUM`), which is twice as fast for two boards, but then the threads' scheduling makes runs differ slightly; a smaller quantum than 100µs trips a Renode bug that delivers SysTick to one machine about a tenth as often as it should while another is busy.

One board runs at about a third of real time, two at about a sixth and three at about an eighth (measured on a 12-core host: Renode emulates each CPU at 100 MIPS, and the firmware's main loops never sleep). Starting a system takes about 5 seconds, most of it compiling the peripheral models, and booting it 3 to 5 seconds of emulated time, most of that waiting for the expansion boards' clocks to synchronise. The whole test suite takes about three minutes.

### Peripheral models

Peripherals that the firmware only configures and then polls until they are ready are register files whose status bits say they are (`SAME5x_RegisterFile`). The rest are modelled as far as the firmware needs; anything not modelled falls back to Renode's SVD-generated registers, which log each access as a warning in the system's `emulation.log`. That log is the list of what to model next.

| Model | Models |
| --- | --- |
| `Common/DuetMCAN.cs` | Bosch M_CAN, SAME70 and SAME5x, with timestamps |
| `Common/CANBusLogger.cs` | Writes the bus traffic to a file |
| `SAME5x/SAME5x_Port.cs` | GPIO. Pins can be driven (switches, straps); STEP pins' rising edges are counted |
| `SAME5x/SAME5x_TimerCounter.cs` | TC: the step clock and its compare interrupts |
| `SAME5x/SAME5x_Dmac.cs` | DMA, and the CRC unit the bootloader checks the firmware with |
| `SAME5x/SAME5x_Adc.cs` | ADC: what each input reads, as a fraction of full scale |
| `SAME5x/SAME5x_RegisterFile.cs` | Clocks, power, NVM controller and the other configure-and-poll peripherals |
| `SAME70/*` | The MB6HC's peripherals, from [meeloo/duet3-emulation](https://github.com/meeloo/duet3-emulation) |

## Adding a board

1. Write `platforms/<board>.repl`. For a new MCU write the MCU's file too (as `SAME51.repl`) and have the board's include it with `using`. The board's file says what is connected: pin straps (`port: drivenLow:`), what the analogue inputs read.
2. Add a `BoardType` to `duet_emu/boards.py`: the preset, its bootloader, CAN controller, address switches, STEP pins and analogue inputs, from the board's `Config/*.h` in Duet3Expansion or `Pins_*.h` in RepRapFirmware. Add the SVD to `SVD_SOURCES` if it is a new MCU.
3. Boot it (`scripts/emulate.py run Duet3_MB6HC <board>@<address>`) and read `emulation.log` in the run directory: a CPU that is stuck is usually spinning on a status bit, and the warnings say which peripheral it is reading. Model it, and repeat.
4. Add tests.

## Not modelled yet

- **Stepper driver communication.** TMC drivers do not answer over SPI or UART, so driver status and StallGuard are not meaningful. Step pulses are counted on the STEP pins, which is what motion tests check.
- **Heaters' effect.** Heater outputs drive nothing; a thermistor reads what a test sets. Heater control loops, tuning and fault detection need a thermal model.
- **Endstops, probes, filament monitors, accelerometers, fans' tachometers.**
- **USB and the network.** The console is Aux2. The MB6HC's Ethernet works in Renode but needs a TAP interface on the host, which the devcontainer does not have.
- **Other boards.** Mini 5+ (SAME54) and the SAME5x expansion boards should need little beyond their platform files; the SAMC21 boards (TOOL1LC, EXP1XD...) need SAMC21 versions of the SAME5x models.

## Credits

The SAME70 peripheral models and the MB6HC platform started from Sébastien Metrot's [duet3-emulation](https://github.com/meeloo/duet3-emulation) (MIT, see `peripherals/SAME70/LICENSE`). `SAME70_ParallelIO.cs` has per-pin edge counts added. `DuetMCAN.cs` is Antmicro's MCAN model from Renode 1.17.0 (MIT) with timestamps added; its header lists the changes. The SVD files are Microchip's, downloaded when first needed rather than committed.
