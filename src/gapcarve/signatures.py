"""Header and footer signatures for PNG and ZIP."""

from __future__ import annotations

import struct
from collections.abc import Iterator
from dataclasses import dataclass

from gapcarve.image import Image

PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
PNG_IEND_CHUNK = b"\x00\x00\x00\x00IEND\xaeB`\x82"
ZIP_LOCAL_SIGNATURE = b"PK\x03\x04"
ZIP_EOCD_SIGNATURE = b"PK\x05\x06"
EOCD_SIZE = 22
_EOCD_STRUCT = struct.Struct("<4sHHHHIIH")


@dataclass(frozen=True)
class Header:
    """A file header found at a cluster-aligned image offset."""

    offset: int
    kind: str  # "png" or "zip"


@dataclass(frozen=True)
class Eocd:
    """A parsed ZIP end-of-central-directory record."""

    offset: int
    end: int
    entries: int
    cd_size: int
    cd_offset: int
    comment_length: int

    @property
    def archive_length(self) -> int:
        """Bytes from the first local header to the end of this record, per the record."""
        return self.cd_offset + self.cd_size + EOCD_SIZE + self.comment_length


def scan_headers(image: Image, align: int | None = None) -> list[Header]:
    """Find PNG and ZIP local-header signatures at offsets that are multiples of ``align``.

    ``align`` defaults to the image's cluster size: file systems start files on a cluster
    boundary, so an unaligned signature is data inside some other file.
    """
    step = align or image.cluster_size
    headers: list[Header] = []
    for kind, signature in (("png", PNG_SIGNATURE), ("zip", ZIP_LOCAL_SIGNATURE)):
        position = image.find(signature)
        while position != -1:
            if position % step == 0:
                headers.append(Header(position, kind))
            position = image.find(signature, position + 1)
    headers.sort(key=lambda header: (header.offset, header.kind))
    return headers


def find_png_footer(image: Image, start: int, end: int | None = None) -> int | None:
    """Return the end offset of the first IEND chunk in ``[start, end)``, or None."""
    position = image.find(PNG_IEND_CHUNK, start, end)
    if position == -1:
        return None
    return position + len(PNG_IEND_CHUNK)


def parse_eocd(record: bytes, offset: int) -> Eocd | None:
    """Parse a 22-byte EOCD record found at ``offset``; None if it is not single-disk ZIP."""
    if len(record) < EOCD_SIZE:
        return None
    signature, disk, cd_disk, on_disk, total, cd_size, cd_offset, comment = _EOCD_STRUCT.unpack(
        record[:EOCD_SIZE]
    )
    if signature != ZIP_EOCD_SIGNATURE or disk or cd_disk or on_disk != total:
        return None
    if cd_size == 0xFFFFFFFF or cd_offset == 0xFFFFFFFF or total == 0xFFFF:
        return None  # ZIP64 is out of scope
    return Eocd(offset, offset + EOCD_SIZE + comment, total, cd_size, cd_offset, comment)


def iter_eocd(image: Image, start: int, end: int | None = None) -> Iterator[Eocd]:
    """Yield every plausible EOCD record at or after ``start`` that fits inside the image."""
    position = image.find(ZIP_EOCD_SIGNATURE, start, end)
    while position != -1:
        record = parse_eocd(image.read(position, EOCD_SIZE), position)
        if record is not None and record.end <= image.size:
            yield record
        position = image.find(ZIP_EOCD_SIGNATURE, position + 1, end)
