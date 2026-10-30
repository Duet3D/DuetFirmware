# pyright: strict
"""The boards the emulator knows: which platform describes each, which peripheral models and SVDs it
needs, and how its firmware is loaded. The firmware is always the image the build ships (the .bin
with its CRC appended), loaded where a real board has it."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from functools import cache
from pathlib import Path
from typing import Any

EMULATION = Path(__file__).resolve().parent.parent
ROOT = EMULATION.parent
BUILD = ROOT / 'build'
PLATFORMS = EMULATION / 'platforms'
PERIPHERALS = EMULATION / 'peripherals'
SVD = EMULATION / 'svd'

# SVDs are Microchip's register descriptions. They are not committed; fetch_svds() downloads them,
# either directly or out of Microchip's device pack for the part (a zip file).
SVD_SOURCES: dict[str, tuple[str, str | None]] = {
    'ATSAME70Q21.svd': ('https://dl.antmicro.com/projects/renode/svd/ATSAME70Q21.svd', None),
    'ATSAME51N19A.svd': ('https://packs.download.microchip.com/Microchip.SAME51_DFP.3.9.267.atpack', 'svd/ATSAME51N19A.svd'),
}

_SAME5X_MODELS = ('SAME5x/SAME5x_RegisterFile.cs', 'SAME5x/SAME5x_Port.cs', 'SAME5x/SAME5x_TimerCounter.cs',
                  'SAME5x/SAME5x_Dmac.cs', 'SAME5x/SAME5x_Adc.cs')
_SAME70_MODELS = ('SAME70/SAME70_TimerCounter.cs', 'SAME70/SAME70_ParallelIO.cs', 'SAME70/SAME70_AnalogFrontEnd.cs',
                  'SAME70/SAME70_Xdmac.cs', 'SAME70/SAME70_Hsmci.cs', 'SAME70/SAME70_ResetController.cs',
                  'SAME70/SAME70_UsartSpi.cs')


@dataclass(frozen=True)
class BoardType:
    preset: str                          # the CMake preset that builds its firmware
    platform: str                        # its platform description, in platforms/
    models: tuple[str, ...]              # C# peripheral models it needs, in peripherals/
    svds: dict[str, str]                 # Renode variable -> SVD file, for the platform's ApplySVD
    app_address: int                     # where the application image goes in flash
    bootloader: str | None = None        # preset of the bootloader that a real board has at 0
    console: str | None = None           # the UART carrying the G-code console (main boards)
    sd_card: str | None = None           # the controller an SD card attaches to
    can: str = 'mcan1'                   # the CAN controller on the board's CAN bus
    # An expansion board's address switches, bit 0 first, which read low when on. Empty for main boards.
    address_switches: tuple[str, ...] = ()
    # Each driver's STEP pin, as (GPIO peripheral, pin argument to its RisingEdges command)
    step_pins: tuple[tuple[str, str], ...] = ()
    # Where the part keeps its 128-bit serial number, which the firmware reports as its unique ID
    serial_number: tuple[int, ...] = ()
    # Analogue inputs by the firmware's pin names, as (ADC peripheral, channel)
    analog_inputs: dict[str, tuple[str, int]] = field(default_factory=dict[str, tuple[str, int]])
    # The resistor in series with each thermistor input, which with the thermistor divides the reference
    thermistor_series_resistance: float = 2200.0

    @property
    def expansion(self) -> bool:
        return bool(self.address_switches)


BOARD_TYPES: dict[str, BoardType] = {b.preset: b for b in [
    # STEP pins: Config/Pins_Duet3_MB6HC.h
    BoardType('Duet3_MB6HC', 'Duet3_MB6HC.repl', _SAME70_MODELS, {'svd_same70': 'ATSAME70Q21.svd'},
              app_address=0x400000, console='usart2', sd_card='hsmci', can='mcan1',
              step_pins=tuple(('pioc', str(pin)) for pin in (18, 16, 28, 1, 4, 9))),
    # Config/EXP3HC.h
    BoardType('EXP3HC', 'EXP3HC.repl', _SAME5X_MODELS, {'svd_same51': 'ATSAME51N19A.svd'},
              app_address=0x10000, bootloader='bootloader-SAME5x', can='can1',
              address_switches=('PC11', 'PC12', 'PC14', 'PC15'),
              step_pins=(('port', '"PA25"'), ('port', '"PA27"'), ('port', '"PA01"')),
              serial_number=(0x008061FC, 0x00806010, 0x00806014, 0x00806018),
              analog_inputs={'temp0': ('adc1', 5), 'temp1': ('adc1', 0), 'temp2': ('adc1', 9),
                             'vin': ('adc0', 10), 'v12': ('adc1', 7)}),
]}


def board_type(preset: str) -> BoardType:
    try:
        return BOARD_TYPES[preset.removesuffix('-debug')]
    except KeyError:
        raise ValueError(f'The emulator does not support {preset}; it supports {", ".join(BOARD_TYPES)}') from None


def firmware(preset: str) -> tuple[Path, Path]:
    """The shipped image (.bin) of a preset's build and the .elf it was made from."""
    directory = BUILD / preset
    elves = sorted(directory.glob('*.elf'))
    if len(elves) != 1:
        raise FileNotFoundError(f'No firmware in {directory}: build it with "scripts/build.py build {preset}"')
    elf = elves[0]
    image = elf.with_suffix('.bin')
    if not image.is_file():
        raise FileNotFoundError(f'{image} is missing: rebuild {preset}')
    return image, elf


