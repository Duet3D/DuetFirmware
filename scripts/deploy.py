#!/usr/bin/env python3
# pyright: strict
"""Deploy firmware to a Duet 3 main board and the boards connected to it over CAN.

The main board is reached through its HTTP API, served by the board when it runs standalone or by
DSF when it runs with an SBC. Its object model says which boards are connected and which firmware file
each one needs. That file is taken from the boards' CMake builds (see scripts/build.py) and uploaded
to the main board's /firmware directory, with the main board's SD or SBC IAP, as it is running, if
that has been built. Then M997 updates the expansion boards one at a time, and finally the main
board, which restarts.

    scripts/deploy.py duet3.local                     upload and update every board
    scripts/deploy.py duet3.local --debug             use the Debug builds
    scripts/deploy.py duet3.local -b 0 -b 121         only the main board and the board at CAN address 121
    scripts/deploy.py duet3.local -t EXP1HCL          only the 1HCL boards
    scripts/deploy.py duet3.local --upload-only       upload the files but do not update the boards
    scripts/deploy.py duet3.local --main Duet3_CAN0   use this build for the main board
    scripts/deploy.py duet3.local --build             build what the boards need, then deploy it
    scripts/deploy.py duet3.local --clean --debug     rebuild it from clean as Debug, then deploy it
    scripts/deploy.py duet3.local --build --dry-run   show what that would do, without doing it
    scripts/deploy.py duet3.local --bootloader        update the expansion boards' bootloaders instead
    scripts/deploy.py duet3.local --bootloader -t EXP3HC --build
                                                      build the 3HCs' bootloader and update theirs

Boards whose firmware has not been built are left alone. When several builds produce the main
board's firmware file (Duet3_MB6HC and Duet3_MB6HC_no_SD both make Duet3Firmware_MB6HC.bin), the
board's own preset (Duet3_MB6HC) is used unless --main names another.

--bootloader updates the bootloaders of the expansion boards instead, over CAN (M997 S3), leaving their
firmware and the main board alone. Each board asks for the bootloader its firmware was built for,
Duet3Bootloader-<BOOTLOADER_NAME>.bin, which is taken from the Release build of the bootloader preset of
that name. The firmware writes the new bootloader over the old one, so a board must be running Release
firmware, which has a bootloader, to do it; a Debug build ignores the request. The STM32 boards cannot
update their bootloader yet, and a board without a working bootloader cannot be reached over CAN: flash
those over SWD with scripts/flash_bootloader.py. A main board in expansion mode has no bootloader: it
updates its firmware with its CAN IAP (Duet3_CANiap32_<board>.bin), which it loads from its own SD card,
so that has to be copied there by hand.
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import re
import sys
import time
import urllib.parse
import urllib.request
import zlib
from dataclasses import dataclass
from pathlib import Path
from typing import cast

from common.firmware import BUILD, ROOT, Board, board, board_names, build, complete, complete_with, load_boards

FIRMWARE_DIRECTORY = '0:/firmware/'
EXPANSION_UPDATE_TIMEOUT = 180  # seconds for an expansion board to flash and restart
MAIN_UPDATE_TIMEOUT = 120  # seconds for the main board to flash and come back on the network
START_TIMEOUT = 30  # seconds for an update to start before it is assumed to have failed
EXPANSION_CONFIGS = ROOT / 'src/Duet3Expansion/src/Config'  # the expansion boards' configuration headers
DIAGNOSTICS_DELAY = 2  # seconds for an expansion board's diagnostics to reach the main board
ANNOUNCE_TIMEOUT = 2  # seconds for the expansion boards to announce themselves to a restarted main board
MAX_ANNOUNCE_RESTARTS = 2  # times to restart the main board to make them announce themselves


@dataclass(frozen=True)
class Options:
    """The command line, typed."""
    host: str
    password: str
    debug: bool
    addresses: list[int]
    types: list[str]
    main: str | None
    upload_only: bool
    bootloader: bool
    build: bool
    clean: bool
    dry_run: bool


class DuetError(Exception):
    pass


# The main board's HTTP API


class Duet:
    """A session with a Duet's HTTP API (the rr_ requests)."""

    def __init__(self, host: str, password: str) -> None:
        self.base = host if '://' in host else f'http://{host}'
        self.password = password
        self.headers: dict[str, str] = {}
        self.sbc = False

    def request(self, path: str, params: dict[str, str] | None = None, data: bytes | None = None,
                timeout: float = 10) -> bytes:
        url = f'{self.base}/{path}'
        if params:
            url += '?' + urllib.parse.urlencode(params)
        headers = dict(self.headers)
        if data is not None:
            headers['Content-Type'] = 'application/octet-stream'
        with urllib.request.urlopen(urllib.request.Request(url, data, headers), timeout=timeout) as response:
            return cast(bytes, response.read())

    def json(self, path: str, params: dict[str, str] | None = None, data: bytes | None = None,
             timeout: float = 10) -> dict[str, object]:
        return cast(dict[str, object], json.loads(self.request(path, params, data, timeout)))

    def connect(self) -> None:
        reply = self.json('rr_connect', {'password': self.password, 'sessionKey': 'yes'})
        if reply.get('err') != 0:
            reasons = {1: 'wrong password', 2: 'no more HTTP sessions available'}
            raise DuetError(f'cannot log in: {reasons.get(cast(int, reply.get("err")), reply)}')
        # DSF says it is emulating the board's HTTP API when the board runs with an SBC
        self.sbc = reply.get('isEmulated') is True
        key = reply.get('sessionKey')
        self.headers = {'X-Session-Key': str(key)} if key else {}

    def disconnect(self) -> None:
        try:
            self.request('rr_disconnect')
        except OSError:
            pass

    def boards(self) -> list[dict[str, object]]:
        """The boards in the object model, main board first; verbose for the file names."""
        reply = self.json('rr_model', {'key': 'boards', 'flags': 'd99v'})
        return cast(list[dict[str, object]], reply['result'])

    def state(self) -> tuple[str, int]:
        """The main board's status and how many seconds it has been up."""
        state = cast(dict[str, object], self.json('rr_model', {'key': 'state', 'flags': 'v'})['result'])
        return cast(str, state.get('status')), cast(int, state.get('upTime'))

    def upload(self, name: str, data: bytes) -> None:
        params = {'name': FIRMWARE_DIRECTORY + name, 'crc32': f'{zlib.crc32(data):08x}'}
        reply = self.json('rr_upload', params, data, timeout=120)
        if reply.get('err') != 0:
            raise DuetError(f'uploading {name} failed: {reply}')

    def gcode(self, code: str) -> None:
        self.request('rr_gcode', {'gcode': code})

    def reply(self) -> str:
        """The replies to G-codes sent since the last call."""
        return self.request('rr_reply').decode(errors='replace').strip()


