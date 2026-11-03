# pyright: strict
"""deploy.py, against a fake main board with an EXP3HC at CAN address 1 and a TOOL1LC at 20."""

from __future__ import annotations

import re
import time
from unittest.mock import patch

import deploy
from common.duet import Connector

from .support import ScriptTest, run_main


class FakeDuet(Connector):
    """A main board's object model, in which an expansion board flashes and restarts when M997 updates it."""
    mode = 'standalone'
    sbc = False

    def __init__(self) -> None:
        super().__init__('http://duet3.local', None, 1, 1)
        self.boards: list[dict[str, object]] = [
            {'canAddress': 0, 'name': 'Duet 3 MB6HC', 'shortName': 'MB6HC', 'state': 'running',
             'firmwareFileName': 'Duet3Firmware_MB6HC.bin', 'iapFileNameSD': 'Duet3_SDiap32_MB6HC.bin'},
            {'canAddress': 1, 'name': 'Duet 3 Expansion 3HC', 'shortName': 'EXP3HC', 'state': 'running',
             'firmwareFileName': 'Duet3Firmware_EXP3HC.bin'},
            {'canAddress': 20, 'name': 'Duet 3 Toolboard 1LC', 'shortName': 'TOOL1LC', 'state': 'running',
             'firmwareFileName': 'Duet3Firmware_TOOL1LC.bin'},
        ]
        self.sent: list[str] = []
        self.uploads: dict[str, bytes] = {}
        self.pending: dict[int, list[str]] = {}  # the states boards being updated go through

    def connect(self) -> None: pass
    def code(self, gcode: str, wait: bool = True) -> str: return self.send(gcode)
    def replies(self) -> str: return ''
    def filelist(self, directory: str) -> list[dict[str, object]]: return []
    def fileinfo(self, name: str) -> object: return None
    def download(self, name: str) -> bytes: return b''
    def delete(self, name: str, recursive: bool) -> None: pass
    def move(self, old: str, new: str, force: bool) -> None: pass
    def mkdir(self, directory: str) -> None: pass

    def send(self, gcode: str) -> str:
        self.sent.append(gcode)
        if found := re.fullmatch(r'M997 B(\d+)', gcode):
            self.pending[int(found[1])] = ['flashing', 'resetting', 'running']
        return ''

    def model(self, key: str, flags: str | None = None) -> object:
        assert key == 'boards'
        for b in self.boards:
            if states := self.pending.get(int(str(b['canAddress']))):
                b['state'] = states.pop(0)
        return [dict(b) for b in self.boards]

    def upload(self, name: str, data: bytes, modified: str | None = None) -> None:
        self.uploads[name] = data


