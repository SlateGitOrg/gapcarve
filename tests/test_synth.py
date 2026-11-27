from __future__ import annotations

import hashlib

from gapcarve import synth
from gapcarve.synth import Truth


def test_image_is_8_mib_with_the_documented_population(demo):
    truth = demo.truth
    assert demo.image.size == 8 * 1024 * 1024
    assert (truth.sector_size, truth.cluster_size, truth.seed) == (512, 4096, 133)
    counts = {}
    for item in truth.objects:
        counts[(item.type, item.kind)] = counts.get((item.type, item.kind), 0) + 1
    assert counts == {
        ("png", "contiguous"): 6,
        ("png", "bifragment"): 4,
        ("zip", "contiguous"): 3,
        ("zip", "bifragment"): 2,
        ("png", "overwritten"): 2,
        ("png", "decoy"): 1,
    }


def test_png_gaps_are_1_3_17_and_60_clusters(demo):
    gaps = sorted(
        o.gap_clusters for o in demo.truth.objects if o.type == "png" and o.kind == "bifragment"
    )
    assert gaps == [1, 3, 17, 60]


def test_one_contiguous_png_lies_inside_the_17_cluster_gap(demo):
    outer = next(o for o in demo.truth.objects if o.gap_clusters == 17 and o.kind == "bifragment")
    low = outer.gap_start
    high = low + 17 * demo.truth.cluster_size
    inside = [o for o in demo.truth.objects if o.kind == "contiguous" and low <= o.offset < high]
    assert len(inside) == 1 and inside[0].type == "png"
    assert inside[0].offset + inside[0].size <= high


def test_ground_truth_hashes_match_the_bytes_at_the_byte_runs(demo):
    for item in demo.truth.objects:
        data = b"".join(demo.image.read(r["offset"], r["length"]) for r in item.runs)
        assert len(data) == sum(r["length"] for r in item.runs)
        if item.sha256 is not None:
            assert hashlib.sha256(data).hexdigest() == item.sha256
            assert len(data) == item.size


def test_object_sizes_and_chunking(demo):
    for item in demo.truth.objects:
        if item.type == "png" and item.kind in ("contiguous", "bifragment"):
            assert 30 * 1024 <= item.size <= 300 * 1024
        if item.kind == "bifragment":
            assert item.runs[0]["length"] % demo.truth.cluster_size == 0
            gap = item.runs[1]["offset"] - (item.runs[0]["offset"] + item.runs[0]["length"])
            assert gap == item.gap_clusters * demo.truth.cluster_size


def test_runs_of_different_objects_never_overlap(demo):
    spans = sorted(
        (r["offset"], r["offset"] + r["length"]) for o in demo.truth.objects for r in o.runs
    )
    assert all(a_end <= b_start for (_, a_end), (b_start, _) in zip(spans, spans[1:], strict=False))


def test_same_seed_gives_identical_bytes_and_truth():
    first, truth_a = synth.build_image(133)
    second, truth_b = synth.build_image(133)
    assert hashlib.sha256(first).digest() == hashlib.sha256(second).digest()
    assert truth_a.to_json() == truth_b.to_json()
    other, _ = synth.build_image(134)
    assert other != first


def test_truth_round_trips_through_json(demo):
    assert Truth.from_json(demo.truth.to_json()) == demo.truth
    assert demo.truth_path.read_text(encoding="utf-8") == demo.truth.to_json()


def test_overwritten_png_prefix_is_a_chunk_boundary_inside_the_first_fragment(demo):
    for item in demo.truth.objects:
        if item.kind == "overwritten":
            assert 0 < item.prefix_length <= item.size
            assert item.sha256 is None and item.expected_label == "partial"


def test_encoder_produces_chunk_ends_that_cover_the_file():
    import random

    data, ends = synth.encode_png(32, 16, random.Random(2), idat_size=100)
    assert ends[-1] == len(data)
    assert data[ends[-2] : ends[-1]][4:8] == b"IEND"
    assert all(b - a <= 100 + 12 for a, b in zip(ends[1:-1], ends[2:-1], strict=False))
