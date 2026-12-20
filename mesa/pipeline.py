"""One sourcing run:  boards -> cheap checks -> JD fetch -> enrichment -> duplicate check -> verdict -> data/jobs.json + data/run_health.json

Run by hand:   python -m mesa.pipeline [--only linkedin,naukri] [--no-batch] [--resume]
The server calls run() for "Refresh now"; the Windows scheduled task calls it every 6 hours.
"""
import ctypes, os, sys, threading, time, traceback
from datetime import date, timedelta
from . import schema
from .context import Ctx

PROGRESS = {"running": False, "step": "", "log": [], "started": None, "finished": None, "error": None}
_LOCK = threading.Lock()
LOCKFILE = schema.CACHE / "run.lock"
LOCK_MAX_SECONDS = 6 * 3600          # a lock older than this is ignored even if its process still exists (a hung run)
CHECKPOINT = "last_fetch.json"       # board results of the run in progress, so a killed run can resume without re-reading the boards
CHECKPOINT_MAX_SECONDS = 6 * 3600
JD_CACHE = "jd_cache.json"           # full job descriptions already read, so a posting's page is read once, not every 6 hours
JD_KEEP_DAYS = 21
JD_FIELDS = ("description", "description_complete", "experience_text", "ctc_text", "work_mode_hint", "is_repost", "original_posted_at", "applicants", "closed")
READABLE = ("ok", "partial")         # board statuses after which it is safe to open that board's job pages


def _log(msg):
    PROGRESS["step"] = msg
    PROGRESS["log"] = (PROGRESS["log"] + [f"{time.strftime('%H:%M:%S')} {msg}"])[-80:]
    print(f"{time.strftime('%H:%M:%S')} {msg}", flush=True)


def _pid_alive(pid):
    if os.name != "nt":
        try: os.kill(pid, 0); return True
        except OSError: return False
    h = ctypes.windll.kernel32.OpenProcess(0x1000, False, int(pid))          # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return False
    code = ctypes.c_ulong()
    ok = ctypes.windll.kernel32.GetExitCodeProcess(h, ctypes.byref(code))
    ctypes.windll.kernel32.CloseHandle(h)
    return bool(ok) and code.value == 259                                    # STILL_ACTIVE


def _acquire():
    """One run at a time across processes (scheduler, server button, command line). A lock left by a killed run is taken over."""
    if not _LOCK.acquire(blocking=False):
        return False
    schema.CACHE.mkdir(parents=True, exist_ok=True)
    try:
        if LOCKFILE.exists():
            try: pid = int(LOCKFILE.read_text(encoding="utf-8").strip() or 0)
            except ValueError: pid = 0
            fresh = time.time() - LOCKFILE.stat().st_mtime < LOCK_MAX_SECONDS
            if fresh and pid and pid != os.getpid() and _pid_alive(pid):
                _LOCK.release(); return False
        LOCKFILE.write_text(str(os.getpid()), encoding="utf-8")
        return True
    except Exception:
        _LOCK.release(); raise


def _release():
    try: LOCKFILE.unlink()
    except OSError: pass
    _LOCK.release()


def _n_unknown(j):
    return sum(1 for c in j.get("checks", []) if c["status"] == "unknown")


def _failed(j):
    return bool(j.get("_error")) or any(c["status"] == "fail" for c in j.get("checks", []))


def _first_fail(j):
    return next((c["id"] for c in j.get("checks", []) if c["status"] == "fail"), None)


def _each(jobs, fn, what, errors):
    """Run fn(job) for every job; one malformed posting is set aside with a reason instead of stopping the run."""
    for j in jobs:
        try:
            fn(j)
        except Exception as e:
            j["_error"] = f"Could not be processed ({what}): {type(e).__name__}: {str(e)[:120]}"
            errors.append(f"{what}: {j.get('id')}: {type(e).__name__}: {str(e)[:160]}")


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
        if any(c["status"] == "review" for c in j.get("checks", [])) and not any(str(n).startswith("Kept by a person") for n in j.get("notes") or []): bad.append(f"qualified with a check awaiting review: {tag}")
        if not (j.get("url") or "").startswith("http"): bad.append(f"no link: {tag}")
        if not j.get("posted_at"): bad.append(f"no post date: {tag}")
        elif not 0 <= (ctx.today - date.fromisoformat(j["posted_at"])).days <= cap: bad.append(f"post date outside 0-{cap} days: {tag}")
        if not j.get("locations") or not set(j["locations"]) <= allowed: bad.append(f"location not allowed: {tag} {j.get('locations')}")
        if not j.get("role_id") or not j.get("level"): bad.append(f"no role or level: {tag}")
        if (j.get("ctc") or {}).get("max_lpa") is not None and j["ctc"]["max_lpa"] < ctx.rules["ctc"]["min_lpa"]: bad.append(f"CTC below floor: {tag}")
        if not j.get("dedupe_key"): bad.append(f"no dedupe key: {tag}")
        if j.get("closed"): bad.append(f"posting is closed: {tag}")
    return bad


