import json
import sqlite3
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

from aro import repository as repo  # noqa: E402
from aro.web import make_handler  # noqa: E402
from aro.workbook import INPUT_TABLES, import_workbook, sample_workbook  # noqa: E402
from aro.xlsx import Sheet, read_xlsx, write_xlsx  # noqa: E402
from init_db import init_db  # noqa: E402

ALLOC_SQL = """SELECT demand_id, site_id, period_id, quantity, routing_priority, overload_flag
               FROM routing_allocation WHERE run_id = ? ORDER BY 1, 2, 3, 6"""


def edited_sample(**changes) -> bytes:
    """The sample workbook with cells replaced: changes = {sheet: {(row, col): value}} (0-based, header = row 0)."""
    wb = read_xlsx(sample_workbook())
    sheets = []
    for name, rows in wb.sheets.items():
        data = [list(vals) for _, vals in rows]
        for (r, c), v in changes.get(name, {}).items():
            while len(data) <= r:
                data.append([])
            data[r] += [None] * (c + 1 - len(data[r]))
            data[r][c] = v
        if changes.get("drop") != name:
            sheets.append(Sheet(name, data))
    return write_xlsx(sheets)


class WorkbookTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = repo.connect_or_create(Path(self.tmp.name) / "aro.db")

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def test_sample_imports_exactly_the_seed_data(self):
        res = import_workbook(self.conn, sample_workbook())
        self.assertTrue(res.ok, res.errors)
        init_db(Path(self.tmp.name) / "seed.db")
        seed = sqlite3.connect(Path(self.tmp.name) / "seed.db")
        for t in INPUT_TABLES:
            q = f"SELECT * FROM {t} ORDER BY 1, 2, 3"
            self.assertEqual([tuple(r) for r in self.conn.execute(q)], seed.execute(q).fetchall(), t)
        seed.close()

    def test_sample_run_matches_seed_run(self):
        import_workbook(self.conn, sample_workbook())
        run_id, _ = repo.run_routing(self.conn, "xlsx")
        init_db(Path(self.tmp.name) / "seed.db")
        seed = repo.connect(Path(self.tmp.name) / "seed.db")
        seed_run, _ = repo.run_routing(seed, "seed")
        self.assertEqual([tuple(r) for r in self.conn.execute(ALLOC_SQL, (run_id,))],
                         [tuple(r) for r in seed.execute(ALLOC_SQL, (seed_run,))])
        seed.close()

    def test_errors_are_reported_and_nothing_is_written(self):
        import_workbook(self.conn, sample_workbook())
        before = {t: self.conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in INPUT_TABLES}
        res = import_workbook(self.conn, edited_sample(
            time_period={(1, 2): "2026-01-01"},               # end before start
            consumption={(1, 3): "DAL-L1"},                   # resource at another site
            routing={(2, 5): 1},                              # 2nd overload site for SKU-100 W01 (row 6 has one)
            demand={(4, 1): "SKU-999"}))                      # unknown part
        self.assertFalse(res.ok)
        got = {(e.sheet, e.row) for e in res.errors}
        self.assertEqual(got, {("time_period", 2), ("consumption", 2), ("routing", 6), ("demand", 5)})
        after = {t: self.conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in INPUT_TABLES}
        self.assertEqual(before, after)

    def test_type_errors_and_missing_sheet(self):
        res = import_workbook(self.conn, edited_sample(demand={(2, 3): "lots"}, drop="site"))
        self.assertEqual({(e.sheet, e.row, e.message) for e in res.errors},
                         {("site", None, "worksheet 'site' is missing"),
                          ("demand", 3, "'lots' is not a number")})

    def test_zero_quantity_demand_is_dropped_without_error(self):
        # demand rows 3 and 6 (SO-10002, SO-10005) get quantity 0; row 6 also has an unknown part
        res = import_workbook(self.conn, edited_sample(demand={(2, 3): 0, (5, 3): "0", (5, 1): "SKU-999"}))
        self.assertTrue(res.ok, res.errors)
        self.assertEqual(res.counts["demand"], 19)
        refs = {r[0] for r in self.conn.execute("SELECT demand_ref FROM demand")}
        self.assertFalse(refs & {"SO-10002", "SO-10005"})
        self.assertEqual([(w.sheet, w.column) for w in res.warnings], [("demand", "quantity")])
        self.assertIn("rows 3, 6", res.warnings[0].message)

    def test_negative_or_blank_quantity_is_still_an_error(self):
        res = import_workbook(self.conn, edited_sample(demand={(2, 3): -5, (3, 3): None}))
        self.assertEqual({(e.row, e.message) for e in res.errors},
                         {(3, "-5 must be greater than 0"), (4, "is required")})

    def test_two_level_route_checks(self):
        wb = read_xlsx(sample_workbook())
        routing = [vals for _, vals in wb.sheets["routing"]]
        r700 = next(i for i, v in enumerate(routing) if v[0] == "SKU-700")   # p1 PEN+SJC, W01
        consumption = [vals for _, vals in wb.sheets["consumption"]]
        c_sjc = next(i for i, v in enumerate(consumption) if v[3] == "SJC-FAB")
        res = import_workbook(self.conn, edited_sample(
            routing={(r700, 4): "XXX"},                      # unknown component site
            consumption={(c_sjc, 2): 3}))                    # bom_level must be 1 or 2
        self.assertEqual({(e.sheet, e.row, e.message) for e in res.errors},
                         {("consumption", c_sjc + 1, "3 must be 1 (the part) or 2 (its component)")})
        res = import_workbook(self.conn, edited_sample(routing={(r700, 4): "XXX"}))
        self.assertEqual({(e.sheet, e.row, e.message) for e in res.errors},
                         {("routing", r700 + 1, "'XXX' is not on the site sheet")})

    def test_component_leg_without_level2_consumption_warns(self):
        wb = read_xlsx(sample_workbook())
        consumption = [vals for _, vals in wb.sheets["consumption"]]
        c_tpe = next(i for i, v in enumerate(consumption) if v[3] == "TPE-FAB")
        res = import_workbook(self.conn, edited_sample(consumption={(c_tpe, 2): 1}))   # TPE die as level 1
        self.assertTrue(res.ok, res.errors)
        self.assertEqual([(w.sheet, w.column) for w in res.warnings], [("routing", "component_site_code")])
        self.assertIn("SKU-700 has no bom_level 2 consumption at TPE", res.warnings[0].message)

    def test_not_an_xlsx(self):
        res = import_workbook(self.conn, b"a,b,c\n1,2,3\n")
        self.assertFalse(res.ok)
        self.assertIn("not an .xlsx", res.errors[0].message)


class WebTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(Path(cls.tmp.name) / "web.db"))
        cls.base = f"http://127.0.0.1:{cls.httpd.server_address[1]}"
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()
        cls.tmp.cleanup()

    def call(self, path, body=None):
        req = urllib.request.Request(self.base + path, data=body, method="POST" if body is not None else "GET")
        try:
            with urllib.request.urlopen(req) as r:
                return r.status, r.read()
        except urllib.error.HTTPError as e:
            return e.code, e.read()

    def test_upload_run_and_dashboard(self):
        status, page = self.call("/")
        self.assertEqual(status, 200)
        self.assertNotIn(b"/*__SPEC__*/", page)
        status, sample = self.call("/sample.xlsx")
        self.assertEqual(status, 200)
        status, body = self.call("/api/import", b"junk")
        self.assertEqual(status, 422)
        status, body = self.call("/api/import", sample)
        self.assertEqual((status, json.loads(body)["counts"]["demand"]), (200, 21))
        status, body = self.call("/api/run", json.dumps({"name": "web"}).encode())
        res = json.loads(body)
        self.assertEqual((res["totals"]["overload"], res["totals"]["unrouted"]), (405, 50))
        status, html = self.call(f"/dashboard?run={res['run_id']}")
        self.assertEqual(status, 200)
        self.assertIn(b"SO-10019", html)
        status, exported = self.call("/export.xlsx")
        self.assertEqual(read_xlsx(exported).sheets["demand"], read_xlsx(sample).sheets["demand"])


if __name__ == "__main__":
    unittest.main()
