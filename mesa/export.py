"""The 14-column sheet: rows, CSV, TSV (for pasting into Google Sheets) and XLSX.

Column names and their order come from rules.json > output_columns; nothing about the rules is hard-coded here.
Every function takes a list of job dicts or a whole batch dict (then batch["jobs"] is used and the file names the batch).

Only qualified jobs are exported.  "Age on sourcing day" is counted on the day of the export (`today`, India time by default);
for a batch that was already sent it is counted on the day it was sent, because that file is the record of what went out.
The XLSX says which batch and which day in its "About" sheet and its file properties.  The CSV and the TSV are the 14 columns
only (header + rows), so nothing shifts when they are opened or pasted; info_line() gives the same sentence for callers that want it.
"""
import csv, io, re
from datetime import date
from urllib.parse import urlsplit

from . import schema

NOT_FOUND = "Not found"
NOT_LISTED = "Not listed"
NOT_CHECKED = "Not checked"
RELATIVE_DATE_NOTE = "Posted date is approximate (the board showed a relative date)"
XLSX_CELL_LIMIT = 32767
_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\ufffe\uffff]")     # never valid in a spreadsheet cell; tab, LF and CR are handled per format
_FORMULA_START = ("=", "+", "-", "@")
# presentation only (not rules): column widths in the XLSX, by column name
_WIDTHS = {"Company": 26, "Role title": 40, "Role family": 24, "Level": 9, "Location": 22, "Posted date": 13, "Age on sourcing day": 11, "CTC": 20,
           "Education asked": 24, "Headcount band": 15, "Funding stage": 15, "Source board": 20, "Link": 48, "Notes": 60}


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
    """Clean text for a cell: control characters dropped (they break Excel files), CRLF folded to one line break."""
    if value is None:
        return ""
    return _CONTROL.sub("", str(value).replace("\r\n", "\n").replace("\r", "\n")).strip()


def guard(value):
    """Spreadsheet formula-injection guard: text that a spreadsheet would run as a formula gets a leading apostrophe."""
    if isinstance(value, str) and value.lstrip(" \t\r\n").startswith(_FORMULA_START):
        return "'" + value
    return value


def _unpack(jobs, today=None):
    """-> (jobs to export, the day ages are counted on, info dict).  Accepts a list of jobs or a batch dict."""
    today = _as_date(today) or schema.today_ist()
    info = {"batch_id": None, "sourcing_day": None, "status": None, "sent_day": None, "left_out": 0, "export_day": today.isoformat()}
    if isinstance(jobs, dict):
        batch, jobs = jobs, list(jobs.get("jobs") or [])
        info.update(batch_id=batch.get("batch_id"), sourcing_day=batch.get("sourcing_day"), status=batch.get("status"))
        if batch.get("status") == "shipped":
            sent = _as_date(batch.get("shipped_day")) or _as_date(batch.get("sourcing_day"))
            if sent:
                info["sent_day"] = sent.isoformat()
                today = sent
    else:
        jobs = list(jobs or [])
    info["age_day"] = today.isoformat()
    return jobs, today, info


def sort_newest_first(jobs):
    """Posted date, newest first; jobs without a date last; ties keep their incoming order."""
    return sorted(jobs, key=lambda j: -(_as_date(j.get("posted_at")) or date.min).toordinal())


