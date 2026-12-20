"""Wellfound (AngelList Talent). Plain HTTP, logged-out; the role pages embed their listings as JSON (__NEXT_DATA__ > apolloState).

Listing: https://wellfound.com/role/l/<role-slug>/<city>  -> title, exact go-live time, locations, pay, experience, company size + pitch + badges.
         Budget kind 'pages'.
Job page: https://wellfound.com/jobs/<id>-<slug>          -> schema.org JobPosting block with the full description. Budget kind 'job_views'.
There is no "newest" sort parameter on these pages; every card carries its own go-live date, which is what the age check uses.
A slug Wellfound does not have returns a generic engineering list with HTTP 200: such pages carry no SeoRoleKeyword record and are
discarded. The slug is skipped for the rest of the run, and for 7 days once it failed in 2 runs in a row (common.MissingPages).

Roles this board cannot search (ROLE_GAPS): only role pages are read. Wellfound's keyword job search (wellfound.com/jobs) asked for
sign-in when last looked at and was not re-checked, so roles without a role page are not searched here.
"""
from .. import schema
from . import common

KEY = "wellfound"
BASE = "https://wellfound.com"
# Wellfound's own role-page names for the 10 roles (board vocabulary, not rule values). Pages the board lacks are detected and skipped.
ROLE_SLUGS = ["chief-of-staff", "founders-office", "strategy", "business-operations", "program-manager",
              "operations-manager", "category-manager", "revenue-operations", "product-manager", "growth-manager", "growth-marketing",
              "marketing-manager", "brand-manager", "product-marketing-manager", "business-development", "partnerships-manager",
              "account-manager", "sales-manager"]
# rules.json role id -> why it cannot be searched here (seen live on 19 Dec 2026: the slugs tried for these roles are not role pages)
ROLE_GAPS = {
    "founders_office": "no role page ('founders-office' is not one)",
    "eir": "no role page ('entrepreneur-in-residence' is not one)",
    "strategy": "no role page ('strategy', 'business-operations' are not role pages)",
    "revenue": "no role page ('revenue-operations' is not one)",
}
CITY_SLUGS = {"Bengaluru": ["bangalore"], "Mumbai": ["mumbai"], "Delhi NCR": ["delhi", "gurgaon", "noida"], "Hyderabad": ["hyderabad"], "Pune": ["pune"], "Chennai": ["chennai"]}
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


def _state(body):
    """The page's apolloState data, or None when the page carries none (not a listing page at all)."""
    nd = common.next_data(body)
    try:
        st = nd["props"]["pageProps"]["apolloState"]["data"]
    except (TypeError, KeyError):
        return None
    return st if isinstance(st, dict) else None


def parse_listing(body, slug=None, skipped=None):
    """-> (jobs, known_slug). known_slug is False when Wellfound served its generic list for a role it does not have,
    and None when the page had no listing data at all."""
    st = _state(body)
    if st is None:
        return [], None
    known = any(k.startswith("SeoRoleKeyword") for k in st)
    if slug and not known:
        return [], False
    owner = {}
    for k, v in st.items():
        if k.startswith("StartupResult") and isinstance(v, dict):
            badges = [st[b["__ref"]] for b in (v.get("badges") or []) if isinstance(b, dict) and b.get("__ref") in st]
            for ref in v.get("highlightedJobListings") or []:
                if isinstance(ref, dict) and ref.get("__ref"):
                    owner[ref["__ref"]] = (v, badges)

    def build(item):
        k, v = item
        if not v.get("title"):
            return None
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
        posted = common.epoch_day(v.get("liveStartAt"))
        j = schema.new_job(
            KEY, v["id"], f"{BASE}/jobs/{v['id']}-{v.get('slug') or ''}", str(v["title"]).strip(), co.get("name") or "",
            company_url=f"{BASE}/company/{co['slug']}" if co.get("slug") else None, locations_raw=locs,
            posted_at=posted, posted_precision="exact" if posted else "unknown",
            ctc_text=v.get("compensation") or "", work_mode_hint=WORK_MODE.get(kind), experience_text=exp,
            logo=co.get("logoUrl"), company_hints=hints)
        j["job_type"] = v.get("jobType")
        return j
    cards = [(k, v) for k, v in st.items() if k.startswith("JobListingSearchResult") and isinstance(v, dict)]
    return common.each_card(cards, build, skipped), True


def parse_job_page(body, job):
    """Fill a job from its page. Returns True when the full description was read."""
    ld = common.ld_jobposting(body)
    if not ld or not ld.get("description"):
        return False
    job["description"] = common.to_text(ld["description"])
    job["description_complete"] = bool(job["description"])
    org = ld.get("hiringOrganization") if isinstance(ld.get("hiringOrganization"), dict) else {}
    if org.get("sameAs"):
        job["company_hints"]["website"] = org["sameAs"]
    if ld.get("industry"):
        job["company_hints"]["industry"] = ld["industry"]
    if not job.get("posted_at") and common.iso_day(ld.get("datePosted")):
        job["posted_at"], job["posted_precision"] = common.iso_day(ld["datePosted"]), "exact"
    return job["description_complete"]


def _fetch(run):
    common.role_gap_stats(run, ROLE_GAPS)
    missing = common.MissingPages(run)
    if missing.skipped_now():
        run.notes.append("role pages skipped (not on this board): " + ", ".join(missing.skipped_now()))

    def one(item):
        role, loc, url = item
        if missing.skip(role):
            return
        run.load("pages")
        body = common.http_get(url, run.ctx)
        run.dump(f"wellfound_{role}_{loc}.html", body)
        jobs, known = parse_listing(body, role, run.skipped)
        if not body:                                   # 404: this role / city combination does not exist
            run.answer([], missing=True)
            return
        if known is None:                              # no listing data in the page at all
            run.answer(None)
            return
        if known is False:
            missing.miss(role)
            run.answer([], missing=True)
            return
        missing.hit(role)
        for j in jobs:
            run.add(j)
        run.log(f"{role}/{loc}: {len(jobs)} cards (unique so far {len(run.jobs)})")
        run.answer([j["id"] for j in jobs])
    try:
        common.rotating(run, search_urls(run.ctx.rules), one)
    finally:
        missing.save()


def fetch(ctx):
    return common.run_fetch(KEY, ctx, _fetch)


def _read_one(job, run, _):
    body = common.http_get(job["url"], run.ctx)
    run.dump(f"wellfound_job_{job['id']}.html", body)
    if not body:
        common.page_gone(job, run)
        return
    parse_job_page(body, job)


def fetch_details(jobs, ctx):
    return common.run_details(KEY, jobs, ctx, _read_one, kind="job_views")
