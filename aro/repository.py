"""Reads routing inputs from the database and writes run results back."""
from __future__ import annotations

import sqlite3
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

from .allocator import CapacityLedger
from .models import Demand, RoutingOption, RoutingResult

DEFAULT_DB = Path(__file__).resolve().parent.parent / "data" / "aro.db"


def connect(db_path: Path | str = DEFAULT_DB) -> sqlite3.Connection:
    db_path = Path(db_path)
    if not db_path.exists():
        raise FileNotFoundError(f"{db_path} not found; run scripts/init_db.py first")
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def load_demands(conn: sqlite3.Connection) -> list[Demand]:
    return [Demand(r["demand_id"], r["demand_ref"] or f"D{r['demand_id']}", r["part_id"],
                   r["period_id"], r["quantity"], r["priority"])
            for r in conn.execute("SELECT * FROM demand")]


def load_routing(conn: sqlite3.Connection) -> list[RoutingOption]:
    return [RoutingOption(r["part_id"], r["site_id"], r["site_code"], r["period_id"],
                          r["priority"], bool(r["overload_flag"]))
            for r in conn.execute("SELECT rt.*, s.site_code FROM routing rt JOIN site s USING (site_id)")]


def load_ledger(conn: sqlite3.Connection) -> CapacityLedger:
    capacity = {(r["resource_id"], r["period_id"]): r["capacity"]
                for r in conn.execute("SELECT * FROM resource_capacity")}
    consumption: dict[tuple[int, int], list[tuple[int, float]]] = defaultdict(list)
    for r in conn.execute("SELECT * FROM consumption"):
        consumption[(r["part_id"], r["site_id"])].append((r["resource_id"], r["qty_per_unit"]))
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
                   (run_id, demand_id, part_id, site_id, period_id, quantity, routing_priority, overload_flag)
               VALUES (?,?,?,?,?,?,?,?)""",
            [(run_id, a.demand_id, a.part_id, a.site_id, a.period_id, a.quantity,
              a.routing_priority, int(a.overload_flag)) for a in result.allocations])
        conn.executemany(
            "INSERT INTO routing_exception (run_id, demand_id, unrouted_qty, reason_code, details) "
            "VALUES (?,?,?,?,?)",
            [(run_id, e.demand_id, e.unrouted_qty, e.reason_code, e.details) for e in result.exceptions])
    return run_id
