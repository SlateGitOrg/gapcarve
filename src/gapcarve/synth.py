"""Seeded synthetic disk images with ground truth.

The image holds PNG and ZIP files laid out the way a long-used volume leaves them: some
contiguous, some split in two with a run of unrelated clusters between the halves, some with
a destroyed second half, and one cluster that only looks like a PNG header. The generator
keeps every byte run, so tests and the demo can check carving against exact answers.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import random
import struct
import zipfile
import zlib
from dataclasses import asdict, dataclass, field
from pathlib import Path

from gapcarve.signatures import PNG_SIGNATURE

SEED = 133
IMAGE_SIZE = 8 * 1024 * 1024
SECTOR_SIZE = 512
CLUSTER_SIZE = 4096
IDAT_CHUNK_SIZE = 8192
PNG_BIFRAGMENT_GAPS = (1, 3, 17, 60)
ZIP_BIFRAGMENT_GAPS = (5, 9)
OVERWRITTEN_GAPS = (2, 7)
CONTIGUOUS_PNGS = 6
CONTIGUOUS_ZIPS = 3
INNER_GAP = 17  # the gap that holds one of the contiguous PNGs

_WORDS = (
    "alpha beta gamma delta kernel buffer socket packet latency window cluster sector "
    "journal inode block extent offset record session policy vector ledger signal"
).split()
_ZIP_DATE = (2026, 1, 1, 0, 0, 0)


@dataclass
class TruthObject:
    id: str
    type: str  # "png" or "zip"
    kind: str  # contiguous, bifragment, overwritten, decoy
    offset: int
    size: int
    sha256: str | None
    runs: list[dict[str, int]]
    expected_label: str
    gap_start: int | None = None
    gap_clusters: int | None = None
    prefix_length: int | None = None  # overwritten PNGs: end of the last intact chunk
    chunk_count: int | None = None  # PNGs: chunks in the original file


@dataclass
class Truth:
    seed: int
    image_size: int
    sector_size: int
    cluster_size: int
    objects: list[TruthObject] = field(default_factory=list)

    def to_json(self) -> str:
        return json.dumps(asdict(self), indent=2, sort_keys=True) + "\n"

    @classmethod
    def from_json(cls, text: str) -> Truth:
        raw = json.loads(text)
        objects = [TruthObject(**item) for item in raw.pop("objects")]
        return cls(objects=objects, **raw)

    def by_offset(self) -> dict[int, TruthObject]:
        return {item.offset: item for item in self.objects}


def _chunk(kind: bytes, data: bytes) -> bytes:
    return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))


def encode_png(
    width: int,
    height: int,
    rng: random.Random,
    *,
    noise_bits: int = 4,
    channels: int = 3,
    idat_size: int = IDAT_CHUNK_SIZE,
) -> tuple[bytes, list[int]]:
    """Encode an 8-bit RGB or RGBA PNG: a colour gradient XORed with seeded low-bit noise.

    Returns the file and the end offset of every chunk in it.
    """
    if channels not in (3, 4):
        raise ValueError("channels must be 3 or 4")
    mask_table = bytes(i & ((1 << noise_bits) - 1) for i in range(256))
    red = bytes(x * 255 // max(width - 1, 1) for x in range(width))
    ramp = bytes(i * 255 // (width + height) for i in range(width + height))
    raw = bytearray()
    for y in range(height):
        pixels = bytearray(width * channels)
        pixels[0::channels] = red
        pixels[1::channels] = bytes([y * 255 // max(height - 1, 1)]) * width
        pixels[2::channels] = ramp[y : y + width]
        if channels == 4:
            pixels[3::channels] = b"\xff" * width
        noise = rng.randbytes(len(pixels)).translate(mask_table)
        mixed = int.from_bytes(pixels) ^ int.from_bytes(noise)
        raw.append(0)  # filter type None
        raw += mixed.to_bytes(len(pixels))
    compressed = zlib.compress(bytes(raw), 6)
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2 if channels == 3 else 6, 0, 0, 0)
    chunks = [_chunk(b"IHDR", ihdr)]
    for start in range(0, len(compressed), idat_size):
        chunks.append(_chunk(b"IDAT", compressed[start : start + idat_size]))
    chunks.append(_chunk(b"IEND", b""))
    ends: list[int] = []
    total = len(PNG_SIGNATURE)
    for chunk in chunks:
        total += len(chunk)
        ends.append(total)
    return PNG_SIGNATURE + b"".join(chunks), ends


def make_png(rng: random.Random, low: int, high: int) -> tuple[bytes, list[int]]:
    """A PNG whose size is within ``[low, high]`` bytes, sized by adjusting the height."""
    target = rng.randrange(low + (high - low) // 6, high - (high - low) // 6)
    width = rng.randrange(160, 321)
    bits = rng.choice((3, 4, 5))
    height = max(8, target * 8 // (width * 3 * bits))
    for _ in range(8):
        data, ends = encode_png(width, height, random.Random(rng.getrandbits(64)), noise_bits=bits)
        if low <= len(data) <= high and abs(len(data) - target) <= (high - low) // 8:
            return data, ends
        height = max(8, height * target // len(data))
    if low <= len(data) <= high:
        return data, ends
    raise RuntimeError("could not size the synthetic PNG")


def make_zip(rng: random.Random) -> bytes:
    """A ZIP of 2-5 deflated CSV or text entries."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for index in range(rng.randrange(2, 6)):
            target = rng.randrange(30_000, 100_000)
            lines: list[str] = []
            length = 0
            csv = index % 3 != 2
            while length < target:
                if csv:
                    line = f"{len(lines)},{1_700_000_000 + len(lines) * 30},"
                    line += f"s{rng.randrange(40)},{rng.random() * 100:.4f}\n"
                else:
                    line = " ".join(rng.choices(_WORDS, k=rng.randrange(6, 14))) + "\n"
                lines.append(line)
                length += len(line)
            info = zipfile.ZipInfo(f"data/part{index + 1}.{'csv' if csv else 'txt'}", _ZIP_DATE)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            archive.writestr(info, "".join(lines).encode(), compresslevel=6)
    return buffer.getvalue()


