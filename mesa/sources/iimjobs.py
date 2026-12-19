"""IIMJobs through Microsoft Edge (Playwright), logged-out, reading the JSON the search page itself receives from
gladiator.iimjobs.com/job/search.

Tested 19 Dec 2026, logged-out: the old keyword address /k/<kw>-jobs shows "No Job Found", but /search/<kw>-jobs lists 50 jobs a page
without sign-in, each with an exact creation time, locations, experience range, applications count and (when the recruiter shows it)
the salary range in lakhs. The job page publishes a schema.org JobPosting block with the full description.
IIMJobs has no boolean search, so each role title is searched on its own free-text search (all 10 roles; a rotating cursor spreads
the titles over runs). Budget kinds: 'pages' for search loads (two per title: the page, then its "Last Week" filter), 'job_views'
for job pages.
Date filter: the page's "Posting > Last Week" control is used; if it cannot be applied the unfiltered newest page is used and
stats.notes says so (the age check still drops old posts).
Title: kept exactly as posted ("Company - Role - detail"); job['title_without_company'] holds the part after the company prefix
when the board's own designation field confirms where the role starts.
A profile folder is never opened (session.SIGNED_IN_READY): the board is read logged-out.
"""
import contextlib, re
from urllib.parse import quote

from .. import schema
from . import common, session

KEY = "iimjobs"
BASE = "https://www.iimjobs.com"
API_MARK = "/job/search"
FILTER_LABEL = "Last Week"


def search_urls(rules):
    return [(t, f"{BASE}/search/{quote(t)}-jobs") for t in common.search_titles(rules)]


def _without_company(x):
    """The title without its 'Company - ' prefix, only when the board's own designation field confirms where the role starts."""
    full, des = str(x.get("title") or "").strip(), str(x.get("jobdesignation") or "").strip()
    if " - " in full and des:
        head, rest = full.split(" - ", 1)
        if rest.lower().startswith(des.lower()[:12]) and not head.lower().startswith(des.lower()[:12]):
            return rest.strip()
    return full


def _names(v):
    """Location names from the board's list of {id, name}; tolerates plain strings."""
    out = []
    for l in v if isinstance(v, list) else ([v] if isinstance(v, str) else []):
        name = l.get("name") if isinstance(l, dict) else l if isinstance(l, str) else None
        if name and str(name).strip():
            out.append(str(name).strip())
    return out


def to_job(x):
    if not x.get("id") or not x.get("title"):
        return None
    co = x.get("companyData") if isinstance(x.get("companyData"), dict) else {}
    full = str(x["title"]).strip()
    company = str(co.get("companyName") or "").strip() or (full.split(" - ", 1)[0] if " - " in full else "")
    locs = _names(x.get("locations") or x.get("location"))
    locs += [s.strip() for s in re.split(r",|/", str(x.get("otherLocation") or "")) if s.strip()]
    lo, hi = x.get("min"), x.get("max")
    pay = ""
    try:
        if not x.get("hideSal") and float(x.get("maxSal") or 0) > 0:
            pay = f"{x.get('minSal')}-{x.get('maxSal')} LPA"            # shown on the job page exactly like this ("20-35 LPA")
    except (TypeError, ValueError):
        pay = ""
    hints = {}
    if x.get("confidential"):
        hints["confidential"] = True
    if x.get("creatorDomainName"):
        hints["poster_email_domain"] = x["creatorDomainName"]         # domain of whoever posted: an agency signal when it is not the company's
    posted = common.epoch_day(x.get("createdTimeMs") or x.get("createdTime"))
    j = schema.new_job(
        KEY, x["id"], x.get("jobDetailUrl") or f"{BASE}/j/{x['id']}", full, company, locations_raw=locs,
        posted_at=posted, posted_precision="exact" if posted else "unknown", ctc_text=pay,
        work_mode_hint="Remote" if x.get("workFromHome") else None,
        experience_text=f"{lo} - {hi} yrs" if lo is not None and hi is not None else "",
        applicants=f"{x['applyCount']} applications" if x.get("applyCount") is not None else "",
        logo=co.get("logo") or co.get("logoPath") or None, company_hints=hints)
    short = _without_company(x)
    if short != full:
        j["title_without_company"] = short
    return j


