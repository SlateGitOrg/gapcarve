from __future__ import annotations

import re
import xml.etree.ElementTree as ET

from gapcarve import cli
from gapcarve.cli import main

ANSI = re.compile(r"\x1b\[[0-9;]*m")


def run(capsys, *argv):
    code = main(list(argv))
    out = capsys.readouterr()
    return code, " ".join(ANSI.sub("", out.out).split()), ANSI.sub("", out.out), out.err


def test_demo_carves_the_synthetic_image_and_agrees_with_ground_truth(tmp_path, capsys):
    code, flat, raw, _ = run(capsys, "demo", "--workdir", str(tmp_path))
    assert code == 0
    assert "byte-exact against ground truth: gapcarve 15/15, naive 9/15" in flat
    assert "problem:" not in flat
    assert len([ln for ln in raw.splitlines() if ln.startswith(("png", "zip"))]) == 18
    assert len(list((tmp_path / "recovered").glob("*.partial"))) == 2


def test_carve_then_report(tmp_path, demo, capsys):
    out = tmp_path / "out"
    code, flat, _, _ = run(capsys, "carve", str(demo.path), "-o", str(out))
    assert code == 0 and "contiguous 9, bifragment 6, partial 2, rejected 1" in flat
    assert len([p for p in out.iterdir() if p.suffix in (".png", ".zip")]) == 15

    code, flat, _, _ = run(capsys, "report", str(out))
    assert code == 0 and "gap_clusters" in flat and "bifragment" in flat
    code, _, raw, _ = run(capsys, "report", str(out), "--format", "xml")
    assert code == 0 and len(ET.fromstring(raw.split("?>", 1)[1]).findall("fileobject")) == 15
    code, _, raw, _ = run(capsys, "report", str(out), "--format", "json")
    assert code == 0 and '"label": "bifragment"' in raw


def test_compare_with_truth_marks_naive_failures(demo, capsys):
    code, _, raw, _ = run(capsys, "compare", str(demo.path), "--truth", str(demo.truth_path))
    rows = [ln.split() for ln in raw.splitlines()[2:]]
    assert code == 0 and len(rows) == 18
    assert sum(r[-2:] == ["match", "match"] for r in rows) == 9
    assert sum(r[-2:] == ["match", "MISMATCH"] for r in rows) == 6


def test_compare_without_truth(demo, capsys):
    code, flat, raw, _ = run(capsys, "compare", str(demo.path))
    rows = [ln.split() for ln in raw.splitlines()[2:]]
    assert code == 0 and "bifragment" in flat
    # no ground truth: nothing independent was compared, so the cell says validated, not match
    assert sum(r[-2] == "validated" for r in rows) == 15
    assert not any(r[-2] == "match" for r in rows)
    assert sum(r[-2:] == ["validated", "match"] for r in rows) == 9


def test_carve_and_compare_close_the_image_when_carving_raises(tmp_path, demo, capsys, monkeypatch):
    images = []
    real_init = cli.Image.__init__

    def tracking_init(self, *args, **kwargs):
        real_init(self, *args, **kwargs)
        images.append(self)

    def boom(*_args, **_kwargs):
        raise ValueError("carving failed")

    monkeypatch.setattr(cli.Image, "__init__", tracking_init)
    monkeypatch.setattr(cli, "carve_image", boom)
    for argv in (
        ["carve", str(demo.path), "-o", str(tmp_path / "o")],
        ["compare", str(demo.path)],
    ):
        code, _, _, err = run(capsys, *argv)
        assert code == 2 and "carving failed" in err
    assert len(images) == 2
    assert all(image._map.closed and image._file.closed for image in images)


def test_geometry_flags_and_errors(tmp_path, demo, capsys):
    code, _, _, err = run(capsys, "carve", str(tmp_path / "missing.img"), "-o", str(tmp_path / "o"))
    assert code == 2 and "gapcarve:" in err
    code, _, _, err = run(
        capsys, "carve", str(demo.path), "-o", str(tmp_path / "o"), "--cluster-size", "1000"
    )
    assert code == 2 and "multiple" in err
    code, _, _, err = run(capsys, "report", str(tmp_path / "nothing"))
    assert code == 2 and "gapcarve carve" in err
