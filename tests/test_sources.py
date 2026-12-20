"""Offline tests for mesa.sources (stdlib unittest, no network).   PYTHONIOENCODING=utf-8 python -m unittest tests.test_sources -v

Fixtures in tests/fixtures/sources/ are real responses saved on 19 Dec 2026, trimmed, with people's names / emails / phones removed
(see README.md there). naukri_search_synthetic.json is hand-made: Naukri refused every live request, so no real body exists.
"""
import contextlib, copy, html, json, os, re, sys, tempfile, types, unittest, urllib.error
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest import mock

from mesa import login, schema, sources
from mesa.context import Ctx
from mesa.sources import common, company_board, cutshort, iimjobs, instahyre, linkedin, naukri, session, wellfound, ycombinator

FIX = schema.FIXTURES / "sources"
TODAY = date(2026, 12, 19)
EXCLUDED = ("kolkata", "calcutta", "ahmedabad", "gandhinagar")
DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def fx(name):
    return (FIX / name).read_text(encoding="utf-8")


def make_ctx(tmp, live=False, **caps):
    """A Ctx that never sleeps, keeps its budget and state in a temp folder, with optional per-board caps, e.g. cutshort={'max_pages_per_run': 2}."""
    rules = copy.deepcopy(schema.load_rules())
    for site, cap in caps.items():
        rules["pacing"][site] = dict(cap, delay_seconds=[0, 0])
    ctx = Ctx(rules=rules, today=TODAY, log=lambda *a: None, live=live, sleep=lambda s: None)
    ctx.cache = Path(tmp)
    ctx._budget_file = Path(tmp) / "budget.json"
    return ctx


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = self._tmp.name
        self.addCleanup(self._tmp.cleanup)
        self.rules = schema.load_rules()
        env = mock.patch.dict(os.environ, {"MESA_PROFILES_DIR": str(Path(self.tmp) / "profiles")})   # never the owner's real profiles
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("MESA_SOURCES_DUMP", None)

    def assert_raw(self, job, key):
        self.assertEqual(set(schema.RAW_FIELDS) - set(job), set(), "every RAW field must be present")
        self.assertRegex(job["id"], rf"^{key}:\S+$")
        self.assertEqual(job["source"], key)
        self.assertTrue(job["url"].startswith("https://"), job["url"])
        self.assertTrue(job["title"] and job["title"] == job["title"].strip())
        self.assertIsInstance(job["locations_raw"], list)
        self.assertIn(job["posted_precision"], ("exact", "relative", "unknown"))
        if job["posted_at"] is None:
            self.assertEqual(job["posted_precision"], "unknown")
        else:
            self.assertRegex(job["posted_at"], DATE)
            self.assertNotEqual(job["posted_precision"], "unknown")
        self.assertIn(job["is_repost"], (True, False, None))
        self.assertTrue(job["original_posted_at"] is None or DATE.match(job["original_posted_at"]))
        self.assertIsInstance(job["ctc_text"], str)
        self.assertIsInstance(job["description"], str)
        self.assertIsInstance(job["description_complete"], bool)
        if job["description_complete"]:
            self.assertGreater(len(job["description"]), 100)
        self.assertIn(job["work_mode_hint"], (None, "Remote", "Hybrid", "On-site"))
        self.assertIsInstance(job["experience_text"], str)
        self.assertIsInstance(job["applicants"], str)
        self.assertIsInstance(job["company_hints"], dict)
        self.assertTrue(job["fetched_at"])
        json.dumps(job)                                           # must serialise unchanged


# ------------------------------------------------------------------ parsers on saved real responses
class Parsers(Base):
    def test_wellfound(self):
        jobs, known = wellfound.parse_listing(fx("wellfound_listing.html"), "product-manager")
        self.assertTrue(known)
        self.assertGreaterEqual(len(jobs), 5)
        for j in jobs:
            self.assert_raw(j, "wellfound")
            self.assertEqual(j["posted_precision"], "exact")
            self.assertFalse(j["description_complete"])
        j = next(x for x in jobs if x["id"] == "wellfound:4785352")
        self.assertEqual((j["title"], j["company"], j["posted_at"], j["work_mode_hint"]), ("Product Manager", "Zixflow", "2026-09-30", "On-site"))
        self.assertEqual(j["ctc_text"], "₹3L – ₹12L • No equity")
        self.assertEqual(j["company_hints"]["size_band"], "51-200")
        self.assertTrue(wellfound.parse_job_page(fx("wellfound_job.html"), j))
        self.assert_raw(j, "wellfound")
        self.assertTrue(j["description_complete"])
        self.assertEqual(j["company_hints"]["website"], "https://zixflow.com/")

    def test_wellfound_unknown_role_page_is_discarded(self):
        # Wellfound answers 200 with a generic engineering list for a role slug it does not know
        self.assertEqual(wellfound.parse_listing(fx("wellfound_unknown_slug.html"), "strategy"), ([], False))

    def test_ycombinator(self):
        jobs = ycombinator.parse_listing(fx("yc_listing.html"), TODAY)
        self.assertEqual(len(jobs), 6)
        for j in jobs:
            self.assert_raw(j, "ycombinator")
            self.assertEqual(j["posted_precision"], "relative")          # YC only says "3 days"
        j = jobs[0]
        self.assertEqual((j["title"], j["company"], j["posted_at"]), ("Content Marketer", "SigNoz", "2026-12-16"))
        self.assertEqual(j["locations_raw"], ["India", "Remote (US)"])
        self.assertTrue(ycombinator.parse_job_page(fx("yc_job.html"), j))
        self.assert_raw(j, "ycombinator")
        self.assertEqual(j["company_hints"]["headcount"], 38)
        self.assertEqual(j["company_hints"]["founded"], 2021)

    def test_cutshort_listing_carries_full_jd(self):
        jobs = cutshort.parse_listing(fx("cutshort_listing.html"))
        self.assertEqual(len(jobs), 5)
        for j in jobs:
            self.assert_raw(j, "cutshort")
            self.assertEqual(j["posted_precision"], "exact")
            self.assertTrue(j["description_complete"])
            self.assertIn("hiring_for_client", j["company_hints"])
        self.assertEqual(jobs[0]["ctc_text"], "₹2L - ₹9L / yr")
        self.assertEqual(jobs[0]["posted_at"], "2026-12-11")
        self.assertEqual(jobs[-1]["ctc_text"], "", "'Best in industry' is not a listed CTC")
        self.assertIsNone(cutshort.page_jobs("<html>no data</html>"))
        self.assertEqual(cutshort.fetch_details(jobs, make_ctx(self.tmp))["read"], 0)

    def test_company_boards(self):
        ctx = make_ctx(self.tmp)
        gh = company_board.parse_board("greenhouse", "6sense", "6sense", json.loads(fx("ats_greenhouse.json")))
        lv = company_board.parse_board("lever", "fampay", "FamPay", json.loads(fx("ats_lever.json")))
        ab = company_board.parse_board("ashby", "apollo", "Apollo", json.loads(fx("ats_ashby.json")))
        self.assertEqual((len(gh), len(lv)), (2, 2))
        for j in gh + lv + ab:
            self.assert_raw(j, "company_board")
            self.assertEqual(j["posted_precision"], "exact")
            self.assertTrue(j["description_complete"])
        self.assertEqual(gh[0]["id"], f"company_board:greenhouse-6sense-{json.loads(fx('ats_greenhouse.json'))['jobs'][0]['id']}")
        self.assertNotIn("&lt;", gh[0]["description"])
        self.assertEqual(company_board.keep(gh[0], ctx), "")                          # Bengaluru, published 15 Dec
        self.assertEqual(gh[1]["locations_raw"], ["United States, Remote"])           # 'Remote' is left for the location check to judge
        self.assertEqual(company_board.keep(gh[1], ctx), "older_than_window")
        gh[1]["locations_raw"] = ["London"]
        self.assertEqual(company_board.keep(gh[1], ctx), "outside_india")
        self.assertEqual(lv[0]["work_mode_hint"], "On-site")
        self.assertEqual(company_board.keep(lv[0], ctx), "older_than_window")
        self.assertEqual(company_board.fetch_details(gh, ctx)["skipped"], 2)

    def test_instahyre_date_comes_from_the_job_page(self):
        jobs, total = instahyre.parse_listing(fx("instahyre_search.json"))
        self.assertEqual((len(jobs), total), (5, 3072))
        for j in jobs:
            self.assert_raw(j, "instahyre")
            self.assertEqual((j["posted_at"], j["posted_precision"]), (None, "unknown"))   # cards have no date logged-out
        j = jobs[0]
        self.assertTrue(instahyre.parse_job_page(fx("instahyre_job.html"), j))
        self.assert_raw(j, "instahyre")
        self.assertEqual((j["posted_at"], j["posted_precision"], j["experience_text"]), ("2026-12-07", "exact", "4 years"))
        self.assertEqual(j["ctc_text"], "")

    def test_iimjobs(self):
        jobs, more = iimjobs.parse_search(json.loads(fx("iimjobs_search.json")))
        self.assertGreaterEqual(len(jobs), 4)
        for j in jobs:
            self.assert_raw(j, "iimjobs")
            self.assertEqual(j["posted_precision"], "exact")
            self.assertRegex(j["experience_text"], r"^\d+ - \d+ yrs$")
            self.assertRegex(j["applicants"], r"^\d+ applications$")
            self.assertNotIn("recruiter", json.dumps(j).lower().replace("recruiter-static", ""))
        paid = [j for j in jobs if j["ctc_text"]]
        self.assertTrue(paid)
        for j in paid:
            self.assertRegex(j["ctc_text"], r"^\d+-\d+ LPA$")
        self.assertTrue(iimjobs.parse_job_page(fx("iimjobs_job.html"), jobs[0]))
        self.assert_raw(jobs[0], "iimjobs")
        # L9: the title is exactly what the board shows; the part after the company prefix is offered separately
        x = {"id": 1, "title": "CheQ - Chief of Staff to CTO's Office", "jobdesignation": "Chief of Staff to CTO's Office", "jobDetailUrl": "https://www.iimjobs.com/j/x-1"}
        j = iimjobs.to_job(x)
        self.assertEqual((j["title"], j["title_without_company"]), ("CheQ - Chief of Staff to CTO's Office", "Chief of Staff to CTO's Office"))
        j = iimjobs.to_job({"id": 2, "title": "Chief of Staff - Business Operation", "jobdesignation": "Chief of Staff", "jobDetailUrl": "https://www.iimjobs.com/j/x-2"})
        self.assertEqual(j["title"], "Chief of Staff - Business Operation")
        self.assertNotIn("title_without_company", j)

    def test_linkedin_search_cards(self):
        jobs = linkedin.parse_search(fx("linkedin_search.html"), TODAY)
        self.assertEqual(len(jobs), 6)
        for j in jobs:
            self.assert_raw(j, "linkedin")
            self.assertEqual(j["posted_precision"], "exact")              # the card's <time datetime="YYYY-MM-DD">
            self.assertRegex(j["url"], r"^https://www\.linkedin\.com/jobs/view/\d+$")
            self.assertNotIn("?", j["company_url"] or "")
            self.assertIsNone(j["work_mode_hint"])
        j = jobs[0]
        self.assertEqual((j["id"], j["title"], j["company"], j["posted_at"], j["locations_raw"]),
                         ("linkedin:4502358320", "Chief of Staff - Business Operations", "Kwan Ventures", "2026-12-17", ["Mumbai Metropolitan Region"]))

    def test_linkedin_job_and_company_pages(self):
        j = linkedin.parse_search(fx("linkedin_search.html"), TODAY)[0]
        linkedin.apply_detail(j, json.loads(fx("linkedin_job.json")), TODAY)
        self.assert_raw(j, "linkedin")
        self.assertTrue(j["description_complete"])
        self.assertEqual(j["applicants"], "Over 200 applicants")
        self.assertEqual(j["company_hints"]["industry"], "Executive Search Services")
        self.assertIsNone(j["is_repost"], "no 'Reposted' marker on this page: the board did not say")
        rec = linkedin.company_record(json.loads(fx("linkedin_company.json")))
        self.assertEqual((rec["headcount"], rec["size"], rec["type"], rec["website"], rec["v"]), (18, "11-50 employees", "Partnership", "https://www.kwanventures.com/", 3))
        linkedin.apply_company(j, rec)
        self.assertEqual((j["company_hints"]["size_band"], j["company_hints"]["headcount"], j["company_hints"]["company_type"]), ("11-50", 18, "Partnership"))

    def test_linkedin_repost_marker(self):
        j = schema.new_job("linkedin", "1", "https://www.linkedin.com/jobs/view/1", "Chief of Staff", "X", posted_at="2026-12-17", posted_precision="exact")
        linkedin.apply_detail(j, {"desc": "x" * 200, "posted": "Reposted 2 days ago", "crit": [], "closed": True}, TODAY)
        self.assertIs(j["is_repost"], True)
        self.assertIsNone(j["original_posted_at"], "LinkedIn never shows the first posting date")
        self.assertEqual(j["posted_at"], "2026-12-17")
        self.assertTrue(j["closed"])

    def test_naukri_parser_on_synthetic_body(self):
        jobs = naukri.parse_search(json.loads(fx("naukri_search_synthetic.json")))
        self.assertEqual(len(jobs), 2)
        for j in jobs:
            self.assert_raw(j, "naukri")
            self.assertFalse(j["description_complete"])
        self.assertEqual((jobs[0]["ctc_text"], jobs[0]["posted_at"], jobs[0]["posted_precision"]), ("25-35 Lacs PA", "2026-12-17", "exact"))
        self.assertEqual(jobs[1]["ctc_text"], "", "'Not disclosed' is not a listed CTC")
        self.assertIsNone(jobs[1]["ctc_hidden_band"], "a hidden band is set only by the salary-filter pass")

    def test_date_helpers(self):
        self.assertEqual(common.relative_day("3 days ago", TODAY), "2026-12-16")
        self.assertEqual(common.relative_day("Reposted 2 weeks ago", TODAY), "2026-12-05")
        self.assertEqual(common.relative_day("22 hours ago", TODAY), "2026-12-19")
        self.assertEqual(common.relative_day("about 1 month", TODAY), "2026-11-19")
        self.assertEqual(common.relative_day("Posted today", TODAY), "2026-12-19")
        self.assertIsNone(common.relative_day("soon", TODAY))
        self.assertEqual(common.iso_day("2026-12-11T20:53:47.318Z"), "2026-12-12")       # India time
        self.assertEqual(common.epoch_day(1796617131692), "2026-12-07")
        self.assertIsNone(common.epoch_day(None))
        self.assertTrue(common.is_repost_text("Reposted 2 days ago"))


