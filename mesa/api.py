"""Request handling for the Mesa dashboard, kept free of sockets so it can be unit-tested.

    handle(method, path, headers=None, body=b"") -> Response(status, headers, body)

server.py is a thin http.server wrapper around handle().  Endpoints (docs/CONTRACT.md, section E):

    GET  /                          the dashboard (index.html)
    GET  /assets/<file>             logo and favicon only (flat names, no folders)
    GET  /api/jobs                  data/jobs.json: every evaluated job with its verdict (the long description text is left out), with
                                    people's Keep / Drop decisions applied, the age counted from today, and a mark on openings already sent
    GET  /api/health                data/run_health.json, plus how old the last run is
    GET  /api/rules                 roles, cities, output columns, boards, batch settings, the eight checks in plain words
    GET  /api/batches               list of batches, newest first
    GET  /api/batch/<id>            one batch, plus "columns", "rows" (exactly as the sheet) and "row_meta" (what could not be confirmed per row)
    GET  /api/batch/<id>/export.csv | export.tsv | export.xlsx
    GET  /api/status                progress of a refresh: {running, step, started, finished, error}
    POST /api/batch/build           body (optional): {"check": true} open every link once, {"replace": true} rebuild an existing draft
    POST /api/batch/<id>/ship       body: {"expected_ids": [job ids on screen], "allow_incomplete": true}
    POST /api/batch/<id>/unship     undo "mark as sent" on the same day
    POST /api/batch/<id>/replace    body: {"job_id": "...", "reason": "...", "expected_ids": [...]}  take one row out of a draft
    POST /api/decision              body: {"job_id": "...", "decision": "keep"|"drop"|"clear", "note": "..."}  -> data/decisions.json
    POST /api/export                body: {"ids": [...], "format": "csv"|"tsv"|"xlsx", "include_sent": false}
    POST /api/ledger/repair         rebuild the record of what was sent from the sent batches
    POST /api/refresh               starts mesa.pipeline.run(ctx) in a background thread (409 while one is running)

mesa.batch, mesa.export and mesa.pipeline are imported lazily; while one is missing the endpoint answers 503 {"error": ...}.
Missing data files are a normal first run and give an empty, well-formed payload.
No reply to the page ever carries exception text, a file name or a command: details go to the server window (stderr) only.
"""
import importlib, inspect, json, os, re, sys, tempfile, threading, time, traceback
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlsplit

from . import schema

ROOT = schema.ROOT
ASSETS = ROOT / "assets"
INDEX = ROOT / "index.html"
DECISIONS_FILE = "decisions.json"     # {job_id: {"decision": "keep"|"drop", "by": "dashboard", "at": iso, "note": str}}
REJECTED_RUN_FILE = "run_health_rejected.json"      # written by the pipeline when a finished run was not published
STALE_HOURS = 12                      # the last finished run is "old" after this; the page then warns on every tab

BATCH_ID = re.compile(r"^BATCH-[0-9A-Za-z-]+$")
ASSET_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]*\.(png|svg|webp|ico|jpg)$")      # flat names only: no slash, no dot-dot, no drive
ASSET_TYPES = {"png": "image/png", "svg": "image/svg+xml", "webp": "image/webp", "ico": "image/x-icon", "jpg": "image/jpeg"}
HOST = re.compile(r"^(localhost|127\.0\.0\.1|\[::1\])(:\d{1,5})?$")      # the whole Host header must be exactly this
MAX_BODY = 1_000_000
EXPORTS = {   # format -> (content type, mesa.export function)
    "csv": ("text/csv; charset=utf-8", "to_csv"),
    "tsv": ("text/tab-separated-values; charset=utf-8", "to_tsv"),
    "xlsx": ("application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", "to_xlsx"),
}
PAGE_CSP = ("default-src 'self'; img-src 'self' https: data:; style-src 'unsafe-inline'; script-src 'unsafe-inline'; "
            "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")

# progress of the background refresh; one per server process
STATUS = {"running": False, "step": "", "started": None, "finished": None, "error": None}
_refresh_lock = threading.Lock()
_write_lock = threading.Lock()      # build, ship, replace, decisions: one writer at a time


class Response:
    def __init__(self, status, body=b"", ctype="application/json; charset=utf-8", headers=None):
        self.status = status
        self.body = body if isinstance(body, bytes) else body.encode("utf-8")
        self.headers = {"Content-Type": ctype, "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer"}
        self.headers.update(headers or {})

    def json(self):
        return json.loads(self.body.decode("utf-8"))


class ApiError(Exception):
    def __init__(self, status, message, code=None):
        super().__init__(message)
        self.status, self.message, self.code = status, message, code


def _json(obj, status=200):
    return Response(status, json.dumps(obj, ensure_ascii=False), headers={"Cache-Control": "no-store"})


def _error(status, message, code=None):
    return _json({"error": message, **({"code": code} if code else {})}, status)


def _log_exception(where):
    """Details of a failure go to the server window, never to the page."""
    print(f"[mesa] {schema.now_iso()} {where}", file=sys.stderr)
    traceback.print_exc()


# ---------------------------------------------------------------- plain words
_MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]


def _day_words(iso_day):
    """'2026-12-19' -> '19 Dec'"""
    try:
        d = date.fromisoformat(str(iso_day)[:10])
    except ValueError:
        return str(iso_day)
    return f"{d.day} {_MONTHS[d.month - 1]}"


