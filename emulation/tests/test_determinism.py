# pyright: strict
"""The emulator is deterministic: the same system given the same G-code sends the same CAN frames at the
same emulated times, and its console prints the same text, every time. Tests rely on that to mean
the same thing on every run, so check it, with two boards, which is where it could go wrong."""

from __future__ import annotations

from conftest import NO_HOMING, SystemFactory

CONFIG = NO_HOMING + 'M584 X1.0\nM92 X80\n'


def test_two_runs_are_identical(boot_system: SystemFactory) -> None:
    traces: list[tuple[bytes, str]] = []
    for _ in range(2):
        system = boot_system('Duet3_MB6HC', expansion={1: 'EXP3HC'}, config=CONFIG)
        system.gcode('M569 P1.0 S0')
        system.gcode('G91')
        system.gcode('G1 X10 F600')
        system.gcode('M400')
        system.close()
        assert system.console is not None
        traces.append((system.can.path.read_bytes(), system.console.transcript))
    (frames, console), (frames_again, console_again) = traces
    assert frames == frames_again
    assert console == console_again
