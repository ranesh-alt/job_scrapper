"""One sourcing run:  boards -> cheap checks -> JD fetch -> enrichment -> duplicate check -> verdict -> data/jobs.json + data/run_health.json

Run by hand:   python -m mesa.pipeline [--only linkedin,naukri] [--no-batch]
The server calls run() for "Refresh now"; the Windows scheduled task calls it every 6 hours.
"""
import os, sys, threading, time, traceback
from datetime import date
from . import schema
from .context import Ctx

PROGRESS = {"running": False, "step": "", "log": [], "started": None, "finished": None, "error": None}
_LOCK = threading.Lock()
LOCKFILE = schema.CACHE / "run.lock"
LOCK_STALE_SECONDS = 3 * 3600


def _log(msg):
    PROGRESS["step"] = msg
    PROGRESS["log"] = (PROGRESS["log"] + [f"{time.strftime('%H:%M:%S')} {msg}"])[-80:]
    print(msg, flush=True)


def _acquire():
    """One run at a time across processes (scheduler, server button, command line)."""
    if not _LOCK.acquire(blocking=False):
        return False
    schema.CACHE.mkdir(parents=True, exist_ok=True)
    if LOCKFILE.exists() and time.time() - LOCKFILE.stat().st_mtime < LOCK_STALE_SECONDS:
        _LOCK.release(); return False
    LOCKFILE.write_text(str(os.getpid()), encoding="utf-8")
    return True


def _release():
    try: LOCKFILE.unlink()
    except FileNotFoundError: pass
    _LOCK.release()


def _n_unknown(j):
    return sum(1 for c in j.get("checks", []) if c["status"] == "unknown")


def _failed(j):
    return any(c["status"] == "fail" for c in j.get("checks", []))


def invariants(jobs, ctx):
    """Last gate before publishing. A qualified job that breaks one of these is a bug, so the run is not published."""
    bad, cap, allowed = [], ctx.rules["post_age"]["max_days"], set(ctx.rules["locations"]["allowed"]) | {ctx.rules["locations"]["remote_india"]["label"]}
    for j in jobs:
        if j.get("verdict") != "qualified":
            continue
        tag = f"{j.get('title')} @ {j.get('company')}"
        ids = [c["id"] for c in j.get("checks", [])]
        if ids != schema.CHECK_IDS: bad.append(f"checks missing or out of order: {tag}")
        if _failed(j): bad.append(f"qualified with a failed check: {tag}")
        if not (j.get("url") or "").startswith("http"): bad.append(f"no link: {tag}")
        if not j.get("posted_at"): bad.append(f"no post date: {tag}")
        elif (ctx.today - date.fromisoformat(j["posted_at"])).days > cap: bad.append(f"older than {cap} days: {tag}")
        if not j.get("locations") or not set(j["locations"]) <= allowed: bad.append(f"location not allowed: {tag} {j.get('locations')}")
        if not j.get("role_id") or not j.get("level"): bad.append(f"no role or level: {tag}")
        if (j.get("ctc") or {}).get("max_lpa") is not None and j["ctc"]["max_lpa"] < ctx.rules["ctc"]["min_lpa"]: bad.append(f"CTC below floor: {tag}")
    return bad


