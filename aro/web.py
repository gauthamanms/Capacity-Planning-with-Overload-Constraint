"""Local web app: load input data from an Excel workbook, run routing, view the dashboard.

    python3 -m aro serve [--host 127.0.0.1] [--port 8000] [--open]

Routes
    GET  /                      upload page
    GET  /sample.xlsx           sample workbook (the data in db/seed.sql)
    GET  /export.xlsx           the data currently in the database
    GET  /dashboard[?run=N]     dashboard for a run (default: latest)
    GET  /api/status            row counts per input table and the latest run
    POST /api/import            body: the .xlsx file -> validation result; replaces data if valid
    POST /api/run               body: {"name": "..."} -> new run id and totals
Standard library only; one SQLite connection per request.
"""
from __future__ import annotations

import json
import sqlite3
import threading
import webbrowser
from contextlib import contextmanager
from dataclasses import asdict
from datetime import date
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from . import repository as repo
from .dashboard import build_payload, render
from .workbook import SHEETS, export_workbook, import_workbook, sample_workbook, table_counts

PAGE = Path(__file__).resolve().parent / "templates" / "upload.html"
XLSX_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
MAX_UPLOAD = 25 * 1024 * 1024

# Serialise writes (import / run) so two uploads can't interleave.
_write_lock = threading.Lock()


@contextmanager
def _open(db: Path):
    conn = repo.connect_or_create(db)
    try:
        yield conn
    finally:
        conn.close()


def _spec() -> list[dict]:
    return [{"name": s.name, "purpose": s.purpose,
             "columns": [{"name": c.name, "required": c.required, "help": c.help} for c in s.columns]}
            for s in SHEETS]


def status(conn: sqlite3.Connection) -> dict:
    run = conn.execute("SELECT * FROM routing_run ORDER BY run_id DESC LIMIT 1").fetchone()
    return {"counts": table_counts(conn), "latest_run": dict(run) if run else None}


def make_handler(db: Path) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        server_version = "ARO"
        verbose = False

        # -- helpers --------------------------------------------------------
        def _send(self, body: bytes, ctype: str, status: int = 200, filename: str | None = None) -> None:
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            if filename:
                self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
            self.end_headers()
            self.wfile.write(body)

        def _json(self, obj, status: int = 200) -> None:
            self._send(json.dumps(obj).encode(), "application/json", status)

        def _html(self, text: str, status: int = 200) -> None:
            self._send(text.encode(), "text/html; charset=utf-8", status)

        def _body(self) -> bytes | None:
            length = int(self.headers.get("Content-Length") or 0)
            if length > MAX_UPLOAD:
                self._json({"ok": False, "errors": [{"sheet": None, "row": None, "column": None,
                            "message": f"file is larger than {MAX_UPLOAD // 1024 // 1024} MB"}]},
                           HTTPStatus.REQUEST_ENTITY_TOO_LARGE)
                return None
            return self.rfile.read(length)

        def log_message(self, fmt, *args):  # quieter than the default
            if self.verbose:
                print(f"  {self.command} {self.path} -> {args[1] if len(args) > 1 else ''}", flush=True)

        # -- routes ---------------------------------------------------------
        def do_GET(self):
            url = urlparse(self.path)
            try:
                if url.path in ("/", "/index.html"):
                    data = json.dumps({"sheets": _spec()}).replace("</", "<\\/")
                    self._html(PAGE.read_text().replace("/*__SPEC__*/null", data))
                elif url.path == "/sample.xlsx":
                    self._send(sample_workbook(), XLSX_TYPE, filename="aro_sample_input.xlsx")
                elif url.path == "/export.xlsx":
                    with _open(db) as conn:
                        body = export_workbook(conn, "ARO input data (exported)")
                    self._send(body, XLSX_TYPE, filename=f"aro_input_{date.today().isoformat()}.xlsx")
                elif url.path == "/api/status":
                    with _open(db) as conn:
                        self._json(status(conn))
                elif url.path == "/dashboard":
                    run = parse_qs(url.query).get("run", [None])[0]
                    with _open(db) as conn:
                        run_id = int(run) if run else conn.execute(
                            "SELECT MAX(run_id) FROM routing_run").fetchone()[0]
                        if run_id is None:
                            self._html("<p>No routing runs yet. <a href='/'>Load data and run routing</a>.</p>",
                                       HTTPStatus.NOT_FOUND)
                            return
                        self._html(render(build_payload(conn, run_id)))
                elif url.path == "/favicon.ico":
                    self._send(b"", "image/x-icon", HTTPStatus.NO_CONTENT)
                else:
                    self._html("<p>Not found. <a href='/'>Home</a></p>", HTTPStatus.NOT_FOUND)
            except ValueError as e:
                self._html(f"<p>{e}. <a href='/'>Home</a></p>", HTTPStatus.NOT_FOUND)

        def do_POST(self):
            url = urlparse(self.path)
            body = self._body()
            if body is None:
                return
            if url.path == "/api/import":
                with _write_lock, _open(db) as conn:
                    result = import_workbook(conn, body)
                    out = result.to_dict()
                    out["status"] = status(conn)
                self._json(out, 200 if result.ok else HTTPStatus.UNPROCESSABLE_ENTITY)
            elif url.path == "/api/run":
                try:
                    name = (json.loads(body or b"{}").get("name") or "").strip() or None
                except (json.JSONDecodeError, AttributeError):
                    name = None
                with _write_lock, _open(db) as conn:
                    if not table_counts(conn)["demand"]:
                        self._json({"ok": False, "error": "there is no demand to route; import a workbook first"},
                                   HTTPStatus.CONFLICT)
                        return
                    run_id, result = repo.run_routing(conn, name)
                    totals = build_payload(conn, run_id)["totals"]
                self._json({"ok": True, "run_id": run_id, "totals": totals,
                            "exceptions": [asdict(e) for e in result.exceptions]})
            else:
                self._json({"ok": False, "error": "not found"}, HTTPStatus.NOT_FOUND)

    return Handler


def serve(db: Path, host: str = "127.0.0.1", port: int = 8000, open_browser: bool = False) -> None:
    repo.connect_or_create(db).close()
    handler = make_handler(Path(db))
    handler.verbose = True
    httpd = ThreadingHTTPServer((host, port), handler)
    url = f"http://{'localhost' if host in ('127.0.0.1', '0.0.0.0') else host}:{port}/"
    print(f"ARO web app on {url}  (database: {Path(db).resolve()})  Ctrl+C to stop")
    if open_browser:
        webbrowser.open(url)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nstopped")
    finally:
        httpd.server_close()
