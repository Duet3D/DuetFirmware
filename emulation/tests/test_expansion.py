# pyright: strict
"""A Duet 3 MB6HC with an EXP3HC at CAN address 1, each running its shipped firmware (the EXP3HC
through its bootloader). G-code sent to the main board must produce the right CAN requests, the
expansion board's replies, and the right object model."""

from __future__ import annotations

import pytest

from conftest import NO_HOMING, SystemFactory, approx
from duet_emu.system import System

CONFIG = NO_HOMING + 'M584 X1.0 Y1.1 Z0.2\nM92 X80 Y80 Z400\n'


@pytest.fixture(scope='module')
def _system(boot_system: SystemFactory) -> System:
    return boot_system('Duet3_MB6HC', expansion={1: 'EXP3HC'}, config=CONFIG)


@pytest.fixture
def duet(_system: System) -> System:
    _system.can.set_mark()
    return _system


def test_board_is_in_the_object_model(duet: System) -> None:
    main, expansion = duet.model('boards')
    assert expansion['canAddress'] == 1
    assert expansion['shortName'] == 'EXP3HC'
    assert expansion['name'] == 'Duet 3 Expansion EXP3HC'
    assert expansion['state'] == 'running'
    assert expansion['firmwareFileName'] == 'Duet3Firmware_EXP3HC.bin'
    assert expansion['firmwareVersion'] == main['firmwareVersion']
    assert len(expansion['drivers']) == 3


def test_board_announced_itself_and_was_acknowledged(duet: System) -> None:
    frames = duet.can.frames                        # from the start, not since the mark
    announce = next(f for f in frames if f.type_name == 'announceV1')
    assert announce.src == 1 and announce.dst == 0
    board_type, version, _date = announce.fields['boardTypeAndFirmwareVersion'].split('|')
    assert board_type == 'EXP3HC'
    assert version == duet.model('boards[0].firmwareVersion')
    assert announce.fields['numDrivers'] == 3
    acknowledge = next(f for f in frames if f.type_name == 'acknowledgeAnnounce' and f.time > announce.time)
    assert acknowledge.src == 0 and acknowledge.dst == 1


def test_board_reports_its_status(duet: System) -> None:
    duet.run_for(0.6)
    reports = duet.can.find('boardStatusReportV1', src=1, dst=0)
    assert len(reports) >= 2                        # every 250ms


def test_board_reports_its_supplies_and_temperature(duet: System) -> None:
    board = duet.model('boards[1]')
    assert board['vIn']['current'] == approx(24.0, abs=0.2)
    assert board['v12']['current'] == approx(12.0, abs=0.2)
    assert board['mcuTemp']['current'] == approx(25.0, abs=1.0)
    assert board['uniqueId']                        # from the part's serial number


def test_m115_is_answered_by_the_expansion_board(duet: System) -> None:
    reply = duet.gcode('M115 B1')
    request = duet.can.find('returnInfo', src=0, dst=1, response=False)[0]
    assert duet.reply_text(request) == reply
    assert reply.startswith('Duet EXP3HC rev 1.03 or later firmware version ')


def test_m569_configures_the_remote_driver(duet: System) -> None:
    assert duet.gcode('M569 P1.0 S0') == ''
    request = duet.wait_for_frame('m569', src=0, dst=1, response=False)
    assert request.params == {'P': 0, 'S': 0}
    assert duet.expect_reply(request).result == 'ok'
    assert duet.model('boards[1].drivers[0].config.direction') is False

    duet.gcode('M569 P1.0 S1')
    assert duet.model('boards[1].drivers[0].config.direction') is True


def test_m569_reports_the_remote_driver(duet: System) -> None:
    reply = duet.gcode('M569 P1.1')
    request = duet.can.find('m569', dst=1)[0]
    assert request.params == {'P': 1}
    assert reply == duet.reply_text(request)
    assert reply.startswith('Driver 1.1 runs forwards')


