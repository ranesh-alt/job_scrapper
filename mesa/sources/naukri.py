"""Naukri through Microsoft Edge (Playwright), reading the JSON the search page itself receives from /jobapi/v3/search.

STATE ON 19 DEC 2026: Naukri (Akamai) answers "Access Denied" to headless Edge that identifies itself honestly, on the first page.
v1 got through only by overriding the browser's user-agent, which this build does not do (no detection evasion). The adapter therefore
reports status 'blocked', and after the first refusal Naukri is left alone for rules.pacing.block_cooldown_hours.
Everything below the block check follows v1's recipe and field names but could NOT be verified against live responses: see
docs/notes/B.md ("Naukri").

Search:  https://www.naukri.com/<slug>-jobs-in-<city>?k=<keywords>&l=<city>&jobAge=<days>   (jobAge = rules.post_age.max_days).
         Budget kind 'pages'. Job pages: budget kind 'job_views' (falls back to the page budget while rules.json sets none for Naukri).
Keywords: the spec's boolean strings first; a boolean search that returns nothing falls back to one search per quoted title, and
         stats.notes records which style returned jobs. The board is given up for the run after QUIET_LIMIT searches in a row without
         an answer ('blocked') or EMPTY_LIMIT searches in a row without jobs ('partial').
Hidden salary band: ctc_hidden_band is set ONLY when the answers themselves prove the salary filter was applied (band_proof):
         the page's own API request carried the filter, the filtered search has strictly fewer jobs than the same search unfiltered,
         and no job in the filtered answer shows a pay below the floor. Otherwise it stays None and a note says why.
"""
import contextlib, re
from urllib.parse import quote

from .. import schema
from . import common, session

KEY = "naukri"
BASE = "https://www.naukri.com"
HEADLESS = True                      # see module docstring; a visible window is the owner's call, not this adapter's
CITY_SLUGS = {"Bengaluru": "bangalore", "Mumbai": "mumbai", "Delhi NCR": "delhi-ncr", "Hyderabad": "hyderabad", "Pune": "pune", "Chennai": "chennai"}
REMOTE_PARAM = "&wfhType=2"          # Naukri's 'Remote' work-mode filter (unverified)
SALARY_PARAM = "ctcFilter"           # (unverified)
SALARY_BANDS = [(0, "0to3"), (3, "3to6"), (6, "6to10"), (10, "10to15"), (15, "15to25"), (25, "25to50"), (50, "50to75"), (75, "75to100")]   # lakhs: (floor, filter value)
PAGES_PER_SEARCH = 2                 # 20 jobs a page
API_MARK = "/jobapi/v3/search"


def _slug(text):
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")


def proving_bands(rules):
    """Naukri salary-filter bands whose floor is at or above the CTC floor -> (label for ctc_hidden_band, URL params, band floor in lakhs)."""
    floor = rules["ctc"]["min_lpa"]
    bands = [(lo, v) for lo, v in SALARY_BANDS if lo >= floor]
    if not bands:
        return None, "", None
    return f"{bands[0][0]}L+", "".join(f"&{SALARY_PARAM}={v}" for _, v in bands), bands[0][0]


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


def _to_job(x):
    if not x.get("jobId") or not x.get("title"):
        return None
    ph = {q.get("type"): str(q.get("label") or "") for q in x.get("placeholders") or [] if isinstance(q, dict)}
    sal = ph.get("salary", "").strip()
    url = str(x.get("jdURL") or "")
    ab = x.get("ambitionBoxData") if isinstance(x.get("ambitionBoxData"), dict) else {}
    hints = {}
    try:
        if ab.get("ReviewsCount"):
            hints["ambitionbox_reviews"] = int(float(ab["ReviewsCount"]))
        if ab.get("AggregateRating"):
            hints["ambitionbox_rating"] = ab["AggregateRating"]
    except (TypeError, ValueError):
        pass
    posted = common.epoch_day(x.get("createdDate"))
    return schema.new_job(
        KEY, x["jobId"], BASE + url if url.startswith("/") else url, str(x["title"]).strip(), x.get("companyName") or "",
        locations_raw=[s.strip() for s in re.split(r",|/", ph.get("location", "")) if s.strip()],
        posted_at=posted, posted_precision="exact" if posted else "unknown",
        ctc_text=sal if re.search(r"\d", sal) else "",            # "Not disclosed" is not a listed CTC
        description=common.to_text(x.get("jobDescription") or ""), description_complete=False,     # the card text is a cut-off snippet
        experience_text=ph.get("experience", "").strip(), logo=x.get("logoPathV3") or x.get("logoPath"), company_hints=hints)


def parse_search(data, skipped=None):
    """/jobapi/v3/search JSON -> raw jobs (field names as used by v1); None when the answer is not a search result."""
    if not isinstance(data, dict):
        return None
    return common.each_card(data.get("jobDetails") or [], _to_job, skipped)


