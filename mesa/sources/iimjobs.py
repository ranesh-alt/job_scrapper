"""IIMJobs through Microsoft Edge (Playwright), reading the JSON the search page itself receives from gladiator.iimjobs.com/job/search.

Re-tested 19 Dec 2026, logged-out: the old keyword address /k/<kw>-jobs shows "No Job Found", but /search/<kw>-jobs lists 50 jobs a page
without sign-in, each with an exact creation time, locations, experience range, applications count and (when the recruiter shows it)
the salary range in lakhs. The job page publishes a schema.org JobPosting block with the full description.
IIMJobs has no boolean search, so each role title is searched on its own (a rotating cursor spreads them over runs).
Date filter: the page's "Posting > Last Week" control is tried once per run; if it cannot be applied the unfiltered newest page is used
and stats.notes says so (the age check still drops old posts).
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


def _title(x):
    """IIMJobs titles are 'Company - Role - detail'. Drop the company prefix only when the board's own designation field confirms where the role starts."""
    full, des = (x.get("title") or "").strip(), (x.get("jobdesignation") or "").strip()
    if " - " in full and des:
        head, rest = full.split(" - ", 1)
        if rest.lower().startswith(des.lower()[:12]) and not head.lower().startswith(des.lower()[:12]):
            return rest.strip()
    return full


def to_job(x):
    co = x.get("companyData") or {}
    full = (x.get("title") or "").strip()
    company = (co.get("companyName") or "").strip() or (full.split(" - ", 1)[0] if " - " in full else "")
    locs = [l.get("name") for l in (x.get("locations") or x.get("location") or []) if l.get("name")]
    locs += [s.strip() for s in re.split(r",|/", x.get("otherLocation") or "") if s.strip()]
    lo, hi = x.get("min"), x.get("max")
    pay = ""
    if not x.get("hideSal") and (x.get("maxSal") or 0) > 0:
        pay = f"{x.get('minSal')}-{x.get('maxSal')} LPA"            # shown on the job page exactly like this ("20-35 LPA")
    hints = {}
    if x.get("confidential"):
        hints["confidential"] = True
    if x.get("creatorDomainName"):
        hints["poster_email_domain"] = x["creatorDomainName"]         # domain of whoever posted: an agency signal when it is not the company's
    posted = common.epoch_day(x.get("createdTimeMs") or x.get("createdTime"))
    j = schema.new_job(
        KEY, x["id"], x.get("jobDetailUrl") or f"{BASE}/j/{x['id']}", _title(x), company, locations_raw=locs,
        posted_at=posted, posted_precision="exact" if posted else "unknown", ctc_text=pay,
        work_mode_hint="Remote" if x.get("workFromHome") else None,
        experience_text=f"{lo} - {hi} yrs" if lo is not None and hi is not None else "",
        applicants=f"{x['applyCount']} applications" if x.get("applyCount") is not None else "",
        logo=co.get("logo") or co.get("logoPath") or None, company_hints=hints)
    j["title_as_posted"] = full
    return j


def parse_search(data):
    """/job/search JSON -> (raw jobs, has_more)."""
    d = data or {}
    return [to_job(x) for x in d.get("data") or [] if x.get("id") and x.get("title")], bool(d.get("hasMore"))


def parse_job_page(body, job):
    ld = common.ld_jobposting(body)
    if not ld or not ld.get("description"):
        return False
    job["description"] = common.to_text(ld["description"])
    job["description_complete"] = bool(job["description"])
    return job["description_complete"]


@contextlib.contextmanager
def _session(run):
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
    except common.BudgetStop:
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
                return
            page.wait_for_timeout(1500)
            _wall(page)
            if run.filter_ok is not False:                 # stop trying after the first failure: no point repeating a dead control
                filtered = _apply_week_filter(run, page)
                run.filter_ok = filtered is not None
                if filtered is not None:
                    data = filtered
            common.dump(f"iimjobs_search_{title}.json", data)
            jobs, _more = parse_search(data)
            for j in jobs:
                run.add(j)
            run.log(f"'{title}': {len(jobs)} cards{' (last week)' if run.filter_ok else ''} (unique so far {len(run.jobs)})")
        common.rotating(run, search_urls(run.ctx.rules), one)
    if run.filter_ok:
        run.notes.append(f"'{FILTER_LABEL}' posting filter applied")


def fetch(ctx):
    return common.run_fetch(KEY, ctx, _fetch)


def _read_one(job, run, page):
    session.visit(page, job["url"], settle=2.5)
    body = page.content()
    common.dump(f"iimjobs_job_{job['id']}.html", body)
    if not parse_job_page(body, job):
        run.notes.append(f"{job['id']}: job page had no description block")


def fetch_details(jobs, ctx):
    return common.run_details(KEY, jobs, ctx, _read_one, kind="job_views", opener=_session)
