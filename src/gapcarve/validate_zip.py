"""ZIP validation: central directory, local headers, and per-entry CRC-32 and size."""

from __future__ import annotations

import struct
import zlib
from dataclasses import dataclass

from gapcarve.image import View
from gapcarve.signatures import EOCD_SIZE, ZIP_EOCD_SIGNATURE, ZIP_LOCAL_SIGNATURE, parse_eocd

_CD_STRUCT = struct.Struct("<4sHHHHHHIIIHHHHHII")
_LOCAL_STRUCT = struct.Struct("<4sHHHHHIIIHH")
_CD_SIGNATURE = b"PK\x01\x02"
_MAX_COMMENT = 0xFFFF


@dataclass(frozen=True)
class ZipResult:
    ok: bool
    reason: str
    entries: int  # entries whose CRC and size verified
    length: int  # archive length when ok, else 0
    failing_offset: int | None = None  # logical offset of the entry that failed


def _read_entry(view: View, local_offset: int, method: int, csize: int, usize: int) -> bytes | str:
    """Return the uncompressed entry bytes, or a reason string."""
    local = view.read(local_offset, _LOCAL_STRUCT.size)
    if len(local) < _LOCAL_STRUCT.size:
        return "truncated local header"
    fields = _LOCAL_STRUCT.unpack(local)
    if fields[0] != ZIP_LOCAL_SIGNATURE:
        return "no local header at the offset the central directory states"
    name_length, extra_length = fields[9], fields[10]
    start = local_offset + _LOCAL_STRUCT.size + name_length + extra_length
    raw = view.read(start, csize)
    if len(raw) != csize:
        return "truncated entry data"
    if method == 0:
        return raw if len(raw) == usize else "stored entry size mismatch"
    if method != 8:
        return f"unsupported compression method {method}"
    inflater = zlib.decompressobj(-15)
    try:
        data = inflater.decompress(raw, usize + 1)
    except zlib.error as error:
        return f"entry does not inflate: {error}"
    if len(data) != usize or not inflater.eof:
        return "entry inflates to the wrong size"
    return data


def validate_zip(view: View) -> ZipResult:
    """Validate a complete archive whose last bytes are its end-of-central-directory record."""
    tail_start = max(0, view.size - EOCD_SIZE - _MAX_COMMENT)
    tail = view.read(tail_start, view.size - tail_start)
    eocd = None
    position = tail.rfind(ZIP_EOCD_SIGNATURE)
    while position != -1:
        candidate = parse_eocd(tail[position : position + EOCD_SIZE], tail_start + position)
        if candidate is not None and candidate.end == view.size:
            eocd = candidate
            break
        position = tail.rfind(ZIP_EOCD_SIGNATURE, 0, position)
    if eocd is None:
        return ZipResult(False, "no end-of-central-directory record at the end", 0, 0)
    if eocd.cd_offset + eocd.cd_size != eocd.offset:
        return ZipResult(False, "central directory does not end at the EOCD record", 0, 0)
    directory = view.read(eocd.cd_offset, eocd.cd_size)
    if len(directory) != eocd.cd_size:
        return ZipResult(False, "truncated central directory", 0, 0)

    verified = 0
    cursor = 0
    for _ in range(eocd.entries):
        raw = directory[cursor : cursor + _CD_STRUCT.size]
        if len(raw) < _CD_STRUCT.size:
            return ZipResult(False, "central directory ends early", verified, 0)
        fields = _CD_STRUCT.unpack(raw)
        if fields[0] != _CD_SIGNATURE:
            return ZipResult(False, "bad central directory signature", verified, 0)
        method, crc, csize, usize = fields[4], fields[7], fields[8], fields[9]
        name_length, extra_length, comment_length, local_offset = (
            fields[10],
            fields[11],
            fields[12],
            fields[16],
        )
        cursor += _CD_STRUCT.size + name_length + extra_length + comment_length
        if local_offset + _LOCAL_STRUCT.size > eocd.cd_offset:
            return ZipResult(False, "entry offset is outside the archive", verified, 0)
        outcome = _read_entry(view, local_offset, method, csize, usize)
        if isinstance(outcome, str):
            return ZipResult(False, outcome, verified, 0, local_offset)
        if zlib.crc32(outcome) != crc:
            return ZipResult(False, "entry CRC-32 mismatch", verified, 0, local_offset)
        verified += 1
    if cursor != eocd.cd_size:
        return ZipResult(False, "central directory size mismatch", verified, 0)
    return ZipResult(True, "", verified, view.size)


def valid_local_prefix(view: View) -> tuple[int, int]:
    """Walk local headers from the start; return ``(prefix_end, verified_entries)``.

    Used when no complete archive validates: the prefix is the end of the last entry whose
    stored CRC-32 and size both check out.
    """
    position = 0
    verified = 0
    while True:
        local = view.read(position, _LOCAL_STRUCT.size)
        if len(local) < _LOCAL_STRUCT.size:
            break
        fields = _LOCAL_STRUCT.unpack(local)
        if fields[0] != ZIP_LOCAL_SIGNATURE or fields[2] & 0x8 or not fields[9]:
            break  # no name, or a data descriptor hides the real sizes: stop rather than guess
        method, crc, csize, usize = fields[3], fields[6], fields[7], fields[8]
        outcome = _read_entry(view, position, method, csize, usize)
        if isinstance(outcome, str) or zlib.crc32(outcome) != crc:
            break
        position += _LOCAL_STRUCT.size + fields[9] + fields[10] + csize
        verified += 1
    return position, verified
