"""
One-time migration: adds the Franchise Transfer tables -- Franchise (outlets),
FranchiseDish (what is supplied, with its food cost per kg), FranchiseShipment
(Morning / Evening ...), FranchiseInvoice and FranchiseInvoiceLine. The app also
creates them on first use, so running this is optional. Safe to re-run
(CREATE TABLE IF NOT EXISTS).

Usage:
    .venv/bin/python tools/migrate_add_franchise.py [path-to-db]
"""
from __future__ import annotations

import sqlite3
import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))

from app.services.franchise import SCHEMA  # noqa: E402


def migrate(db_path: Path) -> None:
    conn = sqlite3.connect(db_path)
    conn.executescript(SCHEMA)
    conn.commit()
    tables = [r[0] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name LIKE 'Franchise%' ORDER BY name")]
    conn.close()
    print(f"Migrated {db_path} -- tables: {', '.join(tables)}")


if __name__ == "__main__":
    target = Path(sys.argv[1]) if len(sys.argv) > 1 else BASE_DIR / "instance" / "dev.db"
    migrate(target)
