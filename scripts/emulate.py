#!/usr/bin/env python3
# pyright: strict
"""Run Duet firmware in the Renode emulator (see emulation/README.md).

A system is a main board and any expansion boards, given as PRESET@ADDRESS, on one CAN bus. Each
board runs the image its build ships, from build/<preset>/.

    scripts/emulate.py boards                         the boards the emulator supports
    scripts/emulate.py run Duet3_MB6HC EXP3HC@1       boot a system and type G-code at it
    scripts/emulate.py run Duet3_MB6HC EXP3HC@1 --config my-config.g --can --build
    scripts/emulate.py test                           run the emulator tests (emulation/tests)
    scripts/emulate.py test --build -k expansion      build what they need first, run some of them

At the run prompt, lines are G-code for the main board, and lines starting with ':' are commands:
    :run SECONDS          let emulated time pass
    :can                  the CAN frames since the last prompt, decoded
    :steps ADDRESS        the step pulses each of a board's drivers has had
    :thermistor ADDRESS PIN CELSIUS
                          make a thermistor input read a temperature
    :monitor COMMAND      a Renode monitor command (on the main board's machine)
    :quit
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

from common.firmware import ROOT, build

sys.path.insert(0, str(ROOT / 'emulation'))

from duet_emu import boards as emulated  # noqa: E402
from duet_emu.renode import RenodeError  # noqa: E402
from duet_emu.system import EmulationError, System  # noqa: E402

# A console on Aux2 (USART2), which the emulator models, in raw mode
CONSOLE = 'M575 P3 S2 B57600\n'
# What the tests need built
TEST_PRESETS = ['Duet3_MB6HC', 'EXP3HC']


@dataclass(frozen=True)
class Options:
    """The command line, typed."""
    command: Callable[[Options], int]
    boards: list[str]
    config: str | None
    sd: str | None
    workdir: str | None
    debug: bool
    build: bool
    can: bool
    pytest: list[str]


def presets_to_build(presets: list[str], debug: bool) -> list[str]:
    """The presets, and the bootloaders the boards need, as the variants to build."""
    needed = presets + [b for b in (emulated.board_type(p).bootloader for p in presets) if b]
    return [p + ('-debug' if debug and not p.startswith('bootloader-') else '') for p in dict.fromkeys(needed)]


def build_all(presets: list[str]) -> bool:
    return all(build(p) for p in presets)


def cmd_boards(options: Options) -> int:
    for board_type in emulated.BOARD_TYPES.values():
        kind = 'expansion board' if board_type.expansion else 'main board'
        bootloader = f', through {board_type.bootloader}' if board_type.bootloader else ''
        print(f'{board_type.preset:<14} {kind}{bootloader}')
    return 0


def parse_system(names: list[str]) -> tuple[str, dict[int, str]]:
    main: str | None = None
    expansion: dict[int, str] = {}
    for name in names:
        preset, _, address = name.partition('@')
        board_type = emulated.board_type(preset)
        if board_type.expansion:
            if not address.isdigit():
                sys.exit(f'Give {preset} a CAN address: {preset}@1')
            expansion[int(address)] = preset
        elif main is None:
            main = preset
        else:
            sys.exit('Only one main board')
    if main is None:
        sys.exit('Name a main board, e.g. Duet3_MB6HC')
    return main, expansion


def sd_files(options: Options) -> dict[str, str | bytes]:
    """The SD card: a directory's files, and config.g with the console opened at its start."""
    files: dict[str, str | bytes] = {}
    if options.sd:
        root = Path(options.sd)
        files = {p.relative_to(root).as_posix(): p.read_bytes() for p in sorted(root.rglob('*')) if p.is_file()}
    existing = files.get('sys/config.g', b'')
    config = Path(options.config).read_text() if options.config else (
        existing.decode(errors='replace') if isinstance(existing, bytes) else existing)
    files['sys/config.g'] = CONSOLE + config
    return files


def print_frames(system: System) -> None:
    for frame in system.can.since_mark():
        if frame.type_name != 'timeSync':
            print(f'  {frame}\n      {frame.fields}')
    system.can.set_mark()


