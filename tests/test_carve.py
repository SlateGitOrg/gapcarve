from __future__ import annotations

import hashlib
import io
import random
import zipfile

import pytest

from gapcarve.carve import (
    BIFRAGMENT,
    CONTIGUOUS,
    PARTIAL,
    REJECTED,
    CarveOptions,
    carve_image,
    carve_png,
    carve_zip,
    output_name,
    write_outputs,
)
from gapcarve.compare import check_against_truth
from gapcarve.image import Image
from gapcarve.synth import make_zip
from tests.helpers import CLUSTER, micro_png, split_layout, write_layout


def objects(demo, type_, kind):
    return [o for o in demo.truth.objects if o.type == type_ and o.kind == kind]


# ---- acceptance, on the seed-133 image -------------------------------------------------


def test_contiguous_files_are_recovered_byte_exact(demo):
    found = objects(demo, "png", "contiguous") + objects(demo, "zip", "contiguous")
    assert len(found) == 9
    for item in found:
        outcome = demo.by_offset[item.offset]
        assert outcome.label == CONTIGUOUS
        assert outcome.sha256 == item.sha256 and outcome.size == item.size
        assert outcome.gap_start is None


def test_bifragmented_pngs_report_the_true_gap(demo):
    found = objects(demo, "png", "bifragment")
    assert sorted(o.gap_clusters for o in found) == [1, 3, 17, 60]
    for item in found:
        outcome = demo.by_offset[item.offset]
        assert outcome.label == BIFRAGMENT
        assert outcome.sha256 == item.sha256
        assert outcome.gap_start == item.gap_start
        assert outcome.gap_length == item.gap_clusters * demo.truth.cluster_size
        assert outcome.gap_source == "search"
        assert [{"offset": o, "length": n} for o, n in outcome.runs] == item.runs


def test_bifragmented_zips_take_the_gap_from_the_central_directory(demo):
    found = objects(demo, "zip", "bifragment")
    assert len(found) == 2
    for item in found:
        outcome = demo.by_offset[item.offset]
        assert outcome.label == BIFRAGMENT and outcome.sha256 == item.sha256
        assert outcome.gap_source == "central_directory"
        assert outcome.gap_length == item.gap_clusters * demo.truth.cluster_size
        data = b"".join(demo.image.read(o, n) for o, n in outcome.runs)
        archive = zipfile.ZipFile(io.BytesIO(data))
        assert archive.testzip() is None  # every entry's CRC-32 verifies
        assert len(archive.namelist()) >= 2


def test_naive_carver_gets_every_contiguous_file_and_no_fragmented_one(demo):
    for item in demo.truth.objects:
        found = demo.naive_by_offset.get(item.offset)
        if item.kind == "contiguous":
            assert found is not None and found.sha256 == item.sha256
        elif item.kind == "bifragment":
            assert found is None or found.sha256 != item.sha256
    fragmented = [o for o in demo.truth.objects if o.kind == "bifragment"]
    assert len(fragmented) == 6
    # it finds a (wrong) file at every fragmented header; none is byte-exact (asserted above)
    assert sum(1 for o in fragmented if o.offset in demo.naive_by_offset) == 6


def test_naive_png_in_the_17_cluster_gap_stops_at_the_wrong_files_iend(demo):
    outer = next(o for o in demo.truth.objects if o.gap_clusters == 17 and o.kind == "bifragment")
    inner = next(
        o
        for o in demo.truth.objects
        if o.kind == "contiguous"
        and o.offset >= outer.gap_start
        and o.offset < outer.gap_start + 17 * demo.truth.cluster_size
    )
    wrong = demo.naive_by_offset[outer.offset]
    assert wrong.end == inner.offset + inner.size  # the inner file's IEND, not the outer one's
    assert wrong.sha256 != outer.sha256


def test_overwritten_pngs_are_partial_with_the_last_intact_chunk_as_prefix(demo):
    for item in objects(demo, "png", "overwritten"):
        outcome = demo.by_offset[item.offset]
        assert outcome.label == PARTIAL
        assert outcome.size == item.prefix_length
        assert outcome.candidates > 0  # the gap search ran and found nothing
        assert not outcome.recovered
        assert output_name(outcome).endswith(".partial")


def test_decoy_is_rejected(demo):
    (decoy,) = objects(demo, "png", "decoy")
    outcome = demo.by_offset[decoy.offset]
    assert outcome.label == REJECTED and outcome.runs == () and outcome.sha256 is None


