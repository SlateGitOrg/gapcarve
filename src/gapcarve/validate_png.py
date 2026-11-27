"""PNG validation by chunk length, chunk CRC-32 and exact decompressed size.

A file is valid only if every chunk's CRC-32 matches, IHDR is 8-bit non-interlaced RGB or
RGBA, and the concatenated IDAT stream inflates to exactly ``height * (1 + width * bpp)``
bytes. When it is not valid the result says where the first bad chunk starts, so a carver
can localise a fragment boundary instead of guessing.
"""

from __future__ import annotations

import struct
import zlib
from dataclasses import dataclass, field

from gapcarve.image import View
from gapcarve.signatures import PNG_SIGNATURE

MAX_CHUNK_LENGTH = 0x7FFFFFFF
MAX_INFLATED_BYTES = 256 * 1024 * 1024
_BYTES_PER_PIXEL = {2: 3, 6: 4}  # colour type -> bytes per pixel at 8-bit depth


@dataclass
class ValidationStats:
    """Counters that let tests prove how much work a search did."""

    validations: int = 0
    chunks_checked: int = 0
    crc_bytes: int = 0


@dataclass(frozen=True)
class PngHeader:
    width: int
    height: int
    color_type: int

    @property
    def bytes_per_pixel(self) -> int:
        return _BYTES_PER_PIXEL[self.color_type]

    @property
    def inflated_size(self) -> int:
        return self.height * (1 + self.width * self.bytes_per_pixel)


@dataclass(frozen=True)
class PngState:
    """Resumable position: everything before ``pos`` passed validation."""

    pos: int = 0
    header: PngHeader | None = None
    idat: tuple[bytes, ...] = ()

    @property
    def idat_chunks(self) -> int:
        return len(self.idat)


@dataclass(frozen=True)
class PngResult:
    ok: bool
    reason: str
    length: int  # file length when ok, else 0
    valid_end: int  # end of the last chunk that passed (the failing chunk starts here)
    fail_end: int | None  # end of the failing chunk as its length field declares it
    header_sane: bool  # the failing chunk's length and type fields look like a real header
    state: PngState = field(default_factory=PngState)


def parse_ihdr(data: bytes) -> tuple[PngHeader | None, str]:
    """Return the header, or (None, reason) when IHDR is not 8-bit non-interlaced RGB/RGBA."""
    if len(data) != 13:
        return None, "IHDR length is not 13"
    width, height, depth, color, compression, filter_method, interlace = struct.unpack(
        ">IIBBBBB", data
    )
    if width == 0 or height == 0:
        return None, "IHDR has a zero dimension"
    if depth != 8 or color not in _BYTES_PER_PIXEL:
        return None, "IHDR is not 8-bit RGB or RGBA"
    if compression or filter_method or interlace:
        return None, "IHDR uses a non-standard method or interlacing"
    header = PngHeader(width, height, color)
    if header.inflated_size > MAX_INFLATED_BYTES:
        return None, "IHDR dimensions are implausibly large"
    return header, ""


def _inflates_exactly(parts: tuple[bytes, ...] | list[bytes], expected: int) -> str:
    """Return an empty string when the IDAT stream inflates to exactly ``expected`` bytes."""
    inflater = zlib.decompressobj()
    try:
        produced = inflater.decompress(b"".join(parts), expected + 1)
    except zlib.error as error:
        return f"IDAT stream does not inflate: {error}"
    if len(produced) != expected or not inflater.eof:
        return f"IDAT stream inflates to {len(produced)} bytes, expected {expected}"
    if inflater.unused_data or inflater.unconsumed_tail:
        return "IDAT stream has trailing bytes"
    return ""


def validate_png(
    view: View, state: PngState | None = None, stats: ValidationStats | None = None
) -> PngResult:
    """Walk chunks from ``state`` (or the signature) until IEND or the first failure."""
    if stats is not None:
        stats.validations += 1
    if state is None:
        if view.read(0, len(PNG_SIGNATURE)) != PNG_SIGNATURE:
            return PngResult(False, "bad PNG signature", 0, 0, None, False)
        state = PngState(pos=len(PNG_SIGNATURE))
    pos = state.pos
    header = state.header
    idat = list(state.idat)

    def fail(reason: str, fail_end: int | None, sane: bool) -> PngResult:
        return PngResult(False, reason, 0, pos, fail_end, sane, PngState(pos, header, tuple(idat)))

    while True:
        head = view.read(pos, 8)
        if len(head) < 8:
            return fail("truncated chunk header", None, False)
        length, kind = struct.unpack(">I4s", head)
        if length > MAX_CHUNK_LENGTH or not kind.isalpha():
            return fail("implausible chunk header", None, False)
        end = pos + 12 + length
        if end > view.size:
            return fail("truncated chunk", end, True)
        body = view.read(pos + 8, length + 4)
        data, stored_crc = body[:-4], struct.unpack(">I", body[-4:])[0]
        if stats is not None:
            stats.chunks_checked += 1
            stats.crc_bytes += length + 4
        if zlib.crc32(kind + data) != stored_crc:
            return fail("chunk CRC mismatch", end, True)
        if header is None:
            if kind != b"IHDR":
                return fail("first chunk is not IHDR", end, True)
            header, reason = parse_ihdr(data)
            if header is None:
                return fail(reason, end, True)
        elif kind == b"IHDR":
            return fail("duplicate IHDR", end, True)
        elif kind == b"IDAT":
            idat.append(data)
        elif kind == b"IEND":
            if length:
                return fail("IEND has data", end, True)
            if not idat:
                return fail("no IDAT chunk before IEND", end, True)
            problem = _inflates_exactly(idat, header.inflated_size)
            if problem:
                return fail(problem, end, True)
            return PngResult(True, "", end, pos, end, True, PngState(end, header, tuple(idat)))
        pos = end