# ------------------------------------------------------------------ what gets searched
class Builders(Base):
    def all_urls(self):
        r = self.rules
        return ([u for *_, u in linkedin.search_urls(r)] + [naukri.search_url(q, c, r, 1, e) for _, q, _, c, e in naukri.search_plan(r)]
                + [u for *_, u in wellfound.search_urls(r)] + [u for *_, u in ycombinator.search_urls(r)] + [u for *_, u in cutshort.search_urls(r)]
                + [u for _, u in instahyre.search_urls(r)] + [u for _, u in iimjobs.search_urls(r)])

    def test_no_excluded_city_is_ever_searched(self):
        urls = self.all_urls()
        self.assertGreater(len(urls), 100)
        for u in urls:
            for city in EXCLUDED:
                self.assertNotIn(city, u.lower())
        self.assertEqual(set(common.excluded_city_terms(self.rules)) & {c.lower() for c in common.allowed_cities(self.rules)}, set())

    def test_linkedin_urls(self):
        urls = linkedin.search_urls(self.rules)
        self.assertEqual(len(urls), 5 * 9)                               # 4 spec strings + uncovered titles, x remote-India + 8 city names
        for fam, label, u in urls:
            self.assertIn(self.rules["linkedin_past_week_param"], u)
            self.assertIn("f_TPR=r604800", u)
            self.assertIn("sortBy=DD", u)
        from urllib.parse import parse_qs, urlparse
        kw = {parse_qs(urlparse(u).query)["keywords"][0] for *_, u in urls}
        for q in self.rules["boolean_strings"].values():
            self.assertIn(q, kw, "the spec's boolean strings are used verbatim")
        places = {parse_qs(urlparse(u).query)["location"][0] for *_, u in urls}
        self.assertEqual(places, {"India", "Bengaluru, Karnataka, India", "Mumbai, Maharashtra, India", "Delhi, India", "Gurugram, Haryana, India",
                                  "Noida, Uttar Pradesh, India", "Hyderabad, Telangana, India", "Pune, Maharashtra, India", "Chennai, Tamil Nadu, India"})
        self.assertTrue(all("f_WT=2" in u for _, label, u in urls if label.startswith("Remote")))

    def test_all_ten_roles_are_searched(self):
        phrases = [common._norm(p) for _, q in common.boolean_queries(self.rules) for p in common.boolean_phrases(q)]
        singles = [common._norm(t) for t in common.search_titles(self.rules)]
        for role in self.rules["roles"]:
            for t in role["titles"]:
                self.assertTrue(any(p in common._norm(t) for p in phrases), f"boolean searches miss {t!r}")
                self.assertTrue(any(s in common._norm(t) for s in singles), f"per-title searches miss {t!r}")
        self.assertEqual([f for f, _ in common.boolean_queries(self.rules)][:4], list(self.rules["boolean_strings"]))

    def test_naukri_urls(self):
        u = naukri.search_url("product manager", "bangalore", self.rules)
        self.assertEqual(u, "https://www.naukri.com/product-manager-jobs-in-bangalore?k=product%20manager&l=bangalore&jobAge=7")
        self.assertEqual(naukri.proving_bands(self.rules), ("25L+", "&ctcFilter=25to50&ctcFilter=50to75&ctcFilter=75to100", 25))
        self.assertEqual(len(naukri.search_plan(self.rules)), 5 * 7)     # 5 keyword sets x (6 city groups + remote)

    def test_title_prefilter(self):
        self.assertTrue(common.title_wanted("Senior Product Manager - Payments", self.rules))
        self.assertTrue(common.title_wanted("Founder’s Office – Strategy", self.rules))
        self.assertFalse(common.title_wanted("Backend Engineer", self.rules))
        self.assertTrue(common.india_or_remote("Bengaluru, Karnataka, India", self.rules))
        self.assertFalse(common.india_or_remote("London", self.rules))