def _top_lakhs(pay):
    """Top figure of a pay text in lakhs a year ('25-35 Lacs PA' -> 35.0); None when it cannot be read with certainty."""
    m = re.search(r"(\d+(?:\.\d+)?)\s*(?:-|to)\s*(\d+(?:\.\d+)?)\s*(lacs?|lakhs?|lpa|cr|crores?)\b", pay or "", re.I) \
        or re.search(r"()(\d+(?:\.\d+)?)\s*(lacs?|lakhs?|lpa|cr|crores?)\b", pay or "", re.I)
    if not m:
        return None
    return float(m.group(2)) * (100 if m.group(3).lower().startswith("cr") else 1)


def band_proof(plain, band, request_url, band_params, floor):
    """'' when the filtered answer `band` proves that Naukri applied the salary filter, else the reason it does not.
    plain / band: the /jobapi/v3/search JSON of the same search without and with the filter; request_url: the address of the API
    request the page itself made for the filtered search."""
    wanted = re.findall(rf"{SALARY_PARAM}=([\w]+)", band_params)
    if not wanted or any(f"{SALARY_PARAM}={v}" not in (request_url or "") for v in wanted):
        return "the page's own search request did not carry the salary filter"
    try:
        n_plain, n_band = int(plain["noOfJobs"]), int(band["noOfJobs"])
    except (KeyError, TypeError, ValueError):
        return "the answers do not state how many jobs matched"
    if not 0 < n_band < n_plain:
        return f"the filtered search matched {n_band} jobs and the unfiltered one {n_plain}: no sign that the filter did anything"
    for j in parse_search(band) or []:
        if j["ctc_text"]:
            top = _top_lakhs(j["ctc_text"])
            if top is None:
                return f"a pay text in the filtered answer could not be read ('{j['ctc_text'][:40]}')"
            if top < floor:
                return f"the filtered answer contains a job that lists pay below the floor ('{j['ctc_text'][:40]}')"
    return ""


@contextlib.contextmanager
def _session(run):
    note = session.profile_note(KEY)
    if note:
        run.stats["profile"] = note
        run.notes.append(note)
    with session.open(KEY, run.ctx, headless=HEADLESS) as (page, logged_in):
        run.logged_in = logged_in
        yield page


def _search(run, page, url):
    """Load one search page -> (JSON its own API request received, that request's address). Wall -> Blocked. No answer -> (None, None)."""
    run.load("pages")
    resp = None
    try:
        with page.expect_response(lambda r: API_MARK in r.url and r.status == 200, timeout=30000) as info:
            resp = page.goto(url, wait_until="domcontentloaded", timeout=45000)
        data = info.value.json()
        api_url = info.value.url
    except Exception as e:
        why = session.is_blocked(page)
        if why:
            raise common.Blocked(why)
        st = getattr(resp, "status", None)
        if st in (403, 429):
            raise common.Blocked(f"HTTP {st}", status=st)
        run.notes.append(f"no search answer for {url.split('?')[0][-60:]}: {e.__class__.__name__}")
        return None, None
    run.dump(f"naukri_search_{run.stats['searches']}.json", data)
    return (data if isinstance(data, dict) else None), api_url


def _fetch(run):
    band_label, band_params, band_floor = proving_bands(run.ctx.rules)
    run.stats["hidden_band_tagged"] = 0
    with _session(run) as page:
        def collect(keywords, city, extra):
            """Plain search, up to PAGES_PER_SEARCH pages -> (number of cards, first page's JSON)."""
            got, first = 0, None
            for n in range(1, PAGES_PER_SEARCH + 1):
                data, _ = _search(run, page, search_url(keywords, city, run.ctx.rules, n, extra))
                jobs = parse_search(data, run.skipped)
                if jobs is None:
                    run.answer(None)
                    break
                first = first if first is not None else data
                for j in jobs:
                    run.add(j)
                run.answer([j["id"] for j in jobs])
                got += len(jobs)
                if len(jobs) < 20:
                    break
            return got, first

        def tag_hidden(keywords, city, extra, plain):
            """Second pass with the salary filter. Tags only on proof (see band_proof)."""
            data, api_url = _search(run, page, search_url(keywords, city, run.ctx.rules, 1, extra + band_params))
            if parse_search(data) is None:
                run.answer(None)
                return
            why = band_proof(plain, data, api_url, band_params, band_floor)
            if why:
                if not getattr(run, "band_noted", False):
                    run.band_noted = True
                    run.notes.append(f"hidden salary band not recorded: {why}")
                return
            for j in parse_search(data) or []:
                mine = run.jobs.get(j["id"])
                if mine is not None and not mine["ctc_text"]:
                    mine["ctc_hidden_band"] = band_label
                    run.stats["hidden_band_tagged"] += 1

        def one(item):
            fam, q, label, city, extra = item
            n, first = collect(q, city, extra)
            searched = [(q, first)]
            if n:
                run.notes.append(f"{fam} / {label}: boolean string returned {n} jobs")
            else:
                searched = []
                for t in common.boolean_phrases(q):
                    k, first = collect(t, city, extra)
                    n += k
                    if k:
                        searched.append((t, first))
                run.notes.append(f"{fam} / {label}: boolean string returned nothing; per-title searches returned {n} jobs")
            if band_label:
                for kw, plain in searched:
                    if plain is not None:
                        tag_hidden(kw, city, extra, plain)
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
    return common.run_details(KEY, jobs, ctx, _read_one, kind="job_views", opener=_session)
