"""Request handling for the Mesa dashboard, kept free of sockets so it can be unit-tested.

    handle(method, path, headers=None, body=b"") -> Response(status, headers, body)

server.py is a thin http.server wrapper around handle().  Endpoints (docs/CONTRACT.md, section E):

    GET  /                          the dashboard (index.html)
    GET  /assets/<file>             logo and favicon only (flat names, no folders)
    GET  /api/jobs                  data/jobs.json  (every evaluated job with its verdict; the long JD text is left out)
    GET  /api/health                data/run_health.json
    GET  /api/rules                 roles, cities, output columns, boards, batch settings, the eight checks
    GET  /api/batches               list of batches, newest first
    GET  /api/batch/<id>            one batch, plus "columns" and "rows" exactly as the sheet
    GET  /api/batch/<id>/export.csv | export.tsv | export.xlsx
    GET  /api/status                progress of a refresh: {running, step, started, finished, error}
    POST /api/batch/build           mesa.batch.build_batch      body (optional): {"check": true} to open every link once, {"batch_id": "BATCH-..."}
    POST /api/batch/<id>/ship       mesa.batch.ship_batch       body (optional): {"allow_incomplete": true}
    POST /api/export                {"ids": [...], "format": "csv"|"tsv"|"xlsx"} -> the same 14 columns for any set of jobs
    POST /api/refresh               starts mesa.pipeline.run(ctx) in a background thread (409 while one is running)

mesa.batch, mesa.export and mesa.pipeline are imported lazily; while one is missing the endpoint answers 503 {"error": ...}.
Missing data files are a normal first run and give an empty, well-formed payload.
"""
import importlib, json, os, re, sys, tempfile, threading, time, traceback
from pathlib import Path
from urllib.parse import urlsplit

from . import schema

ROOT = schema.ROOT
ASSETS = ROOT / "assets"
INDEX = ROOT / "index.html"

BATCH_ID = re.compile(r"^BATCH-[0-9A-Za-z-]+$")
ASSET_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]*\.(png|svg|webp|ico|jpg)$")      # flat names only: no slash, no dot-dot, no drive
ASSET_TYPES = {"png": "image/png", "svg": "image/svg+xml", "webp": "image/webp", "ico": "image/x-icon", "jpg": "image/jpeg"}
LOCAL_HOSTS = {"localhost", "127.0.0.1", "[::1]"}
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
_write_lock = threading.Lock()      # build and ship both rewrite batch files: one at a time


class Response:
    def __init__(self, status, body=b"", ctype="application/json; charset=utf-8", headers=None):
        self.status = status
        self.body = body if isinstance(body, bytes) else body.encode("utf-8")
        self.headers = {"Content-Type": ctype, "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer"}
        self.headers.update(headers or {})

    def json(self):
        return json.loads(self.body.decode("utf-8"))


class ApiError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status, self.message = status, message


def _json(obj, status=200):
    return Response(status, json.dumps(obj, ensure_ascii=False), headers={"Cache-Control": "no-store"})


def _error(status, message):
    return _json({"error": message}, status)


# ---------------------------------------------------------------- data
def data_dir():
    """Where the published results live. MESA_DATA_DIR wins (read on every call so tests and the dev server can redirect it)."""
    return Path(os.environ.get("MESA_DATA_DIR") or schema.DATA)


def make_ctx(log=None):
    from .context import Ctx
    ctx = Ctx(log=log) if log else Ctx()
    ctx.data = data_dir()
    return ctx


def _read(name, default):
    """A missing file is a first run. An unreadable file is reported in 'problem' instead of crashing the page."""
    try:
        got = schema.read_json(data_dir() / name, None)
    except (OSError, ValueError) as e:
        return dict(default, problem=f"The file {name} could not be read ({type(e).__name__}). Run a refresh to rebuild it.")
    if not isinstance(got, dict):
        return dict(default)
    return {**default, **got}


def jobs_payload(full=False):
    d = _read(schema.JOBS_FILE, {"generated_at": None, "today": schema.today_ist().isoformat(), "jobs": []})
    jobs = [j for j in d.get("jobs") or [] if isinstance(j, dict)]
    if not full:      # the page never shows the raw JD; leaving it out keeps the payload small
        jobs = [{k: v for k, v in j.items() if k != "description"} for j in jobs]
    d["jobs"] = jobs
    d["counts"] = {v: sum(1 for j in jobs if j.get("verdict") == v) for v in schema.VERDICTS}
    return d