# ------------------------------------------------------------------ budget, blocks, isolation
class FakePage:
    """Just enough of a Playwright page for the browser adapters. `bodies`: one per page load (the last repeats), or a function of the URL.
    `api`: function URL -> JSON (or None for 'no answer') for adapters that read the page's own API response."""
    def __init__(self, bodies, status=200, title="Jobs", url="https://example.com/jobs", api=None):
        self.bodies, self.status, self._title, self.url, self.visits = bodies, status, title, url, []
        self.api, self.scrolls = api, 0
        self.mouse = types.SimpleNamespace(wheel=self._scroll)
        self.keyboard = types.SimpleNamespace(press=lambda *a: None)

    def _scroll(self, *a):
        self.scrolls += 1

    def goto(self, url, **kw):
        self.visits.append(url)
        self.url = url
        return types.SimpleNamespace(status=self.status)

    def wait_for_timeout(self, ms): pass
    def title(self): return self._title
    def content(self):
        if callable(self.bodies):
            return self.bodies(self.url)
        return self.bodies[min(len(self.visits), len(self.bodies)) - 1]
    def evaluate(self, js): return "" if "innerText.slice" in js else {}
    def locator(self, sel):
        self.scrolls += 1 if "show-more" in sel else 0
        return types.SimpleNamespace(count=lambda: 0)

    def get_by_text(self, *a, **kw): raise RuntimeError("no such control on the fake page")
    def get_by_role(self, *a, **kw): raise RuntimeError("no such control on the fake page")

    @contextlib.contextmanager
    def expect_response(self, predicate, timeout=0):
        info = types.SimpleNamespace(value=None)
        yield info
        data = self.api(self.url) if self.api else None
        if data is None:
            raise TimeoutError("no API response")
        info.value = types.SimpleNamespace(json=lambda: data, url="https://api.example" + self.url[self.url.find("?"):], status=200)


def li_page(n):
    """The saved LinkedIn search page with different job ids for each n (different searches return different lists)."""
    return fx("linkedin_search.html").replace("urn:li:jobPosting:", f"urn:li:jobPosting:{n}")


def fake_session(page, logged_in=False):
    @contextlib.contextmanager
    def _open(site, ctx, headless=True):
        yield page, logged_in
    return _open


class Safety(Base):
    def test_budget_stop_is_partial_and_keeps_jobs(self):
        ctx = make_ctx(self.tmp, live=True, cutshort={"max_pages_per_run": 2})
        with mock.patch.object(common, "http_get", return_value=fx("cutshort_listing.html")) as get:
            r = cutshort.fetch(ctx)
        self.assertEqual(r["status"], "partial")
        self.assertIn("budget", r["reason"])
        self.assertEqual((get.call_count, r["stats"]["searches"]), (2, 2))
        self.assertEqual((r["key"], len(r["jobs"])), ("cutshort", 5))
        self.assertEqual(set(r["stats"]) >= {"searches", "pages", "cards", "logged_in", "seconds"}, True)
        self.assertEqual(ctx.used("cutshort", "pages"), 2)

    def test_partial_run_resumes_where_it_stopped(self):
        ctx = make_ctx(self.tmp, live=True, cutshort={"max_pages_per_run": 2})
        with mock.patch.object(common, "http_get", return_value=fx("cutshort_listing.html")) as get:
            cutshort.fetch(ctx)
            first = [c.args[0] for c in get.call_args_list]
            ctx._budget_file = Path(self.tmp) / "budget2.json"            # the next run has a fresh budget
            get.reset_mock()
            cutshort.fetch(ctx)
            second = [c.args[0] for c in get.call_args_list]
        self.assertEqual(len(first), 2)
        self.assertFalse(set(first) & set(second), "the second run must cover different searches")

    def test_instahyre_searches_everything_first_then_reads_job_pages(self):
        # M6: the daily job-view budget must never cut the searching short
        ctx = make_ctx(self.tmp, live=True, instahyre={"max_pages_per_run": 40, "max_job_views_per_day": 2})
        titles = [t for t, _ in instahyre.search_urls(ctx.rules)]
        opened = []

        def get(url, c, **kw):
            if "/api/v1/" not in url:
                opened.append(url)
                return fx("instahyre_job.html")
            n = next(i for i, (_, u) in enumerate(instahyre.search_urls(ctx.rules)) if u == url)
            return json.dumps({"meta": {"total_count": 2}, "objects": [
                {"id": n * 10 + k, "title": "Product Manager", "public_url": f"https://www.instahyre.com/job-{n * 10 + k}/", "locations": "Pune",
                 "employer": {"company_name": f"Co {n}"}} for k in (1, 2)]})
        with mock.patch.object(common, "http_get", side_effect=get):
            r = instahyre.fetch(ctx)
        self.assertEqual((r["status"], r["stats"]["searches"], r["stats"]["job_views"]), ("partial", len(titles), 2))
        self.assertIn("job_views budget", r["reason"])
        self.assertEqual(len(r["jobs"]), 2 * len(titles), "every card of every title is returned")
        self.assertEqual(sum(1 for j in r["jobs"] if j["posted_precision"] == "exact"), 2)
        pending = [j for j in r["jobs"] if j.get("date_pending")]
        self.assertEqual((len(pending), r["stats"]["dates_pending"]), (2 * len(titles) - 2, 2 * len(titles) - 2))
        self.assertTrue(all(j["posted_at"] is None and j["posted_precision"] == "unknown" for j in pending))
        self.assertEqual(opened, ["https://www.instahyre.com/job-1/", "https://www.instahyre.com/job-2/"])
        # next run: pages already read come from cache/instahyre_pages.json, and job pages start at the title where the budget ran out
        first, ctx2 = list(opened), make_ctx(self.tmp, live=True, instahyre={"max_pages_per_run": 40, "max_job_views_per_day": 2})
        ctx2._budget_file = Path(self.tmp) / "budget2.json"
        opened.clear()
        with mock.patch.object(common, "http_get", side_effect=get):
            r2 = instahyre.fetch(ctx2)
        self.assertEqual(r2["stats"]["searches"], len(titles))
        self.assertEqual(opened, ["https://www.instahyre.com/job-11/", "https://www.instahyre.com/job-12/"], "the next title's cards, not the cached ones")
        self.assertEqual(sum(1 for j in r2["jobs"] if j["posted_precision"] == "exact"), 4)
        self.assertFalse(set(first) & set(opened))

    def test_page_budget_stop_while_searching_still_reads_job_pages(self):
        ctx = make_ctx(self.tmp, live=True, instahyre={"max_pages_per_run": 3, "max_job_views_per_day": 50})
        def get(url, c, **kw):
            if "/api/v1/" not in url:
                return fx("instahyre_job.html")
            n = abs(hash(url)) % 10 ** 6
            return json.dumps({"objects": [{"id": n, "title": "Chief of Staff", "public_url": f"https://www.instahyre.com/job-{n}/", "locations": "Pune", "employer": {}}]})
        with mock.patch.object(common, "http_get", side_effect=get):
            r = instahyre.fetch(ctx)
        self.assertEqual((r["status"], r["stats"]["searches"], r["stats"]["job_views"]), ("partial", 3, 3))
        self.assertTrue(all(j["description_complete"] for j in r["jobs"]))

    def test_job_pages_use_their_own_budget(self):
        # M5: listing pages ('pages') and job pages ('job_views') no longer share one counter
        for mod, key, page in ((wellfound, "wellfound", "wellfound_job.html"), (ycombinator, "ycombinator", "yc_job.html")):
            ctx = make_ctx(self.tmp, live=True, **{key: {"max_pages_per_run": 0, "max_job_views_per_day": 2}})
            ctx._budget_file = Path(self.tmp) / f"budget_{key}.json"
            jobs = [schema.new_job(key, str(i), f"https://x.example/{i}", "Product Manager", "X") for i in range(3)]
            with mock.patch.object(common, "http_get", return_value=fx(page)):
                d = mod.fetch_details(jobs, ctx)
            self.assertEqual((d["read"], d["status"]), (2, "partial"), key)
            self.assertIn("job_views budget", d["reason"])
            self.assertEqual((ctx.used(key, "job_views"), ctx.used(key, "pages")), (2, 0))

    def test_a_kind_without_a_ceiling_is_never_unlimited(self):
        ctx = make_ctx(self.tmp, live=True, naukri={"max_pages_per_run": 2}, tracxn={})
        run = common.Run("naukri", ctx)
        run.load("job_views", search=False)                      # rules.json sets no job-view budget for Naukri: the page budget is used
        run.load("job_views", search=False)
        with self.assertRaises(common.BudgetStop):
            run.load("job_views", search=False)
        self.assertEqual(ctx.used("naukri", "pages"), 2)
        with self.assertRaises(common.BudgetStop) as e:
            common.Run("tracxn", ctx).load("pages")
        self.assertIn("no pages budget is set", str(e.exception))

    def test_details_budget_stop(self):
        ctx = make_ctx(self.tmp, live=True, wellfound={"max_pages_per_run": 50, "max_job_views_per_day": 1})
        jobs = wellfound.parse_listing(fx("wellfound_listing.html"), "product-manager")[0][:3]
        with mock.patch.object(common, "http_get", return_value=fx("wellfound_job.html")):
            d = wellfound.fetch_details(jobs, ctx)
        self.assertEqual((d["read"], d["skipped"], d["status"]), (1, 2, "partial"))
        self.assertTrue(jobs[0]["description_complete"] and not jobs[1]["description_complete"])

    def test_http_429_is_blocked_without_retry(self):
        ctx = make_ctx(self.tmp, live=True)
        err = urllib.error.HTTPError("https://wellfound.com/x", 429, "Too Many Requests", None, None)
        with mock.patch("urllib.request.urlopen", side_effect=err) as op:
            r = wellfound.fetch(ctx)
        self.assertEqual((r["status"], op.call_count), ("blocked", 1))
        self.assertIn("429", r["reason"])
        with mock.patch("urllib.request.urlopen", side_effect=AssertionError("must not be called")):
            jobs = wellfound.parse_listing(fx("wellfound_listing.html"), "product-manager")[0][:2]
            d = wellfound.fetch_details(jobs, ctx)                        # same run: the board is not visited again
            again = wellfound.fetch(ctx)
        self.assertEqual((d["status"], d["read"], again["status"]), ("blocked", 0, "blocked"))

    def test_block_pages_are_recognised(self):
        self.assertIn("Access Denied", common.text_block_reason(fx("naukri_blocked.html")))     # the real page Naukri served
        self.assertIsNone(common.text_block_reason(fx("wellfound_job.html")))
        self.assertIsNone(common.text_block_reason("x" * 7000 + " captcha "), "long pages are content")
        P = FakePage
        self.assertTrue(session.is_blocked(P([""], url="https://www.linkedin.com/authwall?trk=x&sessionRedirect=y")))
        self.assertTrue(session.is_blocked(P([""], url="https://www.linkedin.com/checkpoint/challenge/abc")))
        self.assertTrue(session.is_blocked(P([""], url="https://www.linkedin.com/")))
        self.assertTrue(session.is_blocked(P([""], title="Sign Up | LinkedIn")))
        self.assertTrue(session.is_blocked(P([""], title="Access Denied")))
        self.assertTrue(session.is_blocked(P([""], title="Just a moment...")))
        captcha = P([""])
        captcha.evaluate = lambda js: "We noticed unusual activity from your network. Please verify you are a human."
        self.assertIn("unusual activity", session.is_blocked(captcha))
        ok = P([""], url="https://www.linkedin.com/jobs/view/4502358320", title="Chief of Staff at Kwan Ventures | LinkedIn")
        ok.evaluate = lambda js: "Chief of Staff ... " + "real job text " * 500
        self.assertIsNone(session.is_blocked(ok))
        self.assertIsNone(session.is_blocked(P([""], url="https://www.linkedin.com/jobs/view/login-flow-product-manager-at-x-123")))

    def test_linkedin_through_a_fake_browser(self):
        ctx = make_ctx(self.tmp, live=True, linkedin={"logged_out": {"max_searches_per_run": 3, "max_job_views_per_day": 5, "max_company_views_per_day": 5, "delay_seconds": [0, 0]}})
        page = FakePage(lambda url: li_page(len(page.visits)), title="Jobs | LinkedIn", url="about:blank")
        with mock.patch.object(session, "open", fake_session(page)):
            r = linkedin.fetch(ctx)
        self.assertEqual((r["status"], len(page.visits), len(r["jobs"])), ("partial", 3, 18))
        self.assertIn("searches budget", r["reason"])
        self.assertFalse(r["stats"]["logged_in"])
        for u in page.visits:
            self.assertIn("f_TPR=r604800", u)
        # H7: one search is exactly one paced, counted request: nothing scrolls or clicks 'show more'
        self.assertEqual((page.scrolls, ctx.used("linkedin", "searches"), r["stats"]["searches"]), (0, 3, 3))
        self.assertTrue(any("first page" in n for n in r["stats"]["notes"]))

    def test_linkedin_429_stops_the_board(self):
        ctx = make_ctx(self.tmp, live=True)
        page = FakePage([""], status=429, url="about:blank")
        with mock.patch.object(session, "open", fake_session(page)):
            r = linkedin.fetch(ctx)
            d = linkedin.fetch_details([schema.new_job("linkedin", "1", "https://www.linkedin.com/jobs/view/1", "Chief of Staff", "X")], ctx)
        self.assertEqual((r["status"], len(page.visits)), ("blocked", 1))
        self.assertEqual((d["status"], d["read"], len(page.visits)), ("blocked", 0, 1))

    def test_linkedin_wall_stops_the_board(self):
        ctx = make_ctx(self.tmp, live=True)
        page = FakePage(["<html></html>"], title="Sign Up | LinkedIn", url="about:blank")
        with mock.patch.object(session, "open", fake_session(page)):
            r = linkedin.fetch(ctx)
        self.assertEqual((r["status"], len(page.visits), r["jobs"]), ("blocked", 1, []))

    def test_offline_ctx_never_touches_the_network(self):
        ctx = make_ctx(self.tmp, live=False)
        schema.write_json(Path(self.tmp) / "ats_boards.json", {"x": {"name": "X", "boards": [["greenhouse", "x"]], "checked": 0}})
        with mock.patch("urllib.request.urlopen", side_effect=AssertionError("network used")):
            out = sources.run(ctx)
        self.assertEqual(set(out), set(self.rules["boards"]))
        for k, r in out.items():
            self.assertEqual(r["status"], "error", k)
            self.assertIn("Offline", r["reason"])
            self.assertEqual(r["jobs"], [])

    def test_run_isolates_a_failing_adapter(self):
        ok_job = schema.new_job("cutshort", "1", "https://cutshort.io/job/1", "Product Manager", "Acme")
        good = types.SimpleNamespace(fetch=lambda ctx: {"key": "cutshort", "status": "ok", "reason": "", "jobs": [ok_job], "stats": {}})
        boom = types.SimpleNamespace(fetch=lambda ctx: (_ for _ in ()).throw(RuntimeError("kaboom")))
        junk = types.SimpleNamespace(fetch=lambda ctx: None)
        with mock.patch.dict(sources.ADAPTERS, {"wellfound": boom, "linkedin": junk, "cutshort": good}, clear=True):
            out = sources.run(make_ctx(self.tmp))
            only = sources.run(make_ctx(self.tmp), only=["cutshort"])
        self.assertEqual(list(out), ["wellfound", "linkedin", "cutshort"])               # rules.json priority order
        self.assertEqual((out["wellfound"]["status"], out["linkedin"]["status"], out["cutshort"]["status"]), ("error", "error", "ok"))
        self.assertIn("kaboom", out["wellfound"]["reason"])
        self.assertEqual(out["cutshort"]["jobs"], [ok_job])
        self.assertEqual(list(only), ["cutshort"])

    def test_adapter_exception_becomes_error_status(self):
        ctx = make_ctx(self.tmp, live=True)
        with mock.patch.object(common, "http_get", side_effect=ValueError("bad json")):
            r = ycombinator.fetch(ctx)
        self.assertEqual(r["status"], "error")
        self.assertIn("bad json", r["reason"])

    def test_details_dispatch(self):
        ctx = make_ctx(self.tmp, live=True)
        done = cutshort.parse_listing(fx("cutshort_listing.html"))[:2]
        todo = wellfound.parse_listing(fx("wellfound_listing.html"), "product-manager")[0][:2]
        odd = [schema.new_job("mystery", "1", "https://x.example/1", "PM", "X")]
        with mock.patch.object(common, "http_get", return_value=fx("wellfound_job.html")):
            out = sources.details(done + todo + odd, ctx)
        self.assertEqual((out["cutshort"]["read"], out["cutshort"]["skipped"], out["cutshort"]["status"]), (0, 2, "ok"))
        self.assertEqual((out["wellfound"]["read"], out["wellfound"]["status"]), (2, "ok"))
        self.assertEqual(out["mystery"]["status"], "error")

    def test_interface(self):
        self.assertEqual(set(sources.ADAPTERS), set(self.rules["boards"]))
        for k, mod in sources.ADAPTERS.items():
            self.assertTrue(callable(mod.fetch) and callable(mod.fetch_details), k)
            self.assertEqual(mod.KEY, k)


