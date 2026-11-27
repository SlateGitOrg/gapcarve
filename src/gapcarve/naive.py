"""Header-to-footer carver, kept for comparison with the gap carver."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass

from gapcarve.image import Image
from gapcarve.signatures import find_png_footer, iter_eocd, scan_headers

DEFAULT_MAX_SIZE = 1024 * 1024


@dataclass(frozen=True)
class NaiveOutcome:
    kind: str
    offset: int
    size: int
    sha256: str
    start: int
    end: int


def naive_carve(image: Image, max_size: int = DEFAULT_MAX_SIZE) -> list[NaiveOutcome]:
    """Cut from each header to the first footer after it, with no validation.

    Every header is carved independently, as foremost-style tools do, so a file lying inside
    another file's byte range is still found.
    """
    outcomes: list[NaiveOutcome] = []
    for header in scan_headers(image):
        limit = min(image.size, header.offset + max_size)
        end: int | None
        if header.kind == "png":
            end = find_png_footer(image, header.offset, limit)
        else:
            end = next((e.end for e in iter_eocd(image, header.offset + 4, limit)), None)
        if end is None or end > limit:
            continue
        data = image.read(header.offset, end - header.offset)
        outcomes.append(
            NaiveOutcome(
                header.kind,
                header.offset,
                len(data),
                hashlib.sha256(data).hexdigest(),
                header.offset,
                end,
            )
        )
    return outcomes
