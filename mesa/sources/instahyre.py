"""Instahyre. Works logged-out over plain HTTP (re-tested 19 Dec 2026), in two steps:

Search:  https://www.instahyre.com/api/v1/candidate_opportunities/job_search?...&skills=<title>&jobLocations=<city>  (the JSON the public
         search page itself pages through). 20 cards per call: title, company, locations, the board's note on the company, founding year.
         The cards carry NO post date and NO pay.
Job page: the public job URL publishes a schema.org JobPosting block with datePosted (exact) and the full description.

Because the age check needs a date, fetch() opens the job page for the cards whose title contains one of the Mesa role titles
(loose pre-filter, within the job-view budget). Those jobs come back complete; all other cards come back with posted_at None.
No sort or date filter is exposed logged-out, so the order is the board's own. No sign-in is used; a signed-in path is not built
because nothing about it could be verified (see docs/notes/B.md).
"""
import json
from datetime import timedelta
from pathlib import Path
from urllib.parse import quote

from .. import schema
from . import common

KEY = "instahyre"
BASE = "https://www.instahyre.com"
API = BASE + "/api/v1/candidate_opportunities/job_search?company_size=0&isLandingPage=true&job_type=0&offset={offset}&skills={title}{locs}"
CITY_NAMES = {"Bengaluru": ["Bangalore"], "Mumbai": ["Mumbai"], "Delhi NCR": ["Delhi", "Gurgaon", "Noida"], "Hyderabad": ["Hyderabad"], "Pune": ["Pune"]}
PAGES_PER_TITLE = 1


def city_names(rules):
    out = []
    for c in common.allowed_cities(rules):
        out += CITY_NAMES.get(c, [c])
    return out


def search_urls(rules):
    locs = "".join(f"&jobLocations={quote(c)}" for c in city_names(rules))
    return [(t, API.format(offset=0, title=quote(t), locs=locs)) for t in common.search_titles(rules)]


def parse_listing(body):
    """-> (jobs, total_count). Accepts the API JSON or the search page's embedded 'initial-job-search' block."""
    d = json.loads(body) if isinstance(body, str) else body
    if "response" in d:
        d = d["response"]
    jobs = []
    for x in d.get("objects") or []:
        e = x.get("employer") or {}
        if not x.get("id") or not x.get("title") or not x.get("public_url"):
            continue
        hints = {}
        if e.get("company_founded"):
            hints["founded"] = e["company_founded"]
        about = (e.get("instahyre_note_short") or e.get("company_tagline") or "").strip()
        if about:
            hints["about"] = about
        if e.get("instahyre_note"):
            hints["about_long"] = e["instahyre_note"].strip()
        jobs.append(schema.new_job(
            KEY, x["id"], x["public_url"], x["title"], e.get("company_name") or "",
            locations_raw=[s.strip() for s in (x.get("locations") or "").split(",") if s.strip()],
            logo=e.get("profile_image_src"), company_hints=hints))
    return jobs, (d.get("meta") or {}).get("total_count")


def parse_job_page(body, job):
    ld = common.ld_jobposting(body)
    if not ld:
        return False
    if common.iso_day(ld.get("datePosted")):
        job["posted_at"], job["posted_precision"] = common.iso_day(ld["datePosted"]), "exact"
    if ld.get("description"):
        job["description"] = common.to_text(ld["description"])
        job["description_complete"] = bool(job["description"])
    months = (ld.get("experienceRequirements") or {}).get("monthsOfExperience") if isinstance(ld.get("experienceRequirements"), dict) else None
    if months is not None and not job["experience_text"]:
        job["experience_text"] = f"{int(months) // 12} years" if int(months) % 12 == 0 else f"{int(months)} months"
    pay = ld.get("baseSalary")
    if isinstance(pay, dict) and isinstance(pay.get("value"), dict) and (pay["value"].get("minValue") or pay["value"].get("maxValue") or pay["value"].get("value")):
        v = pay["value"]
        amount = f"{v.get('minValue')} - {v.get('maxValue')}" if v.get("minValue") and v.get("maxValue") else str(v.get("value") or v.get("maxValue") or v.get("minValue"))
        job["ctc_text"] = f"{pay.get('currency', '')} {amount} per {str(v.get('unitText', 'YEAR')).lower()}".strip()
    return job["description_complete"]


PAGE_CACHE = "instahyre_pages.json"     # cache/: what each job page said (date, JD ...), so later runs do not open the same page again
CACHED = ("posted_at", "posted_precision", "description", "description_complete", "experience_text", "ctc_text")


def _from_cache(job, ctx):
    rec = (schema.read_json(Path(ctx.cache) / PAGE_CACHE, {}) or {}).get(job["id"])
    if not rec or not rec.get("description_complete"):
        return False
    job.update({k: rec[k] for k in CACHED if k in rec})
    return True


def _read_one(job, run, _):
    body = common.http_get(job["url"], run.ctx)
    common.dump(f"instahyre_job_{job['id']}.html", body)
    if not body:
        run.notes.append(f"{job['id']}: job page gone (404)")
        return
    if parse_job_page(body, job):
        f = Path(run.ctx.cache) / PAGE_CACHE
        cache = schema.read_json(f, {}) or {}
        cache[job["id"]] = dict({k: job[k] for k in CACHED}, read_on=run.ctx.today.isoformat())
        keep_from = (run.ctx.today - timedelta(days=45)).isoformat()
        schema.write_json(f, {k: v for k, v in cache.items() if v.get("read_on", "") >= keep_from})


def _fetch(run):
    run.stats.update({"job_views": 0, "cards_without_date": 0})

    def one(item):
        title, url = item
        run.load("pages")
        body = common.http_get(url, run.ctx, accept="application/json")
        common.dump(f"instahyre_search_{title}.json", body)
        jobs, total = parse_listing(body) if body else ([], 0)
        run.log(f"'{title}': {len(jobs)} cards of {total}")
        fresh = [j for j in jobs if j["id"] not in run.jobs]
        for j in jobs:                                 # keep every card first, so a budget stop below still returns them
            run.add(j)
        for j in fresh:
            if common.title_wanted(j["title"], run.ctx.rules) and not _from_cache(j, run.ctx):
                run.load("job_views", search=False)
                _read_one(j, run, None)
    try:
        common.rotating(run, search_urls(run.ctx.rules), one)
    finally:
        run.stats["cards_without_date"] = sum(1 for j in run.jobs.values() if not j["posted_at"])


def fetch(ctx):
    return common.run_fetch(KEY, ctx, _fetch)


def fetch_details(jobs, ctx):
    return common.run_details(KEY, jobs, ctx, _read_one, kind="job_views")