def _batch_words(m):
    return f"the {_day_words(m.group(1))} batch" + (f" (number {m.group(2)})" if m.group(2) else "")


_PLAIN = [   # builders' vocabulary that reaches the page inside check details, notes, reasons and messages -> staff vocabulary
    (re.compile(r"\s*\(board status: [^)]*\)"), ""),
    (re.compile(r"[\s:;,]*\brun:?\s+python -m [\w.]+(?: [\w-]+)*"), ""),
    (re.compile(r"\bBATCH-(\d{4}-\d\d-\d\d)(?:-(\d+))?\b"), _batch_words),
    (re.compile(r"\bJDs\b"), "job descriptions"),
    (re.compile(r"\bJD\b"), "job description"),
    (re.compile(r"(days? ago) \(cap is (\d+)\)"), r"\1 (limit is \2 days)"),
    (re.compile(r"\(cap is ([\d,.]+)\)"), r"(limit is \1)"),
    (re.compile(r"^\d+ agency signals?: "), "Might be a recruiting agency: "),
    (re.compile(r"hits exclude keyword"), "contains a word Mesa leaves out:"),
    (re.compile(r"keyword map"), "list of Mesa's roles"),
    (re.compile(r"ranked below the cut \(older, or with unverified checks\)"), "not chosen: older, or with something we could not confirm"),
    (re.compile(r"\bunverified checks\b"), "things we could not confirm"),
    (re.compile(r"\bneeds_login\b"), "needs sign-in"),
    (re.compile(r"\bledger\.json\b|\bthe ledger\b"), "the record of what was sent"),
    (re.compile(r"\b[Uu]nshipped\b"), "not sent"),
    (re.compile(r"\bshipped\b"), "sent"), (re.compile(r"\bShipped\b"), "Sent"),
    (re.compile(r"\bshipping\b"), "sending"), (re.compile(r"\bship\b"), "send"),
]
_TECHNICAL = re.compile(r"\.json\b|\.py\b|python |Traceback|\w+Error\b|\w+Exception\b|[A-Za-z]:[\\/]|rebuild-ledger|BATCH-|\bids?\b|dedupe|_[a-z]+\b")


def plain(text):
    """Rewrite builders' words in a sentence that is about to be shown to placement staff."""
    if not isinstance(text, str) or not text:
        return text
    for rx, to in _PLAIN:
        text = rx.sub(to, text)
    return text.strip()


def _safe_message(e, fallback):
    """A module's own sentence when it reads as plain language; otherwise the fallback. Never exception names, files or commands."""
    msg = plain(str(e).strip("'\""))
    if not msg or len(msg) > 400 or _TECHNICAL.search(msg):
        return fallback
    return msg[0].upper() + msg[1:]


# ---------------------------------------------------------------- data
def data_dir():
    """Where the published results live. MESA_DATA_DIR wins (read on every call so tests and the dev server can redirect it)."""
    return Path(os.environ.get("MESA_DATA_DIR") or schema.DATA)


def make_ctx(log=None):
    from .context import Ctx
    ctx = Ctx(log=log) if log else Ctx()
    ctx.data = data_dir()
    return ctx


_UNREADABLE = {schema.JOBS_FILE: "The saved list of jobs is damaged and could not be read. Run a refresh to rebuild it. Until then, do not build or send a batch.",
               schema.HEALTH_FILE: "The record of the last run is damaged and could not be read. Run a refresh to rebuild it."}


def _read(name, default):
    """A missing file is a first run. An unreadable file is reported in 'problem' instead of crashing the page."""
    try:
        got = schema.read_json(data_dir() / name, None)
    except (OSError, ValueError):
        _log_exception(f"could not read {name}")
        return dict(default, problem=_UNREADABLE.get(name, "A saved file is damaged and could not be read. Run a refresh to rebuild it."))
    if not isinstance(got, dict):
        return dict(default)
    return {**default, **got}


def _to_day(value):
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


def _ist_day(iso_stamp):
    """The India-time day of a UTC ISO timestamp, or None."""
    try:
        t = datetime.fromisoformat(str(iso_stamp).replace("Z", "+00:00"))
    except ValueError:
        return None
    if t.tzinfo is None:
        t = t.replace(tzinfo=timezone.utc)
    return (t.astimezone(timezone.utc) + timedelta(hours=5, minutes=30)).date()


def _hours_since(iso_stamp):
    try:
        t = datetime.fromisoformat(str(iso_stamp).replace("Z", "+00:00"))
    except ValueError:
        return None
    if t.tzinfo is None:
        t = t.replace(tzinfo=timezone.utc)
    return round((datetime.now(timezone.utc) - t).total_seconds() / 3600, 1)


def read_decisions():
    """People's Keep / Drop choices from the review queue. A damaged file counts as empty for reading (and is logged)."""
    try:
        got = schema.read_json(data_dir() / DECISIONS_FILE, {})
    except (OSError, ValueError):
        _log_exception(f"could not read {DECISIONS_FILE}")
        return {}
    return {k: v for k, v in got.items() if isinstance(v, dict) and v.get("decision") in ("keep", "drop")} if isinstance(got, dict) else {}