def _values(job, rules, today, flag_verdict):
    """Every value this module knows how to fill, by column name. A value that is missing or not valid is 'Not found' plus a note,
    never an empty cell and never an invented value."""
    profile = job.get("company_profile") or {}
    posted = _as_date(job.get("posted_at"))
    notes = [_text(n) for n in (job.get("notes") or []) if _text(n)]

    role = _text(job.get("role"))
    if role not in {r.get("role") for r in rules.get("roles") or []}:
        notes.append(f"Role family not recognised ({role})" if role else "Role family missing")
        role = NOT_FOUND
    board = (rules.get("boards") or {}).get(job.get("source")) or {}
    if not _text(board.get("label")):
        notes.append(f"Job board not recognised ({_text(job.get('source'))})" if _text(job.get("source")) else "Job board missing")
    link = _text(job.get("url"))
    try:
        parts = urlsplit(link)
        web = parts.scheme.lower() in ("http", "https") and bool(parts.hostname)
    except ValueError:
        web = False
    if not web:
        link = ""
        notes.append("No working web link")
    age = ""
    if not posted:
        notes.append("Post date missing")
    elif (today - posted).days < 0:
        notes.append("Post date is in the future: check it")       # never a negative age
    else:
        age = (today - posted).days
        if job.get("posted_precision") != "exact" and not any(re.search(r"relative|approx", n, re.I) for n in notes):
            notes.append(RELATIVE_DATE_NOTE)                        # the date cell itself stays a plain YYYY-MM-DD
    if flag_verdict and job.get("verdict") != "qualified":
        notes.insert(0, f"NOT QUALIFIED ({_text(job.get('verdict')) or 'no verdict'})")
    return {
        "Company": _text(profile.get("name")) or _text(job.get("company")) or NOT_FOUND,
        "Role title": _text(job.get("title")) or NOT_FOUND,
        "Role family": role,
        "Level": _text(job.get("level")) or NOT_FOUND,
        "Location": ", ".join(_text(x) for x in (job.get("locations") or []) if _text(x)) or NOT_FOUND,
        "Posted date": posted.isoformat() if posted else "",
        "Age on sourcing day": age,
        "CTC": _text((job.get("ctc") or {}).get("display")) or NOT_LISTED,
        "Education asked": _text((job.get("education") or {}).get("label")) or NOT_CHECKED,
        "Headcount band": _text(profile.get("headcount_band")) or NOT_FOUND,
        "Funding stage": _text(profile.get("funding_stage")) or NOT_FOUND,
        "Source board": _text(board.get("label")) or NOT_FOUND,
        "Link": link,
        "Notes": "; ".join(notes),
    }


def _build(jobs, rules, safe, today, include_unqualified):
    jobs, day, info = _unpack(jobs, today)
    rules = rules or schema.load_rules()
    columns = list(rules["output_columns"])
    wanted = [j for j in jobs if isinstance(j, dict) and (include_unqualified or j.get("verdict") == "qualified")]
    info["left_out"] = len(jobs) - len(wanted)
    rows = [columns]
    for job in sort_newest_first(wanted):
        values = _values(job, rules, day, include_unqualified)
        missing = [c for c in columns if c not in values]
        if missing:
            raise KeyError(f"rules.json > output_columns names columns the export cannot fill: {missing}")
        row = [values[c] for c in columns]
        rows.append([guard(v) for v in row] if safe else row)
    info["rows"] = len(rows) - 1
    return rows, info


def to_rows(jobs, rules=None, safe=True, today=None, include_unqualified=False):
    """[header] + one row per qualified job with exactly rules.output_columns, newest posted date first.
    safe=True applies the formula-injection guard to every text cell.  today: the day ages are counted on (default: today in India).
    include_unqualified=True also exports review / rejected jobs, each marked 'NOT QUALIFIED' at the start of its Notes."""
    return _build(jobs, rules, safe, today, include_unqualified)[0]


def _info_line(info):
    """One plain sentence that names the batch and the day the ages were counted on."""
    n = info["rows"]
    openings = f"{n} opening{'' if n == 1 else 's'}"
    if info["batch_id"]:
        if info["sent_day"]:
            head = f"Mesa batch {info['batch_id']}, made on {info['sourcing_day']} and sent on {info['sent_day']}, {openings}"
            ages = f"Ages are counted on {info['age_day']}, the day it was sent"
        else:
            head = f"Mesa batch {info['batch_id']}, made on {info['sourcing_day']}, not sent yet, {openings}"
            ages = f"Ages are counted on {info['age_day']}, the day of this export"
    else:
        head = f"Mesa job list exported on {info['export_day']}, {openings}"
        ages = f"Ages are counted on {info['age_day']}, the day of this export"
    left = f". {info['left_out']} job{'' if info['left_out'] == 1 else 's'} left out because not qualified" if info["left_out"] else ""
    return f"{head}. {ages}{left}."