# ------------------------------------------------------------------ accounts
class Accounts(Base):
    def setUp(self):
        super().setUp()
        patcher = mock.patch.dict(os.environ, {"MESA_PROFILES_DIR": str(Path(self.tmp) / "profiles")})
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_no_profile_means_logged_out(self):
        self.assertFalse(session.has_profile("linkedin"))
        self.assertFalse(session.marked_signed_in("linkedin"))
        self.assertEqual(common.needs_login_reason("iimjobs"), "Sign-in needed: run  python -m mesa.login iimjobs")
        with self.assertRaises(common.Offline):
            with session.open("linkedin", make_ctx(self.tmp, live=False)):
                pass

    def test_needs_login_status(self):
        def impl(run):
            raise common.NeedsLogin(common.needs_login_reason("iimjobs"))
        r = common.run_fetch("iimjobs", make_ctx(self.tmp), impl)
        self.assertEqual((r["status"], r["reason"], r["jobs"]), ("needs_login", "Sign-in needed: run  python -m mesa.login iimjobs", []))

    def _fake_window(self, urls):
        """A browser context whose single tab walks through these addresses, then is closed by the owner."""
        seq = iter(urls)
        page = types.SimpleNamespace(url="", is_closed=lambda: False)

        class Context:
            @property
            def pages(self):
                try:
                    page.url = next(seq)
                    return [page]
                except StopIteration:
                    return []
            def close(self): pass
        return Context()

    def test_login_helper_prints_only_yes_or_no(self):
        said = []
        for urls, want in ((["https://www.linkedin.com/login", "https://www.linkedin.com/checkpoint/challenge/x", "https://www.linkedin.com/feed/"], "signed in: yes"),
                           (["https://www.linkedin.com/login", "https://www.linkedin.com/login?fromSignIn=true"], "signed in: no")):
            said.clear()
            ctxw = self._fake_window(urls)
            with mock.patch.object(login.time, "sleep", lambda s: None):
                code = login.main(["linkedin"], launch=lambda site: (types.SimpleNamespace(stop=lambda: None), ctxw), out=said.append)
            self.assertEqual((code, said), (0, [want]))
            self.assertEqual(session.marked_signed_in("linkedin") if session.has_profile("linkedin") else None, want.endswith("yes"))
        marker = json.loads((session.profile_dir("linkedin") / session.MARKER).read_text(encoding="utf-8"))
        self.assertEqual(set(marker), {"signed_in", "at"}, "the marker holds a yes/no and a time, nothing else")

    def test_login_helper_rejects_unknown_site(self):
        said = []
        self.assertEqual(login.main(["facebook"], launch=lambda s: self.fail("must not launch"), out=said.append), 2)
        self.assertEqual(login.main([], launch=lambda s: self.fail("must not launch"), out=said.append), 2)
        self.assertTrue(all(s.startswith("usage:") for s in said))

    def test_no_secret_handling_in_the_code(self):
        root = schema.ROOT / "mesa"
        for f in list((root / "sources").glob("*.py")) + [root / "login.py"]:
            code = f.read_text(encoding="utf-8")
            for banned in (".cookies(", "add_cookies", "storage_state", ".fill(", ".type(", "keyboard.type", "user_agent=", "playwright_stealth", "getpass", "input("):
                self.assertNotIn(banned, code, f"{f.name} must not contain {banned}")