def test_outputs_and_report_cover_exactly_the_written_labels(demo, tmp_path):
    write_outputs(demo.image, demo.outcomes, tmp_path)
    names = sorted(p.name for p in tmp_path.iterdir())
    written = sorted(output_name(o) for o in demo.outcomes if o.label != REJECTED)
    assert names == written
    assert sum(n.endswith(".partial") for n in names) == 2
    for outcome in demo.outcomes:
        if outcome.recovered:
            data = (tmp_path / output_name(outcome)).read_bytes()
            assert hashlib.sha256(data).hexdigest() == outcome.sha256
        if outcome.label == REJECTED:
            assert outcome.file is None


def test_validated_byte_runs_never_overlap(demo):
    runs = sorted(r for o in demo.outcomes if o.recovered for r in o.runs)
    assert len(runs) == 9 + 6 * 2  # 15 files: 9 contiguous, 6 in two runs
    for (start, length), (next_start, _) in zip(runs, runs[1:], strict=False):
        assert start + length <= next_start


def test_gap_search_effort_is_linear_in_the_gap(demo):
    for item in objects(demo, "png", "bifragment"):
        outcome = demo.by_offset[item.offset]
        assert 1 <= outcome.candidates <= 3 * (item.gap_clusters + 1)
        # every wrong candidate fails on its first chunk: total chunk checks stay linear
        assert outcome.chunks_checked <= item.chunk_count + outcome.candidates


def test_nothing_disagrees_with_ground_truth(demo):
    assert check_against_truth(demo.outcomes, demo.truth) == []


# ---- every split position, on small images ----------------------------------------------