def apply_decisions(jobs, decisions):
    """The same rule the pipeline applies on its next run, applied now so the page and today's batch agree with the person at once:
    a kept review job counts as qualified, a dropped review or qualified job is rejected. Sets job["decision"] for the page."""
    for j in jobs:
        d = decisions.get(j.get("id"))
        if not d:
            continue
        j["decision"] = {"decision": d["decision"], "at": d.get("at"), "note": d.get("note") or "", "was": j.get("verdict")}
        if d["decision"] == "keep" and j.get("verdict") == "review":
            j["verdict"] = "qualified"
            j["notes"] = [f"Kept by a person on {str(d.get('at') or '')[:10]}"] + list(j.get("notes") or [])
        elif d["decision"] == "drop" and j.get("verdict") in ("review", "qualified"):
            j["verdict"] = "rejected"
            j["reject_reason"] = "Dropped by a person" + (f": {d['note']}" if d.get("note") else "")
    return jobs


def sent_openings():
    """{dedupe_key: {"batch_id", "day"}} for every opening already sent: the saved record plus every sent batch file, so a record
    that is out of date still marks them."""
    out = {}
    try:
        led = schema.read_json(data_dir() / schema.LEDGER_FILE, {})
        for key, v in ((led or {}).get("openings") or {}).items() if isinstance(led, dict) else []:
            if isinstance(v, dict):
                out[key] = {"batch_id": v.get("batch_id"), "day": str(_ist_day(v.get("first_shipped")) or "") or None}
    except (OSError, ValueError, AttributeError):
        _log_exception("could not read the ledger for the sent marks")
    folder = data_dir() / schema.BATCH_DIR
    for p in sorted(folder.glob("BATCH-*.json")) if folder.exists() else []:
        try:
            b = schema.read_json(p) or {}
            if b.get("status") != "shipped":
                continue
            for j in b.get("jobs") or []:
                key = j.get("dedupe_key")
                if key and key not in out:
                    out[key] = {"batch_id": b.get("batch_id"), "day": str(_ist_day(b.get("shipped_at")) or b.get("sourcing_day") or "") or None}
        except (OSError, ValueError, AttributeError):
            _log_exception(f"could not read {p.name} for the sent marks")
    return out


def _max_age(rules=None):
    return int(((rules or schema.load_rules()).get("post_age") or {}).get("max_days", 7))


def raw_jobs():
    """(jobs straight from the file with decisions applied, payload without jobs). Nothing else is changed: this is what a batch is built from."""
    d = _read(schema.JOBS_FILE, {"generated_at": None, "today": schema.today_ist().isoformat(), "jobs": []})
    jobs = [j for j in d.pop("jobs", None) or [] if isinstance(j, dict)]
    decisions = read_decisions()
    apply_decisions(jobs, decisions)
    d["decisions"] = decisions
    return jobs, d


def jobs_payload():
    """What the page shows. On top of raw_jobs(): no long description text, the age counted from today, over-age and sent marks,
    and builders' words in check details, notes and reasons rewritten."""
    jobs, d = raw_jobs()
    today, cap, sent = schema.today_ist(), _max_age(), sent_openings()
    out = []
    for j in jobs:
        j = {k: v for k, v in j.items() if k != "description"}
        posted = _to_day(j.get("posted_at"))
        if posted:
            j["age_days_at_run"], j["age_days"] = j.get("age_days"), (today - posted).days
        j["over_age"] = bool(posted and j["age_days"] > cap)
        if j.get("dedupe_key") in sent:
            j["sent"] = sent[j["dedupe_key"]]
        j["notes"] = [plain(n) for n in j.get("notes") or [] if isinstance(n, str)]
        j["reject_reason"] = plain(j.get("reject_reason") or "")
        j["checks"] = [dict(c, detail=plain(c.get("detail") or "")) for c in j.get("checks") or [] if isinstance(c, dict)]
        out.append(j)
    q = [j for j in out if j.get("verdict") == "qualified"]
    d.update(jobs=out, server_today=today.isoformat(), max_age_days=cap,
             counts={**{v: sum(1 for j in out if j.get("verdict") == v) for v in schema.VERDICTS},
                     "over_age": sum(1 for j in q if j["over_age"]), "sent": sum(1 for j in q if j.get("sent")),
                     "usable": sum(1 for j in q if not j["over_age"] and not j.get("sent"))})
    return d


def health_payload():
    d = _read(schema.HEALTH_FILE, {"started_at": None, "finished_at": None, "boards": {}, "funnel": {}, "errors": []})
    for k, empty in (("boards", {}), ("funnel", {}), ("errors", [])):
        if not isinstance(d.get(k), type(empty)):
            d[k] = empty
    hours = _hours_since(d["finished_at"]) if d.get("finished_at") else None
    d["hours_since_finish"] = hours
    d["stale"] = bool(hours is not None and hours > STALE_HOURS)
    d["stale_after_hours"] = STALE_HOURS
    d["unfinished"] = bool(d.get("started_at") and not d.get("finished_at"))
    try:      # a run that finished but was held back by the safety checks leaves this file; the page says so
        rej, pub = data_dir() / REJECTED_RUN_FILE, data_dir() / schema.HEALTH_FILE
        if rej.exists() and (not pub.exists() or rej.stat().st_mtime > pub.stat().st_mtime):
            r = schema.read_json(rej, {}) or {}
            d["not_published"] = {"finished_at": r.get("finished_at"), "started_at": r.get("started_at")}
    except (OSError, ValueError, AttributeError):
        _log_exception(f"could not read {REJECTED_RUN_FILE}")
    return d