def _filler(rng: random.Random, length: int) -> bytes:
    kind = rng.randrange(3)
    if kind == 0:
        return rng.randbytes(length)
    if kind == 1:
        return bytes(length)
    text = " ".join(rng.choices(_WORDS, k=length // 4 + 8)).encode()
    return (text * (length // len(text) + 1))[:length]


def _clusters(length: int, cluster: int) -> int:
    return -(-length // cluster)


class _Builder:
    def __init__(self, seed: int, size: int, sector: int, cluster: int) -> None:
        if size % cluster:
            raise ValueError("image size must be a multiple of the cluster size")
        self.rng = random.Random(seed)
        self.cluster = cluster
        self.buf = bytearray()
        count = size // cluster
        index = 0
        while index < count:
            run = min(self.rng.randrange(1, 17), count - index)
            self.buf += _filler(self.rng, run * cluster)
            index += run
        self.truth = Truth(seed, size, sector, cluster)
        self.cursor = 0
        self.occupied: list[tuple[int, int]] = []
        self.serial = {"png": 0, "zip": 0}

    def _claim(self, start: int, length: int) -> None:
        self.occupied.append((start, start + length))

    def _write(self, start: int, data: bytes) -> None:
        self.buf[start : start + len(data)] = data
        self._claim(start, _clusters(len(data), self.cluster) * self.cluster)

    def _next_id(self, kind: str) -> str:
        self.serial[kind] += 1
        return f"{kind}-{self.serial[kind]:02d}"

    def _advance(self) -> int:
        self.cursor += self.rng.randrange(2, 25)
        return self.cursor

    def _record(self, **fields: object) -> None:
        self.truth.objects.append(TruthObject(**fields))  # type: ignore[arg-type]

    def contiguous(self, kind: str, data: bytes, chunk_ends: list[int] | None = None) -> int:
        start_cluster = self._advance()
        start = start_cluster * self.cluster
        self._write(start, data)
        self.cursor += _clusters(len(data), self.cluster)
        self._record(
            id=self._next_id(kind),
            type=kind,
            kind="contiguous",
            offset=start,
            size=len(data),
            sha256=hashlib.sha256(data).hexdigest(),
            runs=[{"offset": start, "length": len(data)}],
            expected_label="contiguous",
            chunk_count=None if chunk_ends is None else len(chunk_ends),
        )
        return start

    def _split(self, data: bytes, minimum: int = 1) -> int:
        clusters = _clusters(len(data), self.cluster)
        return self.rng.randrange(minimum, clusters)  # first fragment is k whole clusters

    def fragmented(
        self,
        kind: str,
        data: bytes,
        gap: int,
        chunk_ends: list[int] | None = None,
        inner: bytes | None = None,
        inner_ends: list[int] | None = None,
        overwrite: bool = False,
    ) -> None:
        cluster = self.cluster
        k = self._split(data, 4 if overwrite else 1)
        first, second = data[: k * cluster], data[k * cluster :]
        start_cluster = self._advance()
        start = start_cluster * cluster
        resume = (start_cluster + k + gap) * cluster
        self._write(start, first)
        if overwrite:
            span = _clusters(len(second), cluster) * cluster
            self.buf[resume : resume + span] = self.rng.randbytes(span)
            self._claim(resume, span)
        else:
            self._write(resume, second)
        gap_start = start + k * cluster
        if inner is not None:
            room = gap - _clusters(len(inner), cluster)
            inner_start = gap_start + self.rng.randrange(0, room + 1) * cluster
            self._write(inner_start, inner)
            self._record(
                id=self._next_id("png"),
                type="png",
                kind="contiguous",
                offset=inner_start,
                size=len(inner),
                sha256=hashlib.sha256(inner).hexdigest(),
                runs=[{"offset": inner_start, "length": len(inner)}],
                expected_label="contiguous",
                chunk_count=None if inner_ends is None else len(inner_ends),
            )
        self.cursor += k + gap + _clusters(len(second), cluster)
        runs = [{"offset": start, "length": len(first)}]
        if overwrite:
            prefix = max(end for end in (chunk_ends or []) if end <= len(first))
            self._record(
                id=self._next_id(kind),
                type=kind,
                kind="overwritten",
                offset=start,
                size=len(first),
                sha256=None,
                runs=runs,
                expected_label="partial",
                gap_start=gap_start,
                gap_clusters=gap,
                prefix_length=prefix,
                chunk_count=None if chunk_ends is None else len(chunk_ends),
            )
            return
        runs.append({"offset": resume, "length": len(second)})
        self._record(
            id=self._next_id(kind),
            type=kind,
            kind="bifragment",
            offset=start,
            size=len(data),
            sha256=hashlib.sha256(data).hexdigest(),
            runs=runs,
            expected_label="bifragment",
            gap_start=gap_start,
            gap_clusters=gap,
            chunk_count=None if chunk_ends is None else len(chunk_ends),
        )

    def decoy(self) -> None:
        start = self._advance() * self.cluster
        self._write(start, PNG_SIGNATURE + self.rng.randbytes(self.cluster - len(PNG_SIGNATURE)))
        self.cursor += 1
        self._record(
            id="decoy-01",
            type="png",
            kind="decoy",
            offset=start,
            size=self.cluster,
            sha256=None,
            runs=[{"offset": start, "length": self.cluster}],
            expected_label="rejected",
        )

    def finish(self) -> tuple[bytes, Truth]:
        if self.cursor * self.cluster > len(self.buf):
            raise RuntimeError("synthetic layout does not fit in the image")
        spans = sorted(self.occupied)
        for (_, end), (start, _) in zip(spans, spans[1:], strict=False):
            if start < end:
                raise RuntimeError("synthetic layout overlaps")
        self.truth.objects.sort(key=lambda item: item.offset)
        return bytes(self.buf), self.truth


def build_image(
    seed: int = SEED,
    size: int = IMAGE_SIZE,
    sector_size: int = SECTOR_SIZE,
    cluster_size: int = CLUSTER_SIZE,
) -> tuple[bytes, Truth]:
    """Build the image and its ground truth. The same seed always gives the same bytes."""
    builder = _Builder(seed, size, sector_size, cluster_size)
    rng = builder.rng
    inner, inner_ends = make_png(rng, 30 * 1024, 54 * 1024)
    plans: list[tuple[str, int | None]] = []
    plans += [("png-frag", gap) for gap in PNG_BIFRAGMENT_GAPS]
    plans += [("png-contig", None)] * (CONTIGUOUS_PNGS - 1)
    plans += [("zip-contig", None)] * CONTIGUOUS_ZIPS
    plans += [("zip-frag", gap) for gap in ZIP_BIFRAGMENT_GAPS]
    plans += [("png-over", gap) for gap in OVERWRITTEN_GAPS]
    plans += [("decoy", None)]
    rng.shuffle(plans)
    for plan, gap in plans:
        if plan == "decoy":
            builder.decoy()
        elif plan.startswith("zip"):
            data = make_zip(rng)
            if gap is None:
                builder.contiguous("zip", data)
            else:
                builder.fragmented("zip", data, gap)
        elif plan == "png-contig":
            data, ends = make_png(rng, 30 * 1024, 300 * 1024)
            builder.contiguous("png", data, ends)
        else:
            data, ends = make_png(rng, 30 * 1024, 300 * 1024)
            assert gap is not None
            builder.fragmented(
                "png",
                data,
                gap,
                ends,
                inner=inner if gap == INNER_GAP else None,
                inner_ends=inner_ends if gap == INNER_GAP else None,
                overwrite=plan == "png-over",
            )
    return builder.finish()


def write_image(directory: str | Path, seed: int = SEED) -> tuple[Path, Path]:
    """Write ``disk.img`` and ``truth.json`` into ``directory``."""
    target = Path(directory)
    target.mkdir(parents=True, exist_ok=True)
    data, truth = build_image(seed)
    image_path = target / "disk.img"
    truth_path = target / "truth.json"
    image_path.write_bytes(data)
    truth_path.write_text(truth.to_json(), encoding="utf-8")
    return image_path, truth_path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Write the synthetic image and its ground truth.")
    parser.add_argument("-o", "--out", default=".tmp/synth", help="output directory")
    parser.add_argument("--seed", type=int, default=SEED)
    args = parser.parse_args(argv)
    image_path, truth_path = write_image(args.out, args.seed)
    print(f"wrote {image_path} and {truth_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
