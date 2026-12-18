"""Milestone 1: the moved tracker parser is identical to the legacy loader."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from tests.golden.snapshot import SNAPSHOT_FILE, fingerprint, legacy_module, new_module

XLSX = os.environ.get("TRACKER_XLSX")
needs_xlsx = pytest.mark.skipif(not XLSX or not Path(XLSX).is_file(),
                                reason="TRACKER_XLSX not set or not a file")


@pytest.mark.tracker
@needs_xlsx
def test_new_parser_matches_legacy_in_process():
    """Same workbook, both implementations, same fingerprint."""
    assert fingerprint(new_module(), Path(XLSX)) == fingerprint(legacy_module(), Path(XLSX))


@pytest.mark.tracker
@needs_xlsx
def test_new_parser_matches_committed_snapshot():
    """Same fingerprint as the one the legacy loader produced when the snapshot was taken."""
    expected = json.loads(SNAPSHOT_FILE.read_text(encoding="utf-8"))
    if expected.pop("workbook") != Path(XLSX).name:
        pytest.skip("snapshot was taken from another workbook")
    actual = json.loads(json.dumps(fingerprint(new_module(), Path(XLSX)), default=str))
    assert actual == expected
