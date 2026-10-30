# pyright: strict
"""An emulated Duet system: a main board and any number of expansion boards on one CAN bus, each
running the firmware image its build ships.

    with System(workdir, 'Duet3_MB6HC', expansion={1: 'EXP3HC'}, files={'sys/config.g': CONFIG}) as duet:
        duet.boot()
        print(duet.gcode('M115'))
        boards = duet.model('boards')

Emulated time only passes inside run_for() and the methods that wait for something (boot, gcode,
wait_for_frame), so a test is deterministic: it does the same thing, at the same emulated times, on
every run."""

from __future__ import annotations

import json
import math
import os
import re
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from types import TracebackType
from typing import Any

from . import boards
from .boards import BoardType
from .can import CanLog, Frame
from .renode import Renode, RenodeError
from .sdcard import make_image

# Machines run in lockstep, a quantum at a time, and the CAN hub delivers a frame to the other machines
# at the next step, so the quantum is the bus latency. The CAN timestamps are those of the frame's time
# on the bus (DuetMCAN.cs), so the latency does not disturb the boards' clock sync.
#
# Serially (DUET_EMU_SERIAL, the default), the machines take turns, which makes a run deterministic:
# the same test does the same thing at the same emulated times every time. Run in parallel they are
# faster (twice as fast for two boards) but the threads' scheduling makes runs differ slightly, and
# with a small quantum Renode 1.17 delivers SysTick to one machine only about a tenth as often as it
# should while another is busy (10us does that; 100us does not). Taking turns costs time per quantum,
# so serial runs use a longer one.
SERIAL = os.environ.get('DUET_EMU_SERIAL', '1') != '0'
QUANTUM = float(os.environ.get('DUET_EMU_QUANTUM', '0.001' if SERIAL else '0.0001'))
# How far emulated time advances between checks for a reply
POLL = 0.02
MAIN_MACHINE = 'main'
# Duet3Expansion's StepTimer::MaxSyncCount: the board accepts moves once it has had this many good syncs
EXPANSION_SYNC_COUNT = 10
# StepTimer::syncCount, mangled, which is how Renode knows symbols
EXPANSION_SYNC_SYMBOL = '_ZN9StepTimer9syncCountE'


class EmulationError(Exception):
    pass


@dataclass
class Board:
    """One emulated board: its machine in Renode, its type and its CAN address."""
    machine: str
    type: BoardType
    address: int
    image: Path
    elf: Path


class Console:
    """The G-code console of the main board: a UART whose output Renode writes to a file."""

    def __init__(self, system: System, board: Board, uart: str, path: Path):
        self._system = system
        self._board = board
        self._uart = uart
        self.path = path
        self._read = 0
        self._marker = 0
        self.transcript = ''

    def _new_output(self) -> str:
        data = self.path.read_bytes() if self.path.exists() else b''
        text = data[self._read:].decode(errors='replace')
        self._read = len(data)
        self.transcript += text
        return text

    def write_line(self, line: str) -> None:
        escaped = line.replace('\\', '\\\\').replace('"', '\\"')
        self._system.execute(f'{self._uart} WriteLine "{escaped}" LF', self._board)

    def command(self, line: str, timeout: float = 5.0) -> str:
        """Send a line of G-code and return the firmware's reply. An echo command follows it on the same
        channel, which the firmware runs only after the line, so its output marks the end of the reply."""
        self._new_output()
        self._marker += 1
        marker = f'<<{self._marker}>>'
        self.write_line(line)
        self.write_line(f'echo "{marker}"')
        received = ''
        waited = 0.0
        while marker not in received:
            if waited >= timeout:
                raise EmulationError(f'No reply to {line!r} within {timeout}s of emulated time; got {received!r}')
            self._system.run_for(POLL)
            waited += POLL
            received += self._new_output()
        return received[:received.index(marker)].strip()


