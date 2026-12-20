"""Job-board adapters. See docs/CONTRACT.md > "B. Sources" and docs/notes/B.md.

    ADAPTERS                      {board key: module}
    adapter.fetch(ctx)            cheap listing / search pages -> {"key", "status", "reason", "jobs", "stats"}
    adapter.fetch_details(jobs, ctx)   job pages for the jobs given (survivors of the cheap checks)
    run(ctx, only=None)           every board, one after another; one failing never stops the others
    details(jobs, ctx)            dispatches jobs to their board's fetch_details

    python -m mesa.sources [board ...] [--cap N]     rationed live run that prints a per-board summary
"""
import time

from . import common, session
from . import wellfound, iimjobs, linkedin, instahyre, cutshort, naukri, ycombinator, company_board, google_search

ADAPTERS = {
    "wellfound": wellfound, "iimjobs": iimjobs, "linkedin": linkedin, "instahyre": instahyre,
    "cutshort": cutshort, "naukri": naukri, "ycombinator": ycombinator, "google_search": google_search,
    "company_board": company_board,
}


def _failed(key, e, t0):
    return {"key": key, "status": "error", "reason": f"{e.__class__.__name__}: {str(e)[:300]}", "jobs": [],
            "stats": {"searches": 0, "pages": 0, "cards": 0, "logged_in": False, "seconds": round(time.time() - t0, 1)}}


def run(ctx, only=None):
    """Fetch every board in rules.json priority order. Returns {key: result}."""
    boards = ctx.rules.get("boards", {})
    keys = sorted((k for k in ADAPTERS if not only or k in only), key=lambda k: boards.get(k, {}).get("priority", 99))
    out = {}
    for k in keys:
        t0 = time.time()
        try:
            r = ADAPTERS[k].fetch(ctx)
            if not isinstance(r, dict) or "status" not in r:
                raise TypeError("adapter returned no result")
        except Exception as e:                          # belt and braces: adapters already catch their own errors
            r = _failed(k, e, t0)
        out[k] = r
        ctx.log(f"[sources] {k}: {r['status']}" + (f" ({r['reason']})" if r.get("reason") else "") + f", {len(r.get('jobs') or [])} jobs")
    return out


def details(jobs, ctx):
    """Read job pages for these jobs, board by board. Returns {key: {"read", "skipped", "status", "reason"}}."""
    groups = {}
    for j in jobs:
        groups.setdefault(j.get("source"), []).append(j)
    out = {}
    for k, js in groups.items():
        if k not in ADAPTERS:
            out[k] = {"read": 0, "skipped": len(js), "status": "error", "reason": f"no adapter for source '{k}'"}
            continue
        try:
            out[k] = ADAPTERS[k].fetch_details(js, ctx)
        except Exception as e:
            out[k] = {"read": 0, "skipped": len(js), "status": "error", "reason": f"{e.__class__.__name__}: {str(e)[:300]}"}
    return out
