from __future__ import annotations

import pytest

from gapcarve.image import Image, View


@pytest.fixture
def small(tmp_path):
    path = tmp_path / "small.img"
    path.write_bytes(bytes(range(256)) * 10 + b"tail")  # 2564 bytes
    return path


def test_read_is_clipped_at_the_end(small):
    with Image(small, 512, 1024) as image:
        assert image.size == 2564
        assert image.read(2560, 100) == b"tail"
        assert image.read(2564, 10) == b""
        assert image.read(0, 4) == b"\x00\x01\x02\x03"


def test_cluster_iteration_is_aligned_and_last_cluster_short(small):
    with Image(small, 512, 1024) as image:
        clusters = list(image.clusters())
        assert [offset for offset, _ in clusters] == [0, 1024, 2048]
        assert [len(data) for _, data in clusters] == [1024, 1024, 516]
        assert image.cluster_count == 3
        assert [offset for offset, _ in image.clusters(start=1)] == [1024, 2048]


def test_geometry_is_validated(small):
    with pytest.raises(ValueError, match="multiple"):
        Image(small, 512, 1000)
    with pytest.raises(ValueError, match="positive"):
        Image(small, 0, 4096)


def test_empty_image_is_rejected(tmp_path):
    path = tmp_path / "empty.img"
    path.write_bytes(b"")
    with pytest.raises(ValueError, match="empty"):
        Image(path)


def test_find_respects_the_end_bound(small):
    with Image(small) as image:
        assert image.find(b"tail") == 2560
        assert image.find(b"tail", 0, 2562) == -1
        assert image.align_up(1) == 4096


def test_view_reads_across_runs(small):
    with Image(small, 512, 1024) as image:
        view = View(image, [(0, 4), (2560, 4)])
        assert view.size == 8
        assert view.read(2, 4) == b"\x02\x03ta"
        assert view.tobytes() == b"\x00\x01\x02\x03tail"
        assert view.read(6, 100) == b"il"
        assert view.read(8, 1) == b""


def test_view_from_bytes_and_invalid_runs():
    view = View.from_bytes(b"abcdef")
    assert view.read(1, 3) == b"bcd"
    assert View.from_bytes(b"").size == 0
    with pytest.raises(ValueError):
        View(view, [(0, 0)])