def _carry_over(prev, raw, ctx):
    """Postings published last time that no board returned this time (a blocked board, a board that reads a different slice of its
    searches each run, or --only). They are kept while still inside the age window, as raw fields only: every check runs again today.
    Postings that failed checks 1-4 are not carried: title, city and listed CTC do not change, and age only gets worse."""
    out, cutoff = [], (ctx.today - timedelta(days=ctx.rules["post_age"]["max_days"])).isoformat()
    for p in prev:
        if p.get("id") in raw or p.get("fixture") or not p.get("posted_at") or p["posted_at"] < cutoff:
            continue
        if p.get("verdict") == "rejected" and _first_fail(p) in schema.CHEAP_CHECKS + [None]:
            continue
        c = {k: p.get(k) for k in schema.RAW_FIELDS}
        c["description"] = c.get("description") or ""
        c["description_complete"] = bool(c["description"]) and bool(p.get("description_complete"))   # never claim a JD that is not here
        c["company_hints"] = c.get("company_hints") or {}; c["locations_raw"] = c.get("locations_raw") or []
        c["carried_over"] = True
        if p.get("closed"): c["closed"] = True
        out.append(c)
    return out


def _jd_restore(jobs, ctx):
    cache = schema.read_json(ctx.cache / JD_CACHE, {}) or {}
    n = 0
    for j in jobs:
        e = cache.get(j["id"])
        if e and e.get("description") and not j.get("description_complete") and len(e["description"]) >= len(j.get("description") or ""):
            for k in JD_FIELDS:
                if e.get(k) not in (None, "") or k == "description_complete":
                    j[k] = e.get(k) if k != "ctc_text" else (j.get("ctc_text") or e.get(k))
            n += 1
    return n


def _jd_save(jobs, ctx):
    cache = schema.read_json(ctx.cache / JD_CACHE, {}) or {}
    keep_from = (ctx.today - timedelta(days=JD_KEEP_DAYS)).isoformat()
    cache = {k: v for k, v in cache.items() if (v.get("saved") or "") >= keep_from}
    for j in jobs:
        if j.get("description"):
            cache[j["id"]] = {**{k: j.get(k) for k in JD_FIELDS}, "saved": ctx.today.isoformat()}
    schema.write_json(ctx.cache / JD_CACHE, cache)


