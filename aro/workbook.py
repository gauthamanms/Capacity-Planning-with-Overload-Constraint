"""Excel workbook import/export of ARO's input tables.

One worksheet per input table, named after the table. Rows refer to each
other by code (site_code, part_number, period_code, resource_code), not by
database id, so the workbook can be edited by hand. Ids are assigned in row
order on import; row order of the demand sheet breaks ties between demand
lines of equal priority and period.

An import replaces every input table and clears earlier routing runs. It is
all or nothing: if any row has a problem nothing is written and every problem
is reported with its sheet, row and column.
"""
from __future__ import annotations

import sqlite3
from dataclasses import asdict, dataclass, field
from datetime import date

from . import repository as repo
from .xlsx import STYLE_TITLE, STYLE_WRAP, Sheet, Workbook, XlsxError, read_xlsx, write_xlsx


@dataclass(frozen=True)
class Column:
    name: str
    kind: str                    # code | text | num | int | flag | date
    required: bool = True
    help: str = ""
    check: str | None = None     # gt0 | ge0 | ge1
    default: object = None


@dataclass(frozen=True)
class SheetSpec:
    name: str
    purpose: str
    columns: tuple[Column, ...]
    export_sql: str


SHEETS: tuple[SheetSpec, ...] = (
    SheetSpec("site", "Manufacturing sites, contract manufacturers and 3PLs.", (
        Column("site_code", "code", help="Unique short code, e.g. ATL"),
        Column("name", "text", help="Display name"),
    ), "SELECT site_code, name FROM site ORDER BY site_id"),
    SheetSpec("part", "Parts (SKUs) that demand is placed on.", (
        Column("part_number", "code", help="Unique part number"),
        Column("description", "text", required=False),
    ), "SELECT part_number, description FROM part ORDER BY part_id"),
    SheetSpec("time_period", "Planning buckets. Demand is only loaded in its own period.", (
        Column("period_code", "code", help="Unique code, e.g. 2027-W01"),
        Column("start_date", "date", help="First day, inclusive"),
        Column("end_date", "date", help="Last day, inclusive"),
    ), "SELECT period_code, start_date, end_date FROM time_period ORDER BY period_id"),
    SheetSpec("resource", "Capacity-limited resources at a site (lines, docks, labour).", (
        Column("resource_code", "code", help="Unique code, e.g. ATL-L1"),
        Column("site_code", "code", help="Site the resource belongs to (site sheet)"),
        Column("name", "text"),
        Column("capacity_uom", "code", help="Unit of capacity, e.g. HOURS or UNITS"),
    ), """SELECT r.resource_code, s.site_code, r.name, r.capacity_uom
          FROM resource r JOIN site s USING (site_id) ORDER BY r.resource_id"""),
    SheetSpec("resource_capacity", "Capacity of each resource per period. No row means no capacity.", (
        Column("resource_code", "code", help="resource sheet"),
        Column("period_code", "code", help="time_period sheet"),
        Column("capacity", "num", check="ge0", help="In the resource's capacity_uom"),
    ), """SELECT r.resource_code, tp.period_code, rc.capacity
          FROM resource_capacity rc JOIN resource r USING (resource_id) JOIN time_period tp USING (period_id)
          ORDER BY rc.resource_id, rc.period_id"""),
    SheetSpec("consumption", "Resource used per unit of the demanded part at a site. bom_level 1 is making "
                             "the part; bom_level 2 is making its component at a route's component site, "
                             "still per unit of the demanded part. A part-site-level with no rows is not "
                             "capacity-constrained.", (
        Column("part_number", "code", help="part sheet: the demanded part, also for bom_level 2"),
        Column("site_code", "code", help="site sheet"),
        Column("bom_level", "int", required=False, default=1, check="level",
               help="1 = the part (default), 2 = its component"),
        Column("resource_code", "code", help="resource sheet; must belong to site_code"),
        Column("qty_per_unit", "num", check="gt0",
               help="e.g. 0.05 line-hours per unit; for bom_level 2 include the BOM quantity"),
    ), """SELECT p.part_number, s.site_code, c.bom_level, r.resource_code, c.qty_per_unit
          FROM consumption c JOIN part p USING (part_id) JOIN site s ON s.site_id = c.site_id
          JOIN resource r USING (resource_id)
          ORDER BY c.part_id, c.bom_level, c.site_id, c.resource_id"""),
    SheetSpec("routing", "Routes each part may run on in each period, in priority order. A route is the "
                         "site that makes the part and, for a 2-level BOM, the site that makes its "
                         "component (same period, no lead time). A route fits only what both sites can "
                         "make, and loads both. A part can't run without a row here.", (
        Column("part_number", "code", help="part sheet"),
        Column("period_code", "code", help="time_period sheet"),
        Column("priority", "int", check="ge1", help="1 = load first; unique per part and period"),
        Column("site_code", "code", help="site sheet: makes the part (BOM level 1)"),
        Column("component_site_code", "code", required=False,
               help="site sheet: makes the component (BOM level 2); blank = single level"),
        Column("overload_flag", "flag", required=False, default=0,
               help="1 = overload route (takes what no route can fit); at most one per part and period"),
    ), """SELECT p.part_number, tp.period_code, rt.priority, s.site_code, cs.site_code, rt.overload_flag
          FROM routing rt JOIN part p USING (part_id) JOIN site s ON s.site_id = rt.site_id
          LEFT JOIN site cs ON cs.site_id = rt.component_site_id JOIN time_period tp USING (period_id)
          ORDER BY rt.part_id, rt.period_id, rt.priority"""),
    SheetSpec("demand", "Demand lines to route. Lower priority number is allocated first.", (
        Column("demand_ref", "code", required=False, help="Order or forecast id; unique if given"),
        Column("part_number", "code", help="part sheet"),
        Column("period_code", "code", help="time_period sheet"),
        Column("quantity", "num", check="gt0", help="Rows with quantity 0 are left out on import"),
        Column("priority", "int", required=False, default=100, help="Lower = allocated first (default 100)"),
        Column("customer", "text", required=False, help="Informational"),
    ), """SELECT d.demand_ref, p.part_number, tp.period_code, d.quantity, d.priority, d.customer
          FROM demand d JOIN part p USING (part_id) JOIN time_period tp USING (period_id)
          ORDER BY d.demand_id"""),
)