def test_m308_creates_a_remote_sensor(duet: System) -> None:
    assert duet.gcode('M308 S1 P"1.temp0" Y"thermistor" T100000 B4725') == ''
    request = duet.wait_for_frame('m308V1', src=0, dst=1, response=False)
    # The board number is in the CAN address; the board sees only its own port name
    assert request.params == {'S': 1, 'P': 'temp0', 'Y': 'thermistor', 'T': 100000.0, 'B': 4725.0}
    assert duet.expect_reply(request).result == 'ok'
    sensor = duet.model('sensors.analog[1]')
    assert sensor['type'] == 'remote'
    reply = duet.gcode('M308 S1')
    assert reply.startswith('Sensor 1 type thermistor using pin 1.temp0')


def test_remote_thermistor_temperature_reaches_the_object_model(duet: System) -> None:
    duet.gcode('M308 S3 P"1.temp2" Y"thermistor" T100000 B4725')
    duet.set_thermistor(1, 'temp2', 25.0)
    duet.run_for(1.0)
    assert duet.model('sensors.analog[3].lastReading') == approx(25.0, abs=0.5)

    duet.can.set_mark()
    duet.set_thermistor(1, 'temp2', 100.0)
    duet.run_for(1.0)
    assert duet.model('sensors.analog[3].lastReading') == approx(100.0, abs=0.5)
    # The board broadcasts its sensors' temperatures; the main board puts them in its object model
    report = duet.can.find('sensorTemperaturesReport', src=1)[-1]
    assert report.fields['whichSensors'] & (1 << 3)
    duet.set_thermistor(1, 'temp2', 25.0)


def test_m950_creates_a_remote_heater_and_fan(duet: System) -> None:
    duet.gcode('M308 S2 P"1.temp1" Y"thermistor"')
    assert duet.gcode('M950 H1 C"1.out0" T2') == ''
    heater = duet.wait_for_frame('m950Heater', dst=1)
    assert heater.params['H'] == 1 and heater.params['C'] == 'out0' and heater.params['T'] == 2
    assert duet.expect_reply(heater).result == 'ok'

    assert duet.gcode('M950 F1 C"1.out3"') == ''
    fan = duet.wait_for_frame('m950Fan', dst=1)
    assert fan.params['F'] == 1 and fan.params['C'] == 'out3'
    assert duet.expect_reply(fan).result == 'ok'

    duet.gcode('M106 P1 S0.5')
    speed = duet.wait_for_frame('setFanSpeed', dst=1)
    assert speed.fields['fanNumber'] == 1
    assert speed.fields['pwm'] == approx(0.5)
    assert duet.expect_reply(speed).result == 'ok'
    assert duet.model('fans[1].requestedValue') == approx(0.5)


def test_move_is_stepped_by_the_expansion_board(duet: System) -> None:
    before = [duet.step_count(1, d) for d in range(3)]
    duet.gcode('G91')
    duet.gcode('G1 X10 Y-5 F600')
    move = duet.wait_for_frame('movementLinearShaped', src=0, dst=1)
    duet.gcode('M400', timeout=5.0)
    duet.gcode('G90')
    # The message tells the board how far each of its drivers goes: X and Y are its drivers 0 and 1
    # (CAN-FD pads the frame to its next valid length, so there may be more entries than drivers)
    assert move.fields['numDrivers'] == 2
    assert [d['steps'] for d in move.fields['perDrive'][:2]] == [800, -400]
    # It starts the move in the future by the main board's clock, which the expansion board is synced to
    assert move.fields['whenToExecute'] > 0
    after = [duet.step_count(1, d) for d in range(3)]
    assert [a - b for a, b in zip(after, before)] == [800, 400, 0]
    assert duet.model('move.axes[0].machinePosition') == approx(10.0)
    assert duet.model('move.axes[1].machinePosition') == approx(-5.0)


def test_clock_sync_is_tight(duet: System) -> None:
    # The board reports its clock sync in M122: jitter in step clocks (750kHz) and how often it resynced
    reply = duet.gcode('M122 B1')
    line = next(l for l in reply.splitlines() if l.startswith('Sync err accum'))
    jitter = line.split('peak jitter ')[1].split(',')[0]
    negative, positive = (int(v) for v in jitter.split('/'))
    assert -20 <= negative <= 0 <= positive <= 20
    assert 'resyncs 0/0' in line