@pytest.mark.parametrize("idat_size", [205, 233, 256, 290])
@pytest.mark.parametrize("gap", [1, 4, 9])
def test_every_split_position_is_found(tmp_path, idat_size, gap):
    data, ends = micro_png(idat_size=idat_size)
    clusters = -(-len(data) // CLUSTER)
    for k in range(1, clusters):
        path = write_layout(tmp_path / f"i{k}.img", split_layout(data, 3 * CLUSTER, k, gap))
        with Image(path, 512, CLUSTER) as image:
            outcome = carve_png(image, 3 * CLUSTER)
        assert outcome.label == BIFRAGMENT, (k, outcome.reason)
        assert outcome.sha256 == hashlib.sha256(data).hexdigest()
        assert outcome.gap_start == (3 + k) * CLUSTER
        assert outcome.gap_length == gap * CLUSTER
        assert outcome.candidates <= 3 * (gap + 1)


def test_splits_inside_a_chunk_length_or_type_field_are_found(tmp_path):
    """The declared length of the failing chunk is junk when the split cuts its header."""
    hit = 0
    for idat_size in range(200, 300, 3):
        data, ends = micro_png(idat_size=idat_size)
        starts = [8, *ends[:-1]]
        for k in range(1, -(-len(data) // CLUSTER)):
            boundary = k * CLUSTER
            if not any(s <= boundary < s + 8 for s in starts):
                continue
            hit += 1
            path = write_layout(tmp_path / "h.img", split_layout(data, 3 * CLUSTER, k, 3))
            with Image(path, 512, CLUSTER) as image:
                outcome = carve_png(image, 3 * CLUSTER)
            assert outcome.label == BIFRAGMENT and outcome.gap_length == 3 * CLUSTER
            assert outcome.sha256 == hashlib.sha256(data).hexdigest()
            assert outcome.candidates <= 3 * (3 + 1)
    assert hit >= 5


def test_gap_beyond_the_search_limit_is_not_recovered(tmp_path):
    data, _ = micro_png()
    path = write_layout(tmp_path / "i.img", split_layout(data, 3 * CLUSTER, 4, 12))
    with Image(path, 512, CLUSTER) as image:
        assert carve_png(image, 3 * CLUSTER, CarveOptions(max_gap_clusters=12)).label == BIFRAGMENT
        outcome = carve_png(image, 3 * CLUSTER, CarveOptions(max_gap_clusters=11))
    assert outcome.label == PARTIAL
    assert outcome.candidates > 0


def test_a_png_header_with_no_valid_ihdr_is_rejected_without_searching(tmp_path):
    data, _ = micro_png()
    path = write_layout(tmp_path / "i.img", [(CLUSTER, data[:8] + b"\x00" * 100)])
    with Image(path, 512, CLUSTER) as image:
        outcome = carve_png(image, CLUSTER)
    assert outcome.label == REJECTED and outcome.candidates == 0


# ---- ZIP ---------------------------------------------------------------------------------


def zip_layout(tmp_path, k, gap, overwrite=False):
    data = make_zip(random.Random(11))
    parts = split_layout(data, 2 * CLUSTER, k, gap)
    if overwrite:
        parts[1] = (parts[1][0], random.Random(1).randbytes(len(parts[1][1])))
    return data, write_layout(tmp_path / f"z{k}.img", parts, size=1024 * 1024)


def test_zip_split_anywhere_is_found_and_gap_comes_from_the_directory(tmp_path):
    data = make_zip(random.Random(11))
    clusters = -(-len(data) // CLUSTER)
    for k in range(1, clusters, 7):
        _, path = zip_layout(tmp_path, k, 6)
        with Image(path, 512, CLUSTER) as image:
            outcome = carve_zip(image, 2 * CLUSTER)
        assert outcome.label == BIFRAGMENT, (k, outcome.reason)
        assert outcome.gap_length == 6 * CLUSTER and outcome.gap_start == (2 + k) * CLUSTER
        assert outcome.sha256 == hashlib.sha256(data).hexdigest()
        assert outcome.candidates <= clusters


def test_contiguous_zip_needs_no_search(tmp_path):
    data = make_zip(random.Random(11))
    path = write_layout(tmp_path / "z.img", [(2 * CLUSTER, data)], size=1024 * 1024)
    with Image(path, 512, CLUSTER) as image:
        outcome = carve_zip(image, 2 * CLUSTER)
    assert outcome.label == CONTIGUOUS and outcome.candidates == 1
    assert outcome.runs == ((2 * CLUSTER, len(data)),)


def test_zip_with_destroyed_tail_is_partial_with_the_verified_entries(tmp_path):
    data = make_zip(random.Random(11))
    archive = zipfile.ZipFile(io.BytesIO(data))
    second = archive.infolist()[1].header_offset
    k = -(-second // CLUSTER) + 1  # first fragment holds entry 1 whole and part of entry 2
    path = write_layout(
        tmp_path / "z.img",
        [(2 * CLUSTER, data[: k * CLUSTER]), ((2 + k + 5) * CLUSTER, bytes(CLUSTER))],
        size=1024 * 1024,
    )
    with Image(path, 512, CLUSTER) as image:
        outcome = carve_zip(image, 2 * CLUSTER)
    assert outcome.label == PARTIAL
    assert outcome.size == second
    assert outcome.sha256 == hashlib.sha256(data[:second]).hexdigest()


def test_a_lone_zip_signature_is_rejected(tmp_path):
    path = write_layout(tmp_path / "z.img", [(CLUSTER, b"PK\x03\x04" + b"\x00" * 60)])
    with Image(path, 512, CLUSTER) as image:
        assert carve_zip(image, CLUSTER).label == REJECTED


def test_headers_inside_an_already_carved_file_are_not_carved_again(tmp_path):
    data = make_zip(random.Random(11))
    path = write_layout(tmp_path / "z.img", [(CLUSTER, data)], size=1024 * 1024)
    with Image(path, 512, CLUSTER) as image:
        outcomes = carve_image(image)
    assert [(o.offset, o.label) for o in outcomes] == [(CLUSTER, CONTIGUOUS)]


def test_candidate_budget_ends_the_file_as_partial_with_the_reason(tmp_path):
    data, _ = micro_png()
    path = write_layout(tmp_path / "i.img", split_layout(data, 3 * CLUSTER, 4, 12))
    with Image(path, 512, CLUSTER) as image:
        outcome = carve_png(image, 3 * CLUSTER, CarveOptions(max_candidates=3))
        assert outcome.label == PARTIAL
        assert outcome.candidates == 3
        assert "search budget spent" in outcome.reason
        spent = carve_png(image, 3 * CLUSTER, CarveOptions(max_crc_bytes=1))
        assert spent.label == PARTIAL and "search budget spent" in spent.reason
        assert carve_png(image, 3 * CLUSTER).label == BIFRAGMENT


def test_a_junk_chunk_length_that_looks_sane_does_not_fan_out(tmp_path):
    """A 256 MiB declared length must not become ~65,000 boundaries each swept over the image."""
    data, ends = micro_png()
    junk = (0x10000000).to_bytes(4, "big") + b"IDAT" + b"\x00" * 64
    path = write_layout(
        tmp_path / "i.img", [(3 * CLUSTER, data[: ends[1]] + junk)], size=512 * 1024
    )
    with Image(path, 512, CLUSTER) as image:
        outcome = carve_png(image, 3 * CLUSTER)
    assert outcome.label == PARTIAL
    assert outcome.candidates <= 1  # only the length/type-field boundary can apply


def test_chunks_over_the_plausible_length_get_no_inner_boundaries(tmp_path):
    data, _ = micro_png(idat_size=4096)
    clusters = -(-len(data) // CLUSTER)
    path = write_layout(tmp_path / "i.img", split_layout(data, 3 * CLUSTER, clusters // 2, 3))
    with Image(path, 512, CLUSTER) as image:
        assert carve_png(image, 3 * CLUSTER).label == BIFRAGMENT
        capped = carve_png(image, 3 * CLUSTER, CarveOptions(max_chunk_bytes=1024))
    assert capped.label == PARTIAL
