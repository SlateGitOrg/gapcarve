from __future__ import annotations

import random
import struct
import zlib

from hypothesis import given
from hypothesis import strategies as st

from gapcarve.image import View
from gapcarve.signatures import PNG_SIGNATURE
from gapcarve.synth import encode_png
from gapcarve.validate_png import PngHeader, ValidationStats, validate_png
from tests.helpers import micro_png

PNG, ENDS = micro_png(idat_size=300)
IDAT_RANGES = [(ENDS[i - 1], ENDS[i]) for i in range(1, len(ENDS) - 1)]
IDAT_BITS = sum((end - start) * 8 for start, end in IDAT_RANGES)


def chunk(kind: bytes, data: bytes) -> bytes:
    return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))


def build(ihdr: bytes, raw: bytes, extra: bytes = b"") -> bytes:
    return (
        PNG_SIGNATURE
        + chunk(b"IHDR", ihdr)
        + extra
        + chunk(b"IDAT", zlib.compress(raw))
        + chunk(b"IEND", b"")
    )


def ihdr(width=4, height=2, depth=8, color=2, interlace=0):
    return struct.pack(">IIBBBBB", width, height, depth, color, 0, 0, interlace)


def test_valid_png_reports_its_exact_length():
    assert len(IDAT_RANGES) >= 4  # several IDAT chunks, so the splitting logic is exercised
    result = validate_png(View.from_bytes(PNG + b"trailing junk"))
    assert result.ok and result.length == len(PNG)


def test_rgba_png_is_accepted():
    data, _ = encode_png(20, 10, random.Random(1), channels=4)
    result = validate_png(View.from_bytes(data))
    assert result.ok
    assert result.state.header == PngHeader(20, 10, 6)
    assert result.state.header.inflated_size == 10 * (1 + 20 * 4)


@given(st.integers(min_value=0, max_value=IDAT_BITS - 1))
def test_any_single_flipped_bit_inside_an_idat_chunk_is_rejected(bit):
    for start, end in IDAT_RANGES:
        span = (end - start) * 8
        if bit < span:
            break
        bit -= span
    corrupted = bytearray(PNG)
    corrupted[start + bit // 8] ^= 1 << (bit % 8)
    result = validate_png(View.from_bytes(bytes(corrupted)))
    assert not result.ok
    assert result.valid_end <= start + bit // 8  # nothing at or after the damage is trusted


def test_first_failing_chunk_is_where_the_damage_is():
    start, end = IDAT_RANGES[2]
    corrupted = bytearray(PNG)
    corrupted[start + 20] ^= 0x01
    result = validate_png(View.from_bytes(bytes(corrupted)))
    assert (result.valid_end, result.fail_end) == (start, end)
    assert result.reason == "chunk CRC mismatch"
    assert result.state.idat_chunks == 2
    assert result.header_sane


def test_truncated_file_stops_at_the_last_whole_chunk():
    cut = IDAT_RANGES[3][0] + 50
    result = validate_png(View.from_bytes(PNG[:cut]))
    assert not result.ok
    assert result.valid_end == IDAT_RANGES[3][0]
    assert result.reason == "truncated chunk"


def test_bad_signature_and_garbage_chunk_header():
    assert validate_png(View.from_bytes(b"\x89PNG\r\n\x1a\x00" + PNG[8:])).reason == (
        "bad PNG signature"
    )
    junk = PNG_SIGNATURE + b"\xff\xff\xff\xff\x00\x01\x02\x03" + bytes(40)
    result = validate_png(View.from_bytes(junk))
    assert not result.ok and not result.header_sane and result.valid_end == 8


def test_ihdr_must_be_8_bit_non_interlaced_rgb_or_rgba():
    raw = bytes(2 * (1 + 4 * 3))
    assert validate_png(View.from_bytes(build(ihdr(), raw))).ok
    for bad in (ihdr(color=3), ihdr(depth=16), ihdr(interlace=1), ihdr(width=0)):
        result = validate_png(View.from_bytes(build(bad, raw)))
        assert not result.ok
        assert result.valid_end == 8  # IHDR itself is the first failing chunk
        assert result.state.header is None


def test_decompressed_size_must_be_exact():
    short = bytes(2 * (1 + 4 * 3) - 1)
    long = bytes(2 * (1 + 4 * 3) + 1)
    for raw in (short, long):
        result = validate_png(View.from_bytes(build(ihdr(), raw)))
        assert not result.ok
        assert "inflates to" in result.reason
        assert result.state.idat_chunks == 1  # every chunk CRC passed; only the size check fails


def test_png_without_idat_is_rejected():
    data = PNG_SIGNATURE + chunk(b"IHDR", ihdr()) + chunk(b"IEND", b"")
    assert validate_png(View.from_bytes(data)).reason == "no IDAT chunk before IEND"


def test_ancillary_chunks_are_checked_too():
    text = chunk(b"tEXt", b"Comment\x00hello")
    data = build(ihdr(), bytes(2 * 13), extra=text)
    assert validate_png(View.from_bytes(data)).ok
    broken = data.replace(b"hello", b"hellp")
    assert not validate_png(View.from_bytes(broken)).ok


def test_resuming_from_a_saved_state_gives_the_same_answer():
    cut = IDAT_RANGES[2][0] + 30
    partial = validate_png(View.from_bytes(PNG[:cut]))
    assert partial.state.pos == IDAT_RANGES[2][0]
    resumed = validate_png(View.from_bytes(PNG), partial.state)
    assert resumed.ok and resumed.length == len(PNG)


def test_stats_count_one_chunk_per_chunk():
    stats = ValidationStats()
    validate_png(View.from_bytes(PNG), stats=stats)
    assert stats.validations == 1
    assert stats.chunks_checked == len(ENDS)
    assert stats.crc_bytes == len(PNG) - len(PNG_SIGNATURE) - 8 * len(ENDS)
