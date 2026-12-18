"""Fingerprint of everything the tracker parser produces, for equivalence tests.

The fingerprint holds counts and sha256 hashes only, never provider values, so
it can be committed. It is computed the same way from the legacy loader and
from provider_kdb, and the two must be identical.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace

REPO = Path(__file__).resolve().parents[2]
SNAPSHOT_FILE = Path(__file__).with_name("tracker_snapshot.json")


def _sha(obj) -> str:
    return hashlib.sha256(json.dumps(obj, separators=(",", ":"), default=str).encode()).hexdigest()


def _release_key(r) -> list:
    return [r.source_code, r.region_code, r.label]


def legacy_module():
    """Import legacy/market_loader.py as a module (it is not a package)."""
    spec = importlib.util.spec_from_file_location("legacy_market_loader",
                                                  REPO / "legacy" / "market_loader.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def new_module():
    """Expose provider_kdb with the same function names as the legacy module."""
    from provider_kdb.core import hashing
    from provider_kdb.sources.tracker import parser
    return SimpleNamespace(parse=parser.parse, parse_negative=parser.parse_negative,
                           parse_assumptions=parser.parse_assumptions, slices=hashing.slices,
                           slice_hash=hashing.slice_hash, indicator_hash=hashing.indicator_hash)


def fingerprint(mod, xlsx: Path, sheet: str = "Forecast (raw)") -> dict:
    """Compute the fingerprint of one workbook with one implementation.

    Args:
        mod: Object with parse, parse_negative, parse_assumptions, slices,
            slice_hash and indicator_hash (legacy_module() or new_module()).
        xlsx: Path of Tracker_precios.xlsx.
        sheet: Forecast sheet name.

    Returns:
        A JSON-serialisable dict of counts and hashes.
    """
    cells, price_cells, stats = mod.parse(xlsx, sheet)
    neg_cells, neg_stats = mod.parse_negative(xlsx)
    a = mod.parse_assumptions(xlsx)

    releases = {c.release for c in cells + price_cells + neg_cells}
    slices = sorted(
        [*_release_key(rel), len(rc), mod.slice_hash(rc)]
        for rel, rc in mod.slices(cells + price_cells).items()
    )
    neg_slices = sorted(
        [*_release_key(rel), len(rc), mod.indicator_hash(rel, rc)]
        for rel, rc in mod.slices(neg_cells).items()
    )
    return {
        "stats": dict(sorted(stats.items())),
        "neg_stats": dict(sorted(neg_stats.items())),
        "slices": slices,
        "indicator_slices": neg_slices,
        # fields the content hashes do not cover
        "releases_sha": _sha(sorted([*_release_key(r), r.year, r.quarter, str(r.release_date)]
                                    for r in releases)),
        "raw_tech_sha": _sha(sorted({(c.release.source_code, c.raw_tech) for c in cells})),
        "metrics_sha": _sha(sorted({(c.metric.code, c.metric.label) for c in cells})),
        "assumptions": {
            "base_year": a.base_year,
            "fx_sha": _sha(sorted((k, v[0], str(v[1]), v[2]) for k, v in a.fx.items())),
            "vintage_by_release_sha": _sha(sorted(a.vintage_by_release.items())),
            "inflation_rows": len(a.inflation),
            "inflation_sha": _sha(sorted(list(x) for x in a.inflation)),
        },
    }
