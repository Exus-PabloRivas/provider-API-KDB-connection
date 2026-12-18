"""Regenerate tests/golden/tracker_snapshot.json from the LEGACY loader.

Run only when the reference changes on purpose (a new Tracker_precios.xlsx or a
deliberate mapping change), and say so in the commit message:

    python scripts/make_tracker_snapshot.py C:/path/to/Tracker_precios.xlsx
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tests.golden.snapshot import SNAPSHOT_FILE, fingerprint, legacy_module  # noqa: E402


def main() -> int:
    """Write the legacy fingerprint of the given workbook to the snapshot file."""
    if len(sys.argv) != 2:
        print(__doc__)
        return 2
    xlsx = Path(sys.argv[1])
    fp = fingerprint(legacy_module(), xlsx)
    fp["workbook"] = xlsx.name
    SNAPSHOT_FILE.write_text(json.dumps(fp, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"wrote {SNAPSHOT_FILE} ({len(fp['slices'])} slices, "
          f"{len(fp['indicator_slices'])} indicator slices)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
