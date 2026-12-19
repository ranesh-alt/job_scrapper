"""LinkedIn Jobs through Microsoft Edge (Playwright). Logged-out by default; the owner's profile folder is used when it exists.

Search:  /jobs/search/?keywords=<boolean string>&location=<city>&f_TPR=r604800&sortBy=DD   (rules.linkedin_past_week_param, newest first)
         Cards give title, company + company page, location, a posted DATE (the <time datetime> attribute), logo.
Job page: /jobs/view/<id>  -> full description, seniority / employment type / industry, applicants, 'Reposted' marker when shown.
Company page: /company/<slug> -> industry, size band, type, founded, website, employee count. Shared with enrichment through
         cache/li_company.json (same record shape as v1) so a company is never looked up twice.

Stops for the run at the first login wall, checkpoint, sign-up redirect or HTTP 429 (status 'blocked'); nothing is retried.
Logged-out LinkedIn ignores the f_WT work-mode filter (v1 finding), so no work mode is ever inferred from a search.
The signed-in page layout is different and could not be tested: see docs/notes/B.md.
"""
import contextlib, html, re
from pathlib import Path
from urllib.parse import quote

from .. import schema
from . import common, session

KEY = "linkedin"
BASE = "https://www.linkedin.com"
CITY_NAMES = {"Bengaluru": ["Bengaluru, Karnataka, India"], "Mumbai": ["Mumbai, Maharashtra, India"],
              "Delhi NCR": ["Delhi, India", "Gurugram, Haryana, India", "Noida, Uttar Pradesh, India"],
              "Hyderabad": ["Hyderabad, Telangana, India"], "Pune": ["Pune, Maharashtra, India"]}
REMOTE_PARAM = "&f_WT=2"        # 'Remote' work type; honoured only when signed in
MAX_SCROLLS = 3                 # each scroll asks LinkedIn for 25 more cards of the same search
COMPANY_CACHE = "li_company.json"

DETAIL_JS = """() => ({
  desc: (document.querySelector('.show-more-less-html__markup')||{}).innerText || '',
  crit: Array.from(document.querySelectorAll('.description__job-criteria-item')).map(e => e.innerText.trim()),
  sal: (document.querySelector('.compensation__salary, .top-card-layout .salary')||{}).innerText || '',
  apps: (document.querySelector('.num-applicants__caption, .num-applicants__figure')||{}).innerText || '',
  posted: (document.querySelector('.posted-time-ago__text')||{}).innerText || '',
  closed: document.body.innerText.includes('No longer accepting applications'),
  company_url: (document.querySelector('a.topcard__org-name-link')||{}).href || null
})"""
COMPANY_JS = """() => { const o = {}; document.querySelectorAll('dt').forEach(e => { o[e.innerText.trim()] = e.nextElementSibling ? e.nextElementSibling.innerText.trim() : ''; });
  return {facts: o, text: document.body.innerText.slice(0, 6000), about: (document.querySelector('[data-test-id="about-us__description"]')||{}).innerText || ''}; }"""


def locations(rules):
    """[(label, LinkedIn location text, extra URL params)]: remote roles open across India first, then the allowed cities."""
    out = [("Remote (India)", "India", REMOTE_PARAM)]
    for c in common.allowed_cities(rules):
        out += [(c, name, "") for name in CITY_NAMES.get(c, [f"{c}, India"])]
    return out


def search_url(query, location, rules, extra=""):
    return f"{BASE}/jobs/search/?keywords={quote(query)}&location={quote(location)}&{rules['linkedin_past_week_param']}&sortBy=DD{extra}"


def search_urls(rules):
    """[(family, place label, url)] - the spec's boolean strings (plus the uncovered spec titles) x remote-India and each allowed city."""
    return [(fam, label, search_url(q, loc, rules, extra)) for label, loc, extra in locations(rules) for fam, q in common.boolean_queries(rules)]


def _clean(s):
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", s or ""))).strip()


