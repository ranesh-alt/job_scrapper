"""Cutshort. Plain HTTP, logged-out; listing pages embed 50 jobs each as JSON (__NEXT_DATA__ > dehydratedState > pageData.jobs).

Listing: https://cutshort.io/jobs/<role>-jobs[-in-<city>]   (newest first). Budget kind 'pages'.
Each listed job already carries the whole JD (sanitizedComment; checked against the job page), the exact posted timestamp, pay text,
experience, and company facts (size, founded, stage, type, website, an 'hiring for a client' flag). fetch_details is therefore a no-op.
A role page Cutshort does not have answers 200 with no job data. The slug is skipped for the rest of the run, and for 7 days once it
failed in 2 runs in a row (common.MissingPages).

Roles this board cannot search (ROLE_GAPS): only role pages are read; no keyword search that works without sign-in is known.
"""
from .. import schema
from . import common

KEY = "cutshort"
BASE = "https://cutshort.io"
ROLE_SLUGS = ["product-manager", "business-operations", "operations", "product-strategy", "startup", "marketing", "digital-marketing",
              "business-developer", "sales", "account-management", "program-management", "growth-marketing", "brand-management",
              "category-management", "partnerships", "revenue-operations", "strategy-consulting"]
# rules.json role id -> why it cannot be searched here (seen live on 19 Dec 2026)
ROLE_GAPS = {
    "founders_office": "no role page; such jobs are only met on the broad 'startup' and 'business-operations' pages",
    "chief_of_staff": "no role page ('chief-of-staff-jobs' has no job data)",
    "eir": "no role page",
    "revenue": "no role page ('revenue-operations-jobs' has no job data)",
}
CITY_SLUGS = {"Bengaluru": "bangalore-bengaluru", "Mumbai": "mumbai", "Delhi NCR": "delhi-ncr-gurgaon-noida", "Hyderabad": "hyderabad", "Pune": "pune", "Chennai": "chennai"}
WORK_MODE = {"remote_not_okay": "On-site", "remote_only": "Remote", "hybrid": "Hybrid"}     # only 'remote_not_okay' has been seen live


def search_urls(rules):
    cities = [""] + [CITY_SLUGS.get(c, c.lower().replace(" ", "-")) for c in common.allowed_cities(rules)]   # "" = all India, includes remote
    return [(r, c, f"{BASE}/jobs/{r}-jobs" + (f"-in-{c}" if c else "")) for c in cities for r in ROLE_SLUGS]


def page_jobs(body):
    """-> list of Cutshort's own job dicts, or None when the page has no job data (a role page the board lacks, or a changed layout)."""
    nd = common.next_data(body)
    try:
        queries = nd["props"]["pageProps"]["dehydratedState"]["queries"]
    except (TypeError, KeyError):
        return None
    for q in queries if isinstance(queries, list) else []:
        try:
            pd = q["state"]["data"]["data"]["pageData"]
        except (TypeError, KeyError):
            continue
        if isinstance(pd, dict) and isinstance(pd.get("jobs"), list):
            return pd["jobs"]
    return None


def to_job(x):
    if not x.get("_id") or not x.get("headline"):
        return None
    f, c = x.get("jobFactSummary") or {}, x.get("companyDetails") or {}
    pay = (x.get("salaryRangeText") or f.get("salary") or "").strip()
    if not any(ch.isdigit() for ch in pay):          # "Best in industry": the employer chose not to list a figure
        pay = ""
    hints = {}
    links = c.get("links") if isinstance(c.get("links"), dict) else {}
    for name, val in (("size_band", c.get("size")), ("founded", c.get("founded")), ("company_type", c.get("type")), ("funding_stage", c.get("stage")),
                      ("website", links.get("website")), ("linkedin_url", links.get("linkedin")),
                      ("about", common.to_text(c.get("sanitizedDescription") or c.get("description") or "")[:600])):
        if val:
            hints[name] = val
    hints["hiring_for_client"] = bool(x.get("hiringForClient") or c.get("hiringForClient"))
    desc = common.to_text(x.get("sanitizedComment") or "")
    posted = common.iso_day(f.get("postedDate"))
    j = schema.new_job(
        KEY, x["_id"], x.get("publicUrl") or f"{BASE}/job/{x['_id']}", str(x["headline"]).strip(), c.get("name") or f.get("companyName") or "",
        company_url=f"{BASE}/company/{c['alias']}" if c.get("alias") else None, locations_raw=list(x.get("locations") or []),
        posted_at=posted, posted_precision="exact" if posted else "unknown",
        ctc_text=pay, description=desc, description_complete=bool(desc), work_mode_hint=WORK_MODE.get(x.get("remoteType")),
        experience_text=f.get("experience") or "", logo=c.get("logo"), company_hints=hints)
    j["job_type"] = ", ".join(x.get("roleTypes") or [])
    return j


def parse_listing(body, skipped=None):
    return common.each_card(page_jobs(body) or [], to_job, skipped)


def _fetch(run):
    common.role_gap_stats(run, ROLE_GAPS)
    missing = common.MissingPages(run)
    if missing.skipped_now():
        run.notes.append("role pages skipped (not on this board): " + ", ".join(missing.skipped_now()))

    def one(item):
        role, city, url = item
        if missing.skip(role):
            return
        run.load("pages")
        body = common.http_get(url, run.ctx)
        run.dump(f"cutshort_{role}_{city or 'all'}.html", body)
        raw = page_jobs(body)
        if raw is None:                               # no job data: the board has no such role page (or stopped sending data)
            missing.miss(role)
            run.answer([], missing=True)
            return
        missing.hit(role)
        jobs = common.each_card(raw, to_job, run.skipped)
        for j in jobs:
            run.add(j)
        run.log(f"{role}/{city or 'all India'}: {len(jobs)} cards (unique so far {len(run.jobs)})")
        run.answer([j["id"] for j in jobs])
    try:
        common.rotating(run, search_urls(run.ctx.rules), one)
    finally:
        missing.save()


def fetch(ctx):
    return common.run_fetch(KEY, ctx, _fetch)


def fetch_details(jobs, ctx):
    return common.noop_details(jobs)