INSTRUCTIONS_SHEET = "README"
INPUT_TABLES = [s.name for s in SHEETS]
_DELETE_ORDER = ["routing_exception", "routing_allocation", "routing_run",
                 "demand", "routing", "consumption", "resource_capacity", "resource",
                 "time_period", "part", "site"]


# ---------------------------------------------------------------------------
# Export
# ---------------------------------------------------------------------------

def _instructions(title: str) -> Sheet:
    rows: list[list] = [
        [title],
        ["One worksheet per ARO input table. Keep the sheet names and the header row; "
         "columns may be in any order. Rows refer to each other by code. "
         "Importing replaces all input data and clears earlier routing runs."],
        [],
        ["sheet", "column", "required", "type", "notes"],
    ]
    for spec in SHEETS:
        rows.append([spec.name, "", "", "", spec.purpose])
        for c in spec.columns:
            kind = {"code": "text", "flag": "0 / 1", "num": "number",
                    "int": "1 or 2" if c.check == "level" else "whole number",
                    "date": "date (yyyy-mm-dd)"}.get(c.kind, c.kind)
            rows.append(["", c.name, "yes" if c.required else "no", kind, c.help])
    styles = {(0, 0): STYLE_TITLE, (1, 0): STYLE_WRAP}
    styles.update({(3, c): 1 for c in range(5)})
    return Sheet(INSTRUCTIONS_SHEET, rows, header=False, widths=[20, 16, 10, 18, 80], styles=styles)


