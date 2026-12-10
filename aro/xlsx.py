"""Minimal .xlsx reader and writer (standard library only).

Covers what ARO's input workbook needs: several worksheets of plain values
(text, numbers, dates, booleans). No formulas are evaluated: a formula cell
is read as the value Excel last cached for it.
"""
from __future__ import annotations

import io
import posixpath
import re
import zipfile
from datetime import date, datetime, timedelta
from xml.etree import ElementTree as ET
from xml.sax.saxutils import escape

NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
REL_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
PKG_REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"
_M = f"{{{NS}}}"


class XlsxError(ValueError):
    """The file is not a readable .xlsx workbook."""


# ---------------------------------------------------------------------------
# Reading
# ---------------------------------------------------------------------------

def _col_index(ref: str) -> int:
    """'A1' -> 0, 'AB12' -> 27."""
    n = 0
    for ch in ref:
        if not ch.isalpha():
            break
        n = n * 26 + (ord(ch.upper()) - 64)
    return n - 1


def _text(el: ET.Element | None) -> str:
    """Concatenated text of <t> runs, skipping phonetic (<rPh>) runs."""
    if el is None:
        return ""
    parts = []
    for child in el:
        if child.tag == _M + "t":
            parts.append(child.text or "")
        elif child.tag == _M + "r":
            parts.append("".join(t.text or "" for t in child.iter(_M + "t")))
    return "".join(parts)


class Workbook:
    """A workbook read into memory: sheet name -> list of (row number, values)."""

    def __init__(self, sheets: dict[str, list[tuple[int, list]]], date1904: bool):
        self.sheets = sheets
        self.date1904 = date1904

    def to_date(self, value) -> date:
        """Convert an Excel date serial number to a date."""
        base = date(1904, 1, 1) if self.date1904 else date(1899, 12, 30)
        return base + timedelta(days=int(value))


def read_xlsx(data: bytes) -> Workbook:
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as e:
        raise XlsxError("not an .xlsx file (it is not a zip archive). "
                        "Save the workbook as Excel Workbook (.xlsx), not .xls or .csv.") from e
    with zf:
        names = set(zf.namelist())
        if "xl/workbook.xml" not in names:
            raise XlsxError("not an .xlsx workbook (xl/workbook.xml is missing)")
        try:
            wb = ET.fromstring(zf.read("xl/workbook.xml"))
            rels = ET.fromstring(zf.read("xl/_rels/workbook.xml.rels"))
            shared = []
            if "xl/sharedStrings.xml" in names:
                shared = [_text(si) for si in ET.fromstring(zf.read("xl/sharedStrings.xml"))
                          .iter(_M + "si")]
        except (KeyError, ET.ParseError) as e:
            raise XlsxError(f"the workbook structure could not be read ({e})") from e

        pr = wb.find(_M + "workbookPr")
        date1904 = pr is not None and pr.get("date1904") in ("1", "true")
        targets = {r.get("Id"): r.get("Target") for r in rels}

        sheets: dict[str, list[tuple[int, list]]] = {}
        for sh in wb.iter(_M + "sheet"):
            target = targets.get(sh.get(f"{{{REL_NS}}}id"), "")
            path = target.lstrip("/") if target.startswith("/") else posixpath.normpath("xl/" + target)
            if path not in names:
                continue
            try:
                sheets[sh.get("name")] = _read_sheet(zf.read(path), shared)
            except ET.ParseError as e:
                raise XlsxError(f"worksheet '{sh.get('name')}' could not be read ({e})") from e
        return Workbook(sheets, date1904)


def _read_sheet(xml: bytes, shared: list[str]) -> list[tuple[int, list]]:
    rows = []
    for row_no, row in enumerate(ET.fromstring(xml).iter(_M + "row"), start=1):
        row_no = int(row.get("r", row_no))
        values: list = []
        for i, c in enumerate(row.iter(_M + "c")):
            col = _col_index(c.get("r")) if c.get("r") else i
            t = c.get("t", "n")
            v = c.find(_M + "v")
            raw = v.text if v is not None else None
            if t == "s":
                val = shared[int(raw)] if raw is not None else None
            elif t == "inlineStr":
                val = _text(c.find(_M + "is"))
            elif t in ("str", "e"):
                val = raw
            elif t == "b":
                val = raw == "1"
            elif raw is None or raw == "":
                val = None
            else:
                num = float(raw)
                val = int(num) if num.is_integer() else num
            while len(values) <= col:
                values.append(None)
            values[col] = val
        rows.append((row_no, values))
    return rows


# ---------------------------------------------------------------------------
# Writing
# ---------------------------------------------------------------------------

