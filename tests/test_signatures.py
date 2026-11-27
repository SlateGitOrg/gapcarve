from __future__ import annotations

import struct

from gapcarve.image import Image
from gapcarve.signatures import (
    PNG_IEND_CHUNK,
    PNG_SIGNATURE,
    ZIP_EOCD_SIGNATURE,
    find_png_footer,
    iter_eocd,
    parse_eocd,
    scan_headers,
)


def eocd(entries=1, cd_size=46, cd_offset=100, comment=b""):
    return (
        struct.pack(
            "<4sHHHHIIH",
            ZIP_EOCD_SIGNATURE,
            0,
            0,
            entries,
            entries,
            cd_size,
            cd_offset,
            len(comment),
        )
        + comment
    )


def test_headers_must_sit_on_a_cluster_boundary(tmp_path):
    data = bytearray(8192)
    data[0:8] = PNG_SIGNATURE
    data[4096:4100] = b"PK\x03\x04"
    data[100:108] = PNG_SIGNATURE  # unaligned: data inside another file
    path = tmp_path / "i.img"
    path.write_bytes(data)
    with Image(path, 512, 4096) as image:
        assert [(h.offset, h.kind) for h in scan_headers(image)] == [(0, "png"), (4096, "zip")]
        unaligned = scan_headers(image, align=1)
        assert [h.offset for h in unaligned] == [0, 100, 4096]


def test_png_footer_is_the_end_of_the_iend_chunk(tmp_path):
    data = b"x" * 10 + PNG_IEND_CHUNK + b"y" * 5
    path = tmp_path / "i.img"
    path.write_bytes(data)
    with Image(path) as image:
        assert find_png_footer(image, 0) == 10 + 12
        assert find_png_footer(image, 11) is None
        assert find_png_footer(image, 0, 20) is None


def test_eocd_parsing_and_archive_length():
    record = parse_eocd(eocd(entries=2, cd_size=120, cd_offset=900, comment=b"hi"), 5000)
    assert record is not None
    assert (record.offset, record.end, record.entries) == (5000, 5024, 2)
    assert record.archive_length == 900 + 120 + 22 + 2


def test_eocd_rejects_multi_disk_and_zip64():
    multi = bytearray(eocd())
    multi[4] = 1
    assert parse_eocd(bytes(multi), 0) is None
    assert parse_eocd(eocd(cd_offset=0xFFFFFFFF), 0) is None
    assert parse_eocd(b"short", 0) is None


def test_iter_eocd_skips_records_that_overrun_the_image(tmp_path):
    good = eocd(comment=b"ab")
    overrun = eocd()[:-2] + struct.pack("<H", 500)  # claims a 500-byte comment
    path = tmp_path / "i.img"
    path.write_bytes(b"\x00" * 10 + good + b"\x00" * 10 + overrun)
    with Image(path) as image:
        assert [e.offset for e in iter_eocd(image, 0)] == [10]
