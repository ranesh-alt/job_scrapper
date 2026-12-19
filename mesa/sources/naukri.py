"""Naukri through Microsoft Edge (Playwright), reading the JSON the search page itself receives from /jobapi/v3/search.

STATE ON 19 DEC 2026: Naukri (Akamai) answers "Access Denied" to headless Edge that identifies itself honestly, on the first page.
v1 got through only by overriding the browser's user-agent, which this build does not do (no detection evasion). The adapter therefore
reports status 'blocked' today. Everything below the block check follows v1's working recipe and field names but could NOT be
re-verified against live responses in this build: see docs/notes/B.md ("Naukri").

Search:  https://www.naukri.com/<slug>-jobs-in-<city>?k=<keywords>&l=<city>&jobAge=<days>   (jobAge = rules.post_age.max_days)
Keywords: the spec's boolean strings first; a boolean search that returns nothing falls back to one search per quoted title, and
         stats.notes records which style returned jobs.
Salary band: Naukri's salary filter also matches jobs whose figure is hidden. A second pass with the bands at or above ctc.min_lpa
         marks those jobs ctc_hidden_band = '<band floor>L+' (e.g. '25L+'), the only place a hidden band is ever set.
"""
import contextlib, re
from urllib.parse import quote

from .. import schema
from . import common, session

KEY = "naukri"
BASE = "https://www.naukri.com"
HEADLESS = True                      # see module docstring; a visible window is the owner's call, not this adapter's
CITY_SLUGS = {"Bengaluru": "bangalore", "Mumbai": "mumbai", "Delhi NCR": "delhi-ncr", "Hyderabad": "hyderabad", "Pune": "pune"}
REMOTE_PARAM = "&wfhType=2"          # Naukri's 'Remote' work-mode filter (unverified in this build)
SALARY_BANDS = [(0, "0to3"), (3, "3to6"), (6, "6to10"), (10, "10to15"), (15, "15to25"), (25, "25to50"), (50, "50to75"), (75, "75to100")]   # lakhs: (floor, filter value)
PAGES_PER_SEARCH = 2                 # 20 jobs a page


def _slug(text):
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")


def proving_bands(rules):
    """Naukri salary-filter bands whose floor is at or above the CTC floor -> (label for ctc_hidden_band, URL params)."""
    floor = rules["ctc"]["min_lpa"]
    bands = [(lo, v) for lo, v in SALARY_BANDS if lo >= floor]
    return (f"{bands[0][0]}L+", "".join(f"&ctcFilter={v}" for _, v in bands)) if bands else (None, "")


def search_url(keywords, city, rules, page=1, extra="", slug=None):
    days = rules["post_age"]["max_days"]
    path = f"{slug or _slug(keywords)[:60] or 'jobs'}-jobs" + (f"-in-{city}" if city else "") + (f"-{page}" if page > 1 else "")
    return f"{BASE}/{path}?k={quote(keywords)}" + (f"&l={city}" if city else "") + f"&jobAge={days}{extra}"


def places(rules):
    """[(label, city slug or '', extra params)]: each allowed city, then remote roles."""
    return [(c, CITY_SLUGS.get(c, _slug(c)), "") for c in common.allowed_cities(rules)] + [("Remote (India)", "", REMOTE_PARAM)]


def search_plan(rules):
    """[(family, boolean string, place label, city slug, extra)]"""
    return [(fam, q, label, city, extra) for label, city, extra in places(rules) for fam, q in common.boolean_queries(rules)]


