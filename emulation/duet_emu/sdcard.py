# pyright: strict
"""SD card images: a FAT32 filesystem holding a directory tree, as RepRapFirmware expects to find
on its card (sys/config.g and so on)."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

# FAT32 needs at least 65525 clusters; at 512 byte sectors and one sector per cluster that is 32MB
SIZE_MB = 64


def make_image(image: Path, files: dict[str, str | bytes], size_mb: int = SIZE_MB) -> Path:
    """Write a FAT32 image holding `files`, which maps paths on the card (such as "sys/config.g")
    to their contents. Needs mkfs.vfat (dosfstools) and mcopy (mtools)."""
    for tool in ('mkfs.vfat', 'mcopy', 'mmd'):
        if not shutil.which(tool):
            raise RuntimeError(f'{tool} is needed to build SD card images: install dosfstools and mtools')
    image.parent.mkdir(parents=True, exist_ok=True)
    with image.open('wb') as f:
        f.truncate(size_mb * 1024 * 1024)
    subprocess.run(['mkfs.vfat', '-F', '32', '-n', 'DUET', str(image)], check=True, capture_output=True)

    staging = image.with_suffix('.files')
    shutil.rmtree(staging, ignore_errors=True)
    for path, contents in files.items():
        target = staging / path
        target.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(contents, str):
            # RepRapFirmware reads either line ending; CRLF is what DWC writes
            contents = contents.replace('\r\n', '\n').replace('\n', '\r\n').encode()
        target.write_bytes(contents)

    environment = os.environ | {'MTOOLS_SKIP_CHECK': '1'}
    directories = sorted({p.parent for p in staging.rglob('*') if p.is_file()} - {staging})
    made: set[Path] = set()
    for directory in directories:
        relative = directory.relative_to(staging)
        for part in reversed([relative, *relative.parents][:-1]):
            if part not in made:
                subprocess.run(['mmd', '-i', str(image), f'::/{part.as_posix()}'],
                               check=True, capture_output=True, env=environment)
                made.add(part)
    for file in sorted(p for p in staging.rglob('*') if p.is_file()):
        relative = file.relative_to(staging).as_posix()
        subprocess.run(['mcopy', '-i', str(image), str(file), f'::/{relative}'],
                       check=True, capture_output=True, env=environment)
    shutil.rmtree(staging)
    return image