def _check_labels(r):
    """The eight checks in staff words (schema.CHECKS keeps the builders' wording; ids and order are the same)."""
    cap, lpa, heads = _max_age(r), (r.get("ctc") or {}).get("min_lpa", 20), (r.get("company") or {}).get("max_headcount", 1000)
    words = {
        "title": ("Role title", "The title is one of Mesa's 10 roles"),
        "age": ("Post age", f"Posted in the last {cap} days"),
        "location": ("Location", "In one of Mesa's cities, or remote within India"),
        "ctc": ("CTC", f"The CTC listed is {lpa:g} LPA or more, or no CTC is listed"),
        "education": ("Education", "The job description asks for a Master's or MBA"),
        "company": ("Company", f"A startup with up to {heads:,} employees"),
        "agency": ("Not an agency", "Not a staffing or recruiting agency"),
        "duplicate": ("Not a repeat", "Not already sent, and not the same opening twice"),
    }
    return [{"id": c, "short": words.get(c, (c, label))[0], "label": words.get(c, (c, label))[1]} for c, label in schema.CHECKS]


def rules_payload():
    r = schema.load_rules()
    pub = lambda d: {k: v for k, v in (d or {}).items() if not k.startswith("_")}
    loc = r.get("locations", {})
    cities = list(loc.get("allowed", {}))
    remote = (loc.get("remote_india") or {}).get("label")
    return {
        "roles": [{"n": x.get("n"), "id": x.get("id"), "role": x.get("role"), "family": x.get("family"), "level_band": x.get("level_band")} for x in r.get("roles", [])],
        "cities": cities + ([remote] if remote else []),
        "output_columns": r.get("output_columns", []),
        "boards": {k: {"label": v.get("label", k), "login": v.get("login"), "priority": v.get("priority")} for k, v in r.get("boards", {}).items()},
        "batch": pub(r.get("batch")),
        "checks": _check_labels(r),
        "headcount_bands": r.get("headcount_bands", []),
        "funding_stages": r.get("funding_stages", []),
        "post_age": pub(r.get("post_age")),
        "ctc": {k: v for k, v in pub(r.get("ctc")).items() if k in ("min_lpa", "not_listed")},
        "schedule": pub(r.get("schedule")),
        "stale_after_hours": STALE_HOURS,
    }


# ---------------------------------------------------------------- lazy modules
_NICE = {"mesa.batch": "The batch builder", "mesa.export": "The sheet export", "mesa.pipeline": "The part that reads the job boards"}


def _module(name):
    try:
        return importlib.import_module(name)
    except ImportError:
        _log_exception(f"{name} could not be loaded")
        raise ApiError(503, f"{_NICE.get(name, 'A part of the tool')} is not available yet. The rest of the dashboard still works.", "unavailable")


def _accepts(fn, name):
    """True when fn takes a keyword called `name` (the batch module grows options over time; older copies must keep working)."""
    try:
        ps = inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return False
    return name in ps or any(p.kind is inspect.Parameter.VAR_KEYWORD for p in ps.values())


def _batch_summary(b):
    if isinstance(b, str):
        return {"batch_id": b}
    s = {k: v for k, v in b.items() if k not in ("jobs", "detail")}
    if "count" not in s and isinstance(b.get("jobs"), list):
        s["count"] = len(b["jobs"])
    if "shortfall_reason" in s:
        s["shortfall_reason"] = _reason(s["shortfall_reason"])
    return s


_LEDGER_MSG = "The record of what was already sent is missing or damaged. Do not build or send a batch until it is repaired."
_CONFLICT_MSG = "This batch changed since you opened it. The page now shows the current rows: look at them again before you go on."


def _batch_error(e):
    """Map the batch module's errors onto HTTP statuses and plain sentences. Anything unknown is re-raised (and becomes a plain 500)."""
    names = {c.__name__ for c in type(e).__mro__}
    if "InvalidBatchId" in names:
        return ApiError(400, "That batch name is not valid.")
    if names & {"BatchNotFound", "LookupError", "FileNotFoundError"}:
        return ApiError(404, "That batch does not exist.")
    if "LedgerError" in names:
        _log_exception("ledger problem")
        return ApiError(500, _LEDGER_MSG, "ledger")
    if "BatchConflict" in names:
        return ApiError(409, _safe_message(e, _CONFLICT_MSG), "conflict")
    if "BatchIncomplete" in names:
        return ApiError(409, _safe_message(e, "This batch is short. Confirm that you want to send it as it is."), "incomplete")
    if "BatchShipped" in names:
        return ApiError(409, _safe_message(e, "That batch was already sent and cannot be changed."), "sent")
    if names & {"BatchError", "ValueError", "PermissionError"}:
        _log_exception("batch request refused")
        return ApiError(409, _safe_message(e, "The batch could not be changed. Reload the page and try again."))
    raise e


def _reason(text):
    """A shortfall reason for the screen: builders' words rewritten and the leading 'N of M:' dropped (the page says the count itself)."""
    text = re.sub(r"^\s*\d+ of \d+:\s*", "", plain(text or "") or "")
    return text[:1].upper() + text[1:]


