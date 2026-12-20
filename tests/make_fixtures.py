"""Writes tests/fixtures/data/ : fake but correctly shaped published data, so the batch builder and the dashboard can be built and
tested before a real scrape exists.  Every company is called 'Fixture Co N' and every link points at example.com: this data must never
be copied into data/.   Run:  python tests/make_fixtures.py
"""
import random, sys
from datetime import timedelta
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from mesa import schema

R = random.Random(19)
rules = schema.load_rules()
today = schema.today_ist()
BOARDS = ["linkedin", "naukri", "wellfound", "ycombinator", "company_board", "cutshort"]
CITIES = ["Bengaluru", "Mumbai", "Delhi NCR", "Hyderabad", "Pune", "Remote"]
EDU = [("masters_required", "Master's/MBA required", "MBA from a Tier 1 institute required."), ("masters_preferred", "Master's/MBA preferred", "MBA preferred."),
       ("not_stated", "Not stated", ""), ("not_checked", "Not checked", "")]
STAGES = ["Seed", "Series A", "Series B", "Series C", "Late stage", "Bootstrapped", None, None]
BANDS = ["11-50", "51-200", "201-500", "501-1,000", None]
REJECTS = [("title", "Title 'Technical Program Manager' hits exclude keyword 'Technical'"), ("age", "Posted 11 days ago (cap is 7)"), ("location", "Kolkata is not on Mesa's city list"),
           ("ctc", "Listed CTC tops out at 14 LPA (floor is 20)"), ("education", "JD asks only for a bachelor's degree"), ("company", "4,200 employees (cap is 1,000)"),
           ("agency", "2 agency signals: name contains 'Staffing'; JD says 'our client'"), ("duplicate", "Already shipped in BATCH-2026-12-18")]


def make(i, verdict):
    role = rules["roles"][i % 10]
    age = R.randint(0, 7)
    src = BOARDS[i % len(BOARDS)]
    title = role["titles"][i % len(role["titles"])]
    company = f"Fixture Co {i % 37 + 1}"
    j = schema.new_job(src, f"fx{i}", f"https://example.com/jobs/{i}", title, company, locations_raw=[CITIES[i % 6]],
                       posted_at=(today - timedelta(days=age)).isoformat(), posted_precision="exact" if i % 3 else "relative",
                       ctc_text="₹22L - ₹30L" if i % 4 == 0 else "", description="Fixture job description. " * 20, description_complete=i % 5 != 0,
                       company_hints={})
    edu = EDU[3] if not j["description_complete"] else EDU[i % 3]
    stage, band = STAGES[i % len(STAGES)], BANDS[i % len(BANDS)]
    j.update(role_id=role["id"], role=role["role"], family=role["family"], level=["Junior", "Mid", "Senior"][i % 3], locations=[CITIES[i % 6]],
             work_mode=["Not stated", "Hybrid", "On-site", "Remote"][i % 4] if CITIES[i % 6] != "Remote" else "Remote", age_days=age, years_min=[None, 2, 4, 7][i % 4],
             ctc={"listed": i % 4 == 0, "min_lpa": 22.0 if i % 4 == 0 else None, "max_lpa": 30.0 if i % 4 == 0 else None, "display": "₹22L - ₹30L" if i % 4 == 0 else "Not listed"},
             education={"outcome": edu[0], "label": edu[1], "evidence": edu[2]},
             company_profile={"name": company, "headcount": None if band is None else 120, "headcount_band": band, "headcount_source": "LinkedIn" if band else None, "founded": 2019,
                              "company_type": "Privately Held", "industry": "Software Development", "funding_stage": stage, "raised_usd": 12000000 if stage and stage.startswith("Series") else None,
                              "latest_round": stage, "latest_round_date": "Mar 2026" if stage else None, "investors": "Fixture Ventures" if stage else None,
                              "funding_source": "Tracxn" if stage else None, "funding_url": "https://example.com/funding" if stage else None,
                              "about": "Fixture company that builds example software for tests.", "about_long": "Longer fixture description. " * 6, "website": "https://example.com",
                              "on_mesa_list": i % 6 == 0, "scaled_startup": False, "legacy_or_mnc": False},
             agency={"signals": [], "website_checked": False, "website_sells_hiring": None}, checks=[], notes=[], reject_reason="",
             dedupe_key=f"fixture co {i % 37 + 1}|{title.lower()}")
    for cid in schema.CHECK_IDS:
        schema.check(j, cid, "pass", "ok")
    if edu[0] == "not_checked":
        schema.check(j, "education", "unknown", "JD could not be read in full"); j["notes"].append("Education not checked (JD not readable)")
    if band is None:
        schema.check(j, "company", "unknown", "Headcount not verified"); j["notes"].append("Headcount not verified")
    if not j["ctc"]["listed"]:
        j["notes"].append("CTC not listed")
    if verdict == "review":
        schema.check(j, "agency", "review", "1 agency signal: name contains 'Consulting'; website could not be checked")
        j["agency"]["signals"] = [{"id": "name", "detail": "name contains 'Consulting'"}]; j["notes"].append("Agency doubt: name contains 'Consulting'")
    if verdict == "rejected":
        cid, detail = REJECTS[i % len(REJECTS)]
        j["checks"] = [c for c in j["checks"] if schema.CHECK_IDS.index(c["id"]) < schema.CHECK_IDS.index(cid)]   # checks stop at the first failure
        schema.check(j, cid, "fail", detail); j["reject_reason"] = detail
    j["verdict"] = verdict
    return j


jobs = [make(i, "qualified") for i in range(46)] + [make(100 + i, "review") for i in range(7)] + [make(200 + i, "rejected") for i in range(40)]
out = schema.FIXTURES / "data"
schema.write_json(out / schema.JOBS_FILE, {"generated_at": schema.now_iso(), "today": today.isoformat(), "fixture": True, "jobs": jobs})
boards = {}
for k in rules["boards"]:
    n = sum(1 for j in jobs if j["source"] == k)
    boards[k] = {"key": k, "status": "ok" if n else ("needs_login" if rules["boards"][k]["login"] == "required" else "blocked"),
                 "reason": "" if n else ("Sign-in needed: run  python -m mesa.login " + k if rules["boards"][k]["login"] == "required" else "Sign-up wall after 14 searches"),
                 "stats": {"searches": 12 if n else 14, "pages": 30 if n else 0, "cards": n * 9, "logged_in": False, "seconds": 61.0}}
funnel = {"scraped": sum(b["stats"]["cards"] for b in boards.values()), "evaluated": len(jobs)}
for v in schema.VERDICTS:
    funnel[v] = sum(1 for j in jobs if j["verdict"] == v)
funnel["rejected_by_check"] = {c: sum(1 for j in jobs if j["verdict"] == "rejected" and j["checks"][-1]["id"] == c) for c in schema.CHECK_IDS}
schema.write_json(out / schema.HEALTH_FILE, {"started_at": schema.now_iso(), "finished_at": schema.now_iso(), "fixture": True, "boards": boards, "funnel": funnel, "errors": []})
schema.write_json(out / schema.LEDGER_FILE, {"openings": {}})
print(f"wrote {len(jobs)} fixture jobs to {out}")
