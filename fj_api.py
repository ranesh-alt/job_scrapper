"""Optional paid source: Fantastic.jobs active-jb (the only route to LinkedIn data that doesn't need a browser).
MANUAL ONLY - never called by the scheduler, because every returned job costs 1 credit.
Run:  python fj_api.py [max_jobs]    -> saves cache/api_raw.json, which the pipeline merges on every run.
"""
import json, os, sys, urllib.parse, urllib.request
from datetime import datetime, timezone, timedelta
from pathlib import Path

ROOT = Path(__file__).parent
CITIES = "Bengaluru OR Bangalore OR Mumbai OR Hyderabad OR Kolkata"
TITLES = ('"founders office" OR "founder\'s office" OR "chief of staff" OR strategy OR "program manager" OR "operations manager" '
          'OR "business operations" OR "product manager" OR "product lead" OR growth OR "performance marketing" OR "brand manager" '
          'OR gtm OR partnerships OR "key account" OR "enterprise sales" OR "business development"')
FILTERS = {  # tuned with the free active-jb-count endpoint: 661 -> ~160 jobs / 7d
    "time_frame": "7d", "source": "linkedin,wellfound,ycombinator", "location": CITIES, "title": TITLES,
    "ai_employment_type": "FULL_TIME", "organization_agency": "exclude", "ai_experience_level": "0-2,2-5",
    "organization_size": "11-50,51-200,201-500,501-1000",
    "exclude_ai_taxonomies_a": "Engineering,Software,Finance & Accounting,Human Resources,Art & Design,Customer Service & Support,Healthcare,Education",
    "exclude_recruiter_fields": "true",
}


def key():
    for line in (ROOT / ".env").read_text().splitlines():
        if line.startswith("FANTASTIC_JOBS_API_KEY="):
            return line.split("=", 1)[1].strip()
    raise RuntimeError("FANTASTIC_JOBS_API_KEY missing in .env")


def _pay(j):
    lo, hi, cur, unit = j.get("ai_salary_min_value"), j.get("ai_salary_max_value"), j.get("ai_salary_currency"), (j.get("ai_salary_unit_text") or "").upper()
    if not (lo or hi) or cur != "INR":
        return f"{cur or ''} {lo or ''}-{hi or ''}/{unit}".strip() if (lo or hi) else ""
    f = {"YEAR": 1, "MONTH": 12, "WEEK": 52, "DAY": 260, "HOUR": 2080}.get(unit, 1)
    v = [x * f / 1e5 for x in (lo, hi) if x]
    return "₹" + "L – ₹".join(f"{x:g}" for x in v) + "L"


def fetch(max_jobs=100):
    p = dict(FILTERS, limit=max_jobs)
    req = urllib.request.Request("https://data.fantastic.jobs/v1/active-jb?" + urllib.parse.urlencode(p), headers={"Authorization": f"Bearer {key()}"})
    with urllib.request.urlopen(req, timeout=90) as r:
        hdr = {k.lower(): v for k, v in r.headers.items()}
        data = json.load(r)
    out = []
    for j in data:
        out.append({
            "source": j["source"], "id": f"fj-{j['id']}", "title": j["title"], "organization": j["organization"] or "",
            "organization_url": j.get("organization_url") or "", "organization_logo": j.get("organization_logo"), "url": j["url"],
            "date_posted": (j["date_posted"] or "")[:19] or None, "locations_normalized": j.get("locations_normalized") or [],
            "ai_work_arrangement": j.get("ai_work_arrangement"), "job_type": "full-time", "ctc": _pay(j),
            "experience": j.get("ai_experience_level") or "", "headcount": str(j.get("org_linkedin_headcount") or ""),
            "headcount_n": j.get("org_linkedin_headcount"), "via_api": True,
        })
    return out, hdr


if __name__ == "__main__":
    n = int(sys.argv[1]) if len(sys.argv) > 1 else 100
    jobs, hdr = fetch(n)
    (ROOT / "cache").mkdir(exist_ok=True)
    (ROOT / "cache" / "api_raw.json").write_text(json.dumps({"fetched_at": datetime.now(timezone.utc).isoformat(), "jobs": jobs,
        "credits_remaining_header": hdr.get("x-api-jobs-remaining")}), encoding="utf-8")
    print(f"saved {len(jobs)} jobs, credits remaining (header, may lag): {hdr.get('x-api-jobs-remaining')}")