def _decorate(batch):
    """What the page needs on top of the stored batch: the sheet view (header + rows from mesa.export.to_rows, so the screen shows what the
    export contains), which rows carry a check that could not be done, and what can still be done with this batch."""
    out = dict(batch)
    jobs = [j for j in batch.get("jobs") or [] if isinstance(j, dict)]
    today = schema.today_ist()
    out["shortfall_reason"] = _reason(batch.get("shortfall_reason"))
    if isinstance(out.get("board_report"), dict):
        # "detail" is the engineers' version of each line (raw status words, commands): it stays in the file and never goes to the page
        out["board_report"] = {k: {**{a: b for a, b in v.items() if a != "detail"}, "why": plain(v.get("why") or "")}
                               for k, v in out["board_report"].items() if isinstance(v, dict)}
    if isinstance(out.get("last_change"), dict):
        out["last_change"] = dict(out["last_change"], note=plain(out["last_change"].get("note") or ""))
    out["is_today"] = (batch.get("sourcing_day") or str(batch.get("batch_id") or "")[6:16]) == today.isoformat()
    labels = {c["id"]: c["short"] for c in _check_labels(schema.load_rules())}
    meta = {}
    for j in jobs:
        unknown = [c.get("id") for c in j.get("checks") or [] if isinstance(c, dict) and c.get("status") == "unknown"]
        meta[j.get("id")] = {"id": j.get("id"), "title": j.get("title"), "company": j.get("company"),
                             "unknown": unknown, "unknown_labels": [labels.get(c, c) for c in unknown]}
    out["unconfirmed"] = sum(1 for m in meta.values() if m["unknown"])
    mod = sys.modules.get("mesa.batch")
    shipped = batch.get("status") == "shipped"
    out["can"] = {"replace": bool(not shipped and jobs and hasattr(mod, "replace_row")),
                  "unship": bool(shipped and hasattr(mod, "unship_batch") and _ist_day(batch.get("shipped_at")) == today),
                  "ship": bool(not shipped and jobs and out["is_today"])}
    try:
        to_rows = _module("mesa.export").to_rows

        def rows_of(b):      # safe=False: the page escapes text itself (the leading ' that protects spreadsheets belongs in the files)
            try:
                return to_rows(b, safe=False)
            except TypeError:
                return to_rows(b)
        rows = rows_of(batch)
        out["columns"], out["rows"] = list(rows[0]), [list(x) for x in rows[1:]]
        # to_rows sorts and carries no ids, so each job's own row is made once and matched back to learn which row is which job
        own = {}
        for j in jobs:
            r = rows_of({**batch, "jobs": [j]})
            if len(r) == 2:
                own.setdefault(json.dumps(r[1], default=str), []).append(j.get("id"))
        out["row_meta"] = []
        for r in out["rows"]:
            ids = own.get(json.dumps(r, default=str)) or []
            out["row_meta"].append(meta.get(ids.pop(0)) if ids else None)
        if "Notes" in out["columns"]:      # on screen only: the same notes in staff words (the files keep the stored text)
            n = out["columns"].index("Notes")
            for r in out["rows"]:
                r[n] = plain(r[n]) if isinstance(r[n], str) else r[n]
    except ApiError:
        out["row_meta_by_id"] = meta          # mesa.export not there yet: the page falls back to its own rendering of the same columns
    return out


def _load_batch(batch_id):
    mod = _module("mesa.batch")
    try:
        b = mod.load_batch(batch_id, make_ctx())
    except Exception as e:
        raise _batch_error(e)
    if not isinstance(b, dict):
        raise ApiError(404, "That batch does not exist.")
    return b


def _ids(batch):
    return sorted(str(j.get("id")) for j in batch.get("jobs") or [] if isinstance(j, dict))


def _expected_ids(payload):
    ids = payload.get("expected_ids")
    if ids is not None and not (isinstance(ids, list) and all(isinstance(i, str) for i in ids)):
        raise ApiError(400, "The list of rows on screen was not understood. Reload the page and try again.")
    return ids


def _same_rows_or_conflict(batch, expected):
    """The person acts on the rows they saw. If the stored batch holds other rows by now, refuse and let the page reload."""
    if expected is not None and sorted(expected) != _ids(batch):
        raise ApiError(409, _CONFLICT_MSG, "conflict")


def _export(jobs, fmt, filename, extra=None):
    ctype, fn = EXPORTS[fmt]
    ex = _module("mesa.export")
    try:
        if fmt == "xlsx" and hasattr(ex, "xlsx_bytes"):
            body = ex.xlsx_bytes(jobs)
        elif fmt == "xlsx":
            fd, tmp = tempfile.mkstemp(suffix=".xlsx")
            os.close(fd)
            try:
                ex.to_xlsx(jobs, tmp)
                body = Path(tmp).read_bytes()
            finally:
                try:
                    os.remove(tmp)
                except OSError:
                    pass
        else:
            body = getattr(ex, fn)(jobs).encode("utf-8")
    except Exception:
        _log_exception(f"export as {fmt} failed")
        raise ApiError(500, "The Excel file could not be made. Try Download CSV instead." if fmt == "xlsx"
                       else "The file could not be made. Try again; if it keeps happening, tell the administrator.", "export")
    return Response(200, body, ctype, {"Cache-Control": "no-store", "Content-Disposition": f'attachment; filename="{filename}"', **(extra or {})})


