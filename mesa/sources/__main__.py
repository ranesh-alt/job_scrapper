"""Rationed live run of the adapters, for a human to look at.

    python -m mesa.sources                      every board, real budgets from rules.json
    python -m mesa.sources linkedin cutshort    only these boards
    python -m mesa.sources --cap 5              at most 5 search pages per board (and 5 job / company views with --details)
    python -m mesa.sources --cap 5 --details 5  then read up to 5 job pages per board
    python -m mesa.sources --out summary.json   also write the summary as JSON

--cap uses its own budget file (cache/budget_smoke_*.json) so a test never eats the scheduled run's daily budget.
"""
import copy, json, sys, time

from .. import schema
from ..context import Ctx
from . import ADAPTERS, common, details, run


def capped_ctx(cap=None, tag="smoke"):
    rules = copy.deepcopy(schema.load_rules())
    if cap is not None:
        def squeeze(d):
            for k, v in list(d.items()):
                if isinstance(v, dict):
                    squeeze(v)
                elif k.startswith("max_"):
                    d[k] = min(v, cap)
        squeeze(rules["pacing"])
    ctx = Ctx(rules=rules)
    if cap is not None:
        ctx._budget_file = ctx.cache / f"budget_{tag}_{int(time.time())}.json"
    return ctx


def summarise(result):
    jobs = result.get("jobs") or []
    n = len(jobs) or 1
    return {"status": result["status"], "reason": result.get("reason", ""), "jobs": len(jobs),
            "with_post_date": round(sum(1 for j in jobs if j["posted_at"]) / n, 2) if jobs else None,
            "date_precision": {p: sum(1 for j in jobs if j["posted_precision"] == p) for p in ("exact", "relative", "unknown")},
            "full_jd_from_listing": round(sum(1 for j in jobs if j["description_complete"]) / n, 2) if jobs else None,
            "with_ctc_text": round(sum(1 for j in jobs if j["ctc_text"]) / n, 2) if jobs else None,
            "sample_titles": [f"{j['title']} | {j['company']}" for j in jobs[:3]], "stats": result.get("stats", {})}


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    def opt(name, cast=str):
        if name in argv:
            i = argv.index(name)
            v = cast(argv[i + 1])
            del argv[i:i + 2]
            return v
        return None
    cap, n_details, out = opt("--cap", int), opt("--details", int), opt("--out")
    only = [a for a in argv if a in ADAPTERS] or None
    ctx = capped_ctx(cap)
    made = [ctx._budget_file] if cap is not None else []      # smoke budget files are removed again at the end
    results = run(ctx, only)
    summary = {k: summarise(r) for k, r in results.items()}
    if n_details:
        dctx = capped_ctx(n_details, "smoke_details")       # blocks are shared through cache/blocks.json: a walled board is not visited again
        made.append(dctx._budget_file)
        for k, r in results.items():
            todo = [j for j in r["jobs"] if not j["description_complete"]]
            todo.sort(key=lambda j: not common.title_wanted(j["title"], ctx.rules))
            todo = todo[:n_details]
            if not todo:
                summary[k]["details"] = {"read": 0, "skipped": 0, "status": "ok", "reason": "nothing to read: " + ("listing carried the JD" if r["jobs"] else "no jobs")}
                continue
            d = details(todo, dctx).get(k, {})
            d["full_jd_after"] = sum(1 for j in todo if j["description_complete"])
            d["sample"] = [{"title": j["title"], "posted_at": j["posted_at"], "precision": j["posted_precision"], "is_repost": j["is_repost"], "jd_chars": len(j["description"]),
                            "ctc_text": j["ctc_text"], "applicants": j["applicants"], "hints": sorted(j["company_hints"])} for j in todo[:3]]
            summary[k]["details"] = d
    for f in made:
        if "budget_smoke" in f.name:
            f.unlink(missing_ok=True)
    text = json.dumps(summary, ensure_ascii=False, indent=1)
    print(text)
    if out:
        with open(out, "w", encoding="utf-8") as f:
            f.write(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