def info_line(jobs, rules=None, today=None):
    """The first line of the CSV, on its own (e.g. to show above the table)."""
    return _info_line(_build(jobs, rules, True, today, False)[1])


def to_csv(jobs, rules=None, today=None, info=False, include_unqualified=False):
    """CSV text with a UTF-8 byte-order mark and CRLF line ends (opens cleanly in Excel). Encode with 'utf-8', not 'utf-8-sig'.
    Line 1 is the 14-column header, so the file opens as a plain table; the batch is named by the file name (the caller's job).
    info=True puts one extra line above the header that names the batch and the day ages were counted on."""
    rows, meta = _build(jobs, rules, True, today, include_unqualified)
    out = io.StringIO(newline="")
    w = csv.writer(out, lineterminator="\r\n", quoting=csv.QUOTE_MINIMAL)
    if info:
        w.writerow([_info_line(meta)])
    w.writerows(rows)
    return "\ufeff" + out.getvalue()


def to_tsv(jobs, rules=None, today=None, include_unqualified=False):
    """Tab-separated text for pasting into Google Sheets: the 14 columns only (header + rows). Tabs and line breaks inside a value
    become spaces; a value containing a double quote is wrapped in quotes with the quotes doubled, as Sheets and Excel expect on paste."""
    def cell(v):
        s = re.sub(r"\s*[\t\r\n\v\f\u0085\u2028\u2029]+\s*", " ", str(v)).strip()
        return '"' + s.replace('"', '""') + '"' if '"' in s else s
    return "\n".join("\t".join(cell(v) for v in row) for row in to_rows(jobs, rules, True, today, include_unqualified)) + "\n"


def to_xlsx(jobs, path, rules=None, today=None, include_unqualified=False):
    """Formatted workbook. Sheet "Batch": bold frozen header, column widths, Link as a hyperlink, Posted date as a real date cell.
    Sheet "About" and the file properties name the batch and the day ages were counted on. `path` may be a file object."""
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    rows, meta = _build(jobs, rules, True, today, include_unqualified)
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
                if len(value) > XLSX_CELL_LIMIT:                # Excel's limit for one cell; say that it was cut
                    value = value[:XLSX_CELL_LIMIT - 20] + " [text cut short]"
                cell.value = value
                cell.data_type = "s"            # always text: openpyxl must never turn a value into a formula
                if name == "Link" and re.match(r"https?://", value, re.I) and len(value) < 2000:
                    cell.hyperlink = value
                    cell.font = Font(color="0563C1", underline="single")
            else:
                cell.value = value
    ws.freeze_panes = "A2"
    ws.auto_filter.ref = ws.dimensions

    line = _info_line(meta)
    about = wb.create_sheet("About")
    facts = [("Batch", meta["batch_id"] or "(not a batch: a list of jobs)"), ("Made on", meta["sourcing_day"] or ""),
             ("Sent on", meta["sent_day"] or ("not sent yet" if meta["batch_id"] else "")), ("Openings", meta["rows"]),
             ("Ages counted on", meta["age_day"]), ("File made on", meta["export_day"]), ("Summary", line)]
    for r, (k, v) in enumerate(facts, 1):
        about.cell(row=r, column=1, value=k).font = Font(bold=True)
        about.cell(row=r, column=2, value=guard(v) if isinstance(v, str) else v)
    about.column_dimensions["A"].width = 18
    about.column_dimensions["B"].width = 90
    wb.properties.title = meta["batch_id"] or f"Mesa job list {meta['export_day']}"
    wb.properties.subject = line
    wb.properties.creator = "Mesa job sourcing"
    if hasattr(path, "write"):
        wb.save(path)
    else:
        from pathlib import Path
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        wb.save(str(path))
    return path


def xlsx_bytes(jobs, rules=None, today=None, include_unqualified=False):
    buf = io.BytesIO()
    to_xlsx(jobs, buf, rules, today, include_unqualified)
    return buf.getvalue()
