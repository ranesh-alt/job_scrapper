"""Offline tests for mesa.sources (stdlib unittest, no network).   PYTHONIOENCODING=utf-8 python -m unittest tests.test_sources -v

Fixtures in tests/fixtures/sources/ are real responses saved on 19 Dec 2026, trimmed, with people's names / emails / phones removed
(see README.md there). naukri_search_synthetic.json is hand-made: Naukri refused every live request, so no real body exists.
"""
import contextlib, copy, json, os, re, tempfile, types, unittest, urllib.error
from datetime import date
from pathlib import Path
from unittest import mock

from mesa import login, schema, sources
from mesa.context import Ctx
from mesa.sources import common, company_board, cutshort, iimjobs, instahyre, linkedin, naukri, session, wellfound, ycombinator

FIX = schema.FIXTURES / "sources"
TODAY = date(2026, 12, 19)
EXCLUDED = ("chennai", "kolkata", "calcutta", "ahmedabad", "gandhinagar")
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
        self.assertEqual(iimjobs._title({"title": "CheQ - Chief of Staff to CTO's Office", "jobdesignation": "Chief of Staff to CTO's Office"}), "Chief of Staff to CTO's Office")
        self.assertEqual(iimjobs._title({"title": "Chief of Staff - Business Operation", "jobdesignation": "Chief of Staff"}), "Chief of Staff - Business Operation")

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
        self.assertEqual(len(urls), 5 * 8)                               # 4 spec strings + uncovered titles, x remote-India + 7 city names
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
                                  "Noida, Uttar Pradesh, India", "Hyderabad, Telangana, India", "Pune, Maharashtra, India"})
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
        self.assertEqual(naukri.proving_bands(self.rules), ("25L+", "&ctcFilter=25to50&ctcFilter=50to75&ctcFilter=75to100"))
        self.assertEqual(len(naukri.search_plan(self.rules)), 5 * 6)     # 5 keyword sets x (5 city groups + remote)

    def test_title_prefilter(self):
        self.assertTrue(common.title_wanted("Senior Product Manager - Payments", self.rules))
        self.assertTrue(common.title_wanted("Founder’s Office – Strategy", self.rules))
        self.assertFalse(common.title_wanted("Backend Engineer", self.rules))
        self.assertTrue(common.india_or_remote("Bengaluru, Karnataka, India", self.rules))
        self.assertFalse(common.india_or_remote("London", self.rules))


# ------------------------------------------------------------------ budget, blocks, isolation
class FakePage:
    """Just enough of a Playwright page for the browser adapters."""
    def __init__(self, bodies, status=200, title="Jobs", url="https://example.com/jobs"):
        self.bodies, self.status, self._title, self.url, self.visits = list(bodies), status, title, url, []
        self.mouse = types.SimpleNamespace(wheel=lambda *a: None)

    def goto(self, url, **kw):
        self.visits.append(url)
        self.url = url
        return types.SimpleNamespace(status=self.status)

    def wait_for_timeout(self, ms): pass
    def title(self): return self._title
    def content(self): return self.bodies[min(len(self.visits), len(self.bodies)) - 1]
    def evaluate(self, js): return "" if "innerText.slice" in js else {}
    def locator(self, sel): return types.SimpleNamespace(count=lambda: 0)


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

    def test_instahyre_reads_job_pages_for_wanted_titles_within_budget(self):
        ctx = make_ctx(self.tmp, live=True, instahyre={"max_pages_per_run": 30, "max_job_views_per_day": 2})
        get = lambda url, c, **kw: fx("instahyre_search.json") if "/api/v1/" in url else fx("instahyre_job.html")
        with mock.patch.object(common, "http_get", side_effect=get):
            r = instahyre.fetch(ctx)
        self.assertEqual((r["status"], len(r["jobs"]), r["stats"]["job_views"]), ("partial", 5, 2))     # every card kept, 2 job pages read
        self.assertIn("job_views budget", r["reason"])
        self.assertEqual(sum(1 for j in r["jobs"] if j["posted_precision"] == "exact"), 2)
        self.assertEqual(r["stats"]["cards_without_date"], 3)
        ctx._budget_file = Path(self.tmp) / "budget2.json"                # next run: pages already read come from cache/instahyre_pages.json
        with mock.patch.object(common, "http_get", side_effect=get) as g2:
            r2 = instahyre.fetch(ctx)
        self.assertEqual(sum(1 for j in r2["jobs"] if j["posted_precision"] == "exact"), 4)
        self.assertEqual(sum(1 for c in g2.call_args_list if "/api/v1/" not in c.args[0]), 2, "only the 2 unread pages are opened")

    def test_details_budget_stop(self):
        ctx = make_ctx(self.tmp, live=True, wellfound={"max_pages_per_run": 1})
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
        page = FakePage([fx("linkedin_search.html")], title="Jobs | LinkedIn", url="about:blank")
        with mock.patch.object(session, "open", fake_session(page)):
            r = linkedin.fetch(ctx)
        self.assertEqual((r["status"], len(page.visits), len(r["jobs"])), ("partial", 3, 6))
        self.assertFalse(r["stats"]["logged_in"])
        for u in page.visits:
            self.assertIn("f_TPR=r604800", u)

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


if __name__ == "__main__":
    unittest.main()