def health_payload():
    d = _read(schema.HEALTH_FILE, {"started_at": None, "finished_at": None, "boards": {}, "funnel": {}, "errors": []})
    for k, empty in (("boards", {}), ("funnel", {}), ("errors", [])):
        if not isinstance(d.get(k), type(empty)):
            d[k] = empty
    return d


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
        "checks": [{"id": c, "label": label} for c, label in schema.CHECKS],
        "headcount_bands": r.get("headcount_bands", []),
        "funding_stages": r.get("funding_stages", []),
        "post_age": pub(r.get("post_age")),
        "ctc": {k: v for k, v in pub(r.get("ctc")).items() if k in ("min_lpa", "not_listed")},
        "schedule": pub(r.get("schedule")),
    }


# ---------------------------------------------------------------- lazy modules
_NICE = {"mesa.batch": "The batch builder", "mesa.export": "The sheet export", "mesa.pipeline": "The scraper"}


def _module(name):
    try:
        return importlib.import_module(name)
    except ImportError as e:
        raise ApiError(503, f"{_NICE.get(name, name)} is not installed yet ({name}: {e}). The rest of the dashboard still works.")


def _batch_summary(b):
    if isinstance(b, str):
        return {"batch_id": b}
    s = {k: v for k, v in b.items() if k != "jobs"}
    if "count" not in s and isinstance(b.get("jobs"), list):
        s["count"] = len(b["jobs"])
    return s


def _batch_error(e):
    """Agent D's errors carry a plain sentence in str(e); map them onto HTTP statuses (docs/notes/D.md). Anything else is re-raised."""
    names = {c.__name__ for c in type(e).__mro__}
    msg = str(e).strip("'\"") or "The batch could not be processed."
    if "InvalidBatchId" in names:
        return ApiError(400, "That batch name is not valid.")
    if names & {"BatchNotFound", "LookupError", "FileNotFoundError"}:
        return ApiError(404, "That batch does not exist.")
    if "LedgerError" in names:
        return ApiError(500, msg)
    if names & {"BatchError", "ValueError", "PermissionError"}:
        return ApiError(409, msg)
    raise e


def _with_rows(batch):
    """Add the sheet view (header + rows from mesa.export.to_rows) so the page shows exactly what the export contains."""
    out = dict(batch)
    try:
        to_rows = _module("mesa.export").to_rows
        try:      # the whole batch, so ages are counted from its sourcing day; safe=False because the page escapes text itself
            rows = to_rows(batch, safe=False)      # (the leading ' that protects spreadsheets belongs in the files, not on screen)
        except TypeError:
            rows = to_rows(batch)
        out["columns"], out["rows"] = list(rows[0]), [list(x) for x in rows[1:]]
    except ApiError:
        pass          # mesa.export not there yet: the page falls back to its own rendering of the same columns
    return out


def _load_batch(batch_id):
    mod = _module("mesa.batch")
    try:
        b = mod.load_batch(batch_id, make_ctx())
    except Exception as e:
        raise _batch_error(e)
    if not b:
        raise ApiError(404, "That batch does not exist.")
    return b


def _export(jobs, fmt, filename):
    ctype, fn = EXPORTS[fmt]
    ex = _module("mesa.export")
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
    return Response(200, body, ctype, {"Cache-Control": "no-store", "Content-Disposition": f'attachment; filename="{filename}"'})


# ---------------------------------------------------------------- refresh
def _lock_age(pipeline):
    """Seconds since another process (the 6-hourly scheduled run, the command line) took the pipeline's lock file, else None."""
    lf, stale = getattr(pipeline, "LOCKFILE", None), getattr(pipeline, "LOCK_STALE_SECONDS", 3 * 3600)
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
        s["step"] = progress.get("step") or s["step"]
        s["log"] = [str(x) for x in (progress.get("log") or [])][-30:]
    if not s["running"] and pipeline is not None and _lock_age(pipeline) is not None:
        s.update(running=True, external=True, step="A scheduled refresh is running in the background")
    return s


def _run_pipeline(pipeline):
    own_log = getattr(pipeline, "_log", None)      # the pipeline's own progress logger, when it has one

    def log(*a):
        msg = " ".join(str(x) for x in a)
        STATUS["step"] = msg[:300]
        if callable(own_log):
            own_log(msg)
        else:
            print(msg, flush=True)
    try:
        pipeline.run(make_ctx(log=log))
    except BaseException as e:      # a failed run must always release the guard
        traceback.print_exc()
        STATUS["error"] = (str(e) if isinstance(e, RuntimeError) and str(e) else f"The refresh stopped early ({type(e).__name__}: {e})")[:500]
    finally:
        STATUS.update(running=False, finished=schema.now_iso())
        _refresh_lock.release()


