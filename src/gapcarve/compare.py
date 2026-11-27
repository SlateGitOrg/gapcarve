"""Gap carving against header-to-footer carving, and checks against ground truth."""

from __future__ import annotations

from dataclasses import dataclass

from gapcarve.carve import PARTIAL, RECOVERED_LABELS, REJECTED, Outcome
from gapcarve.naive import NaiveOutcome
from gapcarve.report import format_table
from gapcarve.synth import Truth

MATCH = "match"
VALIDATED = "validated"
MISMATCH = "MISMATCH"
NO_FILE = "no file"


@dataclass(frozen=True)
class Row:
    kind: str
    offset: int
    label: str
    gap_start: int | None
    gap_clusters: int | None
    gapcarve: str
    naive: str


def _verdict(sha256: str | None, expected: str | None) -> str:
    if sha256 is None:
        return NO_FILE
    return MATCH if sha256 == expected else MISMATCH


def compare_rows(
    outcomes: list[Outcome],
    naive: list[NaiveOutcome],
    cluster_size: int,
    truth: Truth | None = None,
) -> list[Row]:
    """One row per object. With ground truth, cells say whether SHA-256 equals the truth.

    Without truth the reference is the gap carver's own validated output, so the naive cell
    reads ``match`` when it produced the same bytes and ``MISMATCH`` when it did not. The
    gap carver's own cell then reads ``validated`` (it passed its integrity checks), not
    ``match``, because nothing independent was compared.
    """
    by_offset = {outcome.offset: outcome for outcome in outcomes}
    naive_by_offset = {item.offset: item for item in naive}
    rows: list[Row] = []

    def row_for(offset: int, kind: str, expected: str | None, have_truth: bool) -> Row:
        outcome = by_offset.get(offset)
        found = naive_by_offset.get(offset)
        label = outcome.label if outcome else REJECTED
        written = outcome.sha256 if outcome is not None and outcome.recovered else None
        reference = expected if have_truth else written
        gap_clusters = None
        if outcome is not None and outcome.gap_length is not None:
            gap_clusters = outcome.gap_length // cluster_size
        return Row(
            kind,
            offset,
            label,
            outcome.gap_start if outcome else None,
            gap_clusters,
            _verdict(written, reference) if have_truth else (VALIDATED if written else NO_FILE),
            _verdict(found.sha256 if found else None, reference),
        )

    if truth is not None:
        for item in truth.objects:
            rows.append(row_for(item.offset, item.type, item.sha256, True))
        known = {item.offset for item in truth.objects}
        for outcome in outcomes:
            if outcome.offset not in known and outcome.label != REJECTED:
                rows.append(row_for(outcome.offset, outcome.kind, None, True))
    else:
        for outcome in sorted(outcomes, key=lambda o: (o.offset, o.kind)):
            rows.append(row_for(outcome.offset, outcome.kind, None, False))
    rows.sort(key=lambda r: (r.offset, r.kind))
    return rows


def format_compare(rows: list[Row]) -> str:
    header = ["type", "offset", "label", "gap_start", "gap_clusters", "gapcarve", "naive"]
    body = [
        [
            row.kind,
            str(row.offset),
            row.label,
            "-" if row.gap_start is None else str(row.gap_start),
            "-" if row.gap_clusters is None else str(row.gap_clusters),
            row.gapcarve,
            row.naive,
        ]
        for row in rows
    ]
    return format_table(body, header)


def compare_totals(rows: list[Row]) -> tuple[int, int]:
    """Return ``(gapcarve exact, naive exact)``: rows whose cell reads ``match``."""
    return (
        sum(1 for r in rows if r.gapcarve == MATCH),
        sum(1 for r in rows if r.naive == MATCH),
    )


def check_against_truth(outcomes: list[Outcome], truth: Truth) -> list[str]:
    """Return a list of disagreements between carving results and ground truth."""
    problems: list[str] = []
    by_offset = {outcome.offset: outcome for outcome in outcomes}
    for item in truth.objects:
        outcome = by_offset.get(item.offset)
        if outcome is None:
            problems.append(f"{item.id}: no outcome at offset {item.offset}")
            continue
        if outcome.label != item.expected_label:
            problems.append(f"{item.id}: label {outcome.label}, expected {item.expected_label}")
            continue
        if item.expected_label in RECOVERED_LABELS and outcome.sha256 != item.sha256:
            problems.append(f"{item.id}: SHA-256 differs from ground truth")
        if item.expected_label == "bifragment":
            gap = None if outcome.gap_length is None else outcome.gap_length // truth.cluster_size
            if (outcome.gap_start, gap) != (item.gap_start, item.gap_clusters):
                problems.append(f"{item.id}: gap {outcome.gap_start}/{gap} differs from truth")
        if item.expected_label == PARTIAL and outcome.size != item.prefix_length:
            problems.append(f"{item.id}: prefix {outcome.size}, expected {item.prefix_length}")
    known = {item.offset for item in truth.objects}
    for outcome in outcomes:
        if outcome.offset not in known and outcome.label != REJECTED:
            problems.append(f"unexpected {outcome.label} object at offset {outcome.offset}")
    recovered = sorted(r for o in outcomes if o.recovered for r in o.runs)
    for (start, length), (next_start, _) in zip(recovered, recovered[1:], strict=False):
        if start + length > next_start:
            problems.append(f"recovered byte runs overlap at {next_start}")
    return problems
