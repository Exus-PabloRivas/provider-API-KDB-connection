"""Connection to the KDB through the standard libpq PG* environment variables.

The caller must say which environment it means to write to (sandbox, dev or
prod). The target is inferred from PGHOST and PGDATABASE and the connection is
refused when they disagree, so a shell left pointing at prod cannot be used by a
command that was meant for the sandbox.

Credentials: PGPASSWORD holds an Entra access token
(`az account get-access-token --resource-type oss-rdbms`). Never print it.
"""

from __future__ import annotations

import os
from typing import Literal

Target = Literal["sandbox", "dev", "prod"]

DEV_HOST = "psql-knowledge-db-dev.postgres.database.azure.com"
PROD_HOST = "psql-knowledge-db-prod.postgres.database.azure.com"
KDB_DATABASE = "kdb"
SANDBOX_PREFIX = "sandbox_"


class TargetMismatchError(RuntimeError):
    """The PG* environment does not point at the requested target."""


def infer_target(host: str | None, database: str | None) -> Target | None:
    """Classify a (host, database) pair as one of the known KDB targets.

    Args:
        host: The value of PGHOST.
        database: The value of PGDATABASE.

    Returns:
        "sandbox", "dev" or "prod", or None when the pair matches none of them.
    """
    host = (host or "").strip().lower()
    database = (database or "").strip()
    if host == DEV_HOST and database.startswith(SANDBOX_PREFIX):
        return "sandbox"
    if host == DEV_HOST and database == KDB_DATABASE:
        return "dev"
    if host == PROD_HOST and database == KDB_DATABASE:
        return "prod"
    return None


def check_target(expected: Target, env: dict[str, str] | None = None) -> None:
    """Fail unless the PG* environment points at the expected target.

    Args:
        expected: The target the command was asked to use.
        env: Environment to read; defaults to os.environ.

    Raises:
        TargetMismatchError: If PGHOST/PGDATABASE point elsewhere or nowhere known.
    """
    env = os.environ if env is None else env
    host, database = env.get("PGHOST"), env.get("PGDATABASE")
    actual = infer_target(host, database)
    if actual != expected:
        raise TargetMismatchError(
            f"--target {expected} but PGHOST={host!r} PGDATABASE={database!r} "
            f"is {actual or 'not a known KDB target'}"
        )


def connect(expected: Target, app_name: str = "provider-kdb"):
    """Open a psycopg connection (autocommit off) after checking the target.

    Args:
        expected: The target the command was asked to use.
        app_name: application_name when PGAPPNAME is not set.

    Returns:
        An open psycopg.Connection.

    Raises:
        TargetMismatchError: If the environment points at another target.
    """
    import psycopg  # imported here so parse-only commands need no driver

    check_target(expected)
    kwargs = {}
    if not os.environ.get("PGAPPNAME"):
        kwargs["application_name"] = f"{app_name}:{os.environ.get('PGUSER', 'unknown')}"
    conn = psycopg.connect("", **kwargs)
    conn.autocommit = False
    return conn