_STYLES = f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<styleSheet xmlns="{NS}">
<numFmts count="1"><numFmt numFmtId="164" formatCode="yyyy-mm-dd"/></numFmts>
<fonts count="3">
<font><sz val="11"/><name val="Calibri"/><family val="2"/></font>
<font><b/><sz val="11"/><color rgb="FFFFFFFF"/><name val="Calibri"/><family val="2"/></font>
<font><b/><sz val="14"/><name val="Calibri"/><family val="2"/></font>
</fonts>
<fills count="3">
<fill><patternFill patternType="none"/></fill>
<fill><patternFill patternType="gray125"/></fill>
<fill><patternFill patternType="solid"><fgColor rgb="FF2370CD"/><bgColor indexed="64"/></patternFill></fill>
</fills>
<borders count="1"><border><left/><right/><top/><bottom/><diagonal/></border></borders>
<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>
<cellXfs count="5">
<xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>
<xf numFmtId="0" fontId="1" fillId="2" borderId="0" xfId="0" applyFont="1" applyFill="1"/>
<xf numFmtId="164" fontId="0" fillId="0" borderId="0" xfId="0" applyNumberFormat="1"/>
<xf numFmtId="0" fontId="2" fillId="0" borderId="0" xfId="0" applyFont="1"/>
<xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0" applyAlignment="1"><alignment wrapText="1" vertical="top"/></xf>
</cellXfs>
<cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles>
</styleSheet>"""

STYLE_HEADER, STYLE_DATE, STYLE_TITLE, STYLE_WRAP = 1, 2, 3, 4
_BAD_XML = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f]")


def _col_letter(i: int) -> str:
    s = ""
    i += 1
    while i:
        i, r = divmod(i - 1, 26)
        s = chr(65 + r) + s
    return s


def _cell(ref: str, value, style: int = 0) -> str:
    s = f' s="{style}"' if style else ""
    if value is None or value == "":
        return f'<c r="{ref}"{s}/>' if style else ""
    if isinstance(value, bool):
        return f'<c r="{ref}" t="b"{s}><v>{int(value)}</v></c>'
    if isinstance(value, (date, datetime)):
        d = value.date() if isinstance(value, datetime) else value
        return f'<c r="{ref}" s="{style or STYLE_DATE}"><v>{(d - date(1899, 12, 30)).days}</v></c>'
    if isinstance(value, (int, float)):
        num = int(value) if float(value).is_integer() else value
        return f'<c r="{ref}"{s}><v>{num!r}</v></c>'
    text = escape(_BAD_XML.sub("", str(value)))
    return f'<c r="{ref}" t="inlineStr"{s}><is><t xml:space="preserve">{text}</t></is></c>'


def _sheet_xml(rows: list[list], widths: list[float], header: bool, styles: dict[tuple[int, int], int]) -> str:
    out = [f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n<worksheet xmlns="{NS}">']
    if header:
        out.append('<sheetViews><sheetView workbookViewId="0"><pane ySplit="1" topLeftCell="A2" '
                   'activePane="bottomLeft" state="frozen"/></sheetView></sheetViews>')
    if widths:
        out.append("<cols>" + "".join(f'<col min="{i + 1}" max="{i + 1}" width="{w}" customWidth="1"/>'
                                      for i, w in enumerate(widths)) + "</cols>")
    out.append("<sheetData>")
    for r, row in enumerate(rows):
        cells = "".join(_cell(f"{_col_letter(c)}{r + 1}", v,
                              STYLE_HEADER if header and r == 0 else styles.get((r, c), 0))
                        for c, v in enumerate(row))
        out.append(f'<row r="{r + 1}">{cells}</row>')
    out.append("</sheetData></worksheet>")
    return "".join(out)


class Sheet:
    def __init__(self, name: str, rows: list[list], *, header: bool = True,
                 widths: list[float] | None = None, styles: dict[tuple[int, int], int] | None = None):
        self.name, self.rows, self.header = name, rows, header
        self.styles = styles or {}
        if widths is None:
            ncols = max((len(r) for r in rows), default=0)
            widths = [min(60, max(10, *(len(_display(r[c])) + 2 for r in rows if c < len(r))))
                      for c in range(ncols)]
        self.widths = widths


def _display(v) -> str:
    if isinstance(v, (date, datetime)):
        return "yyyy-mm-dd"
    return "" if v is None else str(v)


def write_xlsx(sheets: list[Sheet]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml",
                   '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
                   '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
                   '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
                   '<Default Extension="xml" ContentType="application/xml"/>'
                   '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
                   '<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>'
                   + "".join(f'<Override PartName="/xl/worksheets/sheet{i}.xml" ContentType="application/'
                             f'vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
                             for i in range(1, len(sheets) + 1))
                   + "</Types>")
        z.writestr("_rels/.rels",
                   f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n<Relationships xmlns="{PKG_REL_NS}">'
                   '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/'
                   'relationships/officeDocument" Target="xl/workbook.xml"/></Relationships>')
        z.writestr("xl/workbook.xml",
                   f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n<workbook xmlns="{NS}" '
                   f'xmlns:r="{REL_NS}"><sheets>'
                   + "".join(f'<sheet name="{escape(s.name)}" sheetId="{i}" r:id="rId{i}"/>'
                             for i, s in enumerate(sheets, start=1))
                   + "</sheets></workbook>")
        z.writestr("xl/_rels/workbook.xml.rels",
                   f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n<Relationships xmlns="{PKG_REL_NS}">'
                   + "".join(f'<Relationship Id="rId{i}" Type="{REL_NS}/worksheet" Target="worksheets/sheet{i}.xml"/>'
                             for i in range(1, len(sheets) + 1))
                   + f'<Relationship Id="rId{len(sheets) + 1}" Type="{REL_NS}/styles" Target="styles.xml"/>'
                   + "</Relationships>")
        z.writestr("xl/styles.xml", _STYLES)
        for i, s in enumerate(sheets, start=1):
            z.writestr(f"xl/worksheets/sheet{i}.xml", _sheet_xml(s.rows, s.widths, s.header, s.styles))
    return buf.getvalue()