def export_workbook(conn: sqlite3.Connection, title: str = "ARO input data") -> bytes:
    """The input tables of `conn` as an .xlsx workbook."""
    sheets = [_instructions(title)]
    for spec in SHEETS:
        rows: list[list] = [[c.name for c in spec.columns]]
        for r in conn.execute(spec.export_sql):
            rows.append([date.fromisoformat(v) if c.kind == "date" and v else v
                         for c, v in zip(spec.columns, tuple(r))])
        sheets.append(Sheet(spec.name, rows))
    return write_xlsx(sheets)


def sample_workbook() -> bytes:
    """The sample data from db/seed.sql (the data the tests use) as a workbook."""
    conn = sqlite3.connect(":memory:")
    try:
        conn.executescript(repo.SCHEMA_SQL.read_text())
        conn.executescript(repo.SEED_SQL.read_text())
        return export_workbook(conn, "ARO sample input data (8 sites, 7 parts, 4 weekly periods, Jan 2027)")
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# Import
# ---------------------------------------------------------------------------

@dataclass
class Issue:
    sheet: str | None
    row: int | None
    column: str | None
    message: str


@dataclass
class ImportResult:
    ok: bool
    counts: dict[str, int] = field(default_factory=dict)
    errors: list[Issue] = field(default_factory=list)
    warnings: list[Issue] = field(default_factory=list)

    def to_dict(self) -> dict:
        return asdict(self)


class _Invalid(Exception):
    pass


def _norm(h) -> str:
    return str(h).strip().lower().replace(" ", "_") if h is not None else ""


def _is_blank(v) -> bool:
    return v is None or (isinstance(v, str) and not v.strip())


def _cell_at(vals: list, i: int | None):
    return vals[i] if i is not None and i < len(vals) else None


def _is_zero(v) -> bool:
    """A cell holding the number 0 (or text such as '0' or '0.00')."""
    if isinstance(v, bool) or _is_blank(v):
        return False
    try:
        return float(str(v).replace(",", "").strip()) == 0
    except ValueError:
        return False


def _convert(col: Column, v, wb: Workbook):
    if _is_blank(v):
        if col.required:
            raise _Invalid("is required")
        return col.default
    if col.kind in ("code", "text"):
        if isinstance(v, float) and v.is_integer():
            v = int(v)
        return str(v).strip()
    if col.kind == "date":
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            return wb.to_date(v).isoformat()
        try:
            return date.fromisoformat(str(v).strip()[:10]).isoformat()
        except ValueError:
            raise _Invalid(f"'{v}' is not a date; use yyyy-mm-dd") from None
    if col.kind == "flag":
        s = str(v).strip().lower()
        if s in ("1", "1.0", "true", "yes", "y", "x"):
            return 1
        if s in ("0", "0.0", "false", "no", "n"):
            return 0
        raise _Invalid(f"'{v}' must be 0 or 1")
    # num / int
    if isinstance(v, bool):
        raise _Invalid(f"'{v}' is not a number")
    try:
        num = float(str(v).replace(",", "").strip()) if isinstance(v, str) else float(v)
    except ValueError:
        raise _Invalid(f"'{v}' is not a number") from None
    if col.kind == "int":
        if not num.is_integer():
            raise _Invalid(f"{v} must be a whole number")
        num = int(num)
    if col.check == "gt0" and not num > 0:
        raise _Invalid(f"{v} must be greater than 0")
    if col.check == "ge0" and not num >= 0:
        raise _Invalid(f"{v} must be 0 or more")
    if col.check == "ge1" and not num >= 1:
        raise _Invalid(f"{v} must be 1 or more")
    if col.check == "level" and num not in (1, 2):
        raise _Invalid(f"{v} must be 1 (the part) or 2 (its component)")
    return num


def _col_letter(i: int) -> str:
    s, i = "", i + 1
    while i:
        i, r = divmod(i - 1, 26)
        s = chr(65 + r) + s
    return s


