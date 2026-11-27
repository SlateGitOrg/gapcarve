from __future__ import annotations

import random
from pathlib import Path

from gapcarve.synth import encode_png

CLUSTER = 512


def micro_png(idat_size: int = 256, width: int = 64, height: int = 64) -> tuple[bytes, list[int]]:
    return encode_png(width, height, random.Random(5), noise_bits=6, idat_size=idat_size)


def write_layout(
    path: Path, parts: list[tuple[int, bytes]], size: int = 96 * 1024, seed: int = 9
) -> Path:
    """A random-filled image with ``parts`` (byte offset, data) written over it."""
    buffer = bytearray(random.Random(seed).randbytes(size))
    for offset, data in parts:
        buffer[offset : offset + len(data)] = data
    path.write_bytes(buffer)
    return path


def split_layout(data: bytes, start: int, k: int, gap: int, cluster: int = CLUSTER):
    """Parts that put the first ``k`` clusters at ``start`` and the rest after ``gap`` clusters."""
    resume = start + (k + gap) * cluster
    return [(start, data[: k * cluster]), (resume, data[k * cluster :])]
