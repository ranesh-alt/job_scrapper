"""Instahyre. Works logged-out over plain HTTP (tested 19 Dec 2026), in two steps:

Search:  https://www.instahyre.com/api/v1/candidate_opportunities/job_search?...&skills=<title>&jobLocations=<city>  (the JSON the public
         search page itself pages through; a free-text title search, so every one of the 10 roles is searched by its own titles).
         20 cards per call: title, company, locations, the board's note on the company, founding year. Budget kind 'pages'.
         The cards carry NO post date and NO pay.
Job page: the public job URL publishes a schema.org JobPosting block with datePosted (exact) and the full description.
         Budget kind 'job_views'.

Order of work in fetch():
  1. The whole search plan first (cheap): every title, starting where the last run stopped if the page budget ever ends early.
  2. Then job pages, only for cards whose title contains a Mesa role title and whose page is not already in
     cache/instahyre_pages.json. Cards are taken title by title, starting at a cursor that moves on every run, so no title is
     starved when the daily job-view budget runs out. Running out of job views ends the board as 'partial'; searching is never cut
     short by it.
Cards whose page was not read come back with posted_at None; the wanted ones among them carry job['date_pending'] = True
("date not read yet", not "no date").
No sort or date filter is exposed logged-out, so the order is the board's own. No sign-in is used.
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
CITY_NAMES = {"Bengaluru": ["Bangalore"], "Mumbai": ["Mumbai"], "Delhi NCR": ["Delhi", "Gurgaon", "Noida"], "Hyderabad": ["Hyderabad"], "Pune": ["Pune"], "Chennai": ["Chennai"]}
PAGE_CACHE = "instahyre_pages.json"     # cache/: what each job page said (date, JD ...), so later runs do not open the same page again
CACHED = ("posted_at", "posted_precision", "description", "description_complete", "experience_text", "ctc_text")
VIEWS_CURSOR = "instahyre.views_cursor"


def city_names(rules):
    out = []
    for c in common.allowed_cities(rules):
        out += CITY_NAMES.get(c, [c])
    return out


def search_urls(rules):
    locs = "".join(f"&jobLocations={quote(c)}" for c in city_names(rules))
    return [(t, API.format(offset=0, title=quote(t), locs=locs)) for t in common.search_titles(rules)]


def parse_listing(body, skipped=None):
    """-> (jobs, total_count). Accepts the API JSON or the search page's embedded 'initial-job-search' block.
    jobs is None when the answer is not a search result at all."""
    try:
        d = json.loads(body) if isinstance(body, str) else body
    except ValueError:
        return None, None
    if isinstance(d, dict) and "response" in d:
        d = d["response"]
    if not isinstance(d, dict) or not isinstance(d.get("objects"), list):
        return None, None

    def build(x):
        e = x.get("employer") or {}
        if not x.get("id") or not x.get("title"):
            return None
        hints = {}
        if e.get("company_founded"):
            hints["founded"] = e["company_founded"]
        about = (e.get("instahyre_note_short") or e.get("company_tagline") or "").strip()
        if about:
            hints["about"] = about
        if e.get("instahyre_note"):
            hints["about_long"] = e["instahyre_note"].strip()
        return schema.new_job(
            KEY, x["id"], x.get("public_url"), str(x["title"]).strip(), e.get("company_name") or "",
            locations_raw=[s.strip() for s in (x.get("locations") or "").split(",") if s.strip()],
            logo=e.get("profile_image_src"), company_hints=hints)
    meta = d.get("meta") if isinstance(d.get("meta"), dict) else {}
    return common.each_card(d["objects"], build, skipped), meta.get("total_count")


def parse_job_page(body, job):
    ld = common.ld_jobposting(body)
    if not ld:
        return False
    posted = common.iso_day(ld.get("datePosted"))
    if posted:
        job["posted_at"], job["posted_precision"] = posted, "exact"
    if ld.get("description"):
        job["description"] = common.to_text(ld["description"])
        job["description_complete"] = bool(job["description"])
    exp = ld.get("experienceRequirements")
    try:
        months = int(exp.get("monthsOfExperience")) if isinstance(exp, dict) and exp.get("monthsOfExperience") is not None else None
    except (TypeError, ValueError):
        months = None
    if months is not None and not job["experience_text"]:
        job["experience_text"] = f"{months // 12} years" if months % 12 == 0 else f"{months} months"
    pay = ld.get("baseSalary")
    if isinstance(pay, dict) and isinstance(pay.get("value"), dict) and (pay["value"].get("minValue") or pay["value"].get("maxValue") or pay["value"].get("value")):
        v = pay["value"]
        amount = f"{v.get('minValue')} - {v.get('maxValue')}" if v.get("minValue") and v.get("maxValue") else str(v.get("value") or v.get("maxValue") or v.get("minValue"))
        job["ctc_text"] = f"{pay.get('currency', '')} {amount} per {str(v.get('unitText', 'YEAR')).lower()}".strip()
    job.pop("date_pending", None)
    return job["description_complete"]


def _cache(ctx):
    d = common.read_json_safe(Path(ctx.cache) / PAGE_CACHE, {})
    return d if isinstance(d, dict) else {}


def _from_cache(job, ctx, cache=None):
    rec = (cache if cache is not None else _cache(ctx)).get(job["id"])
    if not isinstance(rec, dict) or not rec.get("description_complete"):
        return False
    if rec.get("posted_at") and not common.valid_day(rec["posted_at"]):
        return False
    job.update({k: rec[k] for k in CACHED if k in rec})
    job.pop("date_pending", None)
    return True


def _read_one(job, run, _):
    body = common.http_get(job["url"], run.ctx)
    run.dump(f"instahyre_job_{job['id']}.html", body)
    if not body:
        common.page_gone(job, run)
        job.pop("date_pending", None)
        return
    if parse_job_page(body, job):
        f = Path(run.ctx.cache) / PAGE_CACHE
        cache = _cache(run.ctx)
        cache[job["id"]] = dict({k: job[k] for k in CACHED}, read_on=run.ctx.today.isoformat())
        keep_from = (run.ctx.today - timedelta(days=45)).isoformat()
        schema.write_json(f, {k: v for k, v in cache.items() if isinstance(v, dict) and v.get("read_on", "") >= keep_from})


def _fetch(run):
    run.stats.update({"job_views": 0, "cards_without_date": 0, "dates_pending": 0})
    plan = search_urls(run.ctx.rules)
    found = {}                                          # title -> ids of the cards its search returned, in the board's order

    def search(item):
        title, url = item
        run.load("pages")
        body = common.http_get(url, run.ctx, accept="application/json")
        run.dump(f"instahyre_search_{title}.json", body)
        jobs, total = parse_listing(body, run.skipped) if body else (None, None)
        if jobs is None:
            run.answer(None)
            return
        run.log(f"'{title}': {len(jobs)} cards of {total}")
        found[title] = [run.add(j)["id"] for j in jobs]
        run.answer(found[title])

    def read_pages():
        """Step 2: job pages for the wanted cards, title by title from a cursor that moves each run."""
        cache = _cache(run.ctx)
        titles = [t for t, _ in plan]
        try:
            start = int(common.state_get(run.ctx, VIEWS_CURSOR, 0) or 0) % len(titles)
        except (TypeError, ValueError):
            start = 0
        order = titles[start:] + titles[:start]
        wanted = []
        for t in order:
            for jid in found.get(t, []):
                j = run.jobs[jid]
                if j.get("_queued") or not common.title_wanted(j["title"], run.ctx.rules):
                    continue
                j["_queued"] = True
                if not _from_cache(j, run.ctx, cache):
                    j["date_pending"] = True
                    wanted.append((t, j))
        stopped_at = None
        try:
            no_jd = 0
            for t, j in wanted:
                stopped_at = t
                run.load("job_views", search=False)
                _read_one(j, run, None)
                no_jd = 0 if (j["description_complete"] or j.get("closed")) else no_jd + 1
                if no_jd >= common.NO_JD_LIMIT:
                    raise common.Blocked(f"{no_jd} job pages in a row showed no description (quiet block or layout change)")
            stopped_at = None
        finally:
            # next run starts its job pages at the title where this one ran out, or one title further on when everything was read
            nxt = titles.index(stopped_at) if stopped_at in titles else (start + 1) % len(titles)
            common.state_set(run.ctx, VIEWS_CURSOR, nxt)

    try:
        try:
            common.rotating(run, plan, search)
        except common.BudgetStop as e:                  # the page budget ended the searching: still read job pages for what was found
            run.notes.append(f"searching stopped early: {e}")
            read_pages()
            raise
        read_pages()
    finally:
        for j in run.jobs.values():
            j.pop("_queued", None)
        run.stats["cards_without_date"] = sum(1 for j in run.jobs.values() if not j["posted_at"])
        run.stats["dates_pending"] = sum(1 for j in run.jobs.values() if j.get("date_pending"))


def fetch(ctx):
    return common.run_fetch(KEY, ctx, _fetch)


def fetch_details(jobs, ctx):
    return common.run_details(KEY, jobs, ctx, _read_one, kind="job_views")
