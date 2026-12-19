"""Offline sanity report: company.profile + company.assess over the real companies v1 collected (cache/jobs.json).

    PYTHONIOENCODING=utf-8 python -m mesa.enrich.report [sample size] [seed]

Reads only cache/. No network. Prints counts, coverage and a sample table (markdown) for docs/notes/C.md.
"""
import random, sys
from collections import Counter

from .. import schema
from ..context import Ctx
from . import company, names

V1_SOURCE = {"linkedin": "linkedin", "naukri": "naukri", "wellfound": "wellfound", "yc": "ycombinator", "cutshort": "cutshort"}


def adapt(v1, li_cache):
    """A v1 job -> a schema job with company_hints. v1 merged AmbitionBox / Tracxn numbers into headcount_n without saying so,
    so the number is passed on as the board's own only when the LinkedIn cache confirms it came from the LinkedIn page."""
    src = V1_SOURCE.get(v1.get("source"), "company_board")
    j = schema.new_job(src, v1.get("id"), v1.get("url"), v1.get("title"), v1.get("organization"), company_url=v1.get("organization_url") or None)
    hints = {}
    confirmed = src == "linkedin" and (li_cache.get(v1.get("organization_url")) or {}).get("headcount") == v1.get("headcount_n")
    if v1.get("headcount_n") is not None and confirmed:
        hints["headcount"] = v1["headcount_n"]
    for mine, theirs in (("founded", "org_founded"), ("company_type", "org_type"), ("industry", "org_industry")):
        if v1.get(theirs):
            hints[mine] = v1[theirs]
    j["company_hints"] = hints
    return j


def main(argv):
    n, seed = (int(argv[0]) if argv else 30), (int(argv[1]) if len(argv) > 1 else 7)
    ctx = Ctx(live=False, log=lambda *a: None)
    v1 = schema.read_json(ctx.cache / "jobs.json", {"jobs": []})["jobs"]
    li = schema.read_json(ctx.cache / "li_company.json", {})
    seen, rows = set(), []
    for x in v1:
        k = names.key(x.get("organization") or "")
        if not k or k in seen:
            continue
        seen.add(k)
        j = adapt(x, li)
        p = company.profile(j, ctx)
        status, detail, notes = company.assess(p, ctx.rules)
        rows.append((p, status, detail, notes, x))
    total = len(rows)
    c = Counter(r[1] for r in rows)
    print(f"companies: {total} (from {len(v1)} v1 jobs)")
    print(f"company check: pass {c['pass']}, fail {c['fail']}, unknown {c['unknown']}")
    cov = lambda f: sum(1 for r in rows if f(r[0]))
    pct = lambda k: f"{k} of {total} ({100 * k // max(total, 1)}%)"
    print("headcount band found:", pct(cov(lambda p: p["headcount_band"])))
    print("  by source:", dict(Counter(r[0]["headcount_source"] for r in rows if r[0]["headcount_band"]).most_common()))
    print("funding stage found:", pct(cov(lambda p: p["funding_stage"])))
    print("  by stage:", dict(Counter(r[0]["funding_stage"] for r in rows if r[0]["funding_stage"]).most_common()))
    print("  by source:", dict(Counter(r[0]["funding_source"] for r in rows if r[0]["funding_stage"]).most_common()))
    print("  money raised known but no stage:", cov(lambda p: p["raised_usd"] and not p["funding_stage"]))
    print("one-line description found:", pct(cov(lambda p: p["about"])))
    print("on Mesa list:", cov(lambda p: p["on_mesa_list"]), "| scaled-startup list:", cov(lambda p: p["scaled_startup"]), "| MNC / legacy list:", cov(lambda p: p["legacy_or_mnc"]))
    why = Counter()
    for p, status, detail, notes, x in rows:
        if status == "fail":
            why["MNC / legacy list" if "MNC / legacy" in detail else "company type" if detail.startswith("Company type") else "legacy industry" if detail.startswith("Industry")
                else "founded before the cut-off" if detail.startswith("Founded") else "over the headcount cap"] += 1
    print("fail reasons:", dict(why.most_common()))
    dropped = sum(1 for p, s, d, nt, x in rows if x.get("headcount_n") is not None and not p["headcount_band"])
    print("v1 had a headcount of unknown origin that this profile could not source:", dropped)
    # names only: every organisation v1 excluded, to eyeball the two company lists against thousands of real names
    excluded = schema.read_json(ctx.cache / "jobs.json", {}).get("excluded") or []
    orgs = sorted({(x.get("organization") or "").strip() for x in excluded if x.get("organization")})
    co = ctx.rules["company"]
    legacy = [(o, names.on_list(o, co["legacy_or_mnc"], ctx.rules)) for o in orgs]
    scaled = [(o, names.on_list(o, co["scaled_startups"], ctx.rules)) for o in orgs]
    legacy, scaled = [x for x in legacy if x[1]], [x for x in scaled if x[1]]
    print(f"\nnames-only check over {len(orgs)} distinct organisations v1 excluded: {len(legacy)} are on the MNC / legacy list, {len(scaled)} on the scaled-startup list")
    print("  MNC / legacy matches where the name is not exactly the entry:", "; ".join(f"{o} -> {e}" for o, e in legacy if o.lower() != e.lower()))
    print("  scaled-startup matches where the name is not exactly the entry:", "; ".join(f"{o} -> {e}" for o, e in scaled if o.lower() != e.lower()))
    firsts = {tuple(names.core(e, ctx.rules)): e for e in co["legacy_or_mnc"] + co["scaled_startups"]}
    hit = {o for o, _ in legacy + scaled}
    near = [o for o in orgs if o not in hit and any(names.core(names.primary(o), ctx.rules)[:len(t)] == list(t) for t in firsts)]
    print("  start with a listed name but were NOT matched (left to the headcount check):", "; ".join(near))
    random.Random(seed).shuffle(rows)
    cell = lambda v: str(v if v not in (None, "") else "-").replace("|", "/")
    print(f"\n| Company | Check | Detail | Band (source) | Funding (source) | Mesa list | One line |\n|---|---|---|---|---|---|---|")
    for p, status, detail, notes, x in rows[:n]:
        band = f"{p['headcount_band']} ({p['headcount_source']})" if p["headcount_band"] else "Not found"
        fund = f"{p['funding_stage']} ({p['funding_source']})" if p["funding_stage"] else "Not found"
        print(f"| {cell(p['name'])[:40]} | {status} | {cell(detail)[:110]} | {band} | {fund} | {'yes' if p['on_mesa_list'] else '-'} | {cell(p['about'])[:70]} |")


if __name__ == "__main__":
    main(sys.argv[1:])
