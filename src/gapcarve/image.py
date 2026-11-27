"""Memory-mapped raw image reader and logical views over fragmented byte runs."""

from __future__ import annotations

import mmap
import os
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import Protocol

DEFAULT_SECTOR_SIZE = 512
DEFAULT_CLUSTER_SIZE = 4096


class Source(Protocol):
    """Anything that can return bytes at an absolute offset."""

    def read(self, offset: int, length: int) -> bytes: ...


class Image:
    """A raw disk image mapped read-only, with sector and cluster geometry."""

    def __init__(
        self,
        path: str | os.PathLike[str],
        sector_size: int = DEFAULT_SECTOR_SIZE,
        cluster_size: int = DEFAULT_CLUSTER_SIZE,
    ) -> None:
        if sector_size <= 0 or cluster_size <= 0:
            raise ValueError("sector and cluster sizes must be positive")
        if cluster_size % sector_size:
            raise ValueError("cluster size must be a multiple of the sector size")
        self.path = Path(path)
        self.sector_size = sector_size
        self.cluster_size = cluster_size
        self._file = open(self.path, "rb")  # noqa: SIM115 - closed in close()
        try:
            self.size = os.fstat(self._file.fileno()).st_size
            if self.size == 0:
                raise ValueError(f"image is empty: {self.path}")
            self._map = mmap.mmap(self._file.fileno(), 0, access=mmap.ACCESS_READ)
        except BaseException:
            self._file.close()
            raise

    def close(self) -> None:
        if not self._map.closed:
            self._map.close()
        if not self._file.closed:
            self._file.close()

    def __enter__(self) -> Image:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    @property
    def cluster_count(self) -> int:
        return -(-self.size // self.cluster_size)

    def read(self, offset: int, length: int) -> bytes:
        """Return up to ``length`` bytes at ``offset``; reads past the end are clipped."""
        if offset < 0:
            raise ValueError("negative offset")
        if length <= 0 or offset >= self.size:
            return b""
        return self._map[offset : offset + length]

    def find(self, needle: bytes, start: int = 0, end: int | None = None) -> int:
        """Return the lowest offset of ``needle`` in ``[start, end)`` or -1."""
        return self._map.find(needle, start, self.size if end is None else min(end, self.size))

    def align_up(self, offset: int) -> int:
        """Round ``offset`` up to the next cluster boundary."""
        return -(-offset // self.cluster_size) * self.cluster_size

    def clusters(self, start: int = 0, end: int | None = None) -> Iterator[tuple[int, bytes]]:
        """Yield ``(offset, data)`` for each cluster boundary in ``[start, end)``.

        ``start`` is rounded up to a cluster boundary. The final cluster may be short.
        """
        stop = self.size if end is None else min(end, self.size)
        offset = self.align_up(start)
        while offset < stop:
            yield offset, self.read(offset, min(self.cluster_size, stop - offset))
            offset += self.cluster_size


class _BytesSource:
    def __init__(self, data: bytes) -> None:
        self._data = data

    def read(self, offset: int, length: int) -> bytes:
        return self._data[offset : offset + length]


class View:
    """A logical byte stream made of ordered runs ``(offset, length)`` of a source.

    Validators read through a View, so a fragmented candidate file is checked without
    first copying it out of the image.
    """

    def __init__(self, source: Source, runs: Sequence[tuple[int, int]]) -> None:
        for offset, length in runs:
            if offset < 0 or length <= 0:
                raise ValueError(f"invalid run ({offset}, {length})")
        self._source = source
        self.runs: tuple[tuple[int, int], ...] = tuple(runs)
        starts: list[int] = []
        total = 0
        for _, length in self.runs:
            starts.append(total)
            total += length
        self._starts = starts
        self.size = total

    @classmethod
    def from_bytes(cls, data: bytes) -> View:
        return cls(_BytesSource(data), [(0, len(data))] if data else [])

    def read(self, position: int, length: int) -> bytes:
        """Return up to ``length`` logical bytes starting at ``position``."""
        if position < 0 or length <= 0 or position >= self.size:
            return b""
        stop = min(position + length, self.size)
        parts: list[bytes] = []
        for (offset, run_length), start in zip(self.runs, self._starts, strict=True):
            if start + run_length <= position:
                continue
            if start >= stop:
                break
            low = max(position, start) - start
            high = min(stop, start + run_length) - start
            parts.append(self._source.read(offset + low, high - low))
        return b"".join(parts)

    def tobytes(self) -> bytes:
        return self.read(0, self.size)