def parse_workbook(data: bytes) -> tuple[dict[str, list[tuple[int, dict]]], list[Issue], list[Issue]]:
    """Read and type-check every input sheet. Returns (rows by sheet, errors, warnings)."""
    errors: list[Issue] = []
    warnings: list[Issue] = []
    try:
        wb = read_xlsx(data)
    except XlsxError as e:
        return {}, [Issue(None, None, None, str(e))], []

    by_name = {n.strip().lower(): n for n in wb.sheets}
    known = {s.name for s in SHEETS} | {INSTRUCTIONS_SHEET.lower()}
    for n in wb.sheets:
        if n.strip().lower() not in known:
            warnings.append(Issue(n, None, None, "sheet is not an ARO input table and was ignored"))

    parsed: dict[str, list[tuple[int, dict]]] = {}
    for spec in SHEETS:
        actual = by_name.get(spec.name)
        if actual is None:
            errors.append(Issue(spec.name, None, None, f"worksheet '{spec.name}' is missing"))
            continue
        rows = [(n, vals) for n, vals in wb.sheets[actual] if not all(_is_blank(v) for v in vals)]
        if not rows:
            errors.append(Issue(spec.name, None, None, "worksheet is empty; it needs a header row"))
            continue
        header_row, header = rows[0]
        positions: dict[str, int] = {}
        for i, h in enumerate(header):
            key = _norm(h)
            if not key:
                continue
            if key in positions:
                errors.append(Issue(spec.name, header_row, key, "column appears twice"))
            positions[key] = i
        wanted = {c.name for c in spec.columns}
        for key in positions.keys() - wanted:
            warnings.append(Issue(spec.name, header_row, key, "unknown column was ignored"))
        missing = [c.name for c in spec.columns if c.required and c.name not in positions]
        for name in missing:
            errors.append(Issue(spec.name, header_row, name, "required column is missing from the header row"))
        if missing:
            continue

        out = []
        skipped: list[int] = []
        for row_no, vals in rows[1:]:
            if spec.name == "demand" and _is_zero(_cell_at(vals, positions.get("quantity"))):
                skipped.append(row_no)     # zero-quantity demand is dropped, not an error
                continue
            rec, bad = {}, False
            for c in spec.columns:
                i = positions.get(c.name)
                raw = _cell_at(vals, i)
                try:
                    rec[c.name] = _convert(c, raw, wb)
                except _Invalid as e:
                    where = f"{c.name} ({_col_letter(i)})" if i is not None else c.name
                    errors.append(Issue(spec.name, row_no, where, str(e)))
                    bad = True
            if not bad:
                out.append((row_no, rec))
        parsed[spec.name] = out
        if skipped:
            rows_txt = ", ".join(map(str, skipped[:20])) + (" …" if len(skipped) > 20 else "")
            warnings.append(Issue(spec.name, None, "quantity",
                                  f"{len(skipped)} row(s) with quantity 0 were left out (rows {rows_txt})"))
    return parsed, errors, warnings


