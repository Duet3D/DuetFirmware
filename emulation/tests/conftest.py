# pyright: strict
"""Fixtures for the emulator tests.

Booting a system costs tens of seconds of host time, so each test module boots one system (a
module-scoped fixture made with `boot_system`) and its tests share it, through a function-scoped
fixture that marks the CAN log so that each test sees only its own traffic. Tests that change the
machine's configuration should put it back, or use a system of their own.

The firmware under test is whatever is in build/<preset>/: build it first, e.g.
    scripts/build.py build Duet3_MB6HC EXP3HC bootloader-SAME5x
Set DUET_EMU_DEBUG=1 to test the -debug builds instead."""

from __future__ import annotations

import os
import sys
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from duet_emu import boards  # noqa: E402
from duet_emu.renode import RenodeError, find_renode  # noqa: E402
from duet_emu.system import System  # noqa: E402

DEBUG = os.environ.get('DUET_EMU_DEBUG', '') not in ('', '0')

# A console on Aux2 (USART2, which the emulator models) in raw mode, so tests can send G-code, and moves
# allowed without homing, since there are no endstops
CONSOLE = 'M575 P3 S2 B57600\n'
NO_HOMING = 'M564 H0 S0\n'

SystemFactory = Callable[..., System]


def approx(expected: float, rel: float | None = None, abs: float | None = None) -> Any:
    """pytest.approx, typed: the pytest in the devcontainer leaves its parameters' types unknown."""
    return pytest.approx(expected, rel=rel, abs=abs)  # pyright: ignore[reportUnknownMemberType]


def _skip_unless_ready(presets: list[str]) -> None:
    try:
        find_renode()
    except RenodeError as e:
        pytest.skip(str(e))
    for preset in presets:
        try:
            boards.firmware(preset + ('-debug' if DEBUG else ''))
        except FileNotFoundError as e:
            pytest.skip(str(e))


@pytest.fixture(scope='module')
def boot_system(request: pytest.FixtureRequest, tmp_path_factory: pytest.TempPathFactory) -> Iterator[SystemFactory]:
    """Make, start and boot a system for this module: boot_system(main, expansion={address: preset}, config=...).
    Its logs (Renode's, the console, the CAN traffic) are kept in pytest's temporary directory."""
    systems: list[System] = []

    def make(main: str = 'Duet3_MB6HC', expansion: dict[int, str] | None = None, config: str = '',
             files: dict[str, str | bytes] | None = None, boot: bool = True) -> System:
        presets = [main, *(expansion or {}).values()]
        bootloaders = [b for b in (boards.board_type(p).bootloader for p in presets) if b]
        _skip_unless_ready(presets + bootloaders)
        system = System(tmp_path_factory.mktemp(request.path.stem), main, expansion, debug=DEBUG,
                        files={'sys/config.g': CONSOLE + config, **(files or {})})
        systems.append(system)
        system.start()
        if boot:
            system.boot()
        return system

    yield make
    for system in systems:
        system.close()