# Firmware files


@dataclass(frozen=True)
class Image:
    """A firmware file from a build tree."""
    path: Path
    preset: str


def built_images(boards: list[Board], debug: bool) -> dict[str, list[Image]]:
    """The firmware files the builds have produced, by file name. The firmware is from the Release or
    Debug builds; the IAPs and bootloaders are always Release, as the IAPs are only used to write the
    firmware and a bootloader has to fit in the space the firmware leaves for it."""
    images: dict[str, list[Image]] = {}
    for b in boards:
        preset = b.variant(debug and b.project in ('RepRapFirmware', 'Duet3Expansion'))
        for path in sorted((BUILD / preset).glob('*.bin')) + sorted((BUILD / preset).glob('*.uf2')):
            images.setdefault(path.name, []).append(Image(path, preset))
    return images


def find_image(name: str, images: dict[str, list[Image]], preset: str | None) -> Image | None:
    """The build of a firmware file: the named preset's file of that name, else its image of that type,
    whatever the build calls it (Duet3_CAN0 builds Duet3Firmware_MB6HC_CAN0.bin for the MB6HC). With
    no preset, the build whose preset has the shortest name, being likely the plain variant."""
    if preset is not None:
        if (BUILD / preset / name).is_file():
            return Image(BUILD / preset / name, preset)
        return next((Image(p, preset) for p in sorted((BUILD / preset).glob('*' + Path(name).suffix))), None)
    return min(images.get(name, []), key=lambda i: len(i.preset), default=None)


