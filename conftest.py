"""Gemeinsame Testvorbereitung für Core und Agent.

Postgres-Integrationstests laufen nur mit TEST_DATABASE_URL. Die Testdatenbank wird hier einmal je Lauf angelegt,
damit die Reihenfolge der Testmodule keine Rolle spielt; die Demo-Datenbank bleibt unberührt.
"""

from __future__ import annotations

import os

import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo


def pytest_sessionstart(session) -> None:  # noqa: ARG001 – Pytest-Hook-Signatur
    url = os.environ.get("TEST_DATABASE_URL")
    if not url:
        return
    name = conninfo_to_dict(url)["dbname"]
    with psycopg.connect(make_conninfo(url, dbname="postgres"), autocommit=True) as conn:
        if not conn.execute("SELECT 1 FROM pg_database WHERE datname = %s", (name,)).fetchone():
            conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
