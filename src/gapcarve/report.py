"""Reports: JSON summary, DFXML-style XML and a text table."""

from __future__ import annotations

import json
import xml.etree.ElementTree as ET
from collections import Counter
from pathlib import Path
from typing import Any

from gapcarve import __version__
from gapcarve.carve import BIFRAGMENT, CONTIGUOUS, PARTIAL, RECOVERED_LABELS, REJECTED, Outcome

GAPCARVE_NS = "urn:gapcarve:1"
SUMMARY_NAME = "summary.json"
DFXML_NAME = "dfxml.xml"
LABEL_ORDER = (CONTIGUOUS, BIFRAGMENT, PARTIAL, REJECTED)

ET.register_namespace("gapcarve", GAPCARVE_NS)


def build_summary(
    outcomes: list[Outcome], image_name: str, sector_size: int, cluster_size: int
) -> dict[str, Any]:
    counts = Counter(outcome.label for outcome in outcomes)
    objects = []
    for outcome in sorted(outcomes, key=lambda o: (o.offset, o.kind)):
        gap_clusters = None if outcome.gap_length is None else outcome.gap_length // cluster_size
        objects.append(
            {
                "offset": outcome.offset,
                "type": outcome.kind,
                "label": outcome.label,
                "size": outcome.size,
                "sha256": outcome.sha256,
                "runs": [{"offset": o, "length": n} for o, n in outcome.runs],
                "gap_start": outcome.gap_start,
                "gap_length": outcome.gap_length,
                "gap_clusters": gap_clusters,
                "gap_source": outcome.gap_source,
                "candidates": outcome.candidates,
                "chunks_checked": outcome.chunks_checked,
                "reason": outcome.reason,
                "file": outcome.file,
            }
        )
    return {
        "tool": "gapcarve",
        "version": __version__,
        "image": image_name,
        "sector_size": sector_size,
        "cluster_size": cluster_size,
        "counts": {label: counts.get(label, 0) for label in LABEL_ORDER},
        "objects": objects,
    }


def to_json(summary: dict[str, Any]) -> str:
    return json.dumps(summary, indent=2, sort_keys=True) + "\n"


def build_dfxml(summary: dict[str, Any]) -> str:
    """DFXML-style document: one ``fileobject`` per recovered file, with image byte runs.

    Only ``contiguous`` and ``bifragment`` outputs are listed. A ``partial`` prefix is
    truncated, so a standard DFXML consumer must never see it carrying a SHA-256 beside the
    recovered files; partials stay in ``summary.json`` with their label and reason.
    """
    root = ET.Element("dfxml", {"version": "1.0"})
    creator = ET.SubElement(root, "creator")
    ET.SubElement(creator, "program").text = summary["tool"]
    ET.SubElement(creator, "version").text = summary["version"]
    source = ET.SubElement(root, "source")
    ET.SubElement(source, "image_filename").text = summary["image"]
    ET.SubElement(source, "sectorsize").text = str(summary["sector_size"])
    ET.SubElement(source, "clustersize").text = str(summary["cluster_size"])
    for item in summary["objects"]:
        if not item["file"] or item["label"] not in RECOVERED_LABELS:
            continue
        fileobject = ET.SubElement(root, "fileobject")
        ET.SubElement(fileobject, "filename").text = item["file"]
        ET.SubElement(fileobject, "filesize").text = str(item["size"])
        runs = ET.SubElement(fileobject, "byte_runs")
        file_offset = 0
        for run in item["runs"]:
            ET.SubElement(
                runs,
                "byte_run",
                {
                    "file_offset": str(file_offset),
                    "img_offset": str(run["offset"]),
                    "len": str(run["length"]),
                },
            )
            file_offset += run["length"]
        ET.SubElement(fileobject, "hashdigest", {"type": "sha256"}).text = item["sha256"]
        ET.SubElement(fileobject, f"{{{GAPCARVE_NS}}}label").text = item["label"]
        if item["gap_start"] is not None:
            ET.SubElement(fileobject, f"{{{GAPCARVE_NS}}}gap_start").text = str(item["gap_start"])
            ET.SubElement(fileobject, f"{{{GAPCARVE_NS}}}gap_length").text = str(item["gap_length"])
    ET.indent(root)
    return ET.tostring(root, encoding="unicode", xml_declaration=True) + "\n"


def write_reports(summary: dict[str, Any], directory: str | Path) -> None:
    target = Path(directory)
    target.mkdir(parents=True, exist_ok=True)
    (target / SUMMARY_NAME).write_text(to_json(summary), encoding="utf-8")
    (target / DFXML_NAME).write_text(build_dfxml(summary), encoding="utf-8")


def load_summary(directory: str | Path) -> dict[str, Any]:
    path = Path(directory) / SUMMARY_NAME
    if not path.is_file():
        raise FileNotFoundError(f"no {SUMMARY_NAME} in {directory}: run `gapcarve carve` first")
    return json.loads(path.read_text(encoding="utf-8"))


def format_table(rows: list[list[str]], header: list[str]) -> str:
    """Left-aligned fixed-width table with a rule under the header."""
    widths = [max(len(str(r[i])) for r in [header, *rows]) for i in range(len(header))]

    def line(cells: list[str]) -> str:
        return "  ".join(str(c).ljust(w) for c, w in zip(cells, widths, strict=True)).rstrip()

    rule = "  ".join("-" * w for w in widths)
    return "\n".join([line(header), rule, *(line(r) for r in rows)])


def summary_table(summary: dict[str, Any]) -> str:
    rows = []
    for item in summary["objects"]:
        gap_start = "-" if item["gap_start"] is None else str(item["gap_start"])
        gap_len = "-" if item["gap_clusters"] is None else str(item["gap_clusters"])
        rows.append(
            [
                item["type"],
                str(item["offset"]),
                item["label"],
                gap_start,
                gap_len,
                str(item["size"]) if item["file"] else "-",
                item["file"] or "-",
            ]
        )
    header = ["type", "offset", "label", "gap_start", "gap_clusters", "size", "file"]
    counts = ", ".join(f"{label} {summary['counts'][label]}" for label in LABEL_ORDER)
    return format_table(rows, header) + f"\n\n{counts}"