def parse_search(data, skipped=None):
    """/job/search JSON -> (raw jobs, has_more). jobs is None when the answer is not a search result at all."""
    if not isinstance(data, dict) or not isinstance(data.get("data"), list):
        return None, False
    return common.each_card(data["data"], to_job, skipped), bool(data.get("hasMore"))


def parse_job_page(body, job):
    ld = common.ld_jobposting(body)
    if not ld or not ld.get("description"):
        return False
    job["description"] = common.to_text(ld["description"])
    job["description_complete"] = bool(job["description"])
    return job["description_complete"]


@contextlib.contextmanager
def _session(run):
    note = session.profile_note(KEY)
    if note:
        run.stats["profile"] = note
        run.notes.append(note)
    with session.open(KEY, run.ctx) as (page, logged_in):
        run.logged_in = logged_in
        yield page


def _wall(page):
    why = session.is_blocked(page)
    if why:
        raise common.Blocked(why)


def _apply_week_filter(run, page):
    """Use the page's own Posting > Last Week control. Returns the filtered JSON, or None when the control did not answer."""
    try:
        page.get_by_text("Posting", exact=True).first.click(timeout=5000)
        page.wait_for_timeout(800)
        page.get_by_text(FILTER_LABEL, exact=True).first.click(timeout=5000)
        page.wait_for_timeout(500)
        page.keyboard.press("Escape")
        page.wait_for_timeout(300)
        run.load("pages")
        with page.expect_response(lambda r: API_MARK in r.url and r.status == 200, timeout=15000) as info:
            page.get_by_role("button", name="Search").last.click(timeout=5000)
        m = re.search(r"posting=(\d+)", info.value.url)
        if m and not getattr(run, "filter_noted", False):
            run.filter_noted = True
            run.notes.append(f"'{FILTER_LABEL}' is posting={m.group(1)} in the board's own search request")
        return info.value.json()
    except (common.BudgetStop, common.Blocked):
        raise
    except Exception as e:
        _wall(page)
        run.notes.append(f"'{FILTER_LABEL}' filter could not be applied ({e.__class__.__name__}); unfiltered results used")
        return None


def _fetch(run):
    run.filter_ok = None
    with _session(run) as page:
        def one(item):
            title, url = item
            run.load("pages")
            try:
                with page.expect_response(lambda r: API_MARK in r.url and r.status == 200, timeout=30000) as info:
                    page.goto(url, wait_until="domcontentloaded", timeout=45000)
                data = info.value.json()
            except Exception as e:
                _wall(page)
                run.notes.append(f"'{title}': the page made no job search request ({e.__class__.__name__})")
                run.answer(None)
                return
            page.wait_for_timeout(1500)
            _wall(page)
            if parse_search(data)[0] is None:              # an answer that is not a result list: do not go on to the filter
                run.notes.append(f"'{title}': the search answer was not a result list")
                run.answer(None)
                return
            if run.filter_ok is not False:                 # stop trying after the first failure: no point repeating a dead control
                filtered = _apply_week_filter(run, page)
                run.filter_ok = filtered is not None and parse_search(filtered)[0] is not None
                if run.filter_ok:
                    data = filtered
            run.dump(f"iimjobs_search_{title}.json", data)
            jobs, _more = parse_search(data, run.skipped)
            for j in jobs:
                run.add(j)
            run.log(f"'{title}': {len(jobs)} cards{' (last week)' if run.filter_ok else ''} (unique so far {len(run.jobs)})")
            run.answer([j["id"] for j in jobs])
        common.rotating(run, search_urls(run.ctx.rules), one)
    if run.filter_ok:
        run.notes.append(f"'{FILTER_LABEL}' posting filter applied")


def fetch(ctx):
    return common.run_fetch(KEY, ctx, _fetch)


def _read_one(job, run, page):
    session.visit(page, job["url"], settle=2.5)
    body = page.content()
    run.dump(f"iimjobs_job_{job['id']}.html", body)
    if not parse_job_page(body, job):
        run.notes.append(f"{job['id']}: job page had no description block")


def fetch_details(jobs, ctx):
    return common.run_details(KEY, jobs, ctx, _read_one, kind="job_views", opener=_session)
