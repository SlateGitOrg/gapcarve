from __future__ import annotations

import json
import xml.etree.ElementTree as ET

import pytest

from gapcarve.carve import write_outputs
from gapcarve.compare import (
    MATCH,
    MISMATCH,
    NO_FILE,
    VALIDATED,
    check_against_truth,
    compare_rows,
)
from gapcarve.report import (
    GAPCARVE_NS,
    build_dfxml,
    build_summary,
    format_table,
    load_summary,
    summary_table,
    write_reports,
)


@pytest.fixture(scope="module")
def summary(demo, tmp_path_factory):
    directory = tmp_path_factory.mktemp("out")
    write_outputs(demo.image, demo.outcomes, directory)
    return build_summary(demo.outcomes, "disk.img", 512, 4096), directory


def test_dfxml_parses_and_byte_runs_sum_to_the_file_size(summary):
    root = ET.fromstring(build_dfxml(summary[0]).encode())
    objects = root.findall("fileobject")
    assert len(objects) == 15  # recovered files only: the two partial prefixes are not listed
    for fileobject in objects:
        size = int(fileobject.findtext("filesize"))
        runs = fileobject.findall("byte_runs/byte_run")
        assert sum(int(r.get("len")) for r in runs) == size
        digest = fileobject.find("hashdigest")
        assert digest.get("type") == "sha256" and len(digest.text) == 64


def test_dfxml_byte_runs_are_image_offsets_with_file_offsets(demo, summary):
    root = ET.fromstring(build_dfxml(summary[0]).encode())
    by_name = {fo.findtext("filename"): fo for fo in root.findall("fileobject")}
    item = next(o for o in demo.truth.objects if o.gap_clusters == 60)
    fileobject = by_name[f"png-{item.offset:08x}.png"]
    runs = fileobject.findall("byte_runs/byte_run")
    assert [(int(r.get("img_offset")), int(r.get("len"))) for r in runs] == [
        (r["offset"], r["length"]) for r in item.runs
    ]
    assert [int(r.get("file_offset")) for r in runs] == [0, item.runs[0]["length"]]
    assert fileobject.findtext(f"{{{GAPCARVE_NS}}}label") == "bifragment"
    assert int(fileobject.findtext(f"{{{GAPCARVE_NS}}}gap_length")) == 60 * 4096


def test_dfxml_leaves_out_rejected_headers(demo, summary):
    (decoy,) = [o for o in demo.truth.objects if o.kind == "decoy"]
    assert f"{decoy.offset:08x}" not in build_dfxml(summary[0])


def test_json_summary_counts_and_round_trip(summary):
    data, directory = summary
    assert data["counts"] == {"contiguous": 9, "bifragment": 6, "partial": 2, "rejected": 1}
    write_reports(data, directory)
    assert load_summary(directory) == data
    assert json.loads((directory / "summary.json").read_text()) == data
    assert (directory / "dfxml.xml").read_text().startswith("<?xml")


def test_load_summary_without_a_carve_run_explains_itself(tmp_path):
    with pytest.raises(FileNotFoundError, match="gapcarve carve"):
        load_summary(tmp_path)


def test_reports_are_deterministic(demo):
    first = build_summary(demo.outcomes, "disk.img", 512, 4096)
    second = build_summary(list(reversed(demo.outcomes)), "disk.img", 512, 4096)
    assert first == second
    assert build_dfxml(first) == build_dfxml(second)


def test_tables_are_aligned_text(summary):
    text = summary_table(summary[0])
    lines = text.splitlines()
    assert lines[0].split() == [
        "type",
        "offset",
        "label",
        "gap_start",
        "gap_clusters",
        "size",
        "file",
    ]
    assert lines[-1] == "contiguous 9, bifragment 6, partial 2, rejected 1"
    assert format_table([["a", "bb"]], ["x", "yyy"]) == "x  yyy\n-  ---\na  bb"


def test_compare_rows_against_truth(demo):
    rows = compare_rows(demo.outcomes, demo.naive, 4096, demo.truth)
    assert len(rows) == len(demo.truth.objects) == 18
    by_offset = {r.offset: r for r in rows}
    for item in demo.truth.objects:
        row = by_offset[item.offset]
        if item.kind == "contiguous":
            assert (row.gapcarve, row.naive) == (MATCH, MATCH)
        elif item.kind == "bifragment":
            assert (row.gapcarve, row.naive) == (MATCH, MISMATCH)
            assert row.gap_clusters == item.gap_clusters and row.gap_start == item.gap_start
        else:
            assert row.gapcarve == NO_FILE


def test_compare_rows_without_truth_use_the_validated_output_as_reference(demo):
    rows = compare_rows(demo.outcomes, demo.naive, 4096)
    assert len(rows) == len(demo.outcomes)
    recovered = [r for r in rows if r.label in ("contiguous", "bifragment")]
    assert [r.naive for r in recovered].count(MATCH) == 9
    assert all(r.gapcarve == VALIDATED for r in recovered)


def test_check_against_truth_reports_disagreements(demo):
    tampered = [type(o)(**{**o.__dict__}) for o in demo.outcomes]
    victim = next(o for o in tampered if o.label == "bifragment" and o.gap_length == 4096 * 3)
    victim.gap_length = 4096 * 4
    victim.sha256 = "0" * 64
    problems = check_against_truth(tampered, demo.truth)
    assert any("SHA-256" in p for p in problems) and any("gap" in p for p in problems)
    assert check_against_truth(tampered[:-1], demo.truth)


def test_dfxml_lists_recovered_files_only_and_summary_keeps_partials(demo, summary):
    data, directory = summary
    names = {fo.findtext("filename") for fo in ET.fromstring(build_dfxml(data).encode()).iter()}
    assert not any(n and n.endswith(".partial") for n in names)
    partials = [o for o in data["objects"] if o["label"] == "partial"]
    assert len(partials) == 2 and all(o["file"].endswith(".partial") for o in partials)
    assert ".partial" not in build_dfxml(data)
