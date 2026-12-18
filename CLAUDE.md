# provider-API-KDB-connection: rules for Claude

## What this repo is
It downloads forecast data from provider APIs (Aurora Scenario Explorer now, Baringa later),
turns it into the KDB cell model, verifies it, and loads it into the `market` schema of the
Exus KDB (PostgreSQL). It also loads the legacy Excel tracker (`Tracker_precios.xlsx`)
through the same writer.

It is **not** an Exus app (no FastAPI, no frontend, no OBO). It is a data pipeline.

## Where to find things
Read the file that matches the task before planning or answering.

| Topic | File |
|---|---|
| Why the repo exists, status, verified Aurora findings, release cycle, open questions | [docs/CONTEXT.md](docs/CONTEXT.md) |
| Development rules: tests, TDD, specs/plans, branches, PRs, definition of done | [docs/DEVELOPMENT.md](docs/DEVELOPMENT.md) |
| Setup, how a load works, test kinds, roadmap | [README.md](README.md) |
| Plans for milestones and non-trivial features | `docs/plans/` (finished or dropped ones go to `docs/history/`) |
| Exus standard this repo follows (testing, code-style, planning) | `exus-standards` plugin skills |

When a fact in `docs/CONTEXT.md` changes (status, a sandbox slot, a mapping), update it in
the same change.

## What this repo never does
- **No DDL.** It never creates or alters tables, views or grants. The schema lives in
  `Exus-Renewables/knowledge-db` (Flyway migrations). If a load needs a new column or table,
  stop and say so.
- **No second writer.** Every source goes through `provider_kdb.core.writer`. Backfill and
  API loads must produce the same grain, keys and hashes.
- **No secrets in output.** Never read, print, log or commit `.env`, `PGPASSWORD` or
  `AURORA_TOKEN`. Never write a token into a file.
- **No provider data in git.** Provider CSVs, Excel workbooks and Parquet files stay in
  `staging/` or outside the repo (both are gitignored). Tests use small synthetic fixtures,
  or hashes and counts only (`tests/golden/tracker_snapshot.json`).

## Databases
- Targets are `sandbox` (`sandbox_<initials>_sN` on the dev server), `dev` and `prod`. Every
  command that connects needs `--target`. `provider_kdb.db.connection` refuses to connect when
  PGHOST/PGDATABASE point at a different target.
- Claude works against the **sandbox** only. It never runs a command against dev or prod
  itself. It prepares the command and the person runs it.
- Every load is a **dry run** first (the default). `--confirm` only after a person has read
  the dry-run summary.
- Integration tests run only against a sandbox and only as dry runs, unless a test says
  otherwise in its docstring.

## Code
- Python **3.13**. Use built-in generics and `X | None`.
- Code, comments and docstrings in **English**. Google-style docstrings and type hints on
  every new public function.
- Code moved from `legacy/market_loader.py` in milestone 1 keeps its original style (no
  docstrings or type hints yet). Do not restyle it and change behaviour in the same change.
- `legacy/market_loader.py` is the reference implementation. **Do not edit it.** It is
  removed only when the user decides to.

## Behaviour changes need proof
- A change to parsing, mapping, hashing or the writer must keep
  `tests/unit/test_tracker_equivalence.py` green, or come with a deliberate snapshot update
  (`scripts/make_tracker_snapshot.py`) that is explained in the commit message.
- A mapping change bumps the right `*_MAPPING_VERSION` in `core/catalog.py`. Otherwise an
  unchanged slice is skipped as "same hash".
- A new provider mapping (metric, technology, scenario code) comes with a golden-value test
  checked against a known published number.

## Tests come first
Detail in [docs/DEVELOPMENT.md](docs/DEVELOPMENT.md).
- **Every new feature or behaviour change comes with tests**, unless the user says otherwise
  for that change. Only `chore`/docs changes that touch no behaviour ship without tests.
- **Red, then green.** Write the tests first, run them and show they fail for the right
  reason, then implement until green. For a bug: a reproducing test first. Never bend a test
  to fit the code.
- Non-trivial features start with a plan in `docs/plans/YYYY-MM-DD-<topic>.md` whose
  acceptance criteria map to the tests that will be written first.
- Provider HTTP calls are mocked at the boundary. No test calls a real provider API.

## Working style
- Plan before non-trivial changes. Explain the plan and wait for the user's OK.
- Keep changes small and focused. Do not touch unrelated files.
- Git: Claude may create branches and commit on them (never on `main`). **Claude never runs
  `git push`**: the user pushes and opens the PR.
- Every time a PR is ready, give the PR description in the chat as a Markdown block (in
  Spanish), following the template in [docs/DEVELOPMENT.md](docs/DEVELOPMENT.md).

## Commands
```bash
python -m venv .venv && .venv/Scripts/python -m pip install -e ".[dev]"
.venv/Scripts/ruff check --select F src tests scripts
.venv/Scripts/python -m pytest -q                       # unit tests (tracker/integration skip)
TRACKER_XLSX=... .venv/Scripts/python -m pytest -q      # + equivalence against the real workbook
.venv/Scripts/python -m provider_kdb.cli load-tracker <xlsx> --parse-only
```
