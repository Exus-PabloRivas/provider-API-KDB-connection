# provider-API-KDB-connection

Loads forecast data from providers into the `market` schema of the Exus KDB:

- **Today:** the price tracker workbook (`Tracker_precios.xlsx`). This is the former
  `market_loader.py`, now versioned and tested here.
- **Next:** Aurora Scenario Explorer API releases, with an intermediate verification report
  before anything is written. Baringa later, the same way.

The data model, tables and grants live in `Exus-Renewables/knowledge-db` (Flyway). This repo
only writes data.

Background, status and what has been verified against the Aurora API:
[docs/CONTEXT.md](docs/CONTEXT.md). How we develop here (tests first, branches, PRs):
[docs/DEVELOPMENT.md](docs/DEVELOPMENT.md).

## Layout

```
src/provider_kdb/
  core/            cell model, KDB catalog, hashes, idempotent writer, console report
  sources/tracker/ Tracker_precios.xlsx layout and parser
  sources/aurora/  (milestone 2) API client, release discovery, transform
  db/              PG* connection with the sandbox/dev/prod guard
  cli.py           provider-kdb <command>
legacy/            market_loader.py as it ran in prod (reference, do not edit)
tests/
  unit/            no database
  integration/     dry runs against a KDB sandbox
  golden/          tracker fingerprint (hashes and counts only)
scripts/           load_tracker.ps1, make_tracker_snapshot.py
docs/              CONTEXT.md, DEVELOPMENT.md, plans/
```

## Setup

```bash
python -m venv .venv
.venv/Scripts/python -m pip install -e ".[dev]"
cp .env.example .env    # then fill it in; never commit it
```

Python 3.13 or later.

## How a load works

One transaction per run. The data is split into **slices** (source × country × release). Each
slice gets a sha256 of its cells and the mapping version, stored in `market.etl_load.file_hash`:

- same hash already loaded: the slice is skipped;
- new or changed: facts are upserted on their grain, cells that disappeared are soft-deleted,
  and the previous load is marked `rolled_back`.

Every run is a dry run (rolled back) unless `--confirm` is given.

## Loading the tracker

```powershell
.\scripts\load_tracker.ps1 -Target sandbox -Database sandbox_prm_s1 -Xlsx C:\path\Tracker_precios.xlsx
.\scripts\load_tracker.ps1 -Target dev  -Xlsx C:\path\Tracker_precios.xlsx
.\scripts\load_tracker.ps1 -Target prod -Xlsx C:\path\Tracker_precios.xlsx
```

The script runs a dry run, shows the summary, and loads only if you type the confirmation
word. Logs go to `logs/`, which is gitignored. Afterwards run `ANALYZE` on `market.*`: V529
requires it and the loader does not do it yet.

## Tests

| Kind | Needs | Command |
|---|---|---|
| Unit | nothing | `pytest -q` |
| Tracker equivalence | `TRACKER_XLSX` | `TRACKER_XLSX=C:/.../Tracker_precios.xlsx pytest -q` |
| Integration | PG* pointing at a `sandbox_*` database, plus `TRACKER_XLSX` | same, with the PG* variables set |

**Integration tests.** Prepare the sandbox once:
1. Seed it with the dev schema. The dashboard repo's `scripts/seed.py` does this, and it
   **erases** the sandbox.
2. Load it with the legacy loader:
   `python legacy/market_loader.py <xlsx> --confirm`, with PG* pointing at the sandbox.

The tests then dry-run the new code and expect "every slice already loaded, nothing changed".

## Roadmap

| Milestone | Content |
|---|---|
| 0 | Repo skeleton, CI, connection guard |
| 1 | `market_loader.py` moved into `core` + `sources/tracker` with identical behaviour |
| 2 | Aurora client and `check`: published scenarios not yet in `etl_load` |
| 3 | Aurora transform to the cell model, with golden values |
| 4 | Verification report (blocking checks, warnings, deltas vs previous release) |
| 5 | `load` from the Aurora output. Reloading 2026-Oct from the API reproduces the tracker rows |
| 6 | Export a tracker-like Excel from the KDB for cross-checks |
| Phase 2 | The same commands in GitHub Actions with `sp_automation` and an approval gate |
