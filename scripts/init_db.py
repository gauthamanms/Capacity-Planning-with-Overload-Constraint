#!/usr/bin/env python3
"""Create (or recreate) the ARO SQLite database from db/schema.sql and db/seed.sql.

Usage:
    python3 scripts/init_db.py              # schema + sample data -> data/aro.db
    python3 scripts/init_db.py --no-seed    # schema only
    python3 scripts/init_db.py --db path/to/other.db
"""
import argparse
import sqlite3
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCHEMA = ROOT / "db" / "schema.sql"
SEED = ROOT / "db" / "seed.sql"
DEFAULT_DB = ROOT / "data" / "aro.db"


def connect(db_path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path)
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_db(db_path: Path, seed: bool = True) -> None:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    if db_path.exists():
        db_path.unlink()
    with connect(db_path) as conn:
        conn.executescript(SCHEMA.read_text())
        if seed:
            conn.executescript(SEED.read_text())
        problems = conn.execute("PRAGMA foreign_key_check").fetchall()
        if problems:
            raise RuntimeError(f"Foreign key violations: {problems}")


def summary(db_path: Path) -> None:
    with connect(db_path) as conn:
        tables = [r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
        print(f"Database: {db_path}")
        for t in tables:
            n = conn.execute(f'SELECT COUNT(*) FROM "{t}"').fetchone()[0]
            print(f"  {t:<32}{n:>6}")
        orphans = conn.execute(
            "SELECT demand_ref FROM v_demand_without_routing ORDER BY demand_id").fetchall()
        print(f"\n  demand with no routing: {[o[0] for o in orphans] or 'none'}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--db", type=Path, default=DEFAULT_DB)
    ap.add_argument("--no-seed", action="store_true")
    args = ap.parse_args()
    init_db(args.db, seed=not args.no_seed)
    summary(args.db)