def fetch_svds(names: list[str] | None = None) -> None:
    """Download the SVD files (or all of them) that are not already in svd/."""
    import tempfile
    import urllib.request
    import zipfile
    SVD.mkdir(exist_ok=True)
    for name in names if names is not None else list(SVD_SOURCES):
        target = SVD / name
        if target.is_file():
            continue
        url, member = SVD_SOURCES[name]
        temporary = target.with_suffix('.part')
        if member is None:
            urllib.request.urlretrieve(url, temporary)
        else:
            with tempfile.TemporaryDirectory() as directory:
                pack = Path(directory) / 'pack.zip'
                urllib.request.urlretrieve(url, pack)
                with zipfile.ZipFile(pack) as archive:
                    temporary.write_bytes(archive.read(member))
        temporary.rename(target)


def combined_models(models: list[str]) -> Path:
    """One C# file holding the given peripheral models, so that Renode compiles them in one go, which
    is several seconds faster than including them one by one."""
    import hashlib
    sources = [(PERIPHERALS / m).read_text() for m in models]
    digest = hashlib.sha256('\0'.join(sources).encode()).hexdigest()[:16]
    target = BUILD / 'emulation' / f'models-{digest}.cs'
    if not target.is_file():
        usings: list[str] = []
        bodies: list[str] = []
        for model, source in zip(models, sources):
            start = re.search(r'^namespace ', source, re.MULTILINE).start()  # type: ignore[union-attr]
            usings += [line.strip() for line in source[:start].splitlines() if line.startswith('using ')]
            bodies.append(f'// {model}\n{source[start:]}')
        target.parent.mkdir(parents=True, exist_ok=True)
        text = '// Generated by duet_emu.boards.combined_models from emulation/peripherals\n'
        text += '\n'.join(sorted(set(usings))) + '\n\n' + '\n'.join(bodies)
        temporary = target.with_suffix('.part')
        temporary.write_text(text)
        temporary.rename(target)
    return target


@cache
def symbols(elf: Path) -> dict[str, int]:
    """The addresses of an image's symbols, by mangled name. (Renode's own lookup only knows code.)"""
    import importlib
    elffile: Any = importlib.import_module('elftools.elf.elffile')      # pyelftools has no type information
    result: dict[str, int] = {}
    with elf.open('rb') as f:
        for section in elffile.ELFFile(f).iter_sections():
            if section['sh_type'] == 'SHT_SYMTAB':
                for symbol in section.iter_symbols():
                    if symbol.name:
                        result[symbol.name] = int(symbol['st_value'])
    return result