IAP_PREFIXES = {'Duet3_SDiap32_': '_SD', 'Duet3_SBCiap32_': '_SBC'}


def is_iap(file_name: str) -> bool:
    return file_name.startswith(tuple(IAP_PREFIXES))


def preset_for(file_name: str, boards: list[Board]) -> Board | None:
    """The preset that builds a file a board asks for, to build it before it is looked for. The files
    are named after the board's short name: Duet3Firmware_<name> is built by the RepRapFirmware or
    Duet3Expansion preset of that name less any Duet3 prefix (Duet3_MB6HC, Duet3Mini5plus, EXP3HC),
    Duet3_SDiap32_<name> or Duet3_SBCiap32_<name> by the DuetIAP _SD or _SBC preset whose name, so
    shortened, is or starts it (iap-Duet3_MB6HC_SD, iap-Duet3Mini_SBC for Mini5plus), Duet3Bootloader-<name> by the
    Duet3Bootloader preset bootloader-<name>, and Duet3_CANiap32_<name> by bootloader-Duet3_<name>."""

    def short(b: Board, suffix: str = '') -> str:
        return b.preset.removeprefix('iap-').removesuffix(suffix).removeprefix('Duet3_').removeprefix('Duet3')

    stem = Path(file_name).stem
    if stem.startswith('Duet3Firmware_'):
        name = stem.removeprefix('Duet3Firmware_')
        return next((b for b in boards if b.project in ('RepRapFirmware', 'Duet3Expansion') and short(b) == name),
                    None)
    for prefix, suffix in IAP_PREFIXES.items():
        if stem.startswith(prefix):
            name = stem.removeprefix(prefix)
            iaps = [b for b in boards
                    if b.project == 'DuetIAP' and b.preset.endswith(suffix) and name.startswith(short(b, suffix))]
            return max(iaps, key=lambda b: len(short(b, suffix)), default=None)
    if stem.startswith('Duet3Bootloader-'):
        preset = 'bootloader-' + stem.removeprefix('Duet3Bootloader-')
    elif stem.startswith('Duet3_CANiap32_'):
        preset = 'bootloader-Duet3_' + stem.removeprefix('Duet3_CANiap32_')
    else:
        return None
    return next((b for b in boards if b.project == 'Duet3Bootloader' and b.preset == preset), None)


def bootloader_names() -> dict[str, str]:
    """The bootloader each type of expansion board asks for, by the short name it reports: the
    BOOTLOADER_NAME and BOARD_TYPE_NAME of the board's configuration header."""
    names: dict[str, str] = {}
    for header in sorted(EXPANSION_CONFIGS.glob('*.h')):
        text = header.read_text(errors='replace')
        board_name = re.search(r'^#define\s+BOARD_TYPE_NAME\s+"([^"]+)"', text, re.MULTILINE)
        bootloader = re.search(r'^#define\s+BOOTLOADER_NAME\s+"([^"]+)"', text, re.MULTILINE)
        if board_name and bootloader:
            names[board_name[1]] = bootloader[1]
    return names


def can_iap_file(b: dict[str, object], boards: list[Board]) -> str | None:
    """The CAN IAP of a main board in expansion mode, which has no bootloader to update (M997 S3). Its
    firmware is updated by its CAN IAP, which it loads from its own SD card, as files cannot be sent to it
    over CAN. None for an expansion board."""
    firmware = preset_for(cast(str, b.get('firmwareFileName', '')), boards)
    if firmware is None or firmware.project != 'RepRapFirmware':
        return None
    return f'Duet3_CANiap32_{b.get("shortName", "")}.bin'


