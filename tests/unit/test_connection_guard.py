"""The connection guard refuses any PG* environment that is not the requested target."""

from __future__ import annotations

import pytest

from provider_kdb.db.connection import (
    DEV_HOST, PROD_HOST, TargetMismatchError, check_target, infer_target,
)


@pytest.mark.parametrize(
    ("host", "database", "expected"),
    [
        (DEV_HOST, "sandbox_prm_s1", "sandbox"),
        (DEV_HOST.upper(), "sandbox_prm", "sandbox"),
        (DEV_HOST, "kdb", "dev"),
        (PROD_HOST, "kdb", "prod"),
        (PROD_HOST, "sandbox_prm_s1", None),   # there are no sandboxes on prod
        (DEV_HOST, "postgres", None),
        ("localhost", "kdb", None),
        (None, None, None),
    ],
)
def test_infer_target(host, database, expected):
    assert infer_target(host, database) == expected


def test_check_target_accepts_matching_environment():
    check_target("sandbox", {"PGHOST": DEV_HOST, "PGDATABASE": "sandbox_prm_s1"})


@pytest.mark.parametrize(
    ("expected", "env"),
    [
        ("sandbox", {"PGHOST": PROD_HOST, "PGDATABASE": "kdb"}),
        ("sandbox", {"PGHOST": DEV_HOST, "PGDATABASE": "kdb"}),
        ("dev", {"PGHOST": PROD_HOST, "PGDATABASE": "kdb"}),
        ("prod", {"PGHOST": DEV_HOST, "PGDATABASE": "kdb"}),
        ("dev", {}),
    ],
)
def test_check_target_refuses_other_environment(expected, env):
    with pytest.raises(TargetMismatchError):
        check_target(expected, env)


def test_cli_defaults_are_safe(tmp_path):
    """By default the CLI has no target (so it cannot connect) and does not commit."""
    from provider_kdb import cli

    args = cli.build_parser().parse_args(["load-tracker", str(tmp_path / "x.xlsx")])
    assert args.target is None
    assert not args.confirm
