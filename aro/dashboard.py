"""Builds a self-contained HTML dashboard for a routing run."""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path

TEMPLATE = Path(__file__).resolve().parent / "templates" / "dashboard.html"


def latest_run_id(conn: sqlite3.Connection) -> int | None:
    return conn.execute("SELECT MAX(run_id) FROM routing_run").fetchone()[0]


def build_payload(conn: sqlite3.Connection, run_id: int) -> dict:
    def rows(sql: str, *args) -> list[dict]:
        return [dict(r) for r in conn.execute(sql, args)]

    run = conn.execute("SELECT * FROM routing_run WHERE run_id = ?", (run_id,)).fetchone()
    if run is None:
        raise ValueError(f"run {run_id} not found")

    return {
        "run": dict(run),
        "periods": rows("SELECT period_id AS id, period_code AS code, start_date, end_date "
                        "FROM time_period ORDER BY start_date"),
        "sites": rows("SELECT site_id AS id, site_code AS code, name FROM site ORDER BY site_code"),
        "resources": rows("SELECT resource_id AS id, site_id, resource_code AS code, name, capacity_uom AS uom "
                          "FROM resource ORDER BY resource_code"),
        "capacity": rows("SELECT resource_id, period_id, capacity FROM resource_capacity"),
        # One row per allocation x resource it loads.
        "loads": rows("""
            SELECT c.resource_id, a.period_id, p.part_number AS part, p.description AS part_name,
                   d.demand_ref, d.customer, d.priority AS demand_priority,
                   a.routing_priority, a.bom_level,
                   'p' || a.routing_priority || ' ' || s1.site_code
                       || COALESCE('+' || s2.site_code, '') AS route,
                   a.quantity AS qty, a.quantity * c.qty_per_unit AS load,
                   a.overload_flag AS overload
            FROM routing_allocation a
            JOIN consumption c ON c.part_id = a.part_id AND c.site_id = a.site_id AND c.bom_level = a.bom_level
            JOIN part p        ON p.part_id = a.part_id
            JOIN demand d      ON d.demand_id = a.demand_id
            JOIN routing rt    ON rt.part_id = a.part_id AND rt.period_id = a.period_id
                              AND rt.priority = a.routing_priority
            JOIN site s1       ON s1.site_id = rt.site_id
            LEFT JOIN site s2  ON s2.site_id = rt.component_site_id
            WHERE a.run_id = ?
            ORDER BY p.part_number, d.priority, d.demand_ref""", run_id),
        "totals": dict(conn.execute("""
            SELECT (SELECT SUM(quantity) FROM demand)                                              AS demand,
                   (SELECT COALESCE(SUM(quantity),0) FROM routing_allocation WHERE run_id = ? AND overload_flag = 0 AND bom_level = 1) AS normal,
                   (SELECT COALESCE(SUM(quantity),0) FROM routing_allocation WHERE run_id = ? AND overload_flag = 1 AND bom_level = 1) AS overload,
                   (SELECT COALESCE(SUM(unrouted_qty),0) FROM routing_exception WHERE run_id = ?)  AS unrouted""",
            (run_id, run_id, run_id)).fetchone()),
        "exceptions": rows("""
            SELECT d.demand_ref, p.part_number AS part, tp.period_code AS period, d.customer,
                   e.unrouted_qty AS qty, e.reason_code AS reason, e.details
            FROM routing_exception e
            JOIN demand d       ON d.demand_id = e.demand_id
            JOIN part p         ON p.part_id = d.part_id
            JOIN time_period tp ON tp.period_id = d.period_id
            WHERE e.run_id = ? ORDER BY d.priority, d.demand_ref""", run_id),
    }


def render(payload: dict) -> str:
    data = json.dumps(payload).replace("</", "<\\/")   # safe inside <script>
    return TEMPLATE.read_text().replace("/*__DATA__*/null", data)


def write_dashboard(conn: sqlite3.Connection, out: Path, run_id: int | None = None) -> Path:
    run_id = run_id or latest_run_id(conn)
    if run_id is None:
        raise ValueError("no routing runs yet; run `python3 -m aro run` first")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(render(build_payload(conn, run_id)))
    return out