def bootloader_file(b: dict[str, object], names: dict[str, str], boards: list[Board]) -> tuple[str | None, str]:
    """The bootloader file an expansion board asks for, or None and why it cannot be updated."""
    short_name = str(b.get('shortName', ''))
    if (iap := can_iap_file(b, boards)) is not None:
        found = preset_for(iap, boards)
        if found is None:
            where = f'{iap}, which no preset builds'
        elif (path := BUILD / found.preset / iap).exists():
            where = f'{iap}, so copy {path.relative_to(ROOT)} to its /firmware directory'
        else:
            where = f'{iap}, so build {found.preset} and copy that to its /firmware directory'
        return None, f'a main board in expansion mode has no bootloader; it loads its CAN IAP from its own SD card: {where}'
    if short_name not in names:
        return None, f'the bootloader of a {short_name} board is not known'
    file_name = f'Duet3Bootloader-{names[short_name]}.bin'
    found = preset_for(file_name, boards)
    if found is None:
        return None, f'no preset builds {file_name}'
    if found.mcu == 'STM32H5':
        return None, ('its firmware cannot update its bootloader yet; '
                      f'flash it with scripts/flash_bootloader.py {found.preset}')
    return file_name, ''


# Updating


@dataclass(frozen=True)
class Target:
    """A connected board and the firmware it is to be given."""
    address: int
    name: str
    image: Image


def check_reply(duet: Duet, what: str) -> None:
    reply = duet.reply()
    if 'Error' in reply:
        raise DuetError(f'{what}: {reply}')


def update_command(target: Target, bootloader: bool) -> str:
    return f'M997 B{target.address}' + (' S3' if bootloader else '')


def bootloader_id(duet: Duet, address: int) -> str | None:
    """The bootloader an expansion board reports in its diagnostics."""
    duet.reply()
    duet.gcode(f'M122 B{address}')
    time.sleep(DIAGNOSTICS_DELAY)
    found = re.search(r'Bootloader ID: (.*)', duet.reply())
    return found[1].strip() if found else None


def update_expansion_board(duet: Duet, target: Target, bootloader: bool) -> None:
    """Update an expansion board's firmware or bootloader and wait for it to restart. The main board
    reports it as flashing, then resetting, and it may then drop out of the object model until it is
    running again."""
    what = 'the bootloader of ' if bootloader else ''
    print(f'Updating {what}{target.name} at CAN address {target.address}', flush=True)
    if bootloader:
        print(f'  bootloader {bootloader_id(duet, target.address) or "not reported"}')
    command = update_command(target, bootloader)
    duet.reply()
    duet.gcode(command)
    start = time.monotonic()
    started = False
    state = None
    while time.monotonic() - start < EXPANSION_UPDATE_TIMEOUT:
        time.sleep(1)
        check_reply(duet, command)
        board_data = next((b for b in duet.boards() if b.get('canAddress') == target.address), None)
        new_state = cast(str, board_data.get('state', 'unknown')) if board_data else 'unknown'
        if new_state != state:
            print(f'  {new_state}', flush=True)
            state = new_state
        if state == 'flashFailed':
            raise DuetError(f'{target.name} at CAN address {target.address} failed to flash')
        if state != 'running':
            started = True
        elif started and board_data:
            if bootloader:
                print(f'  bootloader {bootloader_id(duet, target.address) or "not reported"}')
            else:
                print(f'  firmware {board_data.get("firmwareVersion")} ({board_data.get("firmwareDate")})')
            return
        elif time.monotonic() - start > START_TIMEOUT:
            raise DuetError(f'{target.name} at CAN address {target.address} did not start updating')
    # Debug firmware accepts M997 S3 but does nothing; a failed bootloader update flashes the LED forever
    hint = (': it must be running Release firmware, and if its LED is flashing the update failed '
            '(see scripts/flash_bootloader.py)' if bootloader else '')
    raise DuetError(f'{target.name} at CAN address {target.address} did not finish updating{hint}')


