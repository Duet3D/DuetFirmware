# pyright: strict
"""Several expansion boards on one bus: two EXP3HCs, at addresses 2 and 5 set by their switches. Each
must be enumerated, configured and moved on its own, with the CAN traffic for one board going only
to that board."""

from __future__ import annotations

import pytest

from conftest import NO_HOMING, SystemFactory
from duet_emu.system import System

ADDRESSES = (2, 5)
CONFIG = NO_HOMING + 'M584 X2.0 Y5.0 Z0.2\nM92 X80 Y80 Z400\n'


@pytest.fixture(scope='module')
def _system(boot_system: SystemFactory) -> System:
    return boot_system('Duet3_MB6HC', expansion={a: 'EXP3HC' for a in ADDRESSES}, config=CONFIG)


@pytest.fixture
def duet(_system: System) -> System:
    _system.can.set_mark()
    return _system


def test_each_board_is_in_the_object_model_at_its_address(duet: System) -> None:
    boards = duet.model('boards')
    assert [b['canAddress'] for b in boards] == [0, *ADDRESSES]
    assert all(b['shortName'] == 'EXP3HC' and b['state'] == 'running' for b in boards[1:])
    # Each has its own serial number
    assert boards[1]['uniqueId'] != boards[2]['uniqueId']


def test_each_board_announced_itself_from_its_own_address(duet: System) -> None:
    announcers = sorted({f.src for f in duet.can.frames if f.type_name == 'announceV1'})
    assert announcers == list(ADDRESSES)


def test_driver_configuration_goes_only_to_its_board(duet: System) -> None:
    duet.gcode('M569 P5.0 S0')
    requests = duet.can.find('m569', src=0, response=False)
    assert [r.dst for r in requests] == [5]
    assert duet.model('boards[1].drivers[0].config.direction') is True
    assert duet.model('boards[2].drivers[0].config.direction') is False
    duet.gcode('M569 P5.0 S1')


def test_one_move_steps_both_boards(duet: System) -> None:
    before = {a: duet.step_count(a, 0) for a in ADDRESSES}
    duet.gcode('G91')
    duet.gcode('G1 X5 Y2.5 F600')
    duet.gcode('M400', timeout=5.0)
    duet.gcode('G90')
    moves = {f.dst: f for f in duet.can.find('movementLinearShaped', src=0)}
    assert sorted(moves) == list(ADDRESSES)
    assert moves[2].fields['perDrive'][0]['steps'] == 400
    assert moves[5].fields['perDrive'][0]['steps'] == 200
    # Both boards start the move at the same time by the main board's clock
    assert moves[2].fields['whenToExecute'] == moves[5].fields['whenToExecute']
    assert {a: duet.step_count(a, 0) - before[a] for a in ADDRESSES} == {2: 400, 5: 200}


def test_each_board_answers_for_itself(duet: System) -> None:
    for address in ADDRESSES:
        duet.can.set_mark()
        assert duet.gcode(f'M115 B{address}').startswith('Duet EXP3HC')
        replies = duet.can.find('standardReply', response=True, dst=0)
        assert {r.src for r in replies} == {address}
