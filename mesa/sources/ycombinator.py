"""Y Combinator jobs (ycombinator.com/jobs; workatastartup.com itself answers 406 to scripts). Plain HTTP, no login.

Listing: https://www.ycombinator.com/jobs/role/<role>/<location>   -> data-page JSON > props.jobPostings
Job page: https://www.ycombinator.com/companies/<co>/jobs/<id>-...  -> props.job.description + props.company (team size, founded, website)
The board states the age only as text ("3 days", "about 1 month"), so posted_precision is always 'relative'.
"""
import html, json, re

from .. import schema
from . import common

KEY = "ycombinator"
BASE = "https://www.ycombinator.com"
ROLES = ["operations", "product-manager", "marketing", "sales-manager"]       # YC's own role pages that hold the 10 Mesa roles
CITY_SLUGS = {"Bengaluru": ["bengaluru"], "Mumbai": ["mumbai"], "Delhi NCR": ["delhi"], "Hyderabad": ["hyderabad"], "Pune": ["pune"]}


def search_urls(rules):
    locs = ["india"]                                   # India-wide first: it also carries the remote roles open to India
    for c in common.allowed_cities(rules):
        locs += CITY_SLUGS.get(c, [c.lower().replace(" ", "-")])
    return [(r, l, f"{BASE}/jobs/role/{r}/{l}") for l in locs for r in ROLES]


def _page(body):
    m = re.search(r'data-page="([^"]+)"', body or "")
    return json.loads(html.unescape(m.group(1))) if m else None


def parse_listing(body, today):
    d = _page(body)
    jobs = []
    for x in ((d or {}).get("props") or {}).get("jobPostings") or []:
        if not x.get("id") or not x.get("title"):
            continue
        posted = common.relative_day(x.get("createdAt"), today)
        hints = {}
        if x.get("companyOneLiner"):
            hints["about"] = x["companyOneLiner"].strip()
        if x.get("companyBatchName"):
            hints["yc_batch"] = x["companyBatchName"]
        j = schema.new_job(
            KEY, x["id"], BASE + (x.get("url") or ""), x["title"], x.get("companyName") or "",
            company_url=BASE + x["companyUrl"] if x.get("companyUrl") else None,
            locations_raw=[s.strip() for s in (x.get("location") or "").split(" / ") if s.strip()],
            posted_at=posted, posted_precision="relative" if posted else "unknown",
            ctc_text=(x.get("salaryRange") or "").strip(), experience_text=(x.get("minExperience") or "").strip(),
            logo=x.get("companyLogoUrl"), company_hints=hints)
        j["job_type"] = x.get("type")
        jobs.append(j)
    return jobs


def parse_job_page(body, job):
    d = _page(body)
    props = (d or {}).get("props") or {}
    jd, co = props.get("job") or {}, props.get("company") or {}
    if jd.get("description"):
        job["description"] = common.to_text(jd["description"]) if "<" in jd["description"] else jd["description"].strip()
        job["description_complete"] = True
    h = job["company_hints"]
    if co.get("team_size"):
        h["headcount"] = co["team_size"]
    if co.get("year_founded"):
        h["founded"] = co["year_founded"]
    if co.get("website"):
        h["website"] = co["website"]
    if co.get("tags"):
        h["industry"] = ", ".join(co["tags"])
    if co.get("long_description"):
        h["about_long"] = co["long_description"].strip()
    if co.get("linkedin_url"):
        h["linkedin_url"] = co["linkedin_url"]
    if co.get("ycdc_status"):
        h["yc_status"] = co["ycdc_status"]
    return job["description_complete"]


def _fetch(run):
    seen, same = {}, set()          # per location: ids already listed / locations whose role pages turned out to be one and the same list

    def one(item):
        role, loc, url = item
        if loc in same:
            return
        run.load("pages")
        body = common.http_get(url, run.ctx)
        common.dump(f"yc_{role}_{loc}.html", body)
        jobs = parse_listing(body, run.ctx.today)
        ids = {j["id"] for j in jobs}
        if loc in seen and ids and ids <= seen[loc]:
            same.add(loc)           # seen live: /jobs/role/<role>/india returns the same list whatever the role
            run.notes.append(f"{loc}: role pages repeat the same list; remaining role pages skipped")
        seen.setdefault(loc, set()).update(ids)
        for j in jobs:
            run.add(j)
        run.log(f"{role}/{loc}: {len(jobs)} cards (unique so far {len(run.jobs)})")
    common.rotating(run, search_urls(run.ctx.rules), one)


def fetch(ctx):
    return common.run_fetch(KEY, ctx, _fetch)


def _read_one(job, run, _):
    body = common.http_get(job["url"], run.ctx)
    common.dump(f"yc_job_{job['id']}.html", body)
    if body:
        parse_job_page(body, job)


def fetch_details(jobs, ctx):
    return common.run_details(KEY, jobs, ctx, _read_one, kind="pages")
