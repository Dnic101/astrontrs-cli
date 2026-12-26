"""Shared pytest fixtures keeping all runtime DBs and blobs outside the synced repo."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Iterator

import pytest

from astrontrs.config import RuntimeConfig, load_config
from astrontrs.db import connect, init_db

REPO_ROOT = Path(__file__).resolve().parent.parent
FIXTURES_DIR = REPO_ROOT / "tests" / "fixtures"
HIPEP_PDF = FIXTURES_DIR / "hipep_20040139476.pdf"
HIPEP_REF_JSON = FIXTURES_DIR / "hipep_table1_reference.json"


@pytest.fixture()
def isolated_env(tmp_path: Path) -> Iterator[tuple[RuntimeConfig, sqlite3.Connection]]:
    """Provide an isolated RuntimeConfig and initialized SQLite connection in tmp_path."""
    cfg = load_config(tmp_path / "astrontrs_data")
    conn = connect(cfg.db_path)
    init_db(conn)
    try:
        yield cfg, conn
    finally:
        conn.close()