class DeployTest(ScriptTest):
    def setUp(self) -> None:
        super().setUp()
        self.duet = FakeDuet()
        self.open_session = self.enterContext(patch.object(deploy, 'open_session', return_value=self.duet))
        self.build_preset = self.enterContext(patch.object(deploy, 'build', return_value=True))
        self.enterContext(patch.object(deploy, 'bootloader_names', return_value={'EXP3HC': 'SAME5x', 'TOOL1LC': 'SAMC21'}))
        self.enterContext(patch.object(time, 'sleep'))
        for preset in ('Duet3_MB6HC', 'Duet3_MB6HC-debug', 'Duet3_MB6HC_no_SD'):
            self.built(preset, 'Duet3Firmware_MB6HC.bin', data=preset.encode())
        self.built('EXP3HC', 'Duet3Firmware_EXP3HC.bin', data=b'EXP3HC')
        self.built('EXP3HC-debug', 'Duet3Firmware_EXP3HC.bin', data=b'EXP3HC-debug')
        self.built('iap-Duet3_MB6HC_SD', 'Duet3_SDiap32_MB6HC.bin')
        self.built('bootloader-SAME5x', 'Duet3Bootloader-SAME5x.bin')

    def deploy(self, *argv: str) -> tuple[int, str]:
        return run_main(deploy.main, 'duet3.local', *argv)

    def updated(self, out: str) -> list[str]:
        return re.findall(r'Would update (.*)', out)

    def test_dry_run_plans_every_built_board_main_last(self) -> None:
        status, out = self.deploy('-n')
        self.assertEqual(status, 0)
        self.assertEqual(self.open_session.call_args.args[:2], ('duet3.local', 'reprap'))
        self.assertIn('Would upload Duet3_MB6HC/Duet3Firmware_MB6HC.bin to 0:/firmware/Duet3Firmware_MB6HC.bin', out)
        self.assertIn('Would upload iap-Duet3_MB6HC_SD/Duet3_SDiap32_MB6HC.bin', out)
        self.assertIn('Would upload EXP3HC/Duet3Firmware_EXP3HC.bin', out)
        self.assertIn('Skipping Duet 3 Toolboard 1LC (TOOL1LC) at CAN address 20: Duet3Firmware_TOOL1LC.bin has not been built', out)
        self.assertEqual(self.updated(out), ['Duet 3 Expansion 3HC (EXP3HC) at CAN address 1 (M997 B1)',
                                             'Duet 3 MB6HC (MB6HC) (M997)'])
        self.assertEqual((self.duet.sent, self.duet.uploads), ([], {}))
        self.assertEqual(self.deploy('--dry-run')[1], out)

    def test_password_and_debug(self) -> None:
        status, out = self.deploy('-P', 'secret', '-d', '-n')
        self.assertEqual(status, 0)
        self.assertEqual(self.open_session.call_args.args[:2], ('duet3.local', 'secret'))
        self.assertIn('Would upload Duet3_MB6HC-debug/Duet3Firmware_MB6HC.bin', out)
        self.assertIn('Would upload EXP3HC-debug/Duet3Firmware_EXP3HC.bin', out)
        self.assertIn('Would upload iap-Duet3_MB6HC_SD/', out)  # the IAP is always Release
        self.deploy('--password', 'other', '--debug', '-n')
        self.assertEqual(self.open_session.call_args.args[1], 'other')

    def test_choosing_boards_by_address_and_type(self) -> None:
        main = 'Duet 3 MB6HC (MB6HC) (M997)'
        exp = 'Duet 3 Expansion 3HC (EXP3HC) at CAN address 1 (M997 B1)'
        for argv, expected in ((['-b', '0'], [main]), (['--board', '1'], [exp]), (['-t', 'exp3hc'], [exp]),
                               (['--type', 'Duet3_MB6HC'], [main]), (['-b', '1', '-t', 'MB6HC'], [exp, main])):
            with self.subTest(argv=argv):
                self.assertEqual(self.updated(self.deploy('-n', *argv)[1]), expected)
        self.assertEqual(self.deploy('-n', '-t', 'EXP1XD'), (1, 'No connected board matches the boards asked for\n'))

    def test_main_preset(self) -> None:
        self.assertIn('Would upload Duet3_MB6HC_no_SD/Duet3Firmware_MB6HC.bin', self.deploy('-n', '-m', 'Duet3_MB6HC_no_SD')[1])
        self.built('Duet3_MB6HC_no_SD-debug', 'Duet3Firmware_MB6HC.bin')
        self.assertIn('Would upload Duet3_MB6HC_no_SD-debug/Duet3Firmware_MB6HC.bin',
                      self.deploy('-n', '--main', 'Duet3_MB6HC_no_SD', '-d')[1])
        self.assertIn('Unknown board "NOPE"', self.deploy('-m', 'NOPE')[1])

    def test_upload_only(self) -> None:
        for flag in ('-u', '--upload-only'):
            self.duet.uploads.clear()
            self.assertEqual(self.deploy(flag)[0], 0)
            self.assertEqual(self.duet.uploads, {'0:/firmware/Duet3Firmware_MB6HC.bin': b'Duet3_MB6HC',
                                                 '0:/firmware/Duet3_SDiap32_MB6HC.bin': b'image',
                                                 '0:/firmware/Duet3Firmware_EXP3HC.bin': b'EXP3HC'})
            self.assertEqual(self.duet.sent, [])

    def test_updates_an_expansion_board(self) -> None:
        status, out = self.deploy('-b', '1')
        self.assertEqual(status, 0)
        self.assertEqual(list(self.duet.uploads), ['0:/firmware/Duet3Firmware_EXP3HC.bin'])
        self.assertEqual(self.duet.sent, ['M997 B1'])
        self.assertIn('Updating Duet 3 Expansion 3HC (EXP3HC) at CAN address 1\n  flashing\n  resetting\n  running', out)

    def test_bootloader(self) -> None:
        status, out = self.deploy('--bootloader', '-n')
        self.assertEqual(status, 0)
        self.assertIn('Would upload bootloader-SAME5x/Duet3Bootloader-SAME5x.bin to 0:/firmware/Duet3Bootloader-SAME5x.bin', out)
        self.assertIn('TOOL1LC) at CAN address 20: Duet3Bootloader-SAMC21.bin has not been built', out)
        self.assertEqual(self.updated(out), ['the bootloader of Duet 3 Expansion 3HC (EXP3HC) at CAN address 1 (M997 B1 S3)'])

    def test_build_and_clean(self) -> None:
        expected = ['Duet3_MB6HC', 'iap-Duet3_MB6HC_SD', 'EXP3HC', 'TOOL1LC']
        out = self.deploy('--build', '-n')[1]
        self.assertEqual(re.findall(r'Would build (\S+)\n', out), expected)
        self.build_preset.assert_not_called()
        self.assertEqual(re.findall(r'Would build (\S+) from clean', self.deploy('-c', '-n')[1]), expected)
        self.assertEqual(re.findall(r'Would build (\S+)', self.deploy('--build', '--bootloader', '-n')[1]),
                         ['bootloader-SAME5x', 'bootloader-SAMC21'])

        for flag, clean in (('--build', False), ('--clean', True)):
            with self.subTest(flag=flag):
                self.build_preset.reset_mock()
                self.assertEqual(self.deploy(flag, '-d', '-u')[0], 0)
                self.assertEqual([(c.args[0], c.kwargs['clean']) for c in self.build_preset.call_args_list],
                                 [(p, clean) for p in ('Duet3_MB6HC-debug', 'iap-Duet3_MB6HC_SD', 'EXP3HC-debug', 'TOOL1LC-debug')])

    def test_build_failure(self) -> None:
        self.build_preset.return_value = False
        status, out = self.deploy('--build')
        self.assertEqual(status, 1)
        self.assertIn('Building Duet3_MB6HC failed', out)
        self.assertEqual(self.duet.uploads, {})