def run(ctx=None, only=None, build_batch=True, resume=False):
    if not _acquire():
        raise RuntimeError("A run is already in progress.")
    PROGRESS.update(running=True, started=schema.now_iso(), finished=None, error=None, log=[])
    try:
        from . import rules, sources, enrich
        ctx = ctx or Ctx(log=_log)
        health = {"started_at": schema.now_iso(), "finished_at": None, "today": ctx.today.isoformat(), "boards": {}, "funnel": {}, "errors": []}

        _log("Reading job boards ...")
        ckpt = ctx.cache / "last_fetch.json"
        saved = schema.read_json(ckpt, None) if resume else None
        if saved and saved.get("today") == ctx.today.isoformat() and saved.get("only") == only and time.time() - saved.get("at", 0) < 4 * 3600:
            results = saved["results"]
            _log("Resuming from the board results fetched earlier in this run window (no board is re-read)")
        else:
            results = sources.run(ctx, only=only)
            schema.write_json(ckpt, {"at": time.time(), "today": ctx.today.isoformat(), "only": only, "results": results})   # a crash after this point does not cost a re-scrape
        raw = {}
        for key, r in results.items():
            health["boards"][key] = {k: v for k, v in r.items() if k != "jobs"}
            for j in r.get("jobs") or []:
                raw.setdefault(j["id"], j)
        jobs = list(raw.values())
        _log(f"{len(jobs)} postings from {sum(1 for r in results.values() if r.get('jobs'))} boards")

        # boards that were not read this run (blocked, needs sign-in, --only): carry their still-fresh jobs over from the last run
        prev = (schema.read_json(ctx.data / schema.JOBS_FILE, {}) or {}).get("jobs", [])
        ran_ok = {k for k, r in results.items() if r.get("status") in ("ok", "partial") and r.get("jobs")}
        carried = []
        for p in prev:
            if p["id"] in raw or p["source"] in ran_ok or p.get("fixture"):
                continue
            c = {k: p.get(k) for k in schema.RAW_FIELDS}      # raw fields only: every check is run again today
            c["description"] = c.get("description") or ""; c["carried_over"] = True
            carried.append(c)
        jobs += carried
        if carried: _log(f"{len(carried)} postings carried over from boards not read this run")

        _log("Checks 1-4: title, post age, location, CTC ...")
        for j in jobs:
            rules.apply_cheap_checks(j, ctx)
        alive = [j for j in jobs if not _failed(j)]
        _log(f"{len(alive)} of {len(jobs)} pass the first four checks")

        _log("Reading full job descriptions ...")
        need = [j for j in alive if not j.get("description_complete")]
        health["details"] = sources.details(need, ctx) if need else {}
        for j in alive:
            rules.recheck_with_jd(j, ctx)
        alive = [j for j in alive if not _failed(j)]

        _log(f"Checks 5-7: education, company, agency for {len(alive)} postings ...")
        health["enrich"] = enrich.run(alive, ctx)

        # check 8: duplicates. Best copy of an opening first, so the weaker copy is the one marked duplicate.
        prio = {k: b.get("priority", 99) for k, b in ctx.rules["boards"].items()}
        ledger = (schema.read_json(ctx.data / schema.LEDGER_FILE, {}) or {}).get("openings", {})
        seen = set()
        for j in sorted([j for j in alive if not _failed(j)], key=lambda j: (any(c["status"] == "review" for c in j["checks"]), _n_unknown(j), prio.get(j["source"], 99), -(len(j.get("description") or "")))):
            rules.check_duplicate(j, seen, ledger)
        for j in jobs:
            rules.finalize(j)
            j.pop("description", None) if j["verdict"] == "rejected" else None     # keep the file small: rejected jobs do not need their JD

        bad = invariants(jobs, ctx)
        funnel = {"scraped": len(raw), "carried_over": len(carried), "evaluated": len(jobs)}
        for v in schema.VERDICTS:
            funnel[v] = sum(1 for j in jobs if j["verdict"] == v)
        funnel["rejected_by_check"] = {c: sum(1 for j in jobs if j["verdict"] == "rejected" and j["checks"] and j["checks"][-1]["id"] == c and j["checks"][-1]["status"] == "fail") for c in schema.CHECK_IDS}
        health.update(funnel=funnel, finished_at=schema.now_iso())
        if bad:
            health["errors"] = bad[:50]
            schema.write_json(ctx.data / "run_health_rejected.json", health)
            raise RuntimeError(f"Run not published: {len(bad)} qualified jobs break an invariant, e.g. {bad[0]}. The previous results were kept.")
        order = {"qualified": 0, "review": 1, "rejected": 2}
        jobs.sort(key=lambda j: (order[j["verdict"]], -(date.fromisoformat(j["posted_at"]).toordinal() if j.get("posted_at") else 0)))
        schema.write_json(ctx.data / schema.JOBS_FILE, {"generated_at": schema.now_iso(), "today": ctx.today.isoformat(), "jobs": jobs})
        schema.write_json(ctx.data / schema.HEALTH_FILE, health)
        _log(f"Published: {funnel['qualified']} qualified, {funnel['review']} for review, {funnel['rejected']} rejected")

        if build_batch:
            try:
                from . import batch
                b = batch.build_batch(jobs, ctx)
                _log(f"Draft batch {b['batch_id']}: {len(b['jobs'])} of {ctx.rules['batch']['size']}" + ("" if b.get("complete") else f" ({b.get('shortfall_reason')})"))
            except Exception as e:
                _log(f"Batch not built: {e}")
        return health
    except Exception as e:
        PROGRESS["error"] = str(e)
        traceback.print_exc()
        raise
    finally:
        PROGRESS.update(running=False, finished=schema.now_iso())
        _release()


if __name__ == "__main__":
    only = next((a.split("=", 1)[1].split(",") for a in sys.argv[1:] if a.startswith("--only=")), None)
    if "--only" in sys.argv:
        only = sys.argv[sys.argv.index("--only") + 1].split(",")
    try:
        run(only=only, build_batch="--no-batch" not in sys.argv, resume="--resume" in sys.argv)
    except Exception as e:
        print(f"FAILED: {e}"); sys.exit(1)
