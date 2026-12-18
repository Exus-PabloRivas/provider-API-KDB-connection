"""Command line entry point: `provider-kdb <command> ...`.

Milestone 1 exposes only `load-tracker`, the legacy loader with the same
arguments plus a mandatory --target when it connects to a database.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from provider_kdb.core.catalog import (
    ASSUMPTIONS_SHEET, INFLATION_MAPPING_VERSION, MAPPING_VERSION, NEG_MAPPING_VERSION, NEG_SHEET,
)
from provider_kdb.core.report import print_extra_summary, print_parse_summary


def _load_tracker(args: argparse.Namespace) -> int:
    """Parse Tracker_precios.xlsx and, unless --parse-only, write it to the KDB."""
    from provider_kdb.sources.tracker.parser import parse, parse_assumptions, parse_negative

    xlsx: Path = args.xlsx
    print(f"Reading {xlsx.name} / {args.sheet!r} (mapping {MAPPING_VERSION})")
    cells, price_cells, stats = parse(xlsx, args.sheet)
    print_parse_summary(cells, price_cells, stats)
    print(f"Reading {NEG_SHEET!r} (mapping {NEG_MAPPING_VERSION}) and {ASSUMPTIONS_SHEET!r} "
          f"(mapping {INFLATION_MAPPING_VERSION})")
    neg_cells, neg_stats = parse_negative(xlsx)
    assumptions = parse_assumptions(xlsx)
    print_extra_summary(neg_cells, neg_stats, assumptions)
    if args.parse_only:
        return 0
    if args.target is None:
        print("ABORT: --target {sandbox,dev,prod} is required to connect", file=sys.stderr)
        return 2

    from provider_kdb.core.writer import run
    from provider_kdb.db.connection import connect

    conn = connect(args.target, app_name="provider-kdb:load-tracker")
    run(conn, cells, price_cells, neg_cells, assumptions, xlsx.name, args.sheet, args.confirm)
    return 0


def build_parser() -> argparse.ArgumentParser:
    """Build the argument parser for every command."""
    ap = argparse.ArgumentParser(prog="provider-kdb", description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="command", required=True)

    lt = sub.add_parser("load-tracker", help="load Tracker_precios.xlsx into the market schema")
    lt.add_argument("xlsx", type=Path)
    lt.add_argument("--sheet", default="Forecast (raw)")
    lt.add_argument("--parse-only", action="store_true", help="read and map, no DB")
    lt.add_argument("--target", choices=["sandbox", "dev", "prod"],
                    help="database the PG* variables must point at (required unless --parse-only)")
    lt.add_argument("--confirm", action="store_true", help="commit (default: dry run)")
    lt.set_defaults(func=_load_tracker)
    return ap


def main(argv: list[str] | None = None) -> int:
    """Run the CLI and return its exit code."""
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