def parse_search(page_html, today):
    """Public (logged-out) search page HTML -> raw jobs."""
    jobs = []
    for block in re.split(r'(?=<(?:div|a)\b[^>]*class="base-card\b)', page_html or "")[1:]:
        jid = re.search(r"urn:li:jobPosting:(\d+)", block) or re.search(r'href="[^"]*?/jobs/view/[^"?]*?-(\d{6,})[?"]', block)
        title = re.search(r'base-search-card__title[^>]*>(.*?)</h3>', block, re.S)
        if not jid or not title or not _clean(title.group(1)):
            continue
        sub = re.search(r'base-search-card__subtitle[^>]*>(.*?)</h4>', block, re.S)
        co_url = re.search(r'href="([^"]+)"', sub.group(1)) if sub else None
        loc = re.search(r'job-search-card__location[^>]*>(.*?)</span>', block, re.S)
        tm = re.search(r'<time[^>]*class="[^"]*job-search-card__listdate[^"]*"[^>]*datetime="([^"]*)"[^>]*>(.*?)</time>', block, re.S)
        img = re.search(r'<img[^>]*(?:data-delayed-url|src)="(https://media\.licdn\.com[^"]+)"', block)
        sal = re.search(r'job-search-card__salary-info[^>]*>(.*?)</span>', block, re.S)
        posted, precision = None, "unknown"
        if tm and re.fullmatch(r"\d{4}-\d{2}-\d{2}", tm.group(1).strip()):
            posted, precision = tm.group(1).strip(), "exact"
        elif tm and common.relative_day(_clean(tm.group(2)), today):
            posted, precision = common.relative_day(_clean(tm.group(2)), today), "relative"
        jobs.append(schema.new_job(
            KEY, jid.group(1), f"{BASE}/jobs/view/{jid.group(1)}", _clean(title.group(1)), _clean(sub.group(1)) if sub else "",
            company_url=html.unescape(co_url.group(1)).split("?")[0] if co_url else None,
            locations_raw=[_clean(loc.group(1))] if loc and _clean(loc.group(1)) else [],
            posted_at=posted, posted_precision=precision, ctc_text=_clean(sal.group(1)) if sal else "",
            is_repost=True if tm and common.is_repost_text(tm.group(2)) else None,
            logo=html.unescape(img.group(1)) if img else None))
    return jobs


def apply_detail(job, d, today):
    """Fill a job from what its public job page showed (the dict DETAIL_JS returns)."""
    desc = (d.get("desc") or "").strip()
    if desc:
        job["description"], job["description_complete"] = desc, True
    crit = {}
    for c in d.get("crit") or []:
        parts = [p.strip() for p in c.split("\n") if p.strip()]
        if len(parts) >= 2:
            crit[parts[0].lower()] = parts[-1]
    if crit.get("industries"):
        job["company_hints"]["industry"] = crit["industries"]
    if crit.get("seniority level"):
        job["seniority"] = crit["seniority level"]
    if crit.get("employment type"):
        job["job_type"] = crit["employment type"]
    if (d.get("sal") or "").strip():
        job["ctc_text"] = re.sub(r"\s+", " ", d["sal"]).strip()
    if (d.get("apps") or "").strip():
        job["applicants"] = re.sub(r"\s+", " ", d["apps"]).strip()
    posted = (d.get("posted") or "").strip()
    if common.is_repost_text(posted):
        job["is_repost"] = True             # LinkedIn shows when it was reposted, never the first posting date
    if posted and not job.get("posted_at") and common.relative_day(posted, today):
        job["posted_at"], job["posted_precision"] = common.relative_day(posted, today), "relative"
    if d.get("closed"):
        job["closed"] = True
    if d.get("company_url") and not job.get("company_url"):
        job["company_url"] = d["company_url"].split("?")[0]
    if job.get("company_url") and "/company/" in job["company_url"]:
        job["company_hints"]["linkedin_url"] = job["company_url"]
    return job