def restart_main_board(duet: Duet, name: str, command: str) -> None:
    """Send a command that restarts the main board and wait for it to come back up, logging in again
    if it went off the network. Standalone, it goes off the network as it restarts; with an SBC, DSF
    keeps answering, and the restart shows as a change of status and its up time starting again."""
    status, up_time = duet.state()
    duet.reply()
    start = time.monotonic()
    started = gone = False
    try:
        duet.gcode(command)
    except OSError:
        gone = True
    while time.monotonic() - start < MAIN_UPDATE_TIMEOUT:
        time.sleep(1)
        try:
            if gone:
                duet.connect()
            else:
                check_reply(duet, command)
            new_status, new_up_time = duet.state()
        except OSError:
            gone = True
            new_status, new_up_time = status, up_time
        if not started and (gone or new_status != status or new_up_time < up_time):
            print('  restarting', flush=True)
            started = True
        if not started and time.monotonic() - start > START_TIMEOUT:
            raise DuetError(f'{name} did not restart after {command}')
        if started and new_up_time < up_time:
            return
    raise DuetError(f'{name} did not come back after {command}')


def board_details(b: dict[str, object]) -> tuple[object, ...]:
    """What the main board reports about an expansion board that should not change when it restarts."""
    return (b.get('state'), b.get('firmwareVersion'), b.get('firmwareDate'))


def unannounced_boards(duet: Duet, expected: dict[int, tuple[object, ...]]) -> list[int]:
    """The CAN addresses of the expansion boards the main board does not report as it did before it
    restarted, once they have had time to announce themselves to it."""
    start = time.monotonic()
    while True:
        reported = {cast(int, b.get('canAddress')): board_details(b) for b in duet.boards()[1:]}
        missing = [address for address, details in expected.items() if reported.get(address) != details]
        if not missing or time.monotonic() - start > ANNOUNCE_TIMEOUT:
            return missing
        time.sleep(2)


def update_main_board(duet: Duet, target: Target) -> None:
    """Update the main board, which restarts once it has written its firmware, and log in again.
    Expansion boards sometimes fail to announce themselves to the restarted main board, leaving its
    object model wrong about them; restarting the main board again makes them announce themselves."""
    expected = {cast(int, b.get('canAddress')): board_details(b) for b in duet.boards()[1:]
                if b.get('state') == 'running'}
    print(f'Updating {target.name}', flush=True)
    restart_main_board(duet, target.name, 'M997')
    main = duet.boards()[0]
    print(f'  firmware {main.get("firmwareVersion")} ({main.get("firmwareDate")})')
    for restarts in range(MAX_ANNOUNCE_RESTARTS + 1):
        missing = unannounced_boards(duet, expected)
        if not missing:
            if restarts:
                print('  the expansion boards have announced themselves')
            return
        addresses = ', '.join(map(str, missing))
        if restarts == MAX_ANNOUNCE_RESTARTS:
            raise DuetError(f'the expansion boards at CAN addresses {addresses} have not announced themselves '
                            f'to {target.name} after {restarts} restarts')
        print(f'  the expansion boards at CAN addresses {addresses} have not announced themselves; '
              'restarting it again', flush=True)
        restart_main_board(duet, target.name, 'M999')


def is_selected(b: dict[str, object], main_address: int, options: Options, boards: list[Board]) -> bool:
    """Whether a connected board is to be updated: every board, unless some are chosen by CAN address
    or by type, given as the short name it reports or the preset that builds its firmware."""
    if not options.addresses and not options.types:
        return True
    if cast(int, b.get('canAddress', main_address)) in options.addresses:
        return True
    names = {str(b.get('shortName', '')).lower()}
    if (file_name := cast(str | None, b.get('firmwareFileName'))) and (found := preset_for(file_name, boards)):
        names.add(found.preset.lower())
    return any(t.lower() in names for t in options.types)