class System:
    def __init__(self, workdir: Path, main: str = 'Duet3_MB6HC', expansion: dict[int, str] | None = None,
                 files: dict[str, str | bytes] | None = None, debug: bool = False):
        self.workdir = workdir
        self.workdir.mkdir(parents=True, exist_ok=True)
        self.debug = debug
        self.files = files if files is not None else {}
        self.boards: list[Board] = [self._board(MAIN_MACHINE, main, 0)]
        for address, preset in sorted((expansion or {}).items()):
            self.boards.append(self._board(f'exp{address}', preset, address))
        self.renode: Renode | None = None
        self.console: Console | None = None
        self.can = CanLog(self.workdir / 'can.jsonl')
        self.time = 0.0

    def _board(self, machine: str, preset: str, address: int) -> Board:
        board_type = boards.board_type(preset)
        if address != 0 and not board_type.expansion:
            raise ValueError(f'{preset} is not an expansion board')
        if board_type.expansion and not 0 < address < 2 ** len(board_type.address_switches):
            raise ValueError(f'{preset} cannot have address {address}')
        image, elf = boards.firmware(board_type.preset + ('-debug' if self.debug else ''))
        return Board(machine, board_type, address, image, elf)

    @property
    def main(self) -> Board:
        return self.boards[0]

    def board(self, address: int) -> Board:
        for board in self.boards:
            if board.address == address:
                return board
        raise KeyError(f'No board has CAN address {address}')

    # Renode

    def execute(self, command: str, board: Board | None = None) -> str:
        """Run a Renode monitor command, on a board's machine if one is given."""
        if self.renode is None:
            raise EmulationError('the system is not running')
        wanted = board.machine if board else None
        if wanted and self.renode.context != wanted:
            self.renode.execute(f'mach set "{wanted}"')
        return self.renode.execute(command)

    def value(self, command: str, board: Board | None = None) -> int:
        """Run a monitor command that prints a number, and return the number."""
        output = self.execute(command, board)
        numbers = re.findall(r'0x[0-9a-fA-F]+|-?\d+', output)
        if not numbers:
            raise RenodeError(f'{command} printed {output!r}, not a number')
        return int(numbers[-1], 0)

    def start(self) -> None:
        """Create the machines and load their firmware, without running them."""
        boards.fetch_svds(sorted({s for b in self.boards for s in b.type.svds.values()}))
        self.renode = Renode(self.workdir / 'renode.log')
        self.execute(f'logFile @{self.workdir / "emulation.log"} true')
        for variable, svd in sorted({v: s for b in self.boards for v, s in b.type.svds.items()}.items()):
            self.execute(f'${variable}=@{boards.SVD / svd}')
        models = list(dict.fromkeys(['Common/CANBusLogger.cs', 'Common/DuetMCAN.cs', *[m for b in self.boards for m in b.type.models]]))
        self.execute(f'include @{boards.combined_models(models)}')
        self.execute('emulation CreateCANHub "can"')
        self.execute(f'can LogFramesToFile "{self.can.path}"')
        if len(self.boards) > 1:
            self.execute(f'emulation SetGlobalQuantum "{QUANTUM}"')
            if SERIAL:
                self.execute('emulation SetGlobalSerialExecution true')
        for board in self.boards:
            self._create(board)
        # Warnings include every access to a register that nothing models, which is what to model next
        self.execute('logLevel 2')

    def _create(self, board: Board) -> None:
        self.execute(f'mach create "{board.machine}"')
        self.execute(f'machine LoadPlatformDescription @{boards.PLATFORMS / board.type.platform}', board)
        for bit, pin in enumerate(board.type.address_switches):
            # A switch that is on holds its pin low; the others float up to their pull-ups
            if board.address & (1 << bit):
                self.execute(f'port Drive "{pin}" false', board)
        for index, address in enumerate(board.type.serial_number):
            # Each board gets its own serial number, derived from its address so that runs repeat
            self.execute(f'sysbus WriteDoubleWord {address:#x} {0xD0E70000 | board.address << 8 | index:#x}', board)
        loads = [f'sysbus LoadBinary @{board.image} {board.type.app_address:#x}']
        start = board.type.app_address
        symbols = [board.elf]
        if board.type.bootloader:
            bootloader, bootloader_elf = boards.firmware(board.type.bootloader)
            loads.insert(0, f'sysbus LoadBinary @{bootloader} 0x0')
            symbols.append(bootloader_elf)
            start = 0
        # Renode runs the machine's "reset" macro after every reset, so these also restore the firmware
        # and the boot vectors when the firmware resets itself (M999, a firmware update)
        reset = '; '.join([*loads, f'cpu VectorTableOffset {start:#x}', f'cpu PC `sysbus ReadDoubleWord {start + 4:#x}`',
                           f'cpu SP `sysbus ReadDoubleWord {start:#x}`'])
        self.execute(f'macro reset "{reset}"', board)
        for elf in symbols:
            self.execute(f'sysbus LoadSymbolsFrom @{elf}', board)
        self.execute('runMacro $reset', board)
        self.execute(f'connector Connect sysbus.{board.type.can} can', board)
        if board.type.sd_card:
            image = make_image(self.workdir / f'{board.machine}-sd.img', self.files)
            self.execute(f'machine SdCardFromFile @{image} {board.type.sd_card} {64 * 1024 * 1024:#x} true "sd"', board)
        if board.type.console:
            path = self.workdir / f'{board.machine}-console.txt'
            self.execute(f'{board.type.console} CreateFileBackend @{path} true', board)
            self.console = Console(self, board, board.type.console, path)

    def close(self) -> None:
        if self.renode is not None:
            self.renode.close()
            self.renode = None

    def __enter__(self) -> System:
        self.start()
        return self

    def __exit__(self, exc_type: type[BaseException] | None, exc: BaseException | None,
                 traceback: TracebackType | None) -> None:
        self.close()

    # Running

    def run_for(self, seconds: float) -> None:
        """Let `seconds` of emulated time pass, on every board."""
        self.execute(f'emulation RunFor "{seconds:.6f}"')
        self.time += seconds

    def run_until(self, condition: Callable[[], bool], timeout: float, step: float = POLL, what: str = 'the condition') -> float:
        """Run until `condition` holds, checking every `step` seconds of emulated time (a condition may
        let time pass itself, such as one that sends G-code). Returns the time waited."""
        start = self.time
        while not condition():
            if self.time - start >= timeout:
                raise EmulationError(f'Timed out after {timeout}s of emulated time waiting for {what}')
            if step > 0:
                self.run_for(step)
        return self.time - start

    def boot(self, timeout: float = 15.0) -> None:
        """Run until the system is ready to use: the main board answers on its console (once config.g
        has run), every expansion board is running in its object model, and their step clocks are
        synchronised to the main board's, so they will execute moves."""
        if self.console is None:
            raise EmulationError('the main board has no console')
        console = self.console

        def answers() -> bool:
            try:
                console.command('M115', timeout=0.5)
                return True
            except EmulationError:
                return False

        start = self.time
        self.run_until(answers, timeout, step=0, what='the main board to answer on its console')
        expansion = [b.address for b in self.boards if b.type.expansion]
        if expansion:
            def all_running() -> bool:
                states = {b.get('canAddress'): b.get('state') for b in self.model('boards')}
                return all(states.get(a) == 'running' for a in expansion)
            self.run_until(all_running, timeout - (self.time - start), step=0.25, what=f'boards {expansion} to be running')
            self.run_until(lambda: all(self.synced(a) for a in expansion), timeout - (self.time - start), step=0.1,
                           what=f'boards {expansion} to synchronise their clocks')

    def gcode(self, line: str, timeout: float = 5.0) -> str:
        """Send one line of G-code to the main board and return its reply."""
        if self.console is None:
            raise EmulationError('the main board has no console')
        return self.console.command(line, timeout)

    def model(self, key: str = '', flags: str = 'd99vn') -> Any:
        """The main board's object model at `key` (M409), as Python values."""
        reply = self.gcode(f'M409 K"{key}" F"{flags}"')
        start = reply.find('{')
        if start < 0:
            raise EmulationError(f'M409 K"{key}" returned {reply!r}')
        try:
            document = json.loads(reply[start:])
        except json.JSONDecodeError as e:
            raise EmulationError(f'M409 K"{key}" returned invalid JSON: {e}: {reply!r}') from None
        return document.get('result')

    # CAN

    def wait_for_frame(self, type: str | int | None = None, src: int | None = None, dst: int | None = None,
                       response: bool | None = None, where: Callable[[Frame], bool] | None = None,
                       timeout: float = 2.0) -> Frame:
        """Run until a frame like this has been sent since the log's mark, and return the first one."""
        found: list[Frame] = []

        def seen() -> bool:
            found[:] = self.can.find(type, src, dst, response, where)
            return bool(found)

        self.run_until(seen, timeout, what=f'a CAN frame (type={type}, src={src}, dst={dst}, response={response})')
        return found[0]

    def expect_reply(self, request: Frame, timeout: float = 2.0) -> Frame:
        """The standard reply to a request: from the board it went to, back to its sender, with its request ID."""
        return self.wait_for_frame('standardReply', src=request.dst, dst=request.src, response=True,
                                   where=lambda f: f.request_id == request.request_id, timeout=timeout)

    def reply_text(self, request: Frame, timeout: float = 2.0) -> str:
        """The whole text of the reply to a request, which may come in several fragments."""
        def fragments() -> list[Frame]:
            return self.can.find('standardReply', src=request.dst, dst=request.src, response=True,
                                 where=lambda f: f.request_id == request.request_id)
        self.run_until(lambda: any(not f.fields.get('moreFollows') for f in fragments()), timeout,
                       what=f'the last fragment of the reply to {request.type_name}')
        return ''.join(str(f.fields.get('text', '')) for f in sorted(fragments(), key=lambda f: f.fields['fragmentNumber']))

    # Inspecting the boards

    def synced(self, address: int) -> bool:
        """Whether an expansion board's step clock is synchronised to the main board's, which it must be
        before it executes moves (StepTimer::IsSynced, read from its memory)."""
        board = self.board(address)
        return self.value(f'sysbus ReadDoubleWord {self.symbol(board, EXPANSION_SYNC_SYMBOL):#x}', board) >= EXPANSION_SYNC_COUNT

    def symbol(self, board: Board, name: str) -> int:
        """The address of a symbol (by its mangled name) in a board's firmware."""
        return boards.symbols(board.elf)[name]

    def set_analog_input(self, address: int, pin: str, fraction: float) -> None:
        """Make a board's analogue input read `fraction` of full scale."""
        board = self.board(address)
        try:
            adc, channel = board.type.analog_inputs[pin]
        except KeyError:
            raise KeyError(f'{board.type.preset} has no analogue input {pin!r} the emulator knows of') from None
        self.execute(f'{adc} Set {channel} {fraction:.6f}', board)

    def set_thermistor(self, address: int, pin: str, celsius: float, r25: float = 100000.0, beta: float = 4725.0) -> None:
        """Make a thermistor input read a temperature, for a thermistor with the given R25 and B values."""
        resistance = r25 * math.exp(beta * (1 / (celsius + 273.15) - 1 / 298.15))
        series = self.board(address).type.thermistor_series_resistance
        self.set_analog_input(address, pin, resistance / (resistance + series))

    def step_count(self, address: int, driver: int) -> int:
        """How many step pulses a board's driver has been sent: the rising edges on its STEP pin."""
        board = self.board(address)
        peripheral, pin = board.type.step_pins[driver]
        return self.value(f'{peripheral} RisingEdges {pin}', board)