def interact(system: System, show_can: bool) -> None:
    system.can.set_mark()
    while True:
        try:
            line = input(f'[{system.time:8.3f}s] > ').strip()
        except EOFError:
            print()
            return
        if not line:
            continue
        try:
            if line.startswith(':'):
                command, *args = line[1:].split(maxsplit=1)
                rest = args[0] if args else ''
                if command in ('quit', 'q', 'exit'):
                    return
                elif command == 'run':
                    system.run_for(float(rest or '1'))
                elif command == 'can':
                    print_frames(system)
                elif command == 'steps':
                    address = int(rest or '0')
                    count = len(system.board(address).type.step_pins)
                    print('  ' + ', '.join(f'{d}: {system.step_count(address, d)}' for d in range(count)))
                elif command == 'thermistor':
                    address, pin, celsius = rest.split()
                    system.set_thermistor(int(address), pin, float(celsius))
                elif command == 'monitor':
                    print(system.execute(rest, system.main))
                else:
                    print(f'  unknown command :{command}')
                continue
            reply = system.gcode(line, timeout=30)
            if reply:
                print(reply)
            if show_can:
                print_frames(system)
        except (EmulationError, RenodeError, KeyError, ValueError) as e:
            print(f'  {e}')


def cmd_run(options: Options) -> int:
    main, expansion = parse_system(options.boards)
    presets = [main, *expansion.values()]
    if options.build and not build_all(presets_to_build(presets, options.debug)):
        return 1
    workdir = Path(options.workdir) if options.workdir else ROOT / 'build' / 'emulation' / 'run'
    try:
        with System(workdir, main, expansion, files=sd_files(options), debug=options.debug) as system:
            print(f'Booting {", ".join(f"{p}@{a}" for a, p in expansion.items()) or main}; logs in {workdir}')
            system.boot()
            print(f'Ready after {system.time:.2f}s of emulated time. G-code, or :quit')
            interact(system, options.can)
    except (EmulationError, RenodeError, FileNotFoundError) as e:
        print(e, file=sys.stderr)
        return 1
    return 0


def cmd_test(options: Options) -> int:
    if options.build and not build_all(presets_to_build(TEST_PRESETS, options.debug)):
        return 1
    command = [sys.executable, '-m', 'pytest', str(ROOT / 'emulation' / 'tests'), *options.pytest]
    env = {'DUET_EMU_DEBUG': '1'} if options.debug else {}
    import os
    return subprocess.run(command, cwd=ROOT, env=os.environ | env).returncode


def parse_options(argv: Sequence[str]) -> Options:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(required=True, metavar='command')

    p = sub.add_parser('boards', help='the boards the emulator supports')
    p.set_defaults(command=cmd_boards)

    p = sub.add_parser('run', help='boot a system and type G-code at it')
    p.add_argument('boards', nargs='+', metavar='BOARD', help='a main board preset, and expansion boards as PRESET@ADDRESS')
    p.add_argument('--config', help="config.g for the main board (the console is opened before it)")
    p.add_argument('--sd', metavar='DIR', help='a directory to copy onto the SD card, e.g. one holding sys/ and macros/')
    p.add_argument('--workdir', help='where to keep the logs, SD card image and CAN trace (default build/emulation/run)')
    p.add_argument('--can', action='store_true', help='print the CAN traffic after each command')
    p.set_defaults(command=cmd_run)

    p = sub.add_parser('test', help='run the emulator tests; other arguments go to pytest')
    p.set_defaults(command=cmd_test)

    for p in (sub.choices['run'], sub.choices['test']):
        p.add_argument('-d', '--debug', action='store_true', help='use the Debug builds')
        p.add_argument('-b', '--build', action='store_true', help='build the firmware first')

    args, extra = parser.parse_known_args(argv)
    if extra and args.command is not cmd_test:
        parser.error(f'unrecognised arguments: {" ".join(extra)}')
    return Options(command=args.command, boards=getattr(args, 'boards', []), config=getattr(args, 'config', None),
                   sd=getattr(args, 'sd', None), workdir=getattr(args, 'workdir', None), debug=getattr(args, 'debug', False),
                   build=getattr(args, 'build', False), can=getattr(args, 'can', False), pytest=extra)


def main() -> int:
    options = parse_options(sys.argv[1:])
    return options.command(options)


if __name__ == '__main__':
    sys.exit(main())