def start_refresh():
    if os.environ.get("MESA_DISABLE_REFRESH"):
        raise ApiError(503, "Refresh is switched off on this test copy of the dashboard.")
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
def _host_of(value):
    """'localhost:8765' -> 'localhost' ; '[::1]:8765' -> '[::1]'"""
    value = (value or "").strip().lower()
    if value.startswith("["):
        return value[:value.find("]") + 1]
    return value.rsplit(":", 1)[0] if ":" in value else value


def _local_request(headers):
    """Only answer when the browser thinks it is talking to this PC (stops another site reaching us through a made-up host name)."""
    host = headers.get("host")
    return host is None or _host_of(host) in LOCAL_HOSTS


def _same_origin(headers):
    """POST only: the request must come from the dashboard itself, not from another website open in the same browser."""
    host = (headers.get("host") or "").strip().lower()
    if _host_of(host) not in LOCAL_HOSTS:
        return False
    if (headers.get("sec-fetch-site") or "same-origin").lower() not in ("same-origin", "none"):
        return False
    for h in ("origin", "referer"):
        v = headers.get(h)
        if v:
            return urlsplit(v).netloc.lower() == host      # "null" and other sites fail here
    return True      # no Origin and no Referer: not a browser (command line, the scheduler)


def _body_json(body):
    if not body or not body.strip():
        return {}
    try:
        got = json.loads(body.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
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
        if not _local_request(headers):
            raise ApiError(403, "This dashboard only answers on this computer (localhost).")
        if method in ("GET", "HEAD"):
            return _get(path)
        if method == "POST":
            if not _same_origin(headers):
                raise ApiError(403, "This action can only be started from the dashboard itself.")
            if len(body or b"") > MAX_BODY:
                raise ApiError(413, "The request is too large.")
            return _post(path, _body_json(body))
        raise ApiError(405, "Method not allowed.")
    except ApiError as e:
        return _error(e.status, e.message)
    except Exception as e:
        traceback.print_exc()
        r = _error(500, f"Something went wrong on the server ({type(e).__name__}: {e}).")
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
        return _json({"batches": batches})
    if path.startswith("/api/batch/"):
        batch_id, tail = _batch_route(path)
        if tail == "":
            return _json(_with_rows(_load_batch(batch_id)))
        m = re.fullmatch(r"export\.(csv|tsv|xlsx)", tail)
        if m:
            return _export(_load_batch(batch_id), m.group(1), f"mesa_{batch_id}.{m.group(1)}")
    raise ApiError(404, "Not found.")


def _post(path, payload):
    if path == "/api/refresh":
        return start_refresh()
    if path == "/api/batch/build":
        batch_id = payload.get("batch_id")
        if batch_id is not None and not (isinstance(batch_id, str) and BATCH_ID.match(batch_id)):
            raise ApiError(400, "That batch name is not valid.")
        mod = _module("mesa.batch")
        with _write_lock:
            kw = {"check": True} if payload.get("check") is True else {}      # check=True opens every link once (slower, uses the network)
            try:
                batch = mod.build_batch(jobs_payload(full=True)["jobs"], make_ctx(), batch_id=batch_id, **kw)
            except Exception as e:
                raise _batch_error(e)
        return _json(_with_rows(batch))
    if path == "/api/export":
        fmt, ids = payload.get("format", "csv"), payload.get("ids")
        if fmt not in EXPORTS:
            raise ApiError(400, "Unknown export format.")
        if not isinstance(ids, list) or not all(isinstance(i, str) for i in ids):
            raise ApiError(400, "Send the list of jobs to export.")
        wanted = set(ids)
        jobs = [j for j in jobs_payload(full=True)["jobs"] if j.get("id") in wanted]
        return _export(jobs, fmt, f"mesa_jobs_{schema.today_ist().isoformat()}.{fmt}")
    if path.startswith("/api/batch/"):
        batch_id, tail = _batch_route(path)
        if tail == "ship":
            mod = _module("mesa.batch")
            with _write_lock:
                kw = {"allow_incomplete": True} if payload.get("allow_incomplete") is True else {}
                try:
                    batch = mod.ship_batch(batch_id, make_ctx(), **kw)
                except Exception as e:
                    raise _batch_error(e)
            if not batch:
                raise ApiError(404, "That batch does not exist.")
            return _json(_with_rows(batch))
    raise ApiError(404, "Not found.")