def parse_search(data, place_label=None):
    """/jobapi/v3/search JSON -> raw jobs (field names as used by v1)."""
    jobs = []
    for x in (data or {}).get("jobDetails") or []:
        if not x.get("jobId") or not x.get("title"):
            continue
        ph = {q.get("type"): (q.get("label") or "") for q in x.get("placeholders") or []}
        sal = ph.get("salary", "").strip()
        url = x.get("jdURL") or ""
        ab = x.get("ambitionBoxData") or {}
        hints = {}
        try:
            if ab.get("ReviewsCount"):
                hints["ambitionbox_reviews"] = int(float(ab["ReviewsCount"]))
            if ab.get("AggregateRating"):
                hints["ambitionbox_rating"] = ab["AggregateRating"]
        except (TypeError, ValueError):
            pass
        posted = common.epoch_day(x.get("createdDate"))
        precision = "exact" if posted else "unknown"
        jobs.append(schema.new_job(
            KEY, x["jobId"], BASE + url if url.startswith("/") else url, x["title"], x.get("companyName") or "",
            locations_raw=[s.strip() for s in re.split(r",|/", ph.get("location", "")) if s.strip()],
            posted_at=posted, posted_precision=precision,
            ctc_text=sal if re.search(r"\d", sal) else "",            # "Not disclosed" is not a listed CTC
            description=common.to_text(x.get("jobDescription") or ""), description_complete=False,     # the card text is a cut-off snippet
            experience_text=ph.get("experience", "").strip(), logo=x.get("logoPathV3") or x.get("logoPath"), company_hints=hints))
    return jobs


@contextlib.contextmanager
def _session(run):
    with session.open(KEY, run.ctx, headless=HEADLESS) as (page, logged_in):
        run.logged_in = logged_in
        yield page


def _search(run, page, url):
    """Load one search page and return the JSON its own request received. Wall -> Blocked. No answer -> None."""
    run.load("pages")
    try:
        with page.expect_response(lambda r: "/jobapi/v3/search" in r.url and r.status == 200, timeout=30000) as info:
            resp = page.goto(url, wait_until="domcontentloaded", timeout=45000)
        data = info.value.json()
    except Exception as e:
        why = session.is_blocked(page)
        if why:
            raise common.Blocked(why)
        st = None
        with contextlib.suppress(Exception):
            st = resp.status
        if st in (403, 429):
            raise common.Blocked(f"HTTP {st}")
        run.notes.append(f"no search answer for {url.split('?')[0][-60:]}: {e.__class__.__name__}")
        return None
    common.dump(f"naukri_search_{run.stats['searches']}.json", data)
    return data


def _fetch(run):
    band_label, band_params = proving_bands(run.ctx.rules)
    with _session(run) as page:
        def collect(keywords, city, extra, tag_band=False):
            got = 0
            for n in range(1, PAGES_PER_SEARCH + 1):
                data = _search(run, page, search_url(keywords, city, run.ctx.rules, n, extra + (band_params if tag_band else "")))
                jobs = parse_search(data)
                for j in jobs:
                    if tag_band:
                        if j["id"] in run.jobs and not run.jobs[j["id"]]["ctc_text"]:
                            run.jobs[j["id"]]["ctc_hidden_band"] = band_label
                    else:
                        run.add(j)
                got += len(jobs)
                if len(jobs) < 20:
                    break
            return got

        def one(item):
            fam, q, label, city, extra = item
            n = collect(q, city, extra)
            if n:
                run.notes.append(f"{fam} / {label}: boolean string returned {n} jobs")
                queries = [q]
            else:
                queries = common.boolean_phrases(q)
                n = sum(collect(t, city, extra) for t in queries)
                run.notes.append(f"{fam} / {label}: boolean string returned nothing; per-title searches returned {n} jobs")
            if band_label and n:
                for kw in queries:
                    collect(kw, city, extra, tag_band=True)
            run.log(f"{fam} / {label}: {n} jobs (unique so far {len(run.jobs)})")
        common.rotating(run, search_plan(run.ctx.rules), one)


def fetch(ctx):
    return common.run_fetch(KEY, ctx, _fetch)


def _read_one(job, run, page):
    session.visit(page, job["url"], settle=2.5)
    ld = common.ld_jobposting(page.content())          # the schema.org block job pages publish; no Naukri-specific selectors are guessed
    if ld and ld.get("description"):
        job["description"] = common.to_text(ld["description"])
        job["description_complete"] = bool(job["description"])
    else:
        run.notes.append(f"{job['id']}: job page had no readable description block")


def fetch_details(jobs, ctx):
    return common.run_details(KEY, jobs, ctx, _read_one, kind="pages", opener=_session)