# ---------------------------------------------------------------- refresh
def _lock_age(pipeline):
    """Seconds since another process (the 6-hourly scheduled run, the command line) took the pipeline's lock file, else None."""
    lf, stale = getattr(pipeline, "LOCKFILE", None), getattr(pipeline, "LOCK_STALE_SECONDS", getattr(pipeline, "LOCK_MAX_SECONDS", 3 * 3600))
    try:
        age = time.time() - Path(lf).stat().st_mtime if lf else None
    except OSError:
        return None
    return age if age is not None and age < stale else None


def status_payload():
    s = dict(STATUS, log=[])
    pipeline = sys.modules.get("mesa.pipeline")
    progress = getattr(pipeline, "PROGRESS", None)
    if s["running"] and isinstance(progress, dict):
        s["step"] = plain(str(progress.get("step") or s["step"]))[:300]
        s["log"] = [plain(str(x))[:300] for x in (progress.get("log") or [])][-30:]
    if not s["running"] and pipeline is not None and _lock_age(pipeline) is not None:
        s.update(running=True, external=True, step="A scheduled refresh is running in the background")
    return s


def _run_pipeline(pipeline):
    own_log = getattr(pipeline, "_log", None)      # the pipeline's own progress logger, when it has one

    def log(*a):
        msg = " ".join(str(x) for x in a)
        STATUS["step"] = plain(msg)[:300]
        if callable(own_log):
            own_log(msg)
        else:
            print(msg, flush=True)
    try:
        pipeline.run(make_ctx(log=log))
    except BaseException:      # a failed run must always release the guard
        _log_exception("the refresh stopped early")
        STATUS["error"] = "The refresh stopped before it finished. The results from the run before were kept."
    finally:
        STATUS.update(running=False, finished=schema.now_iso())
        _refresh_lock.release()


def start_refresh():
    if os.environ.get("MESA_DISABLE_REFRESH"):
        raise ApiError(503, "The online dashboard cannot read the job boards itself. The office computer reads them every 6 hours and the results appear here automatically." if os.environ.get("MESA_HOSTED")
                       else "Refresh is switched off on this test copy of the dashboard.", "refresh_off")
    pipeline = _module("mesa.pipeline")
    if not _refresh_lock.acquire(blocking=False):
        raise ApiError(409, "A refresh is already running. Wait for it to finish.")
    try:
        if _lock_age(pipeline) is not None:
            raise ApiError(409, "A scheduled refresh is already running in the background. Wait for it to finish.")
        STATUS.update(running=True, step="Starting", started=schema.now_iso(), finished=None, error=None)
        threading.Thread(target=_run_pipeline, args=(pipeline,), daemon=True, name="mesa-refresh").start()
    except BaseException:
        STATUS.update(running=False)
        _refresh_lock.release()
        raise
    return _json(dict(STATUS, accepted=True), 202)


# ---------------------------------------------------------------- request checks
def _host(headers):
    """The Host header when it is exactly localhost / 127.0.0.1 / [::1] with an optional port, else None. Required on every request:
    it stops another site reaching this server through a made-up host name."""
    host = (headers.get("host") or "").strip().lower()
    return host if HOST.match(host) else None


def _same_origin(headers, host):
    """POST only: the request must come from the dashboard itself, not from another website open in the same browser."""
    if (headers.get("sec-fetch-site") or "same-origin").lower() not in ("same-origin", "none"):
        return False
    origin = headers.get("origin")
    if origin is not None:
        return origin.strip().lower() == f"http://{host}"      # scheme, name and port must all match; "null" fails
    referer = headers.get("referer")
    if referer is not None:
        u = urlsplit(referer.strip())
        return u.scheme.lower() == "http" and u.netloc.lower() == host
    return True      # no Origin and no Referer: not a browser (command line, the scheduler)


def _body_json(body):
    if not body or not body.strip():
        return {}
    try:
        got = json.loads(body.decode("utf-8"))
    except (ValueError, UnicodeDecodeError, RecursionError):
        raise ApiError(400, "The request was not valid JSON.")
    if not isinstance(got, dict):
        raise ApiError(400, "The request must be a JSON object.")
    return got


# ---------------------------------------------------------------- routing
def handle(method, path, headers=None, body=b""):
    headers = {str(k).lower(): str(v) for k, v in (headers or {}).items()}
    path = (path or "/").split("?", 1)[0].split("#", 1)[0]
    is_api = path.startswith("/api/")
    try:
        host = _host(headers)
        if host is None:
            raise ApiError(403, "This dashboard only answers on this computer (localhost).")
        if method in ("GET", "HEAD"):
            return _get(path)
        if method == "POST":
            if not _same_origin(headers, host):
                raise ApiError(403, "This action can only be started from the dashboard itself.")
            if len(body or b"") > MAX_BODY:
                raise ApiError(413, "The request is too large.")
            return _post(path, _body_json(body))
        raise ApiError(405, "Method not allowed.")
    except ApiError as e:
        return _error(e.status, e.message, e.code)
    except Exception:
        _log_exception(f"{method} {path[:200]}")
        r = _error(500, "Something went wrong on the server. Try again; if it keeps happening, tell the administrator.")
        if not is_api:
            r.headers.pop("Cache-Control", None)
        return r


def _batch_route(path):
    """'/api/batch/<id>[/<tail>]' -> (id, tail). Anything that is not a plain batch name is refused before it reaches the disk."""
    parts = path[len("/api/batch/"):].split("/")
    if not BATCH_ID.match(parts[0]) or len(parts) > 2:
        raise ApiError(400, "That batch name is not valid.")
    return parts[0], (parts[1] if len(parts) == 2 else "")