def next_html(jobs):
    """A Cutshort listing page holding these raw job dicts."""
    return '<html><script id="__NEXT_DATA__" type="application/json">' + json.dumps(
        {"props": {"pageProps": {"dehydratedState": {"queries": [{"state": {"data": {"data": {"pageData": {"jobs": jobs}}}}}]}}}}) + "</script></html>"


def fake_playwright(calls, fail=False):
    """A stand-in for playwright.sync_api that records which kind of browser context was asked for."""
    class Context:
        pages = []
        def new_page(self): return "page"
        def close(self): calls.append("context closed")

    class Chromium:
        def launch(self, **kw):
            calls.append("fresh")
            return types.SimpleNamespace(new_context=lambda **k: Context(), close=lambda: None)

        def launch_persistent_context(self, folder, **kw):
            calls.append("profile")
            if fail:
                raise RuntimeError("Edge could not start")
            return Context()

    class Playwright:
        chromium = Chromium()
        def stop(self): calls.append("playwright stopped")
        def start(self): return self
        def __enter__(self): return self
        def __exit__(self, *a): return False
    mod = types.ModuleType("playwright.sync_api")
    mod.sync_playwright = lambda: Playwright()
    return mock.patch.dict(sys.modules, {"playwright.sync_api": mod})


def no_browser(*a, **kw):
    raise AssertionError("no browser may be started")


LONG = "<html><body>" + "nothing to see here " * 400 + "</body></html>"      # a page that loads fine but carries no data


