"""Reads routing inputs from the database and writes run results back."""
from __future__ import annotations

import sqlite3
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

from .allocator import CapacityLedger, PriorityAllocator
from .models import Demand, RoutingOption, RoutingResult

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DB = ROOT / "data" / "aro.db"
SCHEMA_SQL = ROOT / "db" / "schema.sql"
SEED_SQL = ROOT / "db" / "seed.sql"


def connect(db_path: Path | str = DEFAULT_DB) -> sqlite3.Connection:
    db_path = Path(db_path)
    if not db_path.exists():
        raise FileNotFoundError(f"{db_path} not found; run scripts/init_db.py first")
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def connect_or_create(db_path: Path | str = DEFAULT_DB) -> sqlite3.Connection:
    """Open the database, creating it with an empty schema if it does not exist."""
    db_path = Path(db_path)
    if not db_path.exists():
        db_path.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(db_path) as conn:
            conn.executescript(SCHEMA_SQL.read_text())
        conn.close()
    return connect(db_path)


def load_demands(conn: sqlite3.Connection) -> list[Demand]:
    return [Demand(r["demand_id"], r["demand_ref"] or f"D{r['demand_id']}", r["part_id"],
                   r["period_id"], r["quantity"], r["priority"])
            for r in conn.execute("SELECT * FROM demand")]


def load_routing(conn: sqlite3.Connection) -> list[RoutingOption]:
    return [RoutingOption(r["part_id"], r["site_id"], r["site_code"], r["period_id"],
                          r["priority"], bool(r["overload_flag"]),
                          r["component_site_id"], r["component_site_code"])
            for r in conn.execute("""
                SELECT rt.*, s.site_code, cs.site_code AS component_site_code
                FROM routing rt
                JOIN site s       ON s.site_id = rt.site_id
                LEFT JOIN site cs ON cs.site_id = rt.component_site_id""")]


def load_ledger(conn: sqlite3.Connection) -> CapacityLedger:
    capacity = {(r["resource_id"], r["period_id"]): r["capacity"]
                for r in conn.execute("SELECT * FROM resource_capacity")}
    consumption: dict[tuple[int, int, int], list[tuple[int, float]]] = defaultdict(list)
    for r in conn.execute("SELECT * FROM consumption"):
        consumption[(r["part_id"], r["site_id"], r["bom_level"])].append((r["resource_id"], r["qty_per_unit"]))
    return CapacityLedger(capacity, dict(consumption))


def load_period_codes(conn: sqlite3.Connection) -> dict[int, str]:
    return {r["period_id"]: r["period_code"] for r in conn.execute("SELECT * FROM time_period")}


def save_run(conn: sqlite3.Connection, result: RoutingResult, *, name: str | None,
             started_at: datetime) -> int:
    finished = datetime.now(timezone.utc).isoformat(timespec="seconds")
    with conn:
        run_id = conn.execute(
            "INSERT INTO routing_run (run_name, started_at, finished_at) VALUES (?, ?, ?)",
            (name, started_at.isoformat(timespec="seconds"), finished)).lastrowid
        conn.executemany(
            """INSERT INTO routing_allocation
                   (run_id, demand_id, part_id, site_id, bom_level, period_id, quantity,
                    routing_priority, overload_flag)
               VALUES (?,?,?,?,?,?,?,?,?)""",
            [(run_id, a.demand_id, a.part_id, a.site_id, a.bom_level, a.period_id, a.quantity,
              a.routing_priority, int(a.overload_flag)) for a in result.allocations])
        conn.executemany(
            "INSERT INTO routing_exception (run_id, demand_id, unrouted_qty, reason_code, details) "
            "VALUES (?,?,?,?,?)",
            [(run_id, e.demand_id, e.unrouted_qty, e.reason_code, e.details) for e in result.exceptions])
    return run_id


def run_routing(conn: sqlite3.Connection, name: str | None) -> tuple[int, RoutingResult]:
    """Allocate all demand with the current inputs and save it as a new run."""
    started = datetime.now(timezone.utc)
    allocator = PriorityAllocator(load_ledger(conn), load_period_codes(conn))
    result = allocator.run(load_demands(conn), load_routing(conn))
    return save_run(conn, result, name=name, started_at=started), result
