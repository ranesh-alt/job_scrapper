"""Cutshort. Plain HTTP, logged-out; listing pages embed 50 jobs each as JSON (__NEXT_DATA__ > dehydratedState > pageData.jobs).

Listing: https://cutshort.io/jobs/<role>-jobs[-in-<city>]   (newest first)
Each listed job already carries the whole JD (sanitizedComment; checked against the job page), the exact posted timestamp, pay text,
experience, and company facts (size, founded, stage, type, website, an 'hiring for a client' flag). fetch_details is therefore a no-op.
A role page Cutshort does not have answers 200 with no job data; the slug is remembered and not requested again.
"""
from .. import schema
from . import common

KEY = "cutshort"
BASE = "https://cutshort.io"
ROLE_SLUGS = ["product-manager", "business-operations", "operations", "product-strategy", "startup", "marketing", "digital-marketing",
              "business-developer", "sales", "account-management", "program-management", "growth-marketing", "brand-management",
              "category-management", "partnerships", "revenue-operations", "strategy-consulting"]
CITY_SLUGS = {"Bengaluru": "bangalore-bengaluru", "Mumbai": "mumbai", "Delhi NCR": "delhi-ncr-gurgaon-noida", "Hyderabad": "hyderabad", "Pune": "pune"}
WORK_MODE = {"remote_not_okay": "On-site", "remote_only": "Remote", "hybrid": "Hybrid"}     # only 'remote_not_okay' has been seen live


def search_urls(rules):
    cities = [""] + [CITY_SLUGS.get(c, c.lower().replace(" ", "-")) for c in common.allowed_cities(rules)]   # "" = all India, includes remote
    return [(r, c, f"{BASE}/jobs/{r}-jobs" + (f"-in-{c}" if c else "")) for c in cities for r in ROLE_SLUGS]


def page_jobs(body):
    """-> list of Cutshort's own job dicts, or None when the page has no job data (unknown role page)."""
    nd = common.next_data(body)
    try:
        queries = nd["props"]["pageProps"]["dehydratedState"]["queries"]
    except (TypeError, KeyError):
        return None
    for q in queries:
        pd = ((((q or {}).get("state") or {}).get("data") or {}).get("data") or {}).get("pageData")
        if pd and pd.get("jobs") is not None:
            return pd["jobs"]
    return None


def to_job(x):
    f, c = x.get("jobFactSummary") or {}, x.get("companyDetails") or {}
    pay = (x.get("salaryRangeText") or f.get("salary") or "").strip()
    if not any(ch.isdigit() for ch in pay):          # "Best in industry": the employer chose not to list a figure
        pay = ""
    hints = {}
    for name, val in (("size_band", c.get("size")), ("founded", c.get("founded")), ("company_type", c.get("type")), ("funding_stage", c.get("stage")),
                      ("website", (c.get("links") or {}).get("website")), ("linkedin_url", (c.get("links") or {}).get("linkedin")), ("about", common.to_text(c.get("sanitizedDescription") or c.get("description") or "")[:600])):
        if val:
            hints[name] = val
    hints["hiring_for_client"] = bool(x.get("hiringForClient") or c.get("hiringForClient"))
    desc = common.to_text(x.get("sanitizedComment") or "")
    j = schema.new_job(
        KEY, x["_id"], x.get("publicUrl") or f"{BASE}/job/{x['_id']}", x.get("headline") or f.get("roleTitle") or "", c.get("name") or f.get("companyName") or "",
        company_url=f"{BASE}/company/{c['alias']}" if c.get("alias") else None, locations_raw=list(x.get("locations") or []),
        posted_at=common.iso_day(f.get("postedDate")), posted_precision="exact" if common.iso_day(f.get("postedDate")) else "unknown",
        ctc_text=pay, description=desc, description_complete=bool(desc), work_mode_hint=WORK_MODE.get(x.get("remoteType")),
        experience_text=f.get("experience") or "", logo=c.get("logo"), company_hints=hints)
    j["job_type"] = ", ".join(x.get("roleTypes") or [])
    return j


def parse_listing(body):
    return [to_job(x) for x in (page_jobs(body) or []) if x.get("_id") and x.get("headline")]


def _fetch(run):
    bad = set(common.state_get(run.ctx, "cutshort.unknown_slugs", []) or [])

    def one(item):
        role, city, url = item
        if role in bad:
            return
        run.load("pages")
        body = common.http_get(url, run.ctx)
        common.dump(f"cutshort_{role}_{city or 'all'}.html", body)
        raw = page_jobs(body)
        if raw is None:
            if not city:                              # the all-India page is the test of whether the role page exists at all
                bad.add(role)
                common.state_set(run.ctx, "cutshort.unknown_slugs", sorted(bad))
                run.notes.append(f"Cutshort has no role page '{role}-jobs' (skipped from now on)")
            return
        jobs = [to_job(x) for x in raw if x.get("_id") and x.get("headline")]
        for j in jobs:
            run.add(j)
        run.log(f"{role}/{city or 'all India'}: {len(jobs)} cards (unique so far {len(run.jobs)})")
    common.rotating(run, [p for p in search_urls(run.ctx.rules) if p[0] not in bad], one)


def fetch(ctx):
    return common.run_fetch(KEY, ctx, _fetch)


def fetch_details(jobs, ctx):
    return common.noop_details(jobs)