def run(ctx=None, only=None, build_batch=True, resume=False):
    if not _acquire():
        raise RuntimeError("A run is already in progress.")
    PROGRESS.update(running=True, started=schema.now_iso(), finished=None, error=None, log=[])
    try:
        from . import rules, sources, enrich
        ctx = ctx or Ctx(log=_log)
        errors = []
        health = {"started_at": schema.now_iso(), "finished_at": None, "today": ctx.today.isoformat(), "only": only, "boards": {}, "funnel": {}, "errors": errors}

        ckpt = ctx.cache / CHECKPOINT
        saved = schema.read_json(ckpt, None) if resume else None
        if saved and saved.get("today") == ctx.today.isoformat() and saved.get("only") == only and time.time() - saved.get("at", 0) < CHECKPOINT_MAX_SECONDS:
            results = saved["results"]; health["resumed"] = True
            _log("Resuming with the board results fetched earlier today (no board is read again)")
        else:
            _log("Reading job boards ...")
            results = sources.run(ctx, only=only)
            schema.write_json(ckpt, {"at": time.time(), "today": ctx.today.isoformat(), "only": only, "results": results})
        raw = {}
        for key, r in results.items():
            health["boards"][key] = {k: v for k, v in r.items() if k != "jobs"}
            for j in r.get("jobs") or []:
                if isinstance(j, dict) and j.get("id"):
                    raw.setdefault(j["id"], j)
        jobs = list(raw.values())
        _log(f"{len(jobs)} postings from {sum(1 for r in results.values() if r.get('jobs'))} boards")

        prev = (schema.read_json(ctx.data / schema.JOBS_FILE, {}) or {}).get("jobs", [])
        carried = _carry_over(prev, raw, ctx)
        jobs += carried
        if carried: _log(f"{len(carried)} postings carried over from the last run (still inside the age window, not returned by a board this time)")

        _log("Checks 1-4: title, post age, location, CTC ...")
        _each(jobs, lambda j: rules.apply_cheap_checks(j, ctx), "checks 1-4", errors)
        alive = [j for j in jobs if not _failed(j)]
        _log(f"{len(alive)} of {len(jobs)} pass the first four checks")

        restored = _jd_restore(alive, ctx)
        # job pages are opened only on boards that were read without trouble in this run (never on a blocked board, never outside --only)
        readable = {k for k, r in results.items() if r.get("status") in READABLE}
        need = [j for j in alive if not j.get("description_complete") and j["source"] in readable]
        _log(f"Reading full job descriptions: {len(need)} to read, {restored} already on file ...")
        try:
            health["details"] = sources.details(need, ctx) if need else {}
        except Exception as e:
            health["details"] = {}; errors.append(f"job pages: {type(e).__name__}: {str(e)[:200]}")
        _jd_save(alive, ctx)

        def after_jd(j):
            if j.get("closed"):
                schema.check(j, "age", "fail", "The posting says it is no longer accepting applications.")
                return
            rules.recheck_with_jd(j, ctx)
        _each(alive, after_jd, "JD re-check", errors)
        alive = [j for j in alive if not _failed(j)]

        _log(f"Checks 5-7: education, company, agency for {len(alive)} postings ...")
        try:
            health["enrich"] = enrich.run(alive, ctx)
            errors += [f"enrichment: {e}" for e in (health["enrich"] or {}).get("errors", [])]
        except Exception as e:
            errors.append(f"enrichment stopped: {type(e).__name__}: {str(e)[:200]}")
            for j in alive:
                j.setdefault("_error", "Could not be processed (enrichment stopped)")

        # founders from top colleges (rules.json > founders): never rejects; feeds the batch preference, the tag and the filter
        try:
            from .enrich import founders
            live = [j for j in alive if not _failed(j)]
            _log(f"Founders: looking for IIT / IIM / ISB / Ivy League and similar founders at {len({j.get('company') for j in live})} companies ...")
            health["founders"] = founders.run(live, ctx)
            errors += [f"founders: {e}" for e in health["founders"].get("errors", [])]
        except Exception as e:
            errors.append(f"founders lookup stopped: {type(e).__name__}: {str(e)[:200]}")
        # company research with Claude (web search): what it does, size, funding, investors, founders and their colleges
        try:
            from .enrich import claude_research
            live = [j for j in alive if not _failed(j)]
            _log(f"Company research with Claude for {len({j.get('company') for j in live})} companies (new ones only; others from the 30-day cache) ...")
            health["claude_research"] = claude_research.run(live, ctx)
            errors += [f"claude research: {e}" for e in health["claude_research"].get("errors", [])[:10]]
        except Exception as e:
            errors.append(f"claude research stopped: {type(e).__name__}: {str(e)[:200]}")

        # check 8: duplicates. Best copy of an opening first, so the weaker copy is the one marked duplicate.
        prio = {k: b.get("priority", 99) for k, b in ctx.rules["boards"].items()}
        from . import batch
        ledger = batch.Ledger(ctx.data / schema.LEDGER_FILE).openings        # raises if the ledger is missing while shipped batches exist
        seen = set()
        order = sorted([j for j in alive if not _failed(j)], key=lambda j: (any(c["status"] == "review" for c in j["checks"]), _n_unknown(j), prio.get(j["source"], 99), -(len(j.get("description") or ""))))
        _each(order, lambda j: rules.check_duplicate(j, seen, ledger), "duplicate check", errors)

        def fin(j):
            if j.get("_error"):
                j.update(verdict="rejected", reject_reason=j["_error"], notes=[j["_error"]]); j.setdefault("checks", [])
            else:
                rules.finalize(j)
            if j["verdict"] == "rejected" and _first_fail(j) in schema.CHEAP_CHECKS + [None]:
                j["description"] = ""; j["description_complete"] = False        # not needed again, keeps the file small
        _each(jobs, fin, "verdict", errors)
        # a person's Keep / Drop on the review queue (data/decisions.json, written by the dashboard) is final for that posting
        decisions = schema.read_json(ctx.data / "decisions.json", {}) or {}
        for j in jobs:
            d = decisions.get(j.get("id")) or {}
            if j.get("verdict") == "review" and d.get("decision") == "keep":
                j["verdict"] = "qualified"; j["notes"] = [f"Kept by a person on {str(d.get('at', ''))[:10]}"] + (j.get("notes") or [])
            elif j.get("verdict") in ("review", "qualified") and d.get("decision") == "drop":
                j["verdict"] = "rejected"; j["reject_reason"] = "Dropped by a person" + (f": {d['note']}" if d.get("note") else "")
        jobs = [j for j in jobs if j.get("verdict") in schema.VERDICTS]

        bad = invariants(jobs, ctx)
        funnel = {"scraped": len(raw), "carried_over": len(carried), "evaluated": len(jobs)}
        for v in schema.VERDICTS:
            funnel[v] = sum(1 for j in jobs if j["verdict"] == v)
        funnel["rejected_by_check"] = {c: sum(1 for j in jobs if j["verdict"] == "rejected" and _first_fail(j) == c) for c in schema.CHECK_IDS}
        funnel["rejected_other"] = sum(1 for j in jobs if j["verdict"] == "rejected" and _first_fail(j) is None)
        funnel["qualified_by_board"] = {k: sum(1 for j in jobs if j["verdict"] == "qualified" and j["source"] == k) for k in ctx.rules["boards"]}
        health.update(funnel=funnel, finished_at=schema.now_iso())
        if bad:
            errors += bad[:50]
            schema.write_json(ctx.data / "run_health_rejected.json", health)
            raise RuntimeError(f"Run not published: {len(bad)} qualified jobs break an invariant, e.g. {bad[0]}. The previous results were kept.")
        rank = {"qualified": 0, "review": 1, "rejected": 2}
        jobs.sort(key=lambda j: str(j.get("posted_at") or ""), reverse=True)        # newest first (ISO dates sort as text) ...
        jobs.sort(key=lambda j: rank[j["verdict"]])                                    # ... within qualified, review, rejected
        schema.write_json(ctx.data / schema.JOBS_FILE, {"generated_at": schema.now_iso(), "today": ctx.today.isoformat(), "jobs": jobs})
        _log(f"Published: {funnel['qualified']} qualified, {funnel['review']} for review, {funnel['rejected']} rejected")
        try: ckpt.unlink()
        except OSError: pass

        if build_batch:
            try:
                todays = [x for x in batch.list_batches(ctx) if x.get("sourcing_day") == ctx.today.isoformat()]
                if todays:            # never rebuild a draft behind an open page (review R3 F1): staff build again by hand
                    _log(f"Batch for today already exists ({todays[0]['batch_id']}); not rebuilt automatically")
                    raise StopIteration
                b = batch.build_batch(jobs, ctx)
                health["batch"] = {k: b.get(k) for k in ("batch_id", "count", "complete", "shortfall_reason", "boards")}
                _log(f"Draft batch {b['batch_id']}: {len(b['jobs'])} of {ctx.rules['batch']['size']}" + ("" if b.get("complete") else f" ({b.get('shortfall_reason')})"))
            except StopIteration:
                pass
            except Exception as e:
                errors.append(f"batch: {type(e).__name__}: {str(e)[:200]}"); _log(f"Batch not built: {e}")
        schema.write_json(ctx.data / schema.HEALTH_FILE, health)
        return health
    except Exception as e:
        PROGRESS["error"] = str(e)
        traceback.print_exc()
        raise
    finally:
        PROGRESS.update(running=False, finished=schema.now_iso())
        _release()


if __name__ == "__main__":
    only = None
    if "--only" in sys.argv:
        only = sys.argv[sys.argv.index("--only") + 1].split(",")
    for a in sys.argv[1:]:
        if a.startswith("--only="): only = a.split("=", 1)[1].split(",")
    try:
        run(only=only, build_batch="--no-batch" not in sys.argv, resume="--resume" in sys.argv)
    except Exception as e:
        print(f"FAILED: {e}"); sys.exit(1)