def _get(path):
    if path in ("/", "/index.html"):
        return Response(200, INDEX.read_bytes(), "text/html; charset=utf-8", {"Cache-Control": "no-cache", "Content-Security-Policy": PAGE_CSP, "X-Frame-Options": "DENY"})
    if path == "/favicon.ico":
        path = "/assets/mesa-favicon.png"
    if path.startswith("/assets/"):
        name = path[len("/assets/"):]
        f = ASSETS / name
        if not ASSET_NAME.match(name) or not f.is_file() or f.resolve().parent != ASSETS.resolve():
            raise ApiError(404, "Not found.")
        return Response(200, f.read_bytes(), ASSET_TYPES[name.rsplit(".", 1)[1]], {"Cache-Control": "max-age=86400"})
    if path == "/api/jobs":
        return _json(jobs_payload())
    if path == "/api/health":
        return _json(health_payload())
    if path == "/api/rules":
        return _json(rules_payload())
    if path == "/api/status":
        return _json(status_payload())
    if path == "/api/batches":
        mod = _module("mesa.batch")
        try:
            got = mod.list_batches(make_ctx()) or []
        except Exception as e:
            raise _batch_error(e)
        if isinstance(got, dict):
            got = got.get("batches") or list(got.values())
        batches = [_batch_summary(b) for b in got if b]
        batches.sort(key=lambda b: (str(b.get("created_at") or ""), str(b.get("batch_id") or "")), reverse=True)
        return _json({"batches": batches, "server_today": schema.today_ist().isoformat()})
    if path.startswith("/api/batch/"):
        batch_id, tail = _batch_route(path)
        if tail == "":
            return _json(_decorate(_load_batch(batch_id)))
        m = re.fullmatch(r"export\.(csv|tsv|xlsx)", tail)
        if m:
            return _export(_load_batch(batch_id), m.group(1), f"mesa_{batch_id}.{m.group(1)}")
    raise ApiError(404, "Not found.")


def _batch_call(fn, *a, **kw):
    try:
        return fn(*a, **kw)
    except ApiError:
        raise
    except Exception as e:
        raise _batch_error(e)


def _post_build(payload):
    batch_id = payload.get("batch_id")
    if batch_id is not None and not (isinstance(batch_id, str) and BATCH_ID.match(batch_id)):
        raise ApiError(400, "That batch name is not valid.")
    mod = _module("mesa.batch")
    with _write_lock:
        jobs, meta = raw_jobs()
        if meta.get("problem"):      # never replace today's draft with an empty one because the jobs file could not be read
            raise ApiError(409, meta["problem"], "jobs_unreadable")
        kw = {"check": True} if payload.get("check") is True else {}      # check=True opens every link once (slower, uses the network)
        if _accepts(mod.build_batch, "replace"):
            kw["replace"] = payload.get("replace") is True
        batch = _batch_call(mod.build_batch, jobs, make_ctx(), batch_id=batch_id, **kw)
    return _json(_decorate(batch))


def _post_ship(batch_id, payload):
    expected = _expected_ids(payload)
    mod = _module("mesa.batch")
    with _write_lock:
        current = _load_batch(batch_id)
        _same_rows_or_conflict(current, expected)
        day = current.get("sourcing_day")
        if current.get("status") != "shipped" and day and day != schema.today_ist().isoformat():
            raise ApiError(409, f"This batch was made on {_day_words(day)} and was never sent. Its openings may be too old by now. Build today's batch instead.", "stale")
        kw = {"allow_incomplete": True} if payload.get("allow_incomplete") is True else {}
        if expected is not None and _accepts(mod.ship_batch, "expected_ids"):
            kw["expected_ids"] = expected
        batch = _batch_call(mod.ship_batch, batch_id, make_ctx(), **kw)
    if not isinstance(batch, dict):
        raise ApiError(404, "That batch does not exist.")
    return _json(_decorate(batch))


def _post_unship(batch_id):
    mod = _module("mesa.batch")
    if not hasattr(mod, "unship_batch"):
        raise ApiError(501, "Undoing 'sent' is not available yet. Ask the administrator.", "unavailable")
    with _write_lock:
        current = _load_batch(batch_id)
        if current.get("status") != "shipped":
            raise ApiError(409, "This batch has not been marked as sent, so there is nothing to undo.")
        if _ist_day(current.get("shipped_at")) != schema.today_ist():
            raise ApiError(409, "'Sent' can only be undone on the day the batch was marked as sent.", "too_late")
        got = _batch_call(mod.unship_batch, batch_id, make_ctx())
    return _json(_decorate(got if isinstance(got, dict) and got.get("batch_id") else _load_batch(batch_id)))