def _resolve(parsed: dict[str, list[tuple[int, dict]]], errors: list[Issue],
             warnings: list[Issue]) -> dict[str, list[tuple]]:
    """Check keys and references; return database rows (with ids) per table."""
    def err(sheet, row, col, msg):
        errors.append(Issue(sheet, row, col, msg))

    def keyed(sheet: str, key: str) -> dict[str, int]:
        ids: dict[str, int] = {}
        for row_no, r in parsed.get(sheet, []):
            if r[key] in ids:
                err(sheet, row_no, key, f"'{r[key]}' appears more than once")
            else:
                ids[r[key]] = len(ids) + 1
        return ids

    def ref(ids: dict[str, int], target: str, sheet: str, row_no: int, col: str, value: str) -> int | None:
        if value not in ids:
            err(sheet, row_no, col, f"'{value}' is not on the {target} sheet")
            return None
        return ids[value]

    sites, parts, periods = keyed("site", "site_code"), keyed("part", "part_number"), keyed("time_period", "period_code")
    out: dict[str, list[tuple]] = {t: [] for t in INPUT_TABLES}

    def unique_rows(sheet, ids, key, build):
        """First row for each key (duplicates were reported by keyed())."""
        done = set()
        for row_no, r in parsed.get(sheet, []):
            if r[key] not in done:
                done.add(r[key])
                out[sheet].append(build(ids[r[key]], row_no, r))

    unique_rows("site", sites, "site_code", lambda i, n, r: (i, r["site_code"], r["name"]))
    unique_rows("part", parts, "part_number", lambda i, n, r: (i, r["part_number"], r["description"]))

    def period_row(i, n, r):
        if r["end_date"] < r["start_date"]:
            err("time_period", n, "end_date", "end_date is before start_date")
        return i, r["period_code"], r["start_date"], r["end_date"]
    unique_rows("time_period", periods, "period_code", period_row)

    resources: dict[str, int] = {}
    resource_site: dict[int, int] = {}
    for row_no, r in parsed.get("resource", []):
        if r["resource_code"] in resources:
            err("resource", row_no, "resource_code", f"'{r['resource_code']}' appears more than once")
            continue
        site_id = ref(sites, "site", "resource", row_no, "site_code", r["site_code"])
        rid = resources[r["resource_code"]] = len(resources) + 1
        resource_site[rid] = site_id
        out["resource"].append((rid, site_id, r["resource_code"], r["name"], r["capacity_uom"]))

    seen_keys: dict[str, set] = {}

    def unique_key(sheet, row_no, key, label):
        seen = seen_keys.setdefault(sheet, set())
        if key in seen:
            err(sheet, row_no, None, f"duplicate row for {label}")
            return False
        seen.add(key)
        return True

    for row_no, r in parsed.get("resource_capacity", []):
        rid = ref(resources, "resource", "resource_capacity", row_no, "resource_code", r["resource_code"])
        pid = ref(periods, "time_period", "resource_capacity", row_no, "period_code", r["period_code"])
        if rid and pid and unique_key("resource_capacity", row_no, (rid, pid),
                                      f"{r['resource_code']} in {r['period_code']}"):
            out["resource_capacity"].append((rid, pid, r["capacity"]))

    for row_no, r in parsed.get("consumption", []):
        part_id = ref(parts, "part", "consumption", row_no, "part_number", r["part_number"])
        site_id = ref(sites, "site", "consumption", row_no, "site_code", r["site_code"])
        rid = ref(resources, "resource", "consumption", row_no, "resource_code", r["resource_code"])
        if rid and site_id and resource_site.get(rid) and resource_site[rid] != site_id:
            err("consumption", row_no, "resource_code",
                f"resource '{r['resource_code']}' is not at site '{r['site_code']}'")
            continue
        if part_id and site_id and rid and unique_key(
                "consumption", row_no, (part_id, site_id, r["bom_level"], rid),
                f"{r['part_number']} level {r['bom_level']} at {r['site_code']} on {r['resource_code']}"):
            out["consumption"].append((part_id, site_id, r["bom_level"], rid, r["qty_per_unit"]))
    consumed = {(c[0], c[1], c[2]) for c in out["consumption"]}

    prio_seen: dict[tuple, int] = {}
    overload_seen: dict[tuple, int] = {}
    unconstrained_legs: dict[tuple, list[int]] = {}
    for row_no, r in parsed.get("routing", []):
        part_id = ref(parts, "part", "routing", row_no, "part_number", r["part_number"])
        site_id = ref(sites, "site", "routing", row_no, "site_code", r["site_code"])
        pid = ref(periods, "time_period", "routing", row_no, "period_code", r["period_code"])
        comp = r["component_site_code"]
        comp_id = ref(sites, "site", "routing", row_no, "component_site_code", comp) if comp else None
        if not (part_id and site_id and pid) or (comp and not comp_id):
            continue
        route = r["site_code"] + (f"+{comp}" if comp else "")
        if not unique_key("routing", row_no, (part_id, pid, site_id, comp_id),
                          f"{r['part_number']} on route {route} in {r['period_code']}"):
            continue
        pp = (part_id, pid)
        if (pp, r["priority"]) in prio_seen:
            err("routing", row_no, "priority",
                f"priority {r['priority']} is already used for {r['part_number']} in {r['period_code']} "
                f"(row {prio_seen[(pp, r['priority'])]})")
            continue
        prio_seen[(pp, r["priority"])] = row_no
        if r["overload_flag"]:
            if pp in overload_seen:
                err("routing", row_no, "overload_flag",
                    f"{r['part_number']} in {r['period_code']} already has an overload route "
                    f"(row {overload_seen[pp]}); only one is allowed")
                continue
            overload_seen[pp] = row_no
        out["routing"].append((part_id, pid, r["priority"], site_id, comp_id, r["overload_flag"]))
        if comp_id and (part_id, comp_id, 2) not in consumed:
            unconstrained_legs.setdefault((r["part_number"], comp), []).append(row_no)

    for (part_no, comp), row_nos in unconstrained_legs.items():
        warnings.append(Issue("routing", row_nos[0], "component_site_code",
                              f"{part_no} has no bom_level 2 consumption at {comp}, so the component "
                              f"leg does not limit the route (rows {', '.join(map(str, row_nos[:10]))}"
                              f"{' …' if len(row_nos) > 10 else ''})"))

    refs: dict[str, int] = {}
    for row_no, r in parsed.get("demand", []):
        part_id = ref(parts, "part", "demand", row_no, "part_number", r["part_number"])
        pid = ref(periods, "time_period", "demand", row_no, "period_code", r["period_code"])
        if r["demand_ref"]:
            if r["demand_ref"] in refs:
                err("demand", row_no, "demand_ref",
                    f"'{r['demand_ref']}' appears more than once (row {refs[r['demand_ref']]})")
                continue
            refs[r["demand_ref"]] = row_no
        if part_id and pid:
            out["demand"].append((len(out["demand"]) + 1, r["demand_ref"], part_id, pid,
                                  r["quantity"], r["priority"], r["customer"]))
    return out


