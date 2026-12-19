"""The 14-column sheet: rows, CSV, TSV (for pasting into Google Sheets) and XLSX.

Column names and their order come from rules.json > output_columns; nothing about the rules is hard-coded here.
Every function takes a list of job dicts or a whole batch dict (then batch["jobs"] and batch["sourcing_day"] are used).
"""
import csv, io, re
from datetime import date

from . import schema

NOT_FOUND = "Not found"
NOT_LISTED = "Not listed"
RELATIVE_DATE_NOTE = "Posted date is approximate (the board showed a relative date)"
_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
_FORMULA_START = ("=", "+", "-", "@")
# presentation only (not rules): column widths in the XLSX, by column name
_WIDTHS = {"Company": 26, "Role title": 40, "Role family": 24, "Level": 9, "Location": 22, "Posted date": 13, "Age on sourcing day": 11, "CTC": 20,
           "Education asked": 24, "Headcount band": 15, "Funding stage": 15, "Source board": 20, "Link": 48, "Notes": 60}


def _unpack(jobs):
    """-> (list of jobs, sourcing day or None). Accepts a list of jobs or a batch dict."""
    if isinstance(jobs, dict):
        return list(jobs.get("jobs") or []), _as_date(jobs.get("sourcing_day"))
    return list(jobs or []), None


def _as_date(text):
    """'YYYY-MM-DD...' -> date, anything else -> None. A leading '~' or other decoration is never passed through."""
    if isinstance(text, date):
        return text
    m = _DATE.match(text.strip()) if isinstance(text, str) else None
    try:
        return date.fromisoformat(m.group(0)) if m else None
    except ValueError:
        return None


def _text(value):
    return "" if value is None else str(value).strip()


def guard(value):
    """Spreadsheet formula-injection guard: text that a spreadsheet would run as a formula gets a leading apostrophe."""
    if isinstance(value, str) and value.lstrip(" \t\r\n").startswith(_FORMULA_START):
        return "'" + value
    return value


def _notes(job):
    notes = [_text(n) for n in (job.get("notes") or []) if _text(n)]
    if job.get("posted_precision") != "exact" and not any(re.search(r"relative|approx", n, re.I) for n in notes):
        notes.append(RELATIVE_DATE_NOTE)        # the date cell itself stays a plain YYYY-MM-DD
    return "; ".join(notes)


def _age(job, posted, sourcing_day):
    if posted and sourcing_day:
        return (sourcing_day - posted).days
    age = job.get("age_days")
    return age if isinstance(age, int) and not isinstance(age, bool) else ""


def _values(job, rules, sourcing_day):
    """Every value this module knows how to fill, by column name."""
    profile = job.get("company_profile") or {}
    posted = _as_date(job.get("posted_at"))
    board = (rules.get("boards") or {}).get(job.get("source")) or {}
    return {
        "Company": _text(profile.get("name")) or _text(job.get("company")),
        "Role title": _text(job.get("title")),
        "Role family": _text(job.get("role")),
        "Level": _text(job.get("level")),
        "Location": ", ".join(_text(x) for x in (job.get("locations") or []) if _text(x)),
        "Posted date": posted.isoformat() if posted else "",
        "Age on sourcing day": _age(job, posted, sourcing_day),
        "CTC": _text((job.get("ctc") or {}).get("display")) or NOT_LISTED,
        "Education asked": _text((job.get("education") or {}).get("label")),
        "Headcount band": _text(profile.get("headcount_band")) or NOT_FOUND,
        "Funding stage": _text(profile.get("funding_stage")) or NOT_FOUND,
        "Source board": _text(board.get("label")) or _text(job.get("source")),
        "Link": _text(job.get("url")),
        "Notes": _notes(job),
    }


def sort_newest_first(jobs):
    """Posted date, newest first; jobs without a date last; ties keep their incoming order."""
    return sorted(jobs, key=lambda j: -(_as_date(j.get("posted_at")) or date.min).toordinal())


def to_rows(jobs, rules=None, safe=True):
    """[header] + one row per job with exactly rules.output_columns, newest posted date first.
    safe=True applies the formula-injection guard to every text cell."""
    jobs, sourcing_day = _unpack(jobs)
    rules = rules or schema.load_rules()
    columns = list(rules["output_columns"])
    rows = [columns]
    for job in sort_newest_first(jobs):
        values = _values(job, rules, sourcing_day)
        missing = [c for c in columns if c not in values]
        if missing:
            raise KeyError(f"rules.json > output_columns names columns the export cannot fill: {missing}")
        row = [values[c] for c in columns]
        rows.append([guard(v) for v in row] if safe else row)
    return rows


def to_csv(jobs, rules=None):
    """CSV text with a UTF-8 byte-order mark and CRLF line ends (opens cleanly in Excel). Encode with 'utf-8', not 'utf-8-sig'."""
    out = io.StringIO(newline="")
    csv.writer(out, lineterminator="\r\n", quoting=csv.QUOTE_MINIMAL).writerows(to_rows(jobs, rules))
    return "\ufeff" + out.getvalue()


def to_tsv(jobs, rules=None):
    """Tab-separated text for pasting into Google Sheets: tabs and line breaks inside a value become spaces."""
    def cell(v):
        return re.sub(r"\s*[\t\r\n\v\f\u2028\u2029]+\s*", " ", str(v)).strip()
    return "\n".join("\t".join(cell(v) for v in row) for row in to_rows(jobs, rules)) + "\n"


def to_xlsx(jobs, path, rules=None):
    """Formatted sheet: bold frozen header, column widths, Link as a hyperlink, Posted date as a real date cell. `path` may be a file object."""
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    rows = to_rows(jobs, rules)
    header = rows[0]
    wb = Workbook()
    ws = wb.active
    ws.title = "Batch"
    for c, name in enumerate(header, 1):
        cell = ws.cell(row=1, column=c, value=name)
        cell.font = Font(bold=True)
        cell.fill = PatternFill("solid", fgColor="D9E38A")
        cell.alignment = Alignment(vertical="center", wrap_text=True)
        ws.column_dimensions[get_column_letter(c)].width = _WIDTHS.get(name, 18)
    for r, row in enumerate(rows[1:], 2):
        for c, (name, value) in enumerate(zip(header, row), 1):
            cell = ws.cell(row=r, column=c)
            cell.alignment = Alignment(vertical="top", wrap_text=name in ("Notes", "Role title", "Location"))
            posted = _as_date(value) if name == "Posted date" else None
            if posted:
                cell.value = posted
                cell.number_format = "yyyy-mm-dd"
            elif isinstance(value, str):
                cell.value = value
                cell.data_type = "s"            # always text: openpyxl must never turn a value into a formula
                if name == "Link" and re.match(r"https?://", value, re.I):
                    cell.hyperlink = value
                    cell.font = Font(color="0563C1", underline="single")
            else:
                cell.value = value
    ws.freeze_panes = "A2"
    ws.auto_filter.ref = ws.dimensions
    if hasattr(path, "write"):
        wb.save(path)
    else:
        from pathlib import Path
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        wb.save(str(path))
    return path


def xlsx_bytes(jobs, rules=None):
    buf = io.BytesIO()
    to_xlsx(jobs, buf, rules)
    return buf.getvalue()
