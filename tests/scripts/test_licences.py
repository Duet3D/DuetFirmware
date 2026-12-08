# pyright: strict
"""licences.py's ScanCode cache: what it reuses, and how it survives a damaged or foreign file."""

from __future__ import annotations

import json
import tempfile
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

from common import licences

LICENCE_TEXT = b'Permission is hereby granted, free of charge, to any person obtaining a copy\n'


def fake_scancode(files: dict[str, Path]) -> dict[str, object]:
    """ScanCode's answer for the staged copies, one MIT licence file per key"""
    return {
        'files': [{'type': 'file', 'path': f'{key}/{path.name}',
                   'detected_license_expression_spdx': 'MIT', 'holders': [{'holder': 'Duet3D Ltd'}]}
                  for key, path in files.items()],
        'license_references': []}


class ScanCacheTest(TestCase):
    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        root = Path(self.directory.name)
        self.cache = root / 'licence-scan.json'
        self.patches = [patch.object(licences, 'CACHE', self.cache),
                        patch.object(licences, 'scancode_version', lambda: '32.4.0'),
                        patch.object(licences, 'run_scancode', fake_scancode)]
        for p in self.patches:
            p.start()
        self.licence = root / 'LICENSE'
        self.licence.write_bytes(LICENCE_TEXT)

    def tearDown(self) -> None:
        for p in self.patches:
            p.stop()
        self.directory.cleanup()

    def test_an_unchanged_file_is_not_scanned_again(self) -> None:
        self.assertEqual(licences.scan({'licence': self.licence}).files['licence'].licence, 'MIT')
        with patch.object(licences, 'run_scancode', side_effect=AssertionError('scanned again')):
            self.assertEqual(licences.scan({'licence': self.licence}).files['licence'].licence, 'MIT')

    def test_a_changed_file_is_scanned_again(self) -> None:
        licences.scan({'licence': self.licence})
        self.licence.write_bytes(LICENCE_TEXT + b'and another paragraph\n')
        with patch.object(licences, 'run_scancode', side_effect=fake_scancode) as scancode:
            licences.scan({'licence': self.licence})
        scancode.assert_called_once()

    def test_a_damaged_cache_is_replaced_rather_than_fatal(self) -> None:
        self.cache.write_text('{"scancode": "32.4.0", "files": {"abc": {"licen')
        self.assertEqual(licences.scan({'licence': self.licence}).files['licence'].licence, 'MIT')
        self.assertEqual(json.loads(self.cache.read_text())['scancode'], '32.4.0')

    def test_a_cache_of_another_scancode_is_discarded(self) -> None:
        self.cache.write_text(json.dumps({'scancode': '31.0.0', 'licences': {},
                                          'files': {'deadbeef': {'licence': 'GPL-3.0-only', 'holders': []}}}))
        licences.scan({'licence': self.licence})
        self.assertNotIn('deadbeef', json.loads(self.cache.read_text())['files'])

    def test_the_cache_is_not_left_half_written(self) -> None:
        licences.scan({'licence': self.licence})
        self.assertEqual(list(self.cache.parent.glob('*.tmp')), [])
        self.assertIn('files', json.loads(self.cache.read_text()))
