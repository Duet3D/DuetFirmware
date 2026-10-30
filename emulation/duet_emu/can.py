# pyright: strict
"""The CAN traffic between the emulated boards, as the bus logger (peripherals/Common/CANBusLogger.cs)
records it, decoded with CANlib's definitions.

A frame's extended ID carries the message type, the source and destination addresses and whether
it is a response (CANlib's CanId.h). The message types are read from CanId.h itself, so they always
match the firmware being tested."""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from functools import cache, cached_property
from pathlib import Path
from typing import Any

from .boards import ROOT

CANLIB = ROOT / 'lib' / 'CANlib' / 'src'

# CanId's layout
DST_SHIFT = 0
SRC_SHIFT = 8
RESPONSE_BIT = 1 << 15
TYPE_SHIFT = 16
ADDRESS_MASK = 0x7F
TYPE_MASK = 0x1FFF
BROADCAST = 127


@cache
def message_types() -> dict[int, str]:
    """CANlib's CanMessageType values and their names."""
    source = (CANLIB / 'CanId.h').read_text()
    body = source[source.index('enum class CanMessageType'):]
    body = body[body.index('{') + 1:body.index('};')]
    body = re.sub(r'//.*', '', body)
    types: dict[int, str] = {}
    for name, value in re.findall(r'(\w+)\s*=\s*(0x[0-9a-fA-F]+|\d+)', body):
        types[int(value, 0)] = name
    return types


@cache
def gcode_results() -> list[str]:
    """CANlib's GCodeResult names, in order: what a standard reply's resultCode means."""
    source = (CANLIB / 'GCodeResult.h').read_text()
    body = source[source.index('enum class GCodeResult'):]
    body = re.sub(r'//.*', '', body[body.index('{') + 1:body.index('};')])
    return [name.strip() for name in body.split(',') if name.strip()]


@cache
def message_type(name: str) -> int:
    for value, n in message_types().items():
        if n == name:
            return value
    raise KeyError(f'CANlib has no message type "{name}"')


@dataclass(frozen=True)
class Frame:
    time: float                 # emulated seconds at which the sender transmitted it
    machine: str                # the sending machine
    id: int
    data: bytes
    fd: bool = False
    brs: bool = False

    @cached_property
    def fields(self) -> dict[str, Any]:
        """The payload's fields by name, decoded with CANlib's layouts (canmessages.py)"""
        from .canmessages import decode
        return decode(self.type_name, self.data)

    @property
    def params(self) -> dict[str, Any]:
        """The G-code parameters that a CanMessageGeneric request carries, e.g. {'S': 1, 'P': '1.temp0'}"""
        return dict(self.fields.get('params', {}))

    @property
    def type(self) -> int:
        return (self.id >> TYPE_SHIFT) & TYPE_MASK

    @property
    def type_name(self) -> str:
        return message_types().get(self.type, f'unknown{self.type}')

    @property
    def src(self) -> int:
        return (self.id >> SRC_SHIFT) & ADDRESS_MASK

    @property
    def dst(self) -> int:
        return (self.id >> DST_SHIFT) & ADDRESS_MASK

    @property
    def is_response(self) -> bool:
        return bool(self.id & RESPONSE_BIT)

    @property
    def result(self) -> str | None:
        """A standard reply's result: 'ok', 'error', 'warning' and so on (GCodeResult)"""
        if self.type_name != 'standardReply':
            return None
        code = self.fields.get('resultCode')
        results = gcode_results()
        return results[code] if isinstance(code, int) and code < len(results) else None

    @property
    def request_id(self) -> int | None:
        """The request ID that requests and their standard replies carry in their first 12 bits."""
        if len(self.data) < 2:
            return None
        return int.from_bytes(self.data[:2], 'little') & 0x0FFF

    def __str__(self) -> str:
        kind = 'reply' if self.is_response else 'request'
        dst = 'all' if self.dst == BROADCAST else str(self.dst)
        return f'{self.time:10.6f} {self.src:>3} -> {dst:<3} {self.type_name} ({kind}) {self.data.hex()}'


def _matches(frame: Frame, type: str | int | None, src: int | None, dst: int | None, response: bool | None,
             where: Callable[[Frame], bool] | None) -> bool:
    if type is not None:
        wanted = message_type(type) if isinstance(type, str) else type
        if frame.type != wanted:
            return False
    return ((src is None or frame.src == src) and (dst is None or frame.dst == dst)
            and (response is None or frame.is_response == response) and (where is None or where(frame)))


class CanLog:
    """The frames on the bus so far. Reading it does not advance emulated time."""

    def __init__(self, path: Path):
        self.path = path
        self._frames: list[Frame] = []
        self._offset = 0
        self.mark = 0                      # index of the first frame that find() and expect() consider

    def _update(self) -> None:
        if not self.path.exists():
            return
        with self.path.open('rb') as f:
            f.seek(self._offset)
            data = f.read()
        complete = data[:data.rfind(b'\n') + 1]
        self._offset += len(complete)
        for line in complete.decode().splitlines():
            record = json.loads(line)
            self._frames.append(Frame(record['t'] / 1e6, record['machine'], record['id'], bytes.fromhex(record['data']),
                                      record['fd'], record['brs']))

    @property
    def frames(self) -> list[Frame]:
        self._update()
        return list(self._frames)

    def since_mark(self) -> list[Frame]:
        return self.frames[self.mark:]

    def set_mark(self) -> None:
        """Make find() and expect() ignore the frames sent so far."""
        self.mark = len(self.frames)

    def find(self, type: str | int | None = None, src: int | None = None, dst: int | None = None,
             response: bool | None = None, where: Callable[[Frame], bool] | None = None) -> list[Frame]:
        return [f for f in self.since_mark() if _matches(f, type, src, dst, response, where)]

    def __iter__(self) -> Iterator[Frame]:
        return iter(self.frames)

    def __len__(self) -> int:
        return len(self.frames)

    def dump(self, frames: list[Frame] | None = None) -> str:
        return '\n'.join(str(f) for f in (frames if frames is not None else self.frames))
