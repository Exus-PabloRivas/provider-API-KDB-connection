"""Milestone 1 against a real sandbox: the new writer sees nothing to change.

Precondition (manual, see README "Integration tests"): the sandbox in the PG*
variables was seeded with the dev schema and then loaded with the LEGACY
loader (legacy/market_loader.py ... --confirm) from the same TRACKER_XLSX.

The test runs the new code as a DRY RUN (always rolled back) and expects every
slice to be skipped because its hash is already loaded, and no fact changed.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

import pytest

from provider_kdb.db.connection import infer_target

XLSX = os.environ.get("TRACKER_XLSX")

pytestmark = [
    pytest.mark.integration,
    pytest.mark.tracker,
    pytest.mark.skipif(infer_target(os.environ.get("PGHOST"), os.environ.get("PGDATABASE")) != "sandbox",
                       reason="PG* variables do not point at a sandbox_* database"),
    pytest.mark.skipif(not XLSX or not Path(XLSX).is_file(), reason="TRACKER_XLSX not set"),
]


def _totals(out: str) -> dict[str, int]:
    """Parse the 'facts / loads:' block the writer prints."""
    block = out.split("facts / loads:", 1)[1]
    return {k: int(v) for k, v in re.findall(r"^\s+([\w:]+): (\d+)$", block, re.M)}


def test_new_writer_dry_run_finds_legacy_load_unchanged(capsys):
    from provider_kdb.core.writer import run
    from provider_kdb.db.connection import connect
    from provider_kdb.sources.tracker.parser import parse, parse_assumptions, parse_negative

    xlsx = Path(XLSX)
    cells, price_cells, _ = parse(xlsx, "Forecast (raw)")
    neg_cells, _ = parse_negative(xlsx)
    assumptions = parse_assumptions(xlsx)
    n_slices = len({c.release for c in cells + price_cells})

    conn = connect("sandbox", app_name="provider-kdb:tests")
    run(conn, cells, price_cells, neg_cells, assumptions, xlsx.name, "Forecast (raw)", confirm=False)
    out = capsys.readouterr().out

    assert "DRY RUN" in out
    totals = _totals(out)
    assert totals.get("slices_skipped_same_hash") == n_slices, out
    assert totals.get("slices_loaded", 0) == 0, out
    changed = {k: v for k, v in totals.items()
               if v and (k.endswith(":changed") or k.endswith(":inserted") or k.endswith(":soft_deleted"))}
    assert changed == {}, out