class Round2(Base):
    """One test (or more) per finding of docs/review/R2.md that lies in mesa/sources or mesa/login.py."""

    def profile(self, site, signed):
        d = session.profile_dir(site)
        d.mkdir(parents=True, exist_ok=True)
        if signed is not None:
            schema.write_json(d / session.MARKER, {"signed_in": signed, "at": "2026-12-19T10:00:00+05:30"})

    def job(self, key, n=1):
        return schema.new_job(key, str(n), f"https://x.example/{key}/{n}", "Product Manager", "X")

    # ---------------------------------------------------------------- H6: block memory across runs and processes
    def test_h6_block_is_remembered_by_the_next_run_and_process(self):
        ctx = make_ctx(self.tmp, live=True)
        err = urllib.error.HTTPError("https://wellfound.com/x", 429, "Too Many Requests", None, None)
        with mock.patch("urllib.request.urlopen", side_effect=err):
            self.assertEqual(wellfound.fetch(ctx)["status"], "blocked")
        saved = json.loads((Path(self.tmp) / "blocks.json").read_text(encoding="utf-8"))
        self.assertEqual(set(saved["wellfound"]), {"at", "reason", "until"})
        self.assertIn("429", saved["wellfound"]["reason"])

        ctx2 = make_ctx(self.tmp, live=True)                      # another run or process: only the cache folder is shared
        with mock.patch("urllib.request.urlopen", side_effect=AssertionError("nothing may be sent")):
            r = wellfound.fetch(ctx2)
            d = wellfound.fetch_details([self.job("wellfound")], ctx2)
        self.assertEqual((r["status"], r["jobs"], r["stats"]["searches"]), ("blocked", [], 0))
        self.assertRegex(r["reason"], r"^Left alone until \d\d \w{3} \d\d:\d\d after: HTTP 429")
        self.assertEqual((d["status"], d["read"], d["skipped"]), ("blocked", 0, 1))
        self.assertIn("not attempted: Left alone until", d["reason"])
        until = common.blocked_until("wellfound", ctx2)
        hours = (until - common._now()).total_seconds() / 3600
        self.assertTrue(11.9 < hours <= self.rules["pacing"]["block_cooldown_hours"], hours)

        later = common._now() + timedelta(hours=self.rules["pacing"]["block_cooldown_hours"], minutes=1)
        ctx3 = make_ctx(self.tmp, live=True, wellfound={"max_pages_per_run": 1})
        with mock.patch.object(common, "_now", lambda: later), mock.patch.object(common, "http_get", return_value=fx("wellfound_listing.html")):
            self.assertIsNone(common.blocked_until("wellfound", ctx3))
            r = wellfound.fetch(ctx3)
        self.assertEqual(r["status"], "partial")                  # the cooldown is over: the board is read again
        self.assertTrue(r["jobs"])

    def test_h6_cooldown_length_comes_from_rules(self):
        ctx = make_ctx(self.tmp, live=True)
        ctx.rules["pacing"]["block_cooldown_hours"] = 2
        common.record_block("naukri", ctx, "Access Denied")
        self.assertAlmostEqual((common.blocked_until("naukri", ctx) - common._now()).total_seconds() / 3600, 2, delta=0.05)

    def test_h6_a_block_recorded_by_enrichment_stops_the_adapter_too(self):
        ctx = make_ctx(self.tmp, live=True)
        self.assertIsNone(common.blocked_until("linkedin", ctx))
        self.assertIsNone(common.block_reason("linkedin", ctx))
        common.record_block("linkedin", ctx, "HTTP 999 on a company page")       # what mesa/enrich calls when LinkedIn walls a lookup
        first = common.blocked_until("linkedin", ctx)
        self.assertIsInstance(first, datetime)
        common.record_block("linkedin", ctx, "seen again")                        # a running block is kept: the clock is not restarted
        self.assertEqual(common.blocked_until("linkedin", ctx), first)
        self.assertIn("HTTP 999 on a company page", common.block_reason("linkedin", ctx))
        with mock.patch.object(session, "open", no_browser):
            r = linkedin.fetch(ctx)
            d = linkedin.fetch_details([self.job("linkedin")], ctx)
        self.assertEqual((r["status"], d["status"], d["read"]), ("blocked", "blocked", 0))
        self.assertIn("HTTP 999", r["reason"])
        self.assertIsNone(common.blocked_until("cutshort", ctx), "other sites are not affected")
        self.assertTrue(common.blocked_this_run(ctx, "linkedin"))                 # round-1 names still answer from the same memory
        common.mark_blocked(ctx, "tracxn", "HTTP 429")
        self.assertIsNotNone(common.blocked_until("tracxn", ctx))

    def test_h6_a_block_that_arrives_mid_run_stops_the_next_load(self):
        ctx = make_ctx(self.tmp, live=True)
        run = common.Run("cutshort", ctx)
        run.load("pages")
        common.record_block("cutshort", ctx, "HTTP 429")
        with self.assertRaises(common.Cooldown):
            run.load("pages")
        self.assertEqual(ctx.used("cutshort", "pages"), 1)

    def test_h6_unreadable_block_memory_means_leave_everything_alone(self):
        ctx = make_ctx(self.tmp, live=True)
        f = Path(self.tmp) / "blocks.json"
        f.write_text("{broken", encoding="utf-8")
        with mock.patch("urllib.request.urlopen", side_effect=AssertionError("nothing may be sent")):
            r = cutshort.fetch(ctx)
        self.assertEqual(r["status"], "blocked")
        self.assertIn("cannot be read", r["reason"])
        common.record_block("cutshort", ctx, "x")
        self.assertEqual(f.read_text(encoding="utf-8"), "{broken", "the damaged file is left for a person to look at")

    def test_h6_company_boards_block_per_provider(self):
        ctx = make_ctx(self.tmp, live=True)
        schema.write_json(Path(self.tmp) / "ats_boards.json", {
            "a": {"name": "A", "boards": [["lever", "a"]]}, "b": {"name": "B", "boards": [["lever", "b"]]}, "c": {"name": "C", "boards": [["greenhouse", "c"]]}})
        asked = []

        def get(url, c, **kw):
            asked.append(url)
            if "lever" in url:
                raise common.Blocked("HTTP 429 from api.lever.co", status=429)
            return fx("ats_greenhouse.json")
        with mock.patch.object(common, "http_get", side_effect=get):
            r = company_board.fetch(ctx)
        self.assertEqual(sum("lever" in u for u in asked), 1, "the second Lever board is not asked after the 429")
        self.assertEqual((r["status"], len(r["jobs"])), ("ok", 1))
        self.assertIsNotNone(common.blocked_until("company_board:lever", ctx))
        self.assertIsNone(common.blocked_until("company_board", ctx))
        asked.clear()
        with mock.patch.object(common, "http_get", side_effect=get):
            company_board.fetch(make_ctx(self.tmp, live=True))
        self.assertFalse(any("lever" in u for u in asked), "the next run leaves Lever alone")

    # ---------------------------------------------------------------- H8: long pauses
    def test_h8_long_pause_every_n_page_loads(self):
        ctx = make_ctx(self.tmp, live=True)                       # the real rules.json values for signed-in LinkedIn
        lim = ctx.limits("linkedin", True)
        every, (lo, hi) = lim["long_pause_every"], lim["long_pause_seconds"]
        sleeps = []
        ctx._sleep = sleeps.append
        a, b = common.Run("linkedin", ctx), common.Run("linkedin", ctx)      # a fetch and a later fetch_details share the count
        a.logged_in = b.logged_in = True
        for i in range(2 * every + 1):
            (a if i < 5 else b).load("job_views", search=False)
        long = [(i, s) for i, s in enumerate(sleeps) if s >= lo]
        self.assertEqual(len(long), 2, sleeps)
        self.assertTrue(all(lo <= s <= hi for _, s in long))
        self.assertEqual(long[0][0], every, "the long pause comes after N loads, before the next one")
        self.assertEqual(len(sleeps), 2 * every + 1 + 2)
        out = make_ctx(self.tmp, live=True)                       # logged-out LinkedIn has no long pause in rules.json
        slept = []
        out._sleep = slept.append
        r = common.Run("linkedin", out)
        for _ in range(9):
            r.load("searches")
        self.assertTrue(all(s < lo for s in slept))

    # ---------------------------------------------------------------- H9 / H10: profiles
    def test_h9_a_profile_not_marked_signed_in_is_never_opened(self):
        ctx = make_ctx(self.tmp, live=True)
        for marker, ready, want_state in ((False, False, "not_signed_in"), (None, False, "not_signed_in"), (True, False, "signed_in"), (False, True, "not_signed_in")):
            self.profile("iimjobs", marker)
            if marker is None:
                (session.profile_dir("iimjobs") / session.MARKER).write_text("{damaged", encoding="utf-8")
            calls = []
            with fake_playwright(calls), mock.patch.object(session, "SIGNED_IN_READY", frozenset({"iimjobs"} if ready else ())):
                self.assertEqual(session.profile_state("iimjobs"), want_state)
                with session.open("iimjobs", ctx) as (page, logged_in):
                    self.assertFalse(logged_in)
            self.assertEqual(calls[0], "fresh", f"marker={marker} ready={ready}: the profile folder must not be opened")
        calls = []                                                # only a tested signed-in adapter with a 'yes' marker opens the folder,
        self.profile("iimjobs", True)                             # and then always with logged_in=True (the stricter limits)
        with fake_playwright(calls), mock.patch.object(session, "SIGNED_IN_READY", frozenset({"iimjobs"})):
            with session.open("iimjobs", ctx) as (page, logged_in):
                self.assertTrue(logged_in)
        self.assertEqual(calls[0], "profile")
        self.assertEqual(session.SIGNED_IN_READY, frozenset(), "no signed-in parser exists yet")

    def test_h9_ignored_profile_is_reported_in_stats(self):
        self.profile("linkedin", False)
        ctx = make_ctx(self.tmp, live=True, linkedin={"logged_out": {"max_searches_per_run": 1, "delay_seconds": [0, 0]}})
        page = FakePage(lambda url: li_page(len(page.visits)), title="Jobs | LinkedIn", url="about:blank")
        with mock.patch.object(session, "open", fake_session(page)):
            r = linkedin.fetch(ctx)
        self.assertEqual((r["status"], r["stats"]["logged_in"], len(r["jobs"])), ("partial", False, 6))
        self.assertIn("ignored", r["stats"]["profile"])

    def test_h10_signed_in_linkedin_does_nothing_at_all(self):
        self.profile("linkedin", True)
        ctx = make_ctx(self.tmp, live=True)
        calls = []
        with fake_playwright(calls), mock.patch.object(session, "open", no_browser):
            r = linkedin.fetch(ctx)
            d = linkedin.fetch_details([self.job("linkedin", 1), self.job("linkedin", 2)], ctx)
            again = linkedin.fetch(make_ctx(self.tmp, live=True))
        self.assertEqual((r["status"], r["jobs"], r["stats"]["searches"]), ("blocked", [], 0))
        self.assertTrue(r["reason"].startswith(linkedin.SIGNED_IN_REASON), r["reason"])
        self.assertEqual((d["status"], d["read"], d["skipped"]), ("blocked", 0, 2))
        self.assertIn(linkedin.SIGNED_IN_REASON, d["reason"])
        self.assertEqual(again["status"], "blocked")
        self.assertEqual((calls, ctx.used("linkedin", "searches"), ctx.used("linkedin", "job_views"), ctx.used("linkedin", "company_views")), ([], 0, 0, 0))

    def test_h10_unparseable_signed_in_layout_is_a_recorded_block(self):
        # the day a signed-in session is enabled: a search page the parser cannot read must end everything for that account
        self.profile("linkedin", True)
        ctx = make_ctx(self.tmp, live=True)
        page = FakePage(["<html><body><main>a signed-in page with another layout</main></body></html>"], title="Jobs | LinkedIn", url="about:blank")
        with mock.patch.object(session, "SIGNED_IN_READY", frozenset({"linkedin"})), mock.patch.object(session, "open", fake_session(page, logged_in=True)):
            r = linkedin.fetch(ctx)
            d = linkedin.fetch_details([self.job("linkedin", n) for n in range(5)], ctx)
        self.assertEqual((r["status"], r["reason"], len(page.visits)), ("blocked", linkedin.SIGNED_IN_REASON, 1))
        self.assertEqual((d["status"], d["read"], len(page.visits)), ("blocked", 0, 1), "no job or company page is opened with the account")
        self.assertIsNotNone(common.blocked_until("linkedin", ctx))

    def test_h10_job_pages_without_a_description_stop_after_three(self):
        ctx = make_ctx(self.tmp, live=True)
        jobs = [self.job("wellfound", n) for n in range(8)]
        with mock.patch.object(common, "http_get", return_value=LONG) as get:
            d = wellfound.fetch_details(jobs, ctx)
        self.assertEqual((d["status"], d["read"], get.call_count), ("blocked", common.NO_JD_LIMIT, common.NO_JD_LIMIT))
        self.assertIn("no description", d["reason"])
        self.assertIsNotNone(common.blocked_until("wellfound", ctx))

    def test_gone_job_pages_are_marked_closed_not_counted_as_a_quiet_block(self):
        ctx = make_ctx(self.tmp, live=True)
        jobs = [self.job("wellfound", n) for n in range(5)]
        with mock.patch.object(common, "http_get", return_value=""):          # http_get gives '' for 404 / 410
            d = wellfound.fetch_details(jobs, ctx)
        self.assertEqual((d["status"], d["read"]), ("ok", 5))
        self.assertTrue(all(j["closed"] is True and not j["description_complete"] for j in jobs))
        self.assertIsNone(common.blocked_until("wellfound", ctx))

    # ---------------------------------------------------------------- H12 / M4: quiet boards, zero cards
    def test_h12_a_board_that_goes_quiet_is_given_up_quickly(self):
        ctx = make_ctx(self.tmp, live=True)
        with mock.patch.object(common, "http_get", return_value=LONG) as get:
            r = wellfound.fetch(ctx)                                # pages without any listing data
        self.assertEqual((r["status"], get.call_count), ("blocked", common.QUIET_LIMIT))
        self.assertIn("no usable answer", r["reason"])
        self.assertIsNotNone(common.blocked_until("wellfound", ctx))
        for mod in (naukri, iimjobs):                               # pages whose own search request never answers
            page = FakePage([""], url="about:blank")
            with mock.patch.object(session, "open", fake_session(page)):
                r = mod.fetch(ctx)
            self.assertEqual((mod.KEY, r["status"], len(page.visits)), (mod.KEY, "blocked", common.QUIET_LIMIT))
        page = FakePage([LONG], title="Jobs | LinkedIn", url="about:blank")      # search pages without a single card
        with mock.patch.object(session, "open", fake_session(page)):
            r = linkedin.fetch(ctx)
        self.assertEqual((r["status"], len(page.visits)), ("blocked", common.QUIET_LIMIT))

    def test_h12_empty_and_repeated_answers_stop_the_board_as_partial(self):
        ctx = make_ctx(self.tmp, live=True)
        with mock.patch.object(common, "http_get", return_value=LONG) as get:
            r = cutshort.fetch(ctx)                                 # every role page without job data
        self.assertEqual((r["status"], get.call_count, r["jobs"]), ("partial", common.EMPTY_LIMIT, []))
        self.assertIn("returned no cards", r["reason"])
        self.assertIsNone(common.blocked_until("cutshort", ctx))
        self.assertEqual(common.state_get(ctx, "cutshort.missing_pages"), {}, "a run without any card proves nothing about single pages")
        page = FakePage([""], url="about:blank", api=lambda url: {"noOfJobs": 0, "jobDetails": []})
        nk = make_ctx(str(Path(self.tmp)), live=True)
        with mock.patch.object(session, "open", fake_session(page)):
            r = naukri.fetch(nk)                                    # reviewer D: proper answers, never a job
        self.assertEqual((r["status"], len(page.visits)), ("partial", common.EMPTY_LIMIT))
        with mock.patch.object(common, "http_get", return_value=fx("yc_listing.html")) as get:
            r = ycombinator.fetch(ctx)                              # the very same list whatever is asked
        self.assertEqual((r["status"], get.call_count), ("partial", common.SAME_LIMIT))
        self.assertIn("same list", r["reason"])

    def test_m4_zero_cards_is_never_ok(self):
        ctx = make_ctx(self.tmp, live=True)
        schema.write_json(Path(self.tmp) / "ats_boards.json", {"a": {"name": "A", "boards": [["greenhouse", "a"]]}, "b": {"name": "B", "boards": [["ashby", "b"]]}})
        with mock.patch.object(common, "http_get", return_value='{"jobs": []}'):
            r = company_board.fetch(ctx)
        self.assertEqual((r["status"], r["jobs"]), ("error", []))
        self.assertIn("No cards in 2 pages", r["reason"])
        r = common.run_fetch("cutshort", ctx, lambda run: None)
        self.assertEqual(r["status"], "error")
        self.assertIn("Nothing was requested", r["reason"])
        def one_empty_page(run):
            run.load("pages")
            run.answer([])
        self.assertEqual(common.run_fetch("cutshort", ctx, one_empty_page)["status"], "error")
        schema.write_json(Path(self.tmp) / "ats_boards.json", {})
        self.assertEqual(company_board.fetch(ctx)["status"], "error")

    # ---------------------------------------------------------------- M3: role pages a board lacks
    def test_m3_one_odd_answer_does_not_remove_a_role_page(self):
        state = Path(self.tmp) / "sources_state.json"
        schema.write_json(state, {"wellfound.unknown_slugs": ["product-manager", "strategy"], "wellfound.cursor": 0})   # the round-1 list
        asked, bad, n = [], set(), [0]

        def parse(body, slug=None, skipped=None):
            asked.append(slug)
            if slug in bad:
                return [], False
            n[0] += 1
            return [schema.new_job("wellfound", n[0], f"https://wellfound.com/jobs/{n[0]}", "Product Manager", "X")], True

        def run_on(day, failing):
            ctx = make_ctx(self.tmp, live=True, wellfound={"max_pages_per_run": 18})
            ctx.today = day
            common.state_set(ctx, "wellfound.cursor", 0)
            asked.clear(); bad.clear(); bad.update(failing)
            with mock.patch.object(common, "http_get", return_value="x"), mock.patch.object(wellfound, "parse_listing", side_effect=parse):
                r = wellfound.fetch(ctx)
            return r, common.state_get(ctx, "wellfound.missing_pages")

        d1 = TODAY
        r, mem = run_on(d1, {"strategy"})
        self.assertIn("product-manager", asked, "the round-1 list (filled on a single failure) is no longer trusted")
        self.assertNotIn("wellfound.unknown_slugs", json.loads(state.read_text(encoding="utf-8")))
        self.assertEqual((asked.count("strategy"), mem), (1, {"strategy": {"fails": 1, "last": "2026-12-19"}}))
        r, mem = run_on(d1, {"strategy"})
        self.assertEqual((asked.count("strategy"), mem["strategy"]["fails"]), (1, 2), "one failure is not enough: the page is asked again in the next run")
        r, mem = run_on(d1 + timedelta(days=1), {"strategy"})
        self.assertNotIn("strategy", asked, "two runs in a row: skipped now")
        self.assertTrue(any("strategy" in note for note in r["stats"]["notes"]))
        r, mem = run_on(d1 + timedelta(days=common.MISSING_PAGE_DAYS), set())
        self.assertIn("strategy", asked, "after 7 days the page is tried again")
        self.assertEqual(mem, {}, "it worked: forgotten")
        r, mem = run_on(d1, {"sales-manager"})                      # one odd answer ...
        self.assertEqual(mem["sales-manager"]["fails"], 1)
        r, mem = run_on(d1, set())                                  # ... and the page is fine next time
        self.assertEqual((mem, asked.count("sales-manager") >= 1), ({}, True))
        r, mem = run_on(d1, set(wellfound.ROLE_SLUGS))              # a run where nothing works changes nothing
        self.assertEqual((r["status"], mem, len(asked)), ("partial", {}, common.EMPTY_LIMIT))
        five = set(wellfound.ROLE_SLUGS[1:6])
        run_on(d1, five)
        r, mem = run_on(d1, five)
        self.assertEqual(sum(1 for e in mem.values() if e["fails"] >= common.MISSING_PAGE_FAILS), common.MISSING_PER_RUN, "at most 3 pages become skipped in one run")

    # ---------------------------------------------------------------- H13: Naukri hidden salary band
    def test_h13_hidden_band_needs_proof(self):
        plain = json.loads(fx("naukri_search_synthetic.json"))
        label, params, floor = naukri.proving_bands(self.rules)
        band = {"noOfJobs": 1, "jobDetails": [plain["jobDetails"][1]]}
        url = "https://www.naukri.com/jobapi/v3/search?keyword=x" + params
        self.assertEqual(naukri.band_proof(plain, band, url, params, floor), "")
        self.assertIn("no sign", naukri.band_proof(plain, plain, url, params, floor))                   # the same answer with and without the filter
        self.assertIn("did not carry", naukri.band_proof(plain, band, "https://www.naukri.com/jobapi/v3/search?keyword=x", params, floor))
        self.assertIn("do not state", naukri.band_proof({"jobDetails": []}, band, url, params, floor))
        low = {"noOfJobs": 1, "jobDetails": [dict(plain["jobDetails"][0], placeholders=[{"type": "salary", "label": "8-12 Lacs PA"}])]}
        self.assertIn("below the floor", naukri.band_proof(plain, low, url, params, floor))
        odd = {"noOfJobs": 1, "jobDetails": [dict(plain["jobDetails"][0], placeholders=[{"type": "salary", "label": "Upto 40% hike"}])]}
        self.assertIn("could not be read", naukri.band_proof(plain, odd, url, params, floor))
        self.assertEqual((naukri._top_lakhs("25-35 Lacs PA"), naukri._top_lakhs("1.2 Cr"), naukri._top_lakhs("Not disclosed")), (35.0, 120.0, None))

    def test_h13_naukri_tags_a_job_only_on_proof(self):
        plain = json.loads(fx("naukri_search_synthetic.json"))
        band = {"noOfJobs": 1, "jobDetails": [plain["jobDetails"][1]]}
        for api, want, tagged in ((lambda url: plain, None, 0), (lambda url: band if "ctcFilter" in url else plain, "25L+", 1)):
            with tempfile.TemporaryDirectory() as tmp:
                ctx = make_ctx(tmp, live=True, naukri={"max_pages_per_run": 2})
                page = FakePage([""], url="about:blank", api=api)
                with mock.patch.object(session, "open", fake_session(page)):
                    r = naukri.fetch(ctx)
                by_id = {j["id"]: j for j in r["jobs"]}
                self.assertEqual(len(by_id), 2)
                self.assertEqual(by_id["naukri:191226000002"]["ctc_hidden_band"], want)
                self.assertIsNone(by_id["naukri:191226000001"]["ctc_hidden_band"], "a job that lists its pay never gets a hidden band")
                self.assertEqual(r["stats"]["hidden_band_tagged"], tagged)
                if not want:
                    self.assertTrue(any("hidden salary band not recorded" in n for n in r["stats"]["notes"]))

    # ---------------------------------------------------------------- M7: roles a board cannot search
    def test_m7_role_gaps_are_declared_and_reported(self):
        ids = {r["id"] for r in self.rules["roles"]}
        for mod in (wellfound, cutshort, ycombinator):
            self.assertTrue(mod.ROLE_GAPS, mod.KEY)
            self.assertLessEqual(set(mod.ROLE_GAPS), ids, mod.KEY)
        for mod in (linkedin, naukri, iimjobs, instahyre, company_board):
            self.assertFalse(hasattr(mod, "ROLE_GAPS"), f"{mod.KEY} searches every role by its own titles")
        ctx = make_ctx(self.tmp, live=True, cutshort={"max_pages_per_run": 1})
        with mock.patch.object(common, "http_get", return_value=fx("cutshort_listing.html")):
            r = cutshort.fetch(ctx)
        self.assertEqual(r["stats"]["roles_not_searched"], sorted(cutshort.ROLE_GAPS))
        self.assertEqual(len(instahyre.search_urls(self.rules)), len(common.search_titles(self.rules)))
        self.assertEqual(len(iimjobs.search_urls(self.rules)), len(common.search_titles(self.rules)))

    # ---------------------------------------------------------------- M15 / L7: malformed cards
    def test_m15_a_malformed_card_is_skipped_and_counted(self):
        d = json.loads(fx("iimjobs_search.json"))
        n = len(d["data"])
        d["data"][0]["locations"] = "Bangalore"                    # reviewer G: a location that is a plain string
        d["data"].insert(1, "junk")
        d["data"].insert(2, {"id": 5, "title": "T", "companyData": "x", "applyCount": {}, "min": [], "jobDetailUrl": 7})
        bad = []
        jobs, _ = iimjobs.parse_search(d, bad)
        self.assertEqual((len(jobs), jobs[0]["locations_raw"], len(bad)), (n, ["Bangalore"], 2))

        raw = cutshort.page_jobs(fx("cutshort_listing.html"))
        bad = []
        self.assertEqual(len(cutshort.parse_listing(next_html(raw + ["junk", dict(raw[0], _id="z1", locations=5)]), bad)), len(raw))
        self.assertEqual(len(bad), 2)

        bad = []
        cards = linkedin.parse_search(fx("linkedin_search.html") + '<div class="base-card x"><h3 class="base-search-card__title">No id here</h3></div>', TODAY, bad)
        self.assertEqual((len(cards), len(bad)), (6, 1))

        page = ycombinator._page(fx("yc_listing.html"))
        page["props"]["jobPostings"][0]["url"] = None               # L7: no link of its own -> dropped, never the YC home page
        page["props"]["jobPostings"][1] = 17
        bad = []
        jobs = ycombinator.parse_listing('<div data-page="' + html.escape(json.dumps(page), quote=True) + '">', TODAY, bad)
        self.assertEqual((len(jobs), len(bad)), (4, 2))
        self.assertTrue(all(j["url"].startswith("https://www.ycombinator.com/companies/") for j in jobs))

        bad = []
        jobs, _ = instahyre.parse_listing({"objects": [None, {"id": 1, "title": "PM", "public_url": "https://www.instahyre.com/job-1/", "locations": 3}] +
                                           json.loads(fx("instahyre_search.json"))["objects"]}, bad)
        self.assertEqual((len(jobs), len(bad)), (5, 2))

        bad = []
        syn = json.loads(fx("naukri_search_synthetic.json"))
        syn["jobDetails"] += ["x", {"jobId": 9, "title": "T", "placeholders": "oops", "jdURL": None}]
        self.assertEqual((len(naukri.parse_search(syn, bad)), len(bad)), (2, 2))

        bad = []
        gh = json.loads(fx("ats_greenhouse.json"))
        gh["jobs"].append({"id": 1, "title": "T", "absolute_url": "https://x.example/1", "location": "a string"})
        self.assertEqual((len(company_board.parse_board("greenhouse", "x", "X", gh, bad)), len(bad)), (2, 1))

        bad = []
        st = wellfound._state(fx("wellfound_listing.html"))
        good = len(wellfound.parse_listing(fx("wellfound_listing.html"), "product-manager")[0])
        st["JobListingSearchResult:bad"] = {"id": "bad", "title": "T", "locationNames": 5}
        page = '<script id="__NEXT_DATA__" type="application/json">' + json.dumps({"props": {"pageProps": {"apolloState": {"data": st}}}}) + "</script>"
        self.assertEqual((len(wellfound.parse_listing(page, "product-manager", bad)[0]), len(bad)), (good, 1))

    def test_m15_the_board_carries_on_and_reports_the_count(self):
        raw = cutshort.page_jobs(fx("cutshort_listing.html"))
        ctx = make_ctx(self.tmp, live=True, cutshort={"max_pages_per_run": 1})
        with mock.patch.object(common, "http_get", return_value=next_html(raw[:2] + [dict(raw[0], _id="z1", locations=5)] + raw[2:])):
            r = cutshort.fetch(ctx)
        self.assertEqual((r["status"], len(r["jobs"]), r["stats"]["skipped_cards"]), ("partial", len(raw), 1))
        self.assertTrue(any("malformed" in n for n in r["stats"]["notes"]))
        with mock.patch.object(common, "http_get", return_value=fx("cutshort_listing.html")):
            self.assertEqual(cutshort.fetch(make_ctx(self.tmp, live=True, cutshort={"max_pages_per_run": 1}))["stats"]["skipped_cards"], 0)

    # ---------------------------------------------------------------- M16 / M8: dates
    def test_m16_coarse_relative_dates_are_flagged_not_guessed(self):
        self.assertEqual(common.relative_parts("1 week ago", TODAY), ("2026-12-12", True))
        self.assertEqual(common.relative_parts("3 days ago", TODAY), ("2026-12-16", False))
        self.assertEqual(common.relative_parts("about 2 months", TODAY), ("2026-10-20", True))
        self.assertEqual(common.relative_parts("30+ days ago", TODAY), ("2026-11-19", True))
        self.assertEqual(common.relative_parts("22 hours ago", TODAY), ("2026-12-19", False))
        self.assertEqual(common.relative_parts("soon", TODAY), (None, False))
        page = ycombinator._page(fx("yc_listing.html"))
        page["props"]["jobPostings"][0]["createdAt"] = "1 week"
        page["props"]["jobPostings"][1]["createdAt"] = "3 days"
        page["props"]["jobPostings"][2]["createdAt"] = "a while"
        a, b, c = ycombinator.parse_listing('<div data-page="' + html.escape(json.dumps(page), quote=True) + '">', TODAY)[:3]
        self.assertEqual((a["posted_at"], a["posted_precision"], a.get("posted_at_coarse")), ("2026-12-12", "relative", True))
        self.assertEqual((b["posted_at"], b["posted_precision"], "posted_at_coarse" in b), ("2026-12-16", "relative", False))
        self.assertEqual((c["posted_at"], c["posted_precision"], "posted_at_coarse" in c), (None, "unknown", False))
        body = re.sub(r'datetime="[^"]*"([^>]*)>[^<]*</time>', r'datetime=""\1>2 weeks ago</time>', fx("linkedin_search.html"), count=1)
        card = linkedin.parse_search(body, TODAY)[0]
        self.assertEqual((card["posted_at"], card["posted_precision"], card.get("posted_at_coarse")), ("2026-12-05", "relative", True))
        j = self.job("linkedin")
        linkedin.apply_detail(j, {"desc": "x" * 200, "posted": "1 week ago"}, TODAY)
        self.assertEqual((j["posted_at"], j["posted_precision"], j["posted_at_coarse"]), ("2026-12-12", "relative", True))
        exact = linkedin.parse_search(fx("linkedin_search.html"), TODAY)[0]
        self.assertNotIn("posted_at_coarse", exact)

    def test_m8_an_impossible_date_never_leaves_an_adapter(self):
        for bad in ("2026-02-30", "2026-13-01T00:00:00Z", "07-12-2026", "0000-00-00", "soon", "", None, 17):
            self.assertIsNone(common.iso_day(bad), bad)
        for bad in (1e30, -5, "abc", None, float("nan")):
            self.assertIsNone(common.epoch_day(bad), bad)
        self.assertIsNone(common.relative_day("99999999 years ago", TODAY))
        raw = copy.deepcopy(cutshort.page_jobs(fx("cutshort_listing.html"))[0])
        raw["jobFactSummary"]["postedDate"] = "2026-02-30T10:00:00.000Z"
        j = cutshort.to_job(raw)
        self.assertEqual((j["posted_at"], j["posted_precision"]), (None, "unknown"))
        body = re.sub(r'datetime="[^"]*"([^>]*)>[^<]*</time>', r'datetime="2026-02-30"\1></time>', fx("linkedin_search.html"), count=1)
        card = linkedin.parse_search(body, TODAY)[0]
        self.assertEqual((card["posted_at"], card["posted_precision"]), (None, "unknown"))
        gh = json.loads(fx("ats_greenhouse.json"))
        gh["jobs"][0]["first_published"] = "2026-02-30T00:06:52-05:00"
        j = company_board.parse_board("greenhouse", "x", "X", gh)[0]
        self.assertEqual((j["posted_at"], j["posted_precision"]), (None, "unknown"))
        j["posted_at"] = "2026-02-30"                                # even a bad date arriving from elsewhere cannot stop the board
        self.assertEqual(company_board.keep(j, make_ctx(self.tmp)), "")
        every = (cutshort.parse_listing(fx("cutshort_listing.html")) + wellfound.parse_listing(fx("wellfound_listing.html"), "product-manager")[0]
                 + ycombinator.parse_listing(fx("yc_listing.html"), TODAY) + linkedin.parse_search(fx("linkedin_search.html"), TODAY)
                 + iimjobs.parse_search(json.loads(fx("iimjobs_search.json")))[0] + naukri.parse_search(json.loads(fx("naukri_search_synthetic.json"))))
        for j in every:
            if j["posted_at"] is not None:
                date.fromisoformat(j["posted_at"])

    # ---------------------------------------------------------------- M9: damaged files
    def test_m9_damaged_state_files_do_not_stop_a_board(self):
        for name in ("sources_state.json", "instahyre_pages.json", "li_company.json"):
            (Path(self.tmp) / name).write_text("{damaged", encoding="utf-8")
        ctx = make_ctx(self.tmp, live=True, cutshort={"max_pages_per_run": 1}, instahyre={"max_pages_per_run": 1, "max_job_views_per_day": 5})
        with mock.patch.object(common, "http_get", return_value=fx("cutshort_listing.html")):
            self.assertEqual(cutshort.fetch(ctx)["status"], "partial")
        get = lambda url, c, **kw: fx("instahyre_search.json") if "/api/v1/" in url else fx("instahyre_job.html")
        with mock.patch.object(common, "http_get", side_effect=get):
            r = instahyre.fetch(ctx)
        self.assertEqual((r["status"], len(r["jobs"])), ("partial", 5))
        self.assertEqual((Path(self.tmp) / "li_company.json").read_text(encoding="utf-8"), "{damaged", "a file shared with enrichment is not overwritten")

    def test_m9_damaged_budget_file_refuses_the_page_load(self):
        ctx = make_ctx(self.tmp, live=True, wellfound={"max_pages_per_run": 5, "max_job_views_per_day": 5})
        ctx._budget_file.write_text("{damaged", encoding="utf-8")
        with mock.patch.object(common, "http_get", side_effect=AssertionError("nothing may be sent")):
            d = wellfound.fetch_details([self.job("wellfound")], ctx)
        self.assertEqual((d["status"], d["read"]), ("partial", 0))
        self.assertIn("budget file cannot be read", d["reason"])

    # ---------------------------------------------------------------- Low findings
    def test_l3_l4_login_helper(self):
        self.assertEqual(set(session.SITES), {"linkedin", "naukri", "iimjobs"}, "L4: no sign-in is offered for boards whose adapter would never use it")
        said = []
        window = Accounts._fake_window(self, ["https://www.linkedin.com/login", "https://www.linkedin.com/feed/", "https://www.linkedin.com/m/logout/"])
        with mock.patch.object(login.time, "sleep", lambda s: None):
            login.main(["linkedin"], launch=lambda site: (types.SimpleNamespace(stop=lambda: None), window), out=said.append)
        self.assertEqual(said, ["signed in: no"], "signing out again in the same window must not leave a 'yes'")
        said.clear()
        def broken(site):
            raise RuntimeError("Edge could not start")
        self.assertEqual(login.main(["naukri"], launch=broken, out=said.append), 1)
        self.assertEqual(said[-1], "signed in: no")
        calls = []
        with fake_playwright(calls, fail=True), self.assertRaises(RuntimeError):
            login._launch("iimjobs")
        self.assertIn("playwright stopped", calls, "a failed start must not leave Playwright running")
        self.assertEqual(session.profile_state("iimjobs"), "not_signed_in")

    def test_l10_dump_never_saves_a_signed_in_page(self):
        folder = Path(self.tmp) / "dump"
        with mock.patch.dict(os.environ, {"MESA_SOURCES_DUMP": str(folder)}):
            run = common.Run("linkedin", make_ctx(self.tmp))
            run.dump("a.html", "public page")
            run.logged_in = True
            run.dump("b.html", "signed-in page")
        self.assertEqual([p.name for p in folder.iterdir()], ["a.html"])


if __name__ == "__main__":
    unittest.main()