def _post_replace(batch_id, payload):
    job_id, reason, expected = payload.get("job_id"), payload.get("reason") or "", _expected_ids(payload)
    if not isinstance(job_id, str) or not job_id or len(job_id) > 300 or not isinstance(reason, str):
        raise ApiError(400, "Say which row to take out.")
    mod = _module("mesa.batch")
    if not hasattr(mod, "replace_row"):
        raise ApiError(501, "Taking a single row out is not available yet. Rebuild the batch instead.", "unavailable")
    with _write_lock:
        current = _load_batch(batch_id)
        _same_rows_or_conflict(current, expected)
        if current.get("status") == "shipped":
            raise ApiError(409, "That batch was already sent and cannot be changed.", "sent")
        if job_id not in _ids(current):
            raise ApiError(409, _CONFLICT_MSG, "conflict")
        kw = {}
        if _accepts(mod.replace_row, "jobs"):      # the replacement is picked from the same list a build uses (people's decisions applied)
            jobs, meta = raw_jobs()
            if meta.get("problem"):
                raise ApiError(409, meta["problem"], "jobs_unreadable")
            kw["jobs"] = jobs
        if expected is not None and _accepts(mod.replace_row, "expected_ids"):
            kw["expected_ids"] = expected
        got = _batch_call(mod.replace_row, batch_id, job_id, make_ctx(), reason.strip()[:300], **kw)
    return _json(_decorate(got if isinstance(got, dict) and got.get("batch_id") else _load_batch(batch_id)))


def _post_decision(payload):
    job_id, decision, note = payload.get("job_id"), payload.get("decision"), payload.get("note") or ""
    if not isinstance(job_id, str) or not job_id or len(job_id) > 300:
        raise ApiError(400, "Say which job the decision is for.")
    if decision not in ("keep", "drop", "clear"):
        raise ApiError(400, "The decision must be keep, drop or clear.")
    if not isinstance(note, str):
        raise ApiError(400, "The note must be text.")
    path = data_dir() / DECISIONS_FILE
    with _write_lock:
        try:
            stored = schema.read_json(path, {})
        except (OSError, ValueError):
            _log_exception(f"could not read {DECISIONS_FILE}")
            raise ApiError(500, "The saved decisions are damaged and could not be read, so this one was not saved. Tell the administrator.", "decisions")
        if not isinstance(stored, dict):
            stored = {}
        d = _read(schema.JOBS_FILE, {"jobs": []})
        job = next((j for j in d.get("jobs") or [] if isinstance(j, dict) and j.get("id") == job_id), None)
        if decision == "clear":
            stored.pop(job_id, None)
        else:
            if job is None:
                raise ApiError(404, "That job is no longer in the list. Reload the page.")
            before = (stored.get(job_id) or {}).get("decision") if isinstance(stored.get(job_id), dict) else None
            allowed = {"keep": ("review",), "drop": ("review", "qualified")}[decision]
            if job.get("verdict") not in allowed and before is None:
                raise ApiError(409, "Only a job in the review queue can be kept." if decision == "keep" else "Only a qualified job or a job in the review queue can be dropped.")
            stored[job_id] = {"decision": decision, "by": "dashboard", "at": schema.now_iso(), "note": note.strip()[:500]}
        schema.write_json(path, stored)
    return _json({"job_id": job_id, "decision": stored.get(job_id), "decisions": len(stored)})


def _post_export(payload):
    fmt, ids = payload.get("format", "csv"), payload.get("ids")
    if not isinstance(fmt, str) or fmt not in EXPORTS:
        raise ApiError(400, "Unknown export format.")
    if not isinstance(ids, list) or not all(isinstance(i, str) for i in ids):
        raise ApiError(400, "Send the list of jobs to export.")
    include_sent = payload.get("include_sent") is True
    wanted, today, cap, sent = set(ids), schema.today_ist(), _max_age(), sent_openings()
    jobs, _ = raw_jobs()
    out, skipped = [], {"not_qualified": 0, "too_old": 0, "sent": 0}
    for j in jobs:
        if j.get("id") not in wanted:
            continue
        j.pop("decision", None)
        posted = _to_day(j.get("posted_at"))
        if j.get("verdict") != "qualified":
            skipped["not_qualified"] += 1
        elif posted and (today - posted).days > cap:
            skipped["too_old"] += 1
        elif j.get("dedupe_key") in sent and not include_sent:
            skipped["sent"] += 1
        else:
            out.append(j)
    # a batch-shaped dict, so the age column is counted from today and not from the day the job was read
    return _export({"jobs": out, "sourcing_day": today.isoformat()}, fmt, f"mesa_jobs_{today.isoformat()}.{fmt}",
                   {"X-Mesa-Exported": str(len(out)), "X-Mesa-Skipped-Sent": str(skipped["sent"]),
                    "X-Mesa-Skipped-Old": str(skipped["too_old"]), "X-Mesa-Skipped-Other": str(skipped["not_qualified"])})


def _post(path, payload):
    if path == "/api/refresh":
        return start_refresh()
    if path == "/api/batch/build":
        return _post_build(payload)
    if path == "/api/export":
        return _post_export(payload)
    if path == "/api/decision":
        return _post_decision(payload)
    if path == "/api/ledger/repair":
        mod = _module("mesa.batch")
        if not hasattr(mod, "rebuild_ledger"):
            raise ApiError(501, "The repair is not available yet. Ask the administrator.", "unavailable")
        with _write_lock:
            n = _batch_call(mod.rebuild_ledger, make_ctx())
        return _json({"repaired": True, "openings": n if isinstance(n, int) else None})
    if path.startswith("/api/batch/"):
        batch_id, tail = _batch_route(path)
        if tail == "ship":
            return _post_ship(batch_id, payload)
        if tail == "unship":
            return _post_unship(batch_id)
        if tail == "replace":
            return _post_replace(batch_id, payload)
    raise ApiError(404, "Not found.")
