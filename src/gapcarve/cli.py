"""Command line interface: carve, report, compare, demo."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from gapcarve import synth
from gapcarve.carve import CarveOptions, carve_image, write_outputs
from gapcarve.compare import (
    check_against_truth,
    compare_rows,
    compare_totals,
    format_compare,
)
from gapcarve.image import DEFAULT_CLUSTER_SIZE, DEFAULT_SECTOR_SIZE, Image
from gapcarve.naive import naive_carve
from gapcarve.report import (
    DFXML_NAME,
    build_summary,
    load_summary,
    summary_table,
    to_json,
    write_reports,
)


def _add_geometry(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--sector-size", type=int, default=DEFAULT_SECTOR_SIZE)
    parser.add_argument("--cluster-size", type=int, default=DEFAULT_CLUSTER_SIZE)
    parser.add_argument(
        "--max-gap", type=int, default=256, help="largest gap searched, in clusters"
    )
    parser.add_argument(
        "--max-candidates",
        type=int,
        default=CarveOptions.max_candidates,
        help="most (split, gap) candidates tried per PNG before it ends as partial",
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="gapcarve", description="Carve fragmented PNG and ZIP files from a raw disk image."
    )
    commands = parser.add_subparsers(dest="command", required=True)

    carve = commands.add_parser("carve", help="carve an image into a directory")
    carve.add_argument("image")
    carve.add_argument("-o", "--output", required=True, help="output directory")
    _add_geometry(carve)

    report = commands.add_parser("report", help="show the report written by `carve`")
    report.add_argument("directory")
    report.add_argument("--format", choices=("table", "json", "xml"), default="table")

    compare = commands.add_parser("compare", help="gap carving against header-to-footer carving")
    compare.add_argument("image")
    compare.add_argument("--truth", help="ground-truth JSON written by the synthetic generator")
    _add_geometry(compare)

    demo = commands.add_parser("demo", help="build the synthetic image and carve it")
    demo.add_argument("--workdir", default=".tmp/demo")
    demo.add_argument("--seed", type=int, default=synth.SEED)
    return parser


def _options(args: argparse.Namespace) -> CarveOptions:
    return CarveOptions(max_gap_clusters=args.max_gap, max_candidates=args.max_candidates)


def _run_carve(args: argparse.Namespace) -> int:
    with Image(args.image, args.sector_size, args.cluster_size) as image:
        outcomes = carve_image(image, _options(args))
        write_outputs(image, outcomes, args.output)
        summary = build_summary(
            outcomes, Path(args.image).name, image.sector_size, image.cluster_size
        )
    write_reports(summary, args.output)
    print(summary_table(summary))
    return 0


def _run_report(args: argparse.Namespace) -> int:
    summary = load_summary(args.directory)
    if args.format == "json":
        print(to_json(summary), end="")
    elif args.format == "xml":
        print((Path(args.directory) / DFXML_NAME).read_text(encoding="utf-8"), end="")
    else:
        print(summary_table(summary))
    return 0


def _run_compare(args: argparse.Namespace) -> int:
    truth = None
    if args.truth:
        truth = synth.Truth.from_json(Path(args.truth).read_text(encoding="utf-8"))
    with Image(args.image, args.sector_size, args.cluster_size) as image:
        outcomes = carve_image(image, _options(args))
        naive = naive_carve(image)
        rows = compare_rows(outcomes, naive, image.cluster_size, truth)
    print(format_compare(rows))
    return 0


def _run_demo(args: argparse.Namespace) -> int:
    workdir = Path(args.workdir)
    image_path, truth_path = synth.write_image(workdir, args.seed)
    truth = synth.Truth.from_json(truth_path.read_text(encoding="utf-8"))
    options = CarveOptions()
    with Image(image_path, truth.sector_size, truth.cluster_size) as image:
        outcomes = carve_image(image, options)
        write_outputs(image, outcomes, workdir / "recovered")
        summary = build_summary(outcomes, image_path.name, image.sector_size, image.cluster_size)
        write_reports(summary, workdir / "recovered")
        naive = naive_carve(image)
        rows = compare_rows(outcomes, naive, image.cluster_size, truth)
    print(f"image: {image_path.name}, {truth.image_size} bytes, seed {truth.seed}")
    print(f"sector {truth.sector_size} bytes, cluster {truth.cluster_size} bytes\n")
    print(format_compare(rows))
    recoverable = sum(1 for item in truth.objects if item.sha256 is not None)
    exact, naive_exact = compare_totals(rows)
    print(
        f"\nbyte-exact against ground truth: gapcarve {exact}/{recoverable}, "
        f"naive {naive_exact}/{recoverable}"
    )
    problems = check_against_truth(outcomes, truth)
    for problem in problems:
        print(f"problem: {problem}")
    return 1 if problems else 0


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    handlers = {
        "carve": _run_carve,
        "report": _run_report,
        "compare": _run_compare,
        "demo": _run_demo,
    }
    try:
        return handlers[args.command](args)
    except (OSError, ValueError) as error:
        print(f"gapcarve: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
