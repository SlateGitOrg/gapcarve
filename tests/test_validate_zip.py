from __future__ import annotations

import io
import random
import zipfile

from gapcarve.image import View
from gapcarve.synth import make_zip
from gapcarve.validate_zip import valid_local_prefix, validate_zip

ARCHIVE = make_zip(random.Random(3))


def stored_zip() -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_STORED) as archive:
        archive.writestr("a.txt", b"alpha" * 40)
        archive.writestr("b.txt", b"beta" * 40)
    return buffer.getvalue()


def entry_count() -> int:
    return len(zipfile.ZipFile(io.BytesIO(ARCHIVE)).infolist())


def test_valid_archive_verifies_every_entry():
    result = validate_zip(View.from_bytes(ARCHIVE))
    assert result.ok and result.entries == entry_count() >= 2
    assert result.length == len(ARCHIVE)


def test_stored_entries_are_verified_too():
    data = stored_zip()
    assert validate_zip(View.from_bytes(data)).ok
    corrupted = data.replace(b"alphaalpha", b"alphaalphb", 1)
    result = validate_zip(View.from_bytes(corrupted))
    assert not result.ok and result.failing_offset == 0


def test_a_flipped_bit_in_entry_data_fails_that_entry():
    info = zipfile.ZipFile(io.BytesIO(ARCHIVE)).infolist()[1]
    corrupted = bytearray(ARCHIVE)
    corrupted[info.header_offset + 30 + len(info.filename) + 10] ^= 0x04
    result = validate_zip(View.from_bytes(bytes(corrupted)))
    assert not result.ok
    assert result.entries == 1  # the first entry still verifies
    assert result.failing_offset == info.header_offset


def test_central_directory_offset_must_point_at_a_local_header():
    info = zipfile.ZipFile(io.BytesIO(ARCHIVE)).infolist()[0]
    corrupted = bytearray(ARCHIVE)
    corrupted[info.header_offset : info.header_offset + 4] = b"XXXX"
    result = validate_zip(View.from_bytes(bytes(corrupted)))
    assert not result.ok
    assert "local header" in result.reason


def test_missing_or_misplaced_eocd_is_rejected():
    assert not validate_zip(View.from_bytes(ARCHIVE[:-1])).ok
    assert not validate_zip(View.from_bytes(b"\x00" * 10 + ARCHIVE[10:])).ok
    assert not validate_zip(View.from_bytes(ARCHIVE + b"x")).ok  # EOCD must end the file


def test_inserted_gap_bytes_break_the_archive():
    broken = ARCHIVE[:5000] + b"\x00" * 4096 + ARCHIVE[5000:]
    assert not validate_zip(View.from_bytes(broken)).ok


def test_local_prefix_counts_the_leading_verified_entries():
    infos = zipfile.ZipFile(io.BytesIO(ARCHIVE)).infolist()
    second = infos[1]
    corrupted = bytearray(ARCHIVE)
    corrupted[second.header_offset + 30 + len(second.filename) + 5] ^= 0x10
    prefix, entries = valid_local_prefix(View.from_bytes(bytes(corrupted)))
    assert (prefix, entries) == (second.header_offset, 1)
    assert valid_local_prefix(View.from_bytes(b"not a zip")) == (0, 0)
    full_prefix, full_entries = valid_local_prefix(View.from_bytes(ARCHIVE))
    assert full_entries == entry_count()
    assert full_prefix == zipfile.ZipFile(io.BytesIO(ARCHIVE)).start_dir
