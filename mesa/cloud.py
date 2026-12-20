"""Cloud copy of the published results, for the hosted dashboard (Supabase Storage, private bucket). Stdlib only.

The scraper keeps running on the owner's computer (home connection, signed-in boards). After each run it PUSHES the results;
before each run it PULLS what people changed on the hosted dashboard (Keep/Drop decisions, batches marked sent or edited,
the sent-openings ledger), so nothing done online is overwritten.

Files (object names in the bucket = file names under data/):
  jobs.json.gz        jobs.json, gzip; rejected jobs carry no description (keeps it small; the dashboard never shows it)
  run_health.json     last run
  decisions.json      Keep/Drop                    (written by the dashboard too)
  ledger.json         openings already sent         (written by the dashboard too)
  batches/<id>.json   batches                      (written by the dashboard too)

Env (.env locally, Vercel settings online): SUPABASE_URL, SUPABASE_SECRET_KEY. The key is never logged.
  python -m mesa.cloud push | pull | status
"""
import gzip, json, os, sys, urllib.error, urllib.parse, urllib.request
from pathlib import Path

BUCKET = "mesa-data"
SHARED = ("decisions.json", "ledger.json")
REJECTED_KEEP = {"id", "source", "url", "title", "company", "verdict", "checks", "reject_reason", "posted_at", "posted_precision", "age_days",
                 "age_days_at_run", "over_age", "locations", "role", "role_id", "level", "ctc", "dedupe_key", "notes", "is_repost", "work_mode"}          # both sides write these; batches/ too


def _env(name):
    v = os.environ.get(name)
    if v:
        return v
    try:
        from . import schema
        for line in (Path(schema.ROOT) / ".env").read_text(encoding="utf-8").splitlines():
            k, _, val = line.partition("=")
            if k.strip() == name:
                return val.strip()
    except OSError:
        pass
    return None


def configured():
    return bool(_env("SUPABASE_URL") and _env("SUPABASE_SECRET_KEY"))


def _req(method, path, data=None, ctype="application/json", extra=None, timeout=60):
    url, key = _env("SUPABASE_URL").rstrip("/"), _env("SUPABASE_SECRET_KEY")
    h = {"apikey": key, "Authorization": "Bearer " + key}
    if data is not None:
        h["Content-Type"] = ctype
    h.update(extra or {})
    req = urllib.request.Request(url + "/storage/v1/" + path, data=data, method=method, headers=h)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def ensure_bucket():
    st, body = _req("GET", f"bucket/{BUCKET}")
    if st == 200:
        return
    st, body = _req("POST", "bucket", json.dumps({"id": BUCKET, "name": BUCKET, "public": False}).encode())
    if st not in (200, 201) and b"already exists" not in body.lower():
        raise RuntimeError(f"could not create the storage bucket ({st}): {body[:200]!r}")


def put(name, data, ctype="application/json"):
    st, body = _req("POST", f"object/{BUCKET}/{urllib.parse.quote(name)}", data, ctype, {"x-upsert": "true", "cache-control": "no-cache"})
    if st not in (200, 201):
        raise RuntimeError(f"upload of {name} failed ({st}): {body[:200]!r}")


def get(name):
    st, body = _req("GET", f"object/authenticated/{BUCKET}/{urllib.parse.quote(name)}")
    if st == 200:
        return body
    if st in (400, 404):
        return None
    raise RuntimeError(f"download of {name} failed ({st}): {body[:200]!r}")


def delete(names):
    if names:
        _req("DELETE", f"object/{BUCKET}", json.dumps({"prefixes": list(names)}).encode())


def listing(prefix=""):
    """-> {name: updated_at} for objects under prefix ('' or 'batches/')."""
    st, body = _req("POST", f"object/list/{BUCKET}", json.dumps({"prefix": prefix, "limit": 1000, "sortBy": {"column": "name", "order": "asc"}}).encode())
    if st != 200:
        raise RuntimeError(f"listing failed ({st}): {body[:200]!r}")
    out = {}
    for o in json.loads(body):
        if o.get("id"):                                   # folders have no id
            out[prefix + o["name"]] = o.get("updated_at") or ""
    return out


def slim_jobs(doc):
    jobs = []
    for j in doc.get("jobs", []):
        if j.get("verdict") == "rejected":       # the Rejected tab shows title, company, board, date, place and the failed check only
            j = {k: v for k, v in j.items() if k in REJECTED_KEEP}
            j["checks"] = [c for c in j.get("checks") or [] if c.get("status") in ("fail", "review", "unknown")]
        jobs.append(j)
    return {**doc, "jobs": jobs}


def push(data_dir, log=print, shared=True):
    """Upload the results of a run. shared=True also uploads decisions/ledger/batches (after a pull, they are the merged copies)."""
    data_dir = Path(data_dir)
    ensure_bucket()
    jf = data_dir / "jobs.json"
    if jf.exists():
        raw = json.dumps(slim_jobs(json.loads(jf.read_text(encoding="utf-8"))), ensure_ascii=False, separators=(",", ":")).encode()
        put("jobs.json.gz", gzip.compress(raw, 6), "application/gzip")
        log(f"cloud: jobs uploaded ({len(raw) // 1024} KB before compression)")
    names = ["run_health.json"] + (list(SHARED) if shared else [])
    for n in names:
        f = data_dir / n
        if f.exists():
            put(n, f.read_bytes())
    if shared:
        bd = data_dir / "batches"
        n = 0
        for f in sorted(bd.glob("*.json")) if bd.exists() else []:
            put("batches/" + f.name, f.read_bytes()); n += 1
        log(f"cloud: {n} batches uploaded")


def pull(data_dir, log=print, everything=False):
    """Download what the hosted dashboard may have changed (decisions, ledger, batches). everything=True also jobs + health
    (used by the hosted dashboard itself)."""
    data_dir = Path(data_dir)
    (data_dir / "batches").mkdir(parents=True, exist_ok=True)
    got = 0
    names = list(SHARED) + (["run_health.json"] if everything else [])
    for n in names:
        b = get(n)
        if b is not None:
            (data_dir / n).write_bytes(b); got += 1
    for name in listing("batches/"):
        b = get(name)
        if b is not None:
            (data_dir / name).write_bytes(b); got += 1
    if everything:
        b = get("jobs.json.gz")
        if b is not None:
            (data_dir / "jobs.json").write_bytes(gzip.decompress(b)); got += 1
    log(f"cloud: {got} files downloaded")
    return got


if __name__ == "__main__":
    from . import schema
    cmd = (sys.argv[1:] or ["status"])[0]
    if not configured():
        print("cloud: SUPABASE_URL / SUPABASE_SECRET_KEY not set"); sys.exit(1)
    if cmd == "push":
        push(schema.DATA)
    elif cmd == "pull":
        pull(schema.DATA)
    else:
        ensure_bucket()
        print(json.dumps({**listing(""), **listing("batches/")}, indent=1))