def company_record(c):
    """What a public company page showed -> the record kept in cache/li_company.json (v1 shape, 'v': 3, plus website / about)."""
    f = c.get("facts") or {}
    text = c.get("text") or ""
    m = re.search(r"View all ([\d,]+) employees", text) or re.search(r"(\d[\d,]*)\+?(?:\s*[-–]\s*[\d,]+)?\s+employees", text)
    sz = re.search(r"(\d[\d,]*)", f.get("Company size", ""))
    n = int(m.group(1).replace(",", "")) if m else (int(sz.group(1).replace(",", "")) if sz else None)
    fy = re.search(r"(19|20)\d\d", f.get("Founded", ""))
    return {"headcount": n, "industry": f.get("Industry", ""), "type": f.get("Type", ""), "founded": int(fy.group()) if fy else None,
            "size": f.get("Company size", ""), "website": (f.get("Website", "").split() or [""])[0], "about": re.sub(r"\s+", " ", c.get("about") or "").strip()[:600], "v": 3}


def apply_company(job, rec):
    h = job["company_hints"]
    band = re.sub(r"\s*employees?\s*$", "", rec.get("size") or "").strip()
    for name, val in (("headcount", rec.get("headcount")), ("size_band", band), ("industry", rec.get("industry")), ("company_type", rec.get("type")),
                      ("founded", rec.get("founded")), ("website", rec.get("website")), ("about", rec.get("about"))):
        if val and not (name == "industry" and h.get("industry")):
            h[name] = val
    return job


@contextlib.contextmanager
def _session(run):
    with session.open(KEY, run.ctx) as (page, logged_in):
        run.logged_in = logged_in
        yield page


def _fetch(run):
    with _session(run) as page:
        def one(item):
            fam, label, url = item
            run.load("searches")
            session.visit(page, url, settle=3)
            for _ in range(MAX_SCROLLS):
                n = page.locator(".base-card").count()
                if n == 0:
                    break
                page.mouse.wheel(0, 7000)
                page.wait_for_timeout(1400)
                more = page.locator("button.infinite-scroller__show-more-button:visible")
                if more.count():
                    more.first.click()
                    page.wait_for_timeout(1600)
                if page.locator(".base-card").count() == n:
                    break
            why = session.is_blocked(page)
            if why:
                raise common.Blocked(why)
            body = page.content()
            common.dump(f"linkedin_search_{fam}_{label}.html", body)
            jobs = parse_search(body, run.ctx.today)
            if not jobs and run.logged_in:
                raise RuntimeError("signed-in LinkedIn search layout is not supported yet (untested): no cards could be read")
            for j in jobs:
                run.add(j)
            run.notes.append(f"{fam} / {label}: boolean string accepted, {len(jobs)} cards" if jobs else f"{fam} / {label}: 0 cards")
            run.log(f"{fam} / {label}: {len(jobs)} cards (unique so far {len(run.jobs)})")
        common.rotating(run, search_urls(run.ctx.rules), one)


def fetch(ctx):
    return common.run_fetch(KEY, ctx, _fetch)


def _read_one(job, run, page):
    session.visit(page, job["url"], settle=2.5)
    d = page.evaluate(DETAIL_JS)
    common.dump(f"linkedin_job_{job['id']}.json", d)
    apply_detail(job, d, run.ctx.today)
    if not job["description_complete"]:
        run.notes.append(f"{job['id']}: job page showed no description")
    url = job.get("company_url")
    if not url or "/company/" not in url:
        return
    cache_file = Path(run.ctx.cache) / COMPANY_CACHE
    cache = schema.read_json(cache_file, {}) or {}
    rec = cache.get(url)
    if not (rec and rec.get("v") == 3) and not getattr(run, "company_budget_out", False):
        try:
            run.load("company_views", search=False)
        except common.BudgetStop as e:
            run.company_budget_out = True
            run.notes.append(str(e))
            return
        session.visit(page, url, settle=2.5)
        c = page.evaluate(COMPANY_JS)
        common.dump(f"linkedin_company_{url.rsplit('/', 1)[-1]}.json", c)
        rec = company_record(c)
        if rec["headcount"] or rec["industry"] or rec["size"]:      # never cache an empty page as a lookup result
            cache = schema.read_json(cache_file, {}) or {}
            cache[url] = rec
            schema.write_json(cache_file, cache)
        else:
            rec = None
    if rec and rec.get("v") == 3:
        apply_company(job, rec)


def fetch_details(jobs, ctx):
    return common.run_details(KEY, jobs, ctx, _read_one, kind="job_views", opener=_session)
