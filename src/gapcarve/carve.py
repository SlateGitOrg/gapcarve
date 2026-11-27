"""Carving: contiguous attempt first, then CRC-validated bifragment gap search."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path

from gapcarve.image import Image, View
from gapcarve.signatures import iter_eocd, scan_headers
from gapcarve.validate_png import PngResult, ValidationStats, validate_png
from gapcarve.validate_zip import valid_local_prefix, validate_zip

CONTIGUOUS = "contiguous"
BIFRAGMENT = "bifragment"
PARTIAL = "partial"
REJECTED = "rejected"
RECOVERED_LABELS = (CONTIGUOUS, BIFRAGMENT)

_PNG_HEADER_FIELD_BYTES = 8  # chunk length + chunk type


@dataclass(frozen=True)
class CarveOptions:
    max_gap_clusters: int = 256
    max_eocd_candidates: int = 16
    # A failing PNG chunk longer than this is not searched inside: libpng and common encoders
    # write IDAT chunks of 8 KiB to 64 KiB, and a junk length field must not fan out into
    # thousands of split boundaries.
    max_chunk_bytes: int = 64 * 1024
    # Work budget for one PNG: (split, gap) candidates tried and bytes CRC-checked by them.
    # Exhausting either ends the file as ``partial`` with the reason recorded.
    max_candidates: int = 4096
    max_crc_bytes: int = 256 * 1024 * 1024


@dataclass
class Outcome:
    """What happened to one header found in the image."""

    kind: str
    offset: int
    label: str
    runs: tuple[tuple[int, int], ...] = ()
    size: int = 0
    sha256: str | None = None
    gap_start: int | None = None
    gap_length: int | None = None  # bytes
    gap_source: str | None = None  # "search" or "central_directory"
    candidates: int = 0
    chunks_checked: int = 0
    reason: str = ""
    file: str | None = None

    @property
    def recovered(self) -> bool:
        return self.label in RECOVERED_LABELS


def assemble(image: Image, runs: tuple[tuple[int, int], ...]) -> bytes:
    return View(image, runs).tobytes()


def _finish(
    image: Image, kind: str, offset: int, label: str, runs: list[tuple[int, int]], **extra: object
) -> Outcome:
    data = assemble(image, tuple(runs))
    return Outcome(
        kind=kind,
        offset=offset,
        label=label,
        runs=tuple(runs),
        size=len(data),
        sha256=hashlib.sha256(data).hexdigest(),
        **extra,  # type: ignore[arg-type]
    )


def _png_split_candidates(
    image: Image, offset: int, first: PngResult, max_chunk_bytes: int
) -> list[int]:
    """Cluster boundaries that can explain why the chunk at ``first.valid_end`` failed.

    The failing chunk starts at ``valid_end`` and every earlier chunk passed, so the first
    fragment ends somewhere in ``[valid_end, fail_end)``. Two cases:

    * the split falls inside the 8-byte length/type field: the declared length is junk, so
      only a boundary in that field is possible (at most one);
    * the field is intact: the declared length is right and the boundary lies in the chunk,
      which holds at most 3 boundaries for chunks of 8 KiB or less. A chunk declared longer
      than ``max_chunk_bytes`` is implausible for a real encoder (or a junk length field that
      happens to look sane), so it contributes no boundaries.
    """
    low = offset + first.valid_end
    boundaries: set[int] = set()
    field_end = low + _PNG_HEADER_FIELD_BYTES
    boundary = image.align_up(low)
    if boundary < field_end:
        boundaries.add(boundary)
    if (
        first.header_sane
        and first.fail_end is not None
        and first.fail_end - first.valid_end <= max_chunk_bytes + 12
    ):
        boundary = image.align_up(field_end)
        while boundary < offset + first.fail_end:
            boundaries.add(boundary)
            boundary += image.cluster_size
    return sorted(b for b in boundaries if offset < b < image.size)


def carve_png(image: Image, offset: int, options: CarveOptions | None = None) -> Outcome:
    options = options or CarveOptions()
    stats = ValidationStats()
    cluster = image.cluster_size
    contiguous = View(image, [(offset, image.size - offset)])
    first = validate_png(contiguous, stats=stats)
    if first.ok:
        return _finish(
            image,
            "png",
            offset,
            CONTIGUOUS,
            [(offset, first.length)],
            chunks_checked=stats.chunks_checked,
        )

    tried = 0
    reason = first.reason
    exhausted = False
    if first.state.header is not None:
        splits = _png_split_candidates(image, offset, first, options.max_chunk_bytes)
        for gap in range(1, options.max_gap_clusters + 1):
            resumable = [s for s in splits if s + gap * cluster < image.size]
            if not resumable:
                break
            for split in resumable:
                if tried >= options.max_candidates or stats.crc_bytes >= options.max_crc_bytes:
                    exhausted = True
                    break
                resume = split + gap * cluster
                candidate = View(image, [(offset, split - offset), (resume, image.size - resume)])
                tried += 1
                result = validate_png(candidate, first.state, stats)
                if result.ok and result.length > split - offset:
                    runs = [(offset, split - offset), (resume, result.length - (split - offset))]
                    return _finish(
                        image,
                        "png",
                        offset,
                        BIFRAGMENT,
                        runs,
                        gap_start=split,
                        gap_length=gap * cluster,
                        gap_source="search",
                        candidates=tried,
                        chunks_checked=stats.chunks_checked,
                    )
            if exhausted:
                reason = (
                    f"search budget spent after {tried} candidates and {stats.crc_bytes} "
                    f"checked bytes (limits {options.max_candidates} and {options.max_crc_bytes})"
                    f": {first.reason}"
                )
                break

    if first.state.idat_chunks:
        return _finish(
            image,
            "png",
            offset,
            PARTIAL,
            [(offset, first.valid_end)],
            candidates=tried,
            chunks_checked=stats.chunks_checked,
            reason=(
                reason
                if exhausted
                else f"no gap up to {options.max_gap_clusters} clusters validates: {first.reason}"
            ),
        )
    return Outcome(
        "png",
        offset,
        REJECTED,
        candidates=tried,
        chunks_checked=stats.chunks_checked,
        reason=reason,
    )


def carve_zip(image: Image, offset: int, options: CarveOptions | None = None) -> Outcome:
    options = options or CarveOptions()
    cluster = image.cluster_size
    tried = 0
    considered = 0
    reason = "no end-of-central-directory record fits this header"
    for eocd in iter_eocd(image, offset + 4):
        span = eocd.end - offset
        gap = span - eocd.archive_length
        if gap < 0 or gap % cluster or gap > options.max_gap_clusters * cluster:
            continue
        considered += 1
        if considered > options.max_eocd_candidates:
            break
        if gap == 0:
            tried += 1
            result = validate_zip(View(image, [(offset, span)]))
            if result.ok:
                return _finish(image, "zip", offset, CONTIGUOUS, [(offset, span)], candidates=tried)
            reason = result.reason
            continue
        split = image.align_up(offset + 1)
        while split + gap <= eocd.offset:
            resume = split + gap
            candidate = View(image, [(offset, split - offset), (resume, eocd.end - resume)])
            tried += 1
            result = validate_zip(candidate)
            if result.ok:
                runs = [(offset, split - offset), (resume, eocd.end - resume)]
                return _finish(
                    image,
                    "zip",
                    offset,
                    BIFRAGMENT,
                    runs,
                    gap_start=split,
                    gap_length=gap,
                    gap_source="central_directory",
                    candidates=tried,
                )
            reason = result.reason
            split += cluster

    prefix, entries = valid_local_prefix(View(image, [(offset, image.size - offset)]))
    if entries:
        return _finish(
            image,
            "zip",
            offset,
            PARTIAL,
            [(offset, prefix)],
            candidates=tried,
            reason=f"{entries} leading entries verify, the archive does not: {reason}",
        )
    return Outcome("zip", offset, REJECTED, candidates=tried, reason=reason)


def _inside(runs: list[tuple[int, int]], offset: int) -> bool:
    return any(start <= offset < start + length for start, length in runs)


def carve_image(image: Image, options: CarveOptions | None = None) -> list[Outcome]:
    """Carve every cluster-aligned header, skipping headers inside already-carved runs."""
    options = options or CarveOptions()
    claimed: list[tuple[int, int]] = []
    outcomes: list[Outcome] = []
    for header in scan_headers(image):
        if _inside(claimed, header.offset):
            continue
        carver = carve_png if header.kind == "png" else carve_zip
        outcome = carver(image, header.offset, options)
        if outcome.label != REJECTED:
            claimed.extend(outcome.runs)
        outcomes.append(outcome)
    return outcomes


def output_name(outcome: Outcome) -> str:
    suffix = "partial" if outcome.label == PARTIAL else outcome.kind
    return f"{outcome.kind}-{outcome.offset:08x}.{suffix}"


def write_outputs(image: Image, outcomes: list[Outcome], directory: str | Path) -> None:
    """Write recovered files and ``.partial`` prefixes; rejected headers produce nothing."""
    target = Path(directory)
    target.mkdir(parents=True, exist_ok=True)
    for outcome in outcomes:
        if outcome.label == REJECTED:
            continue
        name = output_name(outcome)
        (target / name).write_bytes(assemble(image, outcome.runs))
        outcome.file = name
