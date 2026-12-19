"""Wellfound (AngelList Talent). Plain HTTP, logged-out; the role pages embed their listings as JSON (__NEXT_DATA__ > apolloState).

Listing: https://wellfound.com/role/l/<role-slug>/<city>  -> title, exact go-live time, locations, pay, experience, company size + pitch + badges.
Job page: https://wellfound.com/jobs/<id>-<slug>          -> schema.org JobPosting block with the full description.
There is no "newest" sort parameter on these pages; every card carries its own go-live date, which is what the age check uses.
A slug Wellfound does not know returns a generic engineering list with HTTP 200: such pages carry no SeoRoleKeyword record,
are discarded, and the slug is remembered in cache/sources_state.json so it is not requested again.
"""
from .. import schema
from . import common

KEY = "wellfound"
BASE = "https://wellfound.com"
# Wellfound's own role-page names for the 10 roles (board vocabulary, not rule values). Unknown slugs are detected and skipped.
ROLE_SLUGS = ["chief-of-staff", "founders-office", "strategy", "business-operations", "program-manager",
              "operations-manager", "category-manager", "revenue-operations", "product-manager", "growth-manager", "growth-marketing",
              "marketing-manager", "brand-manager", "product-marketing-manager", "business-development", "partnerships-manager",
              "account-manager", "sales-manager"]
CITY_SLUGS = {"Bengaluru": ["bangalore"], "Mumbai": ["mumbai"], "Delhi NCR": ["delhi", "gurgaon", "noida"], "Hyderabad": ["hyderabad"], "Pune": ["pune"]}
INDIA = "india"                 # the India-wide page also lists remote roles open to India
WORK_MODE = {"ONSITE": "On-site", "REMOTE": "Remote", "HYBRID": "Hybrid"}


def location_slugs(rules):
    out = [INDIA]
    for c in common.allowed_cities(rules):
        out += CITY_SLUGS.get(c, [c.lower().replace(" ", "-")])
    return out


def search_urls(rules):
    return [(r, l, f"{BASE}/role/l/{r}/{l}") for l in location_slugs(rules) for r in ROLE_SLUGS]


def _size_band(bucket):
    return (bucket or "").replace("SIZE_", "").replace("_PLUS", "+").replace("_", "-") or None


def parse_listing(body, slug=None):
    """-> (jobs, known_slug). known_slug is False when Wellfound served its generic list for a role it does not know."""
    nd = common.next_data(body)
    if not nd:
        return [], True
    st = nd["props"]["pageProps"]["apolloState"]["data"]
    known = any(k.startswith("SeoRoleKeyword") for k in st)
    if slug and not known:
        return [], False
    owner = {}
    for k, v in st.items():
        if k.startswith("StartupResult"):
            badges = [st[b["__ref"]] for b in (v.get("badges") or []) if b.get("__ref") in st]
            for ref in v.get("highlightedJobListings") or []:
                owner[ref["__ref"]] = (v, badges)
    jobs = []
    for k, v in st.items():
        if not k.startswith("JobListingSearchResult") or not v.get("title"):
            continue
        co, badges = owner.get(k) or ({}, [])
        locs = list(v.get("locationNames") or [])
        if v.get("remote"):
            ok = v.get("acceptedRemoteLocationNames") or []
            locs.append("Remote (" + ", ".join(ok) + ")" if ok else "Remote")
        lo, hi = v.get("yearsExperienceMin"), v.get("yearsExperienceMax")
        exp = "" if lo is None else (f"{lo}-{hi} years of exp" if hi else f"{lo} years of exp")
        hints = {}
        if _size_band(co.get("companySize")):
            hints["size_band"] = _size_band(co.get("companySize"))
        if co.get("highConcept"):
            hints["about"] = co["highConcept"]
        labels = [b.get("label") for b in badges if b.get("label")]
        if labels:
            hints["badges"] = labels
        stage = next((b.get("label") for b in badges if b.get("name") == "COMPANY_STAGE_BADGE"), None)
        if stage:
            hints["company_stage"] = stage            # Wellfound's own wording ("Early Stage", "Growth Stage" ...), not a funding round
        kind = (v.get("remoteConfig") or {}).get("kind")
        j = schema.new_job(
            KEY, v["id"], f"{BASE}/jobs/{v['id']}-{v.get('slug') or ''}", v["title"], co.get("name") or "",
            company_url=f"{BASE}/company/{co['slug']}" if co.get("slug") else None, locations_raw=locs,
            posted_at=common.epoch_day(v.get("liveStartAt")), posted_precision="exact" if v.get("liveStartAt") else "unknown",
            ctc_text=v.get("compensation") or "", work_mode_hint=WORK_MODE.get(kind), experience_text=exp,
            logo=co.get("logoUrl"), company_hints=hints)
        j["job_type"] = v.get("jobType")
        jobs.append(j)
    return jobs, True


def parse_job_page(body, job):
    """Fill a job from its page. Returns True when the full description was read."""
    ld = common.ld_jobposting(body)
    if not ld or not ld.get("description"):
        return False
    job["description"] = common.to_text(ld["description"])
    job["description_complete"] = bool(job["description"])
    org = ld.get("hiringOrganization") or {}
    if org.get("sameAs"):
        job["company_hints"]["website"] = org["sameAs"]
    if ld.get("industry"):
        job["company_hints"]["industry"] = ld["industry"]
    if not job.get("posted_at") and common.iso_day(ld.get("datePosted")):
        job["posted_at"], job["posted_precision"] = common.iso_day(ld["datePosted"]), "exact"
    return job["description_complete"]


def _fetch(run):
    bad = set(common.state_get(run.ctx, "wellfound.unknown_slugs", []) or [])
    plan = [p for p in search_urls(run.ctx.rules) if p[0] not in bad]

    def one(item):
        role, loc, url = item
        if role in bad:
            return
        run.load("pages")
        body = common.http_get(url, run.ctx)
        common.dump(f"wellfound_{role}_{loc}.html", body)
        jobs, known = parse_listing(body, role)
        if body and not known:
            bad.add(role)
            common.state_set(run.ctx, "wellfound.unknown_slugs", sorted(bad))
            run.notes.append(f"Wellfound has no role page '{role}' (skipped from now on)")
            return
        for j in jobs:
            run.add(j)
        run.log(f"{role}/{loc}: {len(jobs)} cards (unique so far {len(run.jobs)})")
    common.rotating(run, plan, one)


def fetch(ctx):
    return common.run_fetch(KEY, ctx, _fetch)


def _read_one(job, run, _):
    body = common.http_get(job["url"], run.ctx)
    common.dump(f"wellfound_job_{job['id']}.html", body)
    if not body:
        run.notes.append(f"{job['id']}: job page gone (404)")
        return
    parse_job_page(body, job)


def fetch_details(jobs, ctx):
    return common.run_details(KEY, jobs, ctx, _read_one, kind="pages")
