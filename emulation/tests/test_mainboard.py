# pyright: strict
"""A Duet 3 MB6HC on its own: it boots its shipped firmware, runs config.g from its SD card, answers
G-code, reports itself in its object model, moves its own motors and runs its CAN bus."""

from __future__ import annotations

import pytest

from conftest import NO_HOMING, SystemFactory, approx
from duet_emu.system import System

CONFIG = NO_HOMING + 'M92 X80 Y80 Z400\n'


@pytest.fixture(scope='module')
def _mb6hc(boot_system: SystemFactory) -> System:
    return boot_system('Duet3_MB6HC', config=CONFIG)


@pytest.fixture
def duet(_mb6hc: System) -> System:
    _mb6hc.can.set_mark()
    return _mb6hc


def test_reports_its_firmware(duet: System) -> None:
    reply = duet.gcode('M115')
    board = duet.model('boards')[0]
    assert 'FIRMWARE_NAME: RepRapFirmware for Duet 3 MB6HC' in reply
    assert f'FIRMWARE_VERSION: {board["firmwareVersion"]}' in reply
    assert 'ELECTRONICS: Duet 3 MB6HC' in reply


def test_object_model_describes_the_board(duet: System) -> None:
    board = duet.model('boards')[0]
    assert board['canAddress'] == 0
    assert board['shortName'] == 'MB6HC'
    assert board['firmwareFileName'] == 'Duet3Firmware_MB6HC.bin'
    assert len(board['drivers']) == 6
    # The supply voltages the platform's ADC channels hold
    assert board['vIn']['current'] == approx(24.0, abs=0.2)
    assert board['v12']['current'] == approx(12.0, abs=0.2)


def test_object_model_has_the_configured_steps_per_mm(duet: System) -> None:
    axes = duet.model('move.axes')
    assert [a['letter'] for a in axes[:3]] == ['X', 'Y', 'Z']
    assert [a['stepsPerMm'] for a in axes[:3]] == [80, 80, 400]


def test_move_steps_the_local_driver(duet: System) -> None:
    before = duet.step_count(0, 0)
    duet.gcode('G91')
    duet.gcode('G1 X10 F600')
    duet.gcode('M400', timeout=5.0)                 # waits for the move to finish
    duet.gcode('G90')
    assert duet.step_count(0, 0) - before == 800    # 10mm at 80 steps/mm
    assert duet.model('move.axes[0].machinePosition') == approx(10.0)


def test_broadcasts_clock_sync_messages(duet: System) -> None:
    duet.run_for(1.0)
    syncs = duet.can.find('timeSync', src=0)
    assert all(s.dst == 127 for s in syncs)         # broadcast
    # RepRapFirmware sends one every CanClockIntervalMillis = 211ms
    assert 4 <= len(syncs) <= 5
    intervals = [b.time - a.time for a, b in zip(syncs, syncs[1:])]
    assert all(i == approx(0.211, abs=0.002) for i in intervals)
    # Each carries the step clock when it was sent, at 750kHz
    for a, b in zip(syncs, syncs[1:]):
        assert (b.fields['timeSent'] - a.fields['timeSent']) / (b.time - a.time) == approx(750000, rel=0.01)