def file_preset(file_name: str, is_main: bool, options: Options, boards: list[Board]) -> str | None:
    """The preset that builds a file for a board: --main's for the main board's firmware, the
    Release one for an IAP or a bootloader, else the preset_for() it in the build type asked for."""
    is_firmware = file_name.startswith('Duet3Firmware_')
    if is_main and is_firmware and options.main is not None:
        return options.main
    found = preset_for(file_name, boards)
    return found.variant(options.debug and is_firmware) if found else None


def build_firmware(connected: list[dict[str, object]], main_address: int, iap_key: str, options: Options,
                   boards: list[Board]) -> bool:
    """Build the firmware the boards being updated need, and the main board's SD IAP, or with
    --bootloader the bootloaders they need."""
    presets: list[str] = []
    names = bootloader_names()
    for b in connected:
        is_main = cast(int, b.get('canAddress', main_address)) == main_address
        if options.bootloader:
            # The CAN IAPs of main boards in expansion mode are built for copying to them by hand
            files = [bootloader_file(b, names, boards)[0] or can_iap_file(b, boards)]
        else:
            files = [cast(str | None, b.get('firmwareFileName'))]
        if is_main and not options.bootloader:
            files.append(cast(str | None, b.get(iap_key)))
        for file_name in filter(None, files):
            if (preset := file_preset(file_name, is_main, options, boards)) is not None:
                presets.append(preset)
            else:
                print(f'Not building {file_name}: no preset is known to build it')
    for preset in dict.fromkeys(presets):
        if options.dry_run:
            print(f'Would build {preset}' + (' from clean' if options.clean else ''))
        elif not build(preset, clean=options.clean):
            print(f'Building {preset} failed', file=sys.stderr)
            return False
    return True


def deploy(options: Options, boards: list[Board]) -> int:
    duet = Duet(options.host, options.password)
    duet.connect()
    try:
        connected = duet.boards()
        # The IAP the main board loads to write its firmware depends on where it is read from
        iap_key = 'iapFileNameSBC' if duet.sbc else 'iapFileNameSD'
        main_address = cast(int, connected[0].get('canAddress', 0))
        connected = [b for b in connected if is_selected(b, main_address, options, boards)]
        if options.bootloader:
            # The main board has no bootloader to update over CAN
            connected = [b for b in connected if cast(int, b.get('canAddress', main_address)) != main_address]
        if not connected:
            print('No connected board matches the boards asked for')
            return 1
        if options.build:
            # Log in again afterwards, as the session times out while building
            duet.disconnect()
            if not build_firmware(connected, main_address, iap_key, options, boards):
                return 1
            duet.connect()
        images = built_images(boards, options.debug)

        def image_for(file_name: str, is_main: bool) -> Image | None:
            # The board's own preset, so another that happens to leave a file of that name is not used
            preset = file_preset(file_name, is_main, options, boards)
            image = find_image(file_name, images, preset)
            if image is None and options.dry_run and options.build and preset is not None:
                # Not built yet, but it would have been by now
                return Image(BUILD / preset / file_name, preset)
            return image

        targets: list[Target] = []
        uploads: list[tuple[str, Image]] = []  # with the name the main board looks for
        names = bootloader_names()
        for b in connected:
            address = cast(int, b.get('canAddress', main_address))
            name = f'{b.get("name")} ({b.get("shortName")})'
            file_name = cast(str | None, b.get('firmwareFileName'))
            is_main = address == main_address
            if options.bootloader:
                file_name, problem = bootloader_file(b, names, boards)
                if file_name is None:
                    print(f'Skipping {name} at CAN address {address}: {problem}')
                    continue
            if not file_name or (image := image_for(file_name, is_main)) is None:
                print(f'Skipping {name} at CAN address {address}: {file_name or "its firmware file"} has not been built')
                continue
            targets.append(Target(address, name, image))
            uploads.append((file_name, image))
            iap_name = cast(str | None, b.get(iap_key))
            if is_main and iap_name:
                if (iap := image_for(iap_name, True)) is not None:
                    uploads.append((iap_name, iap))
                else:
                    print(f'Not uploading {iap_name}, which has not been built; the one on the board will be used')
        if not targets:
            print('Nothing to deploy')
            return 1

        for remote, image in dict.fromkeys(uploads):
            source = image.path.relative_to(BUILD)
            if options.dry_run:
                print(f'Would upload {source} to {FIRMWARE_DIRECTORY}{remote}')
                continue
            print(f'Uploading {source} to {FIRMWARE_DIRECTORY}{remote}', flush=True)
            duet.upload(remote, image.path.read_bytes())
        if options.upload_only:
            return 0

        # The main board goes last, because it restarts and they are updated through it
        for target in sorted(targets, key=lambda t: t.address == main_address):
            if target.address == main_address:
                if options.dry_run:
                    print(f'Would update {target.name} (M997)')
                else:
                    update_main_board(duet, target)
            elif options.dry_run:
                what = 'the bootloader of ' if options.bootloader else ''
                print(f'Would update {what}{target.name} at CAN address {target.address} '
                      f'({update_command(target, options.bootloader)})')
            else:
                update_expansion_board(duet, target, options.bootloader)
        return 0
    finally:
        duet.disconnect()


