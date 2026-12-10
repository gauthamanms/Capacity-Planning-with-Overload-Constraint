"""Command line entry point.

    python3 -m aro run [--name NAME] [--verbose] [--db PATH]
    python3 -m aro report [--run RUN_ID] [--db PATH]     (default: latest run)
    python3 -m aro dashboard [--run RUN_ID] [--out FILE] [--open]
    python3 -m aro serve [--host HOST] [--port PORT] [--open]   (web app: Excel upload, runs, dashboard)
"""
from __future__ import annotations

import argparse
import webbrowser
import sqlite3
from pathlib import Path

from . import repository as repo
from .dashboard import write_dashboard


def run(db: Path, name: str | None, verbose: bool) -> int:
    with repo.connect(db) as conn:
        run_id, result = repo.run_routing(conn, name)
        if verbose:
            print("Decision log")
            print("\n".join(result.log))
            print()
        report(conn, run_id)
    return run_id


def _table(rows: list[sqlite3.Row], cols: list[str]) -> None:
    if not rows:
        print("  (none)")
        return
    widths = [max(len(c), *(len(_fmt(r[c])) for r in rows)) for c in cols]
    print("  " + "  ".join(c.ljust(w) for c, w in zip(cols, widths)))
    print("  " + "  ".join("-" * w for w in widths))
    for r in rows:
        print("  " + "  ".join(_fmt(r[c]).ljust(w) for c, w in zip(cols, widths)))


def _fmt(v) -> str:
    if v is None:
        return ""
    if isinstance(v, float):
        return f"{v:,.2f}".rstrip("0").rstrip(".")
    return str(v)


def report(conn: sqlite3.Connection, run_id: int | None = None) -> None:
    if run_id is None:
        row = conn.execute("SELECT MAX(run_id) FROM routing_run").fetchone()
        if row[0] is None:
            print("No routing runs yet.")
            return
        run_id = row[0]
    run = conn.execute("SELECT * FROM routing_run WHERE run_id = ?", (run_id,)).fetchone()
    print(f"Run {run_id}  {run['run_name'] or ''}  finished {run['finished_at']}\n")

    print("Allocations")
    _table(conn.execute("""
        SELECT d.demand_ref AS demand, d.priority AS prio, p.part_number AS part, tp.period_code AS period,
               s.site_code AS site, a.bom_level AS level, a.routing_priority AS route_prio,
               a.quantity AS qty, d.quantity AS demand_qty,
               CASE a.overload_flag WHEN 1 THEN 'YES' ELSE '' END AS overload
        FROM routing_allocation a
        JOIN demand d       ON d.demand_id = a.demand_id
        JOIN part p         ON p.part_id = a.part_id
        JOIN site s         ON s.site_id = a.site_id
        JOIN time_period tp ON tp.period_id = a.period_id
        WHERE a.run_id = ?
        ORDER BY d.priority, d.period_id, d.demand_id, a.overload_flag, a.routing_priority, a.bom_level""",
        (run_id,)).fetchall(),
        ["demand", "prio", "part", "period", "route_prio", "site", "level", "qty", "demand_qty", "overload"])

    print("\nExceptions (unrouted demand)")
    _table(conn.execute("""
        SELECT d.demand_ref AS demand, p.part_number AS part, tp.period_code AS period,
               e.unrouted_qty AS qty, e.reason_code AS reason, e.details
        FROM routing_exception e
        JOIN demand d       ON d.demand_id = e.demand_id
        JOIN part p         ON p.part_id = d.part_id
        JOIN time_period tp ON tp.period_id = d.period_id
        WHERE e.run_id = ? ORDER BY d.priority, d.demand_id""", (run_id,)).fetchall(),
        ["demand", "part", "period", "qty", "reason", "details"])

    print("\nResource load")
    _table(conn.execute("""
        SELECT l.resource_code AS resource, tp.period_code AS period, l.capacity, l.used,
               ROUND(l.utilization * 100, 1) AS pct,
               CASE WHEN l.used > l.capacity + 1e-9 THEN 'OVERLOADED' ELSE '' END AS flag
        FROM v_resource_load l
        JOIN time_period tp ON tp.period_id = l.period_id
        WHERE l.run_id = ? ORDER BY l.resource_code, l.period_id""", (run_id,)).fetchall(),
        ["resource", "period", "capacity", "used", "pct", "flag"])


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(prog="aro", description="Route demand to sites by priority and capacity.")
    ap.add_argument("--db", type=Path, default=repo.DEFAULT_DB)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p_run = sub.add_parser("run", help="allocate open demand and save a routing run")
    p_run.add_argument("--name", help="label for the run")
    p_run.add_argument("-v", "--verbose", action="store_true", help="print the decision log")
    p_rep = sub.add_parser("report", help="print the results of a run")
    p_rep.add_argument("--run", type=int, help="run id (default: latest)")
    p_dash = sub.add_parser("dashboard", help="write an HTML dashboard for a run")
    p_dash.add_argument("--run", type=int, help="run id (default: latest)")
    p_dash.add_argument("--out", type=Path, default=repo.DEFAULT_DB.parent / "dashboard.html")
    p_dash.add_argument("--open", action="store_true", help="open it in the browser")
    p_srv = sub.add_parser("serve", help="web app: load data from Excel, run routing, view the dashboard")
    p_srv.add_argument("--host", default="127.0.0.1")
    p_srv.add_argument("--port", type=int, default=8000)
    p_srv.add_argument("--open", action="store_true", help="open it in the browser")
    args = ap.parse_args(argv)

    if args.cmd == "run":
        run(args.db, args.name, args.verbose)
    elif args.cmd == "serve":
        from .web import serve
        serve(args.db, args.host, args.port, open_browser=args.open)
    elif args.cmd == "report":
        with repo.connect(args.db) as conn:
            report(conn, args.run)
    else:
        with repo.connect(args.db) as conn:
            out = write_dashboard(conn, args.out, args.run).resolve()
        print(f"Dashboard written to {out}")
        if args.open:
            webbrowser.open(out.as_uri())