_INSERT = {
    "site": "INSERT INTO site (site_id, site_code, name) VALUES (?,?,?)",
    "part": "INSERT INTO part (part_id, part_number, description) VALUES (?,?,?)",
    "time_period": "INSERT INTO time_period (period_id, period_code, start_date, end_date) VALUES (?,?,?,?)",
    "resource": "INSERT INTO resource (resource_id, site_id, resource_code, name, capacity_uom) VALUES (?,?,?,?,?)",
    "resource_capacity": "INSERT INTO resource_capacity (resource_id, period_id, capacity) VALUES (?,?,?)",
    "consumption": "INSERT INTO consumption (part_id, site_id, bom_level, resource_id, qty_per_unit) "
                   "VALUES (?,?,?,?,?)",
    "routing": "INSERT INTO routing (part_id, period_id, priority, site_id, component_site_id, overload_flag) "
               "VALUES (?,?,?,?,?,?)",
    "demand": "INSERT INTO demand (demand_id, demand_ref, part_id, period_id, quantity, priority, customer) "
              "VALUES (?,?,?,?,?,?,?)",
}


def import_workbook(conn: sqlite3.Connection, data: bytes) -> ImportResult:
    """Validate the workbook and, only if it has no errors, replace all input data with it."""
    parsed, errors, warnings = parse_workbook(data)
    if errors:
        return ImportResult(False, errors=errors, warnings=warnings)
    rows = _resolve(parsed, errors, warnings)
    if errors:
        return ImportResult(False, errors=errors, warnings=warnings)
    try:
        with conn:
            for t in _DELETE_ORDER:
                conn.execute(f"DELETE FROM {t}")
            for t in INPUT_TABLES:
                conn.executemany(_INSERT[t], rows[t])
            problems = conn.execute("PRAGMA foreign_key_check").fetchall()
            if problems:
                raise sqlite3.IntegrityError(f"foreign key violations: {problems}")
    except sqlite3.Error as e:
        return ImportResult(False, errors=[Issue(None, None, None, f"database rejected the data: {e}")],
                            warnings=warnings)
    return ImportResult(True, counts={t: len(rows[t]) for t in INPUT_TABLES}, warnings=warnings)


def table_counts(conn: sqlite3.Connection) -> dict[str, int]:
    return {t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in INPUT_TABLES}