def parse_options(argv: list[str]) -> Options:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('host', help="the main board's host name or IP address")
    parser.add_argument('-P', '--password', default='reprap', help="the main board's password (default: reprap)")
    parser.add_argument('-d', '--debug', action='store_true', help='deploy the Debug builds')
    parser.add_argument('-b', '--board', dest='addresses', type=int, action='append', default=[], metavar='ADDRESS',
                        help='only update the board at this CAN address (repeatable; the main board is 0)')
    complete_with(parser.add_argument('-t', '--type', dest='types', action='append', default=[], metavar='TYPE',
                                      help='only update boards of this type, e.g. EXP1HCL or Duet3_MB6HC (repeatable; '
                                           'with --board, boards matching either are updated)'), board_names)
    complete_with(parser.add_argument('-m', '--main', metavar='PRESET', help="the build to use for the main board's firmware"), board_names)
    parser.add_argument('-u', '--upload-only', action='store_true', help='upload the files but do not update the boards')
    parser.add_argument('--bootloader', action='store_true',
                        help="update the expansion boards' bootloaders instead of the boards' firmware")
    parser.add_argument('--build', action='store_true', help='build the firmware the boards need first')
    parser.add_argument('-c', '--clean', action='store_true', help='clean the build trees before building (implies --build)')
    parser.add_argument('-n', '--dry-run', action='store_true',
                        help='show what would be built, uploaded and updated, without doing it')
    complete(parser)
    ns = parser.parse_args(argv)
    return Options(
        host=cast(str, ns.host),
        password=cast(str, ns.password),
        debug=cast(bool, ns.debug),
        addresses=cast(list[int], ns.addresses),
        types=cast(list[str], ns.types),
        main=cast(str | None, ns.main),
        upload_only=cast(bool, ns.upload_only),
        bootloader=cast(bool, ns.bootloader),
        build=cast(bool, ns.build) or cast(bool, ns.clean),
        clean=cast(bool, ns.clean),
        dry_run=cast(bool, ns.dry_run),
    )


def main() -> int:
    options = parse_options(sys.argv[1:])
    boards = load_boards()
    if options.main is not None:
        options = dataclasses.replace(options, main=board(options.main, boards).variant(options.debug))
    try:
        return deploy(options, boards)
    except (DuetError, OSError) as e:
        print(f'Error: {e}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
