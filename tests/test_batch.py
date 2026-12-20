"""Tests for mesa/batch.py and mesa/export.py.  Offline: the only HTTP traffic goes to a stub server on 127.0.0.1.

    PYTHONIOENCODING=utf-8 python -m unittest tests.test_batch -v
"""
import copy, csv, io, json, os, shutil, subprocess, sys, tempfile, threading, time, unittest
from datetime import date, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
_BOOT_DIR = tempfile.mkdtemp(prefix="mesa_batch_boot_")
os.environ.setdefault("MESA_DATA_DIR", _BOOT_DIR)        # before mesa.schema is imported: these tests must never see the real data/

from mesa import schema, batch, export          # noqa: E402
from mesa.context import Ctx                    # noqa: E402

FIXTURE_DATA = ROOT / "tests" / "fixtures" / "data"
RULES = schema.load_rules()
LIM = RULES["batch"]
COLUMNS = RULES["output_columns"]


def tearDownModule():
    shutil.rmtree(_BOOT_DIR, ignore_errors=True)


def make_job(i, board, today, company=None, title=None, age=1, precision="exact", unknown=0, verdict="qualified", url=None):
    """A correctly shaped evaluated job (same fields as tests/fixtures/data/jobs.json)."""
    company = company or f"Test Co {i}"
    title = title or "Product Manager"
    j = schema.new_job(board, f"t{i}", url or f"https://example.com/t/{i}", title, company, locations_raw=["Pune"],
                       posted_at=(today - timedelta(days=age)).isoformat(), posted_precision=precision)
    j.update(role_id="product_manager", role="Product Manager", family="Product", level="Mid", locations=["Pune"], work_mode="Hybrid", age_days=age,
             years_min=3, ctc={"listed": False, "min_lpa": None, "max_lpa": None, "display": "Not listed"},
             education={"outcome": "not_stated", "label": "Not stated", "evidence": ""},
             company_profile={"name": company, "headcount_band": "51-200", "funding_stage": "Series A"},
             agency={"signals": []}, checks=[], notes=[], reject_reason="", dedupe_key=f"{company.lower()}|{title.lower()}", verdict=verdict)
    for cid in schema.CHECK_IDS:
        schema.check(j, cid, "pass", "ok")
    for cid in ["education", "company", "agency"][:unknown]:
        schema.check(j, cid, "unknown", "could not be checked")
    return j


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="mesa_batch_"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        shutil.copytree(FIXTURE_DATA, self.tmp, dirs_exist_ok=True)
        published = schema.read_json(self.tmp / schema.JOBS_FILE)
        self.jobs = published["jobs"]
        self.today = date.fromisoformat(published["today"])
        self.logs = []
        self.ctx = self.make_ctx()

    def make_ctx(self, live=False, rules=None, **kw):
        ctx = Ctx(rules=copy.deepcopy(rules or RULES), today=self.today, log=self.logs.append, live=live, **kw)
        ctx.data = self.tmp
        return ctx

    def many(self, spec, **kw):
        """spec = {board: count}; every job at its own company."""
        out, i = [], 0
        for board, n in spec.items():
            for _ in range(n):
                i += 1
                out.append(make_job(i, board, self.today, age=i % 5, **kw))
        return out

    def assertCaps(self, b):
        jobs = b["jobs"]
        self.assertLessEqual(len(jobs), LIM["size"])
        keys = [j["dedupe_key"] for j in jobs]
        self.assertEqual(len(keys), len(set(keys)), "one row per opening")
        per_board, per_company = {}, {}
        for j in jobs:
            self.assertEqual(j["verdict"], "qualified")
            per_board[j["source"]] = per_board.get(j["source"], 0) + 1
            c = j["dedupe_key"].split("|")[0]
            per_company[c] = per_company.get(c, 0) + 1
        self.assertLessEqual(max(per_board.values(), default=0), LIM["max_per_board"])
        self.assertLessEqual(max(per_company.values(), default=0), LIM["max_per_company"])
        self.assertEqual(b["boards"], per_board)
        self.assertEqual(b["count"], len(jobs))
        dates = [j["posted_at"] for j in jobs]
        self.assertEqual(dates, sorted(dates, reverse=True), "newest first")
        self.assertEqual(b["complete"], len(jobs) == LIM["size"] and len(per_board) >= LIM["min_boards"])
        self.assertEqual(bool(b["shortfall_reason"]), not b["complete"])


# ---------------------------------------------------------------------------------------------- selection
class TestBuild(Base):
    def test_full_batch_from_fixtures(self):
        b = batch.build_batch(self.jobs, self.ctx, replace=True)
        self.assertEqual(b["batch_id"], f"BATCH-{self.today.isoformat()}")
        self.assertEqual((b["count"], b["complete"], b["shortfall_reason"], b["status"]), (20, True, "", "draft"))
        self.assertEqual(b["sourcing_day"], self.today.isoformat())
        self.assertGreaterEqual(len(b["boards"]), 4)
        self.assertCaps(b)
        self.assertEqual(sum(b["availability"].values()), 46)
        self.assertEqual(set(b["availability"]), set(RULES["boards"]))
        self.assertEqual(len(b["reserve"]), 26)
        self.assertFalse(set(b["reserve"]) & {j["id"] for j in b["jobs"]})
        self.assertEqual(schema.read_json(self.tmp / schema.LEDGER_FILE), {"openings": {}}, "a draft never touches the ledger")
        self.assertEqual(batch.load_batch(b["batch_id"], self.ctx), b)
        for key, r in b["board_report"].items():
            self.assertEqual(r["selected"], b["boards"].get(key, 0))
            self.assertTrue(r["why"])
        self.assertIn("No jobs from this job board", b["board_report"]["iimjobs"]["why"]); self.assertIn("status=", b["board_report"]["iimjobs"]["detail"])

    def test_accepts_the_published_dict(self):
        b = batch.build_batch({"jobs": self.jobs}, self.ctx, replace=True)
        self.assertEqual(b["count"], 20)

    def test_review_and_rejected_never_selected(self):
        b = batch.build_batch(self.jobs, self.ctx, replace=True)
        self.assertEqual({j["verdict"] for j in b["jobs"]}, {"qualified"})
        bad = {j["id"] for j in self.jobs if j["verdict"] != "qualified"}
        self.assertEqual(len(bad), 47)
        self.assertFalse(bad & ({j["id"] for j in b["jobs"]} | set(b["reserve"])))
        only_bad = [j for j in self.jobs if j["verdict"] != "qualified"]
        b = batch.build_batch(only_bad, self.ctx, replace=True)
        self.assertEqual((b["count"], b["complete"]), (0, False))
        self.assertEqual(b["shortfall_reason"], "No openings are ready to send.")

    def test_prefers_verified_then_newer_then_exact_date(self):
        rules = copy.deepcopy(RULES)
        rules["batch"].update(size=1, min_boards=1)
        ctx = self.make_ctx(rules=rules)
        t = self.today
        newest_unknown = make_job(1, "linkedin", t, age=0, unknown=1)
        older_clean = make_job(2, "naukri", t, age=3)
        self.assertEqual(batch.build_batch([newest_unknown, older_clean], ctx, replace=True)["jobs"][0]["id"], older_clean["id"])
        newer_clean = make_job(3, "cutshort", t, age=1)
        self.assertEqual(batch.build_batch([older_clean, newer_clean, newest_unknown], ctx, replace=True)["jobs"][0]["id"], newer_clean["id"])
        relative = make_job(4, "wellfound", t, age=1, precision="relative")
        b = batch.build_batch([relative, newer_clean, older_clean], ctx, replace=True)
        self.assertEqual(b["jobs"][0]["id"], newer_clean["id"])
        self.assertEqual(b["reserve"], [relative["id"], older_clean["id"]])
        self.assertTrue(b["complete"])

    def test_shortfall_too_few_qualified(self):
        jobs = self.many({"linkedin": 3, "naukri": 3, "wellfound": 3, "cutshort": 3, "ycombinator": 2})
        b = batch.build_batch(jobs, self.ctx, replace=True)
        self.assertEqual((b["count"], b["complete"]), (14, False))
        self.assertEqual(b["shortfall_reason"], "Only 14 openings are ready to send; a full batch is 20.")
        self.assertCaps(b)
        self.assertEqual(b["reserve"], [])

    def test_shortfall_only_three_boards(self):
        jobs = self.many({"linkedin": 22, "naukri": 7, "wellfound": 2})
        b = batch.build_batch(jobs, self.ctx, replace=True)
        self.assertEqual((b["count"], b["complete"]), (17, False))
        self.assertEqual(b["boards"], {"linkedin": 8, "naukri": 7, "wellfound": 2})
        r = b["shortfall_reason"]
        self.assertTrue(r.startswith("17 of 20 openings chosen; 31 are ready to send. Only 3 job boards had openings ready today (LinkedIn 22, Naukri 7, Wellfound 2); a batch needs at least 4."), r)
        self.assertIn("No more than 8 may come from one job board, which leaves out 3 (LinkedIn has 22)", r)
        self.assertCaps(b)

    def test_twenty_rows_from_three_boards_is_not_complete(self):
        b = batch.build_batch(self.many({"linkedin": 10, "naukri": 10, "wellfound": 10}), self.ctx, replace=True)
        self.assertEqual((b["count"], b["complete"]), (20, False))
        self.assertIn("20 openings chosen, but they come from only 3 job boards", b["shortfall_reason"])
        self.assertIn("Only 3 job boards had openings ready today (Wellfound 10, LinkedIn 10, Naukri 10)", b["shortfall_reason"])
        self.assertCaps(b)
        with self.assertRaises(batch.BatchIncomplete):
            batch.ship_batch(b["batch_id"], self.ctx)

    def test_shortfall_per_board_cap_is_the_only_obstacle(self):
        jobs = self.many({"linkedin": 22, "naukri": 3, "wellfound": 3, "cutshort": 3})
        b = batch.build_batch(jobs, self.ctx, replace=True)
        self.assertEqual((b["count"], b["complete"]), (17, False))
        self.assertEqual(b["boards"]["linkedin"], LIM["max_per_board"], "the cap is never broken")
        r = b["shortfall_reason"]
        self.assertTrue(r.startswith("17 of 20 openings chosen; 31 are ready to send. The only thing in the way of a full batch is the limit per job board: no more than 8 may come from one job board (LinkedIn has 22)."), r)
        self.assertIn("The limit was kept, so the batch is 3 short.", r)
        self.assertIn("14 not chosen: no more than 8 may come from one job board", b["board_report"]["linkedin"]["why"])
        self.assertCaps(b)

    def test_shortfall_per_company_cap(self):
        boards = ["linkedin", "naukri", "wellfound", "cutshort", "ycombinator"]
        titles = ["Product Manager", "Growth Manager", "Chief of Staff", "Strategy Manager", "Program Manager", "Revenue Manager"]
        jobs = [make_job(c * 10 + t, boards[(c + t) % 5], self.today, company=f"Big Co {c}", title=titles[t], age=t) for c in range(5) for t in range(6)]
        b = batch.build_batch(jobs, self.ctx, replace=True)
        self.assertEqual((b["count"], b["complete"]), (10, False))
        r = b["shortfall_reason"]
        self.assertTrue(r.startswith("10 of 20 openings chosen; 30 are ready to send. No more than 2 may come from one company, which leaves out 10 (Big Co "), r)
        self.assertIn("Big Co 0 has 6", r)
        self.assertNotIn("per board", r)
        self.assertCaps(b)

    def test_caps_never_cost_a_row_the_limits_allow(self):
        """Taking the best-ranked job first would leave 1 row here; the limits allow 2."""
        rules = copy.deepcopy(RULES)
        rules["batch"].update(size=2, min_boards=2, max_per_board=1, max_per_company=1)
        ctx = self.make_ctx(rules=rules)
        t = self.today
        jobs = [make_job(1, "linkedin", t, company="A Co", age=0), make_job(2, "naukri", t, company="A Co", title="Growth Manager", age=1),
                make_job(3, "linkedin", t, company="B Co", age=2)]
        b = batch.build_batch(jobs, ctx, replace=True)
        self.assertEqual((b["count"], b["complete"]), (2, True))
        self.assertEqual({j["id"] for j in b["jobs"]}, {"naukri:t2", "linkedin:t3"})

    def test_min_boards_is_reached_when_possible(self):
        """Three boards hold all the newest jobs; the fourth board's older job must still get in."""
        jobs = self.many({"linkedin": 8, "naukri": 8, "wellfound": 8})
        for j in jobs:
            j["posted_at"], j["age_days"] = self.today.isoformat(), 0
        jobs.append(make_job(99, "cutshort", self.today, age=6))
        b = batch.build_batch(jobs, self.ctx, replace=True)
        self.assertEqual((b["count"], b["complete"], len(b["boards"])), (20, True, 4))
        self.assertCaps(b)

    def test_cross_board_duplicates_collapse(self):
        t = self.today
        clean_naukri = make_job(1, "naukri", t, company="Acme Labs", age=2)
        unknown_wellfound = make_job(2, "wellfound", t, company="Acme Labs", age=0, unknown=1)
        tie_linkedin = make_job(3, "linkedin", t, company="Beta Works", age=1)
        tie_wellfound = make_job(4, "wellfound", t, company="Beta Works", age=3)
        tie_naukri = make_job(5, "naukri", t, company="Beta Works", age=0)
        for j in (clean_naukri, unknown_wellfound):
            j["dedupe_key"] = "acme labs|product manager"
        b = batch.build_batch([unknown_wellfound, clean_naukri, tie_naukri, tie_linkedin, tie_wellfound], self.ctx, replace=True)
        self.assertEqual(sorted(j["id"] for j in b["jobs"]), ["naukri:t1", "wellfound:t4"])   # fewer unknown checks; then lower board priority
        self.assertEqual(b["totals"]["duplicates_collapsed"], 3)
        self.assertEqual(b["totals"]["available"], 2)
        self.assertEqual(b["reserve"], [])
        self.assertTrue(b["shortfall_reason"].startswith("Only 2 openings are ready to send; a full batch is 20."), b["shortfall_reason"])

    def test_unusable_and_too_old_jobs_are_left_out_and_counted(self):
        t = self.today
        no_key, no_link, no_date, stale = (make_job(i, "naukri", t) for i in range(1, 5))
        no_key["dedupe_key"] = ""
        no_link["url"] = ""
        no_date["posted_at"] = None
        stale["posted_at"] = (t - timedelta(days=RULES["post_age"]["max_days"] + 1)).isoformat()
        good = make_job(9, "naukri", t)
        b = batch.build_batch([no_key, no_link, no_date, stale, good], self.ctx, replace=True)
        self.assertEqual([j["id"] for j in b["jobs"]], [good["id"]])
        self.assertEqual((b["totals"]["unusable"], b["totals"]["too_old"]), (3, 1))
        self.assertIn("3 could not be used because the link, the post date or the company name is missing", b["shortfall_reason"])
        self.assertIn("1 is now older than 7 days", b["shortfall_reason"])

    def test_build_does_not_change_the_callers_jobs(self):
        before = copy.deepcopy(self.jobs)
        batch.build_batch(self.jobs, self.ctx, replace=True)
        self.assertEqual(self.jobs, before)


# ---------------------------------------------------------------------------------------------- ledger, ids, shipping
class TestLedgerAndLifecycle(Base):
    def test_build_ship_build_has_no_repeats(self):
        first = batch.build_batch(self.jobs, self.ctx, replace=True)
        shipped = batch.ship_batch(first["batch_id"], self.ctx)
        self.assertEqual(shipped["status"], "shipped")
        self.assertTrue(shipped["shipped_at"])
        ledger = batch.Ledger(self.tmp / schema.LEDGER_FILE)
        self.assertEqual(set(ledger.openings), {j["dedupe_key"] for j in first["jobs"]})
        j = first["jobs"][0]
        self.assertEqual(ledger.openings[j["dedupe_key"]], {"batch_id": first["batch_id"], "company": j["company_profile"]["name"], "title": j["title"],
                                                              "url": j["url"], "first_shipped": shipped["shipped_at"]})
        self.assertTrue(ledger.has(j["dedupe_key"]))
        self.assertFalse(ledger.has("nobody|nothing"))

        second = batch.build_batch(self.jobs, self.ctx, replace=True)
        self.assertEqual(second["batch_id"], first["batch_id"] + "-2")
        self.assertFalse({j["dedupe_key"] for j in second["jobs"]} & {j["dedupe_key"] for j in first["jobs"]})
        self.assertEqual((second["count"], second["totals"]["already_shipped"]), (20, 20))
        self.assertCaps(second)
        batch.ship_batch(second["batch_id"], self.ctx)

        third = batch.build_batch(self.jobs, self.ctx, replace=True)
        self.assertEqual(third["batch_id"], first["batch_id"] + "-3")
        self.assertEqual((third["count"], third["complete"]), (6, False))
        self.assertEqual(third["shortfall_reason"], "Only 6 openings are ready to send; a full batch is 20. 40 others were already sent in earlier batches.")
        seen = {j["dedupe_key"] for b in (first, second) for j in b["jobs"]}
        self.assertFalse({j["dedupe_key"] for j in third["jobs"]} & seen)
        self.assertEqual(len(batch.Ledger(self.tmp / schema.LEDGER_FILE).openings), 40)

    def test_draft_is_replaced_and_shipped_is_immutable(self):
        first = batch.build_batch(self.jobs[:30], self.ctx, replace=True)
        again = batch.build_batch(self.jobs, self.ctx, replace=True)
        self.assertEqual(again["batch_id"], first["batch_id"])
        self.assertEqual(len(batch.list_batches(self.ctx)), 1)
        self.assertEqual(batch.load_batch(first["batch_id"], self.ctx)["totals"]["qualified"], 46)

        shipped = batch.ship_batch(again["batch_id"], self.ctx)
        on_disk = (self.tmp / schema.BATCH_DIR / f"{again['batch_id']}.json").read_text(encoding="utf-8")
        with self.assertRaises(batch.BatchShipped):
            batch.build_batch(self.jobs, self.ctx, batch_id=again["batch_id"], replace=True)
        nxt = batch.build_batch(self.jobs, self.ctx, replace=True)
        self.assertEqual(nxt["batch_id"], again["batch_id"] + "-2")
        self.assertEqual(batch.build_batch(self.jobs, self.ctx, replace=True)["batch_id"], again["batch_id"] + "-2", "the -2 draft is replaced, not followed by -3")
        self.assertEqual((self.tmp / schema.BATCH_DIR / f"{again['batch_id']}.json").read_text(encoding="utf-8"), on_disk)
        self.assertEqual(batch.load_batch(again["batch_id"], self.ctx), shipped)
        listed = batch.list_batches(self.ctx)
        self.assertEqual([b["batch_id"] for b in listed], [again["batch_id"] + "-2", again["batch_id"]])
        self.assertEqual([b["status"] for b in listed], ["draft", "shipped"])
        self.assertNotIn("jobs", listed[0])
        self.assertEqual(listed[0]["count"], 20)

    def test_shipping_twice_is_a_no_op(self):
        b = batch.build_batch(self.jobs, self.ctx, replace=True)
        one = batch.ship_batch(b["batch_id"], self.ctx)
        ledger_text = (self.tmp / schema.LEDGER_FILE).read_text(encoding="utf-8")
        batch_text = (self.tmp / schema.BATCH_DIR / f"{b['batch_id']}.json").read_text(encoding="utf-8")
        time.sleep(1.1)                 # a second shipment would get a later timestamp
        two = batch.ship_batch(b["batch_id"], self.ctx)
        self.assertEqual(one, two)
        self.assertEqual((self.tmp / schema.LEDGER_FILE).read_text(encoding="utf-8"), ledger_text)
        self.assertEqual((self.tmp / schema.BATCH_DIR / f"{b['batch_id']}.json").read_text(encoding="utf-8"), batch_text)

    def test_incomplete_batch_needs_explicit_permission(self):
        b = batch.build_batch(self.jobs[:5], self.ctx, replace=True)
        self.assertFalse(b["complete"])
        with self.assertRaises(batch.BatchIncomplete) as cm:
            batch.ship_batch(b["batch_id"], self.ctx)
        self.assertIn("Only 5 openings are ready to send", str(cm.exception))
        self.assertEqual(batch.load_batch(b["batch_id"], self.ctx)["status"], "draft")
        self.assertEqual(batch.Ledger(self.tmp / schema.LEDGER_FILE).openings, {})
        shipped = batch.ship_batch(b["batch_id"], self.ctx, allow_incomplete=True)
        self.assertEqual((shipped["status"], shipped["shipped_incomplete"]), ("shipped", True))
        self.assertEqual(len(batch.Ledger(self.tmp / schema.LEDGER_FILE).openings), 5)

    def test_empty_batch_cannot_be_shipped(self):
        b = batch.build_batch([], self.ctx, replace=True)
        with self.assertRaises(batch.BatchIncomplete):
            batch.ship_batch(b["batch_id"], self.ctx, allow_incomplete=True)

    def test_stale_draft_cannot_ship_openings_that_already_shipped(self):
        stale = batch.build_batch(self.jobs, self.ctx, batch_id="BATCH-old-draft", replace=True)
        fresh = batch.build_batch(self.jobs, self.ctx, replace=True)
        batch.ship_batch(fresh["batch_id"], self.ctx)
        with self.assertRaises(batch.BatchConflict):
            batch.ship_batch(stale["batch_id"], self.ctx)
        self.assertEqual(len(batch.Ledger(self.tmp / schema.LEDGER_FILE).openings), 20)

    def test_path_traversal_ids_are_rejected(self):
        (self.tmp / "secret.json").write_text('{"jobs": [], "status": "draft"}', encoding="utf-8")
        bad = ["../secret", "..\\secret", "BATCH-../../secret", "BATCH-x/../../secret", "BATCH-2026-12-19.json", "BATCH-", "batch-2026-12-19", "/etc/passwd",
               "C:\\Windows\\win", "BATCH-2026-12-19\x00", "BATCH-a b", "BATCH-2026-12-19\n", "", None, 7, "BATCH-" + "9" * 80, "secret"]
        for bid in bad:
            with self.subTest(bid=bid):
                with self.assertRaises(batch.InvalidBatchId):
                    batch.load_batch(bid, self.ctx)
                with self.assertRaises(ValueError):
                    batch.ship_batch(bid, self.ctx)
                with self.assertRaises(batch.InvalidBatchId):
                    batch.build_batch(self.jobs, self.ctx, batch_id=bid, replace=True) if bid is not None else batch.valid_id(bid)
        self.assertFalse((self.tmp / schema.BATCH_DIR).exists(), "nothing may be written for a bad id")
        with self.assertRaises(batch.BatchNotFound):
            batch.load_batch("BATCH-2026-01-01", self.ctx)
        self.assertEqual(batch.list_batches(self.ctx), [])

    def test_ledger_fails_loudly(self):
        path = self.tmp / schema.LEDGER_FILE
        b = batch.build_batch(self.jobs, self.ctx, replace=True)
        path.unlink()
        self.assertEqual(batch.Ledger(path).openings, {}, "no shipped batch yet: a missing ledger is simply empty")
        batch.ship_batch(b["batch_id"], self.ctx)
        self.assertEqual(len(batch.Ledger(path).openings), 20)

        saved = path.read_text(encoding="utf-8")
        path.unlink()
        with self.assertRaises(batch.LedgerError) as cm:
            batch.Ledger(path)
        self.assertIn("missing", str(cm.exception))
        with self.assertRaises(batch.LedgerError):
            batch.build_batch(self.jobs, self.ctx, replace=True)
        for junk in ("{not json", "[]", '{"openings": []}', '{"jobs": {}}', ""):
            path.write_text(junk, encoding="utf-8")
            with self.subTest(junk=junk), self.assertRaises(batch.LedgerError):
                batch.Ledger(path)
        with self.assertRaises(batch.LedgerError):
            batch.build_batch(self.jobs, self.ctx, replace=True)
        self.assertEqual(batch.rebuild_ledger(self.ctx), 20)
        self.assertEqual(json.loads(path.read_text(encoding="utf-8")), json.loads(saved))

    def test_ledger_add_keeps_the_first_shipment(self):
        path = self.tmp / "sub" / "ledger.json"
        ledger = batch.Ledger(path)
        job = make_job(1, "naukri", self.today)
        self.assertTrue(ledger.add("BATCH-a", job))
        self.assertFalse(ledger.add("BATCH-b", job))
        again = batch.Ledger(path)
        self.assertEqual(again.openings[job["dedupe_key"]]["batch_id"], "BATCH-a")
        self.assertEqual(set(again.openings[job["dedupe_key"]]), {"batch_id", "company", "title", "url", "first_shipped"})
        self.assertFalse(path.with_suffix(".json.tmp").exists())
        with self.assertRaises(batch.LedgerError):
            ledger.add("BATCH-a", {"id": "x", "title": "No key"})


# ---------------------------------------------------------------------------------------------- link check
class Stub(BaseHTTPRequestHandler):
    hits = []
    PAGES = {
        "/ok": (200, "<html><head><title>Product Manager at Acme</title></head><body><h1>Product Manager</h1><p>Apply now</p></body></html>"),
        "/closed": (200, "<html><body><h1>Product Manager</h1><div class='x'>No longer accepting\n   applications</div></body></html>"),
        "/expired": (200, "<html><body>Sorry, this <b>job has expired</b>.</body></html>"),
        "/filled": (200, "<html><body>This position has been filled.</body></html>"),
        "/script-only": (200, "<html><head><script>var i18n={closed:'No longer accepting applications'}</script></head><body>Apply now</body></html>"),
        "/wall": (200, "<html><head><title>Sign in | Board</title></head><body>Please sign in to continue</body></html>"),
        "/login": (200, "<html><head><title>Board</title></head><body>Welcome back</body></html>"),
        "/gone": (404, "not found"), "/gone410": (410, "gone"), "/forbidden": (403, "forbidden"), "/busy": (429, "slow down"), "/broken": (500, "oops"),
    }

    def do_GET(self):
        path = self.path.split("?")[0]
        Stub.hits.append((path, self.headers.get("User-Agent", "")))
        if path == "/slow":
            time.sleep(1.5)
        if path == "/to-login":
            self.send_response(302)
            self.send_header("Location", "/login?next=/job")
            self.end_headers()
            return
        status, body = self.PAGES.get(path, (200, self.PAGES["/ok"][1]))
        data = body.encode("utf-8")
        try:
            self.send_response(status)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        except OSError:
            pass                        # the client gave up (timeout test)

    def log_message(self, *a):
        pass


class TestLinks(Base):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), Stub)
        cls.server.daemon_threads = True
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        super().setUp()
        Stub.hits.clear()
        self.sleeps = []
        self.live = self.make_ctx(live=True, sleep=self.sleeps.append)

    def job(self, i, path, **kw):
        return make_job(i, kw.pop("board", "naukri"), self.today, url=self.base + path, **kw)

    def test_check_links_statuses(self):
        paths = ["/ok", "/gone", "/gone410", "/closed", "/expired", "/filled", "/forbidden", "/busy", "/broken", "/slow", "/script-only", "/wall", "/to-login"]
        jobs = [self.job(i, p) for i, p in enumerate(paths)]
        res = batch.check_links(jobs, self.live, timeout=0.4)
        got = {p: res[j["id"]] for p, j in zip(paths, jobs)}
        want = {"/ok": (True, 200), "/gone": (False, 404), "/gone410": (False, 410), "/closed": (False, 200), "/expired": (False, 200), "/filled": (False, 200),
                "/forbidden": (None, 403), "/busy": (None, 429), "/broken": (None, 500), "/slow": (None, None), "/script-only": (True, 200),
                "/wall": (None, 200), "/to-login": (None, 200)}
        for p, (ok, status) in want.items():
            with self.subTest(path=p):
                self.assertEqual(set(got[p]), {"ok", "status", "detail"})
                self.assertIs(got[p]["ok"], ok, got[p])
                self.assertEqual(got[p]["status"], status, got[p])
                self.assertTrue(got[p]["detail"])
        self.assertIn("no longer accepting applications", got["/closed"]["detail"])
        self.assertIn("no answer within", got["/slow"]["detail"])
        self.assertTrue(got["/forbidden"]["detail"].startswith("Could not check the link"))
        self.assertEqual(len(self.sleeps), len(paths) - 1, "a pause between every two requests")
        self.assertTrue(all(s >= 0.5 for s in self.sleeps), "never more than 2 requests a second")
        self.assertTrue(all("Mozilla/5.0" in ua for _, ua in Stub.hits))
        self.assertEqual([p for p, _ in Stub.hits].count("/ok"), 1)

    def test_one_get_per_link_and_other_edge_cases(self):
        a, b = self.job(1, "/ok"), self.job(2, "/ok", board="linkedin")
        local_file = make_job(3, "naukri", self.today, url=(self.tmp / schema.JOBS_FILE).as_uri())
        nothing = make_job(4, "naukri", self.today)
        nothing["url"] = ""
        refused = make_job(5, "naukri", self.today, url="http://127.0.0.1:9/job")       # nothing listens on port 9
        res = batch.check_links([a, b, local_file, nothing, refused], self.live, timeout=2)
        self.assertEqual(len(Stub.hits), 1)
        self.assertTrue(res[a["id"]]["ok"] and res[b["id"]]["ok"])
        self.assertIs(res[local_file["id"]]["ok"], False, "file:// links are never opened")
        self.assertIs(res[nothing["id"]]["ok"], False)
        self.assertIs(res[refused["id"]]["ok"], None, "an unreachable site is not proof the job is closed")

    def test_offline_runs_never_touch_the_network(self):
        jobs = [self.job(i, "/gone") for i in range(3)]
        self.assertEqual(batch.check_links(jobs, self.ctx), {})
        b = batch.build_batch(jobs, self.ctx, check=True, replace=True)
        self.assertEqual(Stub.hits, [])
        self.assertEqual(b["count"], 3)
        self.assertEqual((b["link_check"]["requested"], b["link_check"]["ran"]), (True, False))
        self.assertIn("offline", b["link_check"]["reason"])
        self.assertFalse(any(batch.LINK_NOTE in j["notes"] for j in b["jobs"]))

    def test_dead_links_are_replaced_from_the_reserve(self):
        jobs = copy.deepcopy([j for j in self.jobs if j["verdict"] == "qualified"])
        for j in jobs:
            j["url"] = f"{self.base}/ok?{j['id']}"
        plain = batch.build_batch(jobs, self.ctx, replace=True)
        picked = [j["id"] for j in plain["jobs"]]
        dead_id, walled_id = picked[0], picked[1]
        by_id = {j["id"]: j for j in jobs}
        by_id[dead_id]["url"] = self.base + "/gone"
        by_id[walled_id]["url"] = self.base + "/forbidden"
        by_id[plain["reserve"][0]]["url"] = self.base + "/closed"         # the first stand-in is dead too

        b = batch.build_batch(jobs, self.live, check=True, replace=True)
        ids = [j["id"] for j in b["jobs"]]
        self.assertEqual((b["count"], b["complete"]), (20, True))
        self.assertCaps(b)
        self.assertNotIn(dead_id, ids)
        new = set(ids) - set(picked)
        self.assertTrue(new and new <= set(plain["reserve"]), "replacements come from the reserve")
        self.assertNotIn(plain["reserve"][0], ids)
        self.assertNotIn(dead_id, b["reserve"])
        lc = b["link_check"]
        self.assertTrue(lc["ran"])
        self.assertEqual({d["id"] for d in lc["dead"]}, {dead_id, plain["reserve"][0]})
        self.assertEqual({d["status"] for d in lc["dead"]}, {404, 200})
        self.assertEqual(lc["unverified"], [walled_id])
        self.assertEqual(b["totals"]["dead_links"], 2)
        self.assertTrue(all(lc["results"][i]["ok"] is not False for i in ids), "every row in the batch was checked")
        walled = next(j for j in b["jobs"] if j["id"] == walled_id)
        self.assertEqual(walled["notes"][-1], "Link not verified")
        self.assertEqual(sum(1 for j in b["jobs"] if "Link not verified" in j["notes"]), 1)
        self.assertNotIn("Link not verified", by_id[walled_id]["notes"], "the caller's job is not modified")
        row = next(r for r in export.to_rows(b, RULES)[1:] if r[COLUMNS.index("Link")] == walled["url"])
        self.assertTrue(row[COLUMNS.index("Notes")].endswith("Link not verified"))
        self.assertEqual(len(Stub.hits), 22, "20 rows + 2 dead ones, one GET each")

    def test_dead_links_without_a_reserve_leave_an_honest_shortfall(self):
        jobs = [self.job(i, "/gone" if i < 2 else f"/ok?{i}", board=["naukri", "linkedin", "wellfound", "cutshort"][i % 4]) for i in range(6)]
        b = batch.build_batch(jobs, self.live, check=True, replace=True)
        self.assertEqual((b["count"], b["complete"]), (4, False))
        self.assertEqual(b["shortfall_reason"], "Only 4 openings are ready to send; a full batch is 20. 2 were left out because the link no longer opens.")
        self.assertIn("dropped naukri:t0", " ".join(self.logs))


# ---------------------------------------------------------------------------------------------- export
class TestExport(Base):
    def setUp(self):
        super().setUp()
        # export ages are counted on the export day (review R3 B1/X3): pin "today" to the fixtures' day
        from unittest import mock
        p = mock.patch.object(export.schema, "today_ist", lambda: self.today); p.start(); self.addCleanup(p.stop)
        self.batch = batch.build_batch(self.jobs, self.ctx, replace=True)

    def col(self, rows, name):
        return [r[COLUMNS.index(name)] for r in rows[1:]]

    def test_rows_columns_order_and_values(self):
        rows = export.to_rows(self.batch)
        self.assertEqual(rows[0], COLUMNS)
        self.assertEqual(rows[0], json.loads((ROOT / "tests" / "cases.json").read_text(encoding="utf-8"))["output_row"]["columns"])
        self.assertEqual(len(rows), 21)
        self.assertTrue(all(len(r) == 14 for r in rows))
        dates = self.col(rows, "Posted date")
        self.assertEqual(dates, sorted(dates, reverse=True))
        self.assertTrue(all(len(d) == 10 and d[4] == d[7] == "-" and d[0].isdigit() for d in dates), "plain YYYY-MM-DD, never '~'")
        by_link = {j["url"]: j for j in self.batch["jobs"]}
        role_names = {r["role"] for r in RULES["roles"]}
        labels = {b["label"] for b in RULES["boards"].values()}
        for r in rows[1:]:
            row = dict(zip(COLUMNS, r))
            j = by_link[row["Link"]]
            self.assertEqual(row["Company"], j["company_profile"]["name"])
            self.assertEqual(row["Role title"], j["title"])
            self.assertIn(row["Role family"], role_names)
            self.assertEqual(row["Role family"], j["role"])
            self.assertIn(row["Level"], ("Junior", "Mid", "Senior"))
            self.assertEqual(row["Location"], ", ".join(j["locations"]))
            self.assertEqual(row["Posted date"], j["posted_at"])
            self.assertIs(type(row["Age on sourcing day"]), int)
            self.assertEqual(row["Age on sourcing day"], (self.today - date.fromisoformat(j["posted_at"])).days)
            self.assertEqual(row["CTC"], j["ctc"]["display"])
            self.assertEqual(row["Education asked"], j["education"]["label"])
            self.assertIn(row["Headcount band"], RULES["headcount_bands"] + ["Not found"])
            self.assertIn(row["Funding stage"], RULES["funding_stages"])
            self.assertIn(row["Source board"], labels)
            self.assertEqual(row["Source board"], RULES["boards"][j["source"]]["label"])
            self.assertTrue(row["Notes"].startswith("; ".join(j["notes"])))
            self.assertEqual("approximate" in row["Notes"], j["posted_precision"] != "exact")

    def test_sorts_a_plain_list_newest_first(self):
        t = self.today
        jobs = [make_job(1, "naukri", t, age=5), make_job(2, "naukri", t, age=0), make_job(3, "naukri", t, age=3), make_job(4, "naukri", t, age=0)]
        rows = export.to_rows(jobs, RULES)
        self.assertEqual(self.col(rows, "Link"), ["https://example.com/t/2", "https://example.com/t/4", "https://example.com/t/3", "https://example.com/t/1"])
        self.assertEqual(self.col(rows, "Age on sourcing day"), [0, 0, 3, 5])
        self.assertEqual(export.to_rows([], RULES), [COLUMNS])

    def test_fallbacks_not_found_and_not_listed(self):
        j = make_job(1, "ycombinator", self.today, company="Raw Name Pvt Ltd", precision="relative")
        j["company_profile"] = {"name": "", "headcount_band": None, "funding_stage": None}
        j["ctc"] = {"listed": False, "display": ""}
        j["locations"] = ["Bengaluru", "Remote"]
        j["notes"] = ["CTC not listed", "Headcount not verified"]
        row = dict(zip(COLUMNS, export.to_rows([j], RULES)[1]))
        self.assertEqual(row["Company"], "Raw Name Pvt Ltd")
        self.assertEqual((row["CTC"], row["Headcount band"], row["Funding stage"]), ("Not listed", "Not found", "Not found"))
        self.assertEqual(row["Location"], "Bengaluru, Remote")
        self.assertEqual(row["Source board"], "Y Combinator")
        self.assertEqual(row["Posted date"], (self.today - timedelta(days=1)).isoformat())
        self.assertEqual(row["Notes"], "CTC not listed; Headcount not verified; " + export.RELATIVE_DATE_NOTE)
        j["company_profile"], j["ctc"], j["notes"] = None, None, ["Relative post date (board said '1 day ago')"]
        row = dict(zip(COLUMNS, export.to_rows([j], RULES)[1]))
        self.assertEqual((row["CTC"], row["Headcount band"], row["Funding stage"]), ("Not listed", "Not found", "Not found"))
        self.assertEqual(row["Notes"], "Relative post date (board said '1 day ago')", "an existing note about the date is not repeated")
        j["posted_at"] = "~2026-12-18"
        self.assertEqual(dict(zip(COLUMNS, export.to_rows([j], RULES)[1]))["Posted date"], "")

    def nasty(self):
        j = make_job(1, "naukri", self.today, company='=HYPERLINK("http://evil.example","Acme")', title="+Growth\tManager\r\n(Remote), \"Lead\"")
        j["notes"] = ["-2+3", "line one\nline two", "@SUM(A1)"]
        j["ctc"]["display"] = "@cmd"
        j["education"]["label"] = "  =1+1"
        j["url"] = "https://example.com/t/1?a=1,2"
        return j

    def test_formula_injection_guard(self):
        row = dict(zip(COLUMNS, export.to_rows([self.nasty()], RULES)[1]))
        self.assertEqual(row["Company"], "'=HYPERLINK(\"http://evil.example\",\"Acme\")")
        self.assertTrue(row["Role title"].startswith("'+Growth"))
        self.assertEqual(row["CTC"], "'@cmd")
        self.assertEqual(row["Education asked"], "'=1+1")
        self.assertEqual(row["Notes"], "'-2+3; line one\nline two; @SUM(A1)")
        self.assertEqual(row["Age on sourcing day"], 1)
        for text in (export.to_csv([self.nasty()], RULES), export.to_tsv([self.nasty()], RULES)):
            parsed = list(csv.reader(io.StringIO(text.lstrip("\ufeff"), newline=""), delimiter="\t" if "\t" in text.split("\n")[0] else ","))
            for cell in parsed[1]:
                self.assertFalse(cell.lstrip().startswith(("=", "+", "-", "@")), cell)

    def test_csv(self):
        text = export.to_csv(self.batch)
        self.assertTrue(text.startswith("\ufeffCompany,Role title,"))
        self.assertEqual(text.count("\r\n"), 21)
        self.assertNotIn("\n", text.replace("\r\n", ""))
        parsed = list(csv.reader(io.StringIO(text[1:], newline="")))
        self.assertEqual(parsed, [[str(v) for v in r] for r in export.to_rows(self.batch)])
        self.assertIn("₹22L - ₹30L", text)
        self.assertIn('"501-1,000"', text, "a value with a comma is quoted")
        self.assertEqual(text.encode("utf-8")[:3], b"\xef\xbb\xbf")
        nasty = export.to_csv([self.nasty()], RULES)
        back = list(csv.reader(io.StringIO(nasty[1:], newline="")))
        self.assertEqual(len(back), 2)
        self.assertEqual(back[1], [str(v) for v in export.to_rows([self.nasty()], RULES)[1]], "quotes, commas and line breaks survive a round trip")

    def test_tsv_has_no_stray_tabs_or_newlines(self):
        text = export.to_tsv(self.batch)
        self.assertFalse(text.startswith("\ufeff"))
        lines = text.split("\n")
        self.assertEqual((len(lines), lines[-1]), (22, ""))
        self.assertTrue(all(l.count("\t") == 13 for l in lines[:-1]))
        self.assertEqual(lines[0].split("\t"), COLUMNS)
        self.assertNotIn("\r", text)
        nasty = export.to_tsv([self.nasty()], RULES).split("\n")
        self.assertEqual((len(nasty), nasty[1].count("\t")), (3, 13))
        cells = dict(zip(COLUMNS, nasty[1].split("\t")))
        # a cell with a double quote is wrapped in quotes with the quotes doubled, so a Sheets / Excel paste reads it as one cell (review R3 X2)
        self.assertEqual(cells["Role title"], "\"'+Growth Manager (Remote), \"\"Lead\"\"\"")
        self.assertEqual(cells["Notes"], "'-2+3; line one line two; @SUM(A1)")

    def test_xlsx(self):
        from openpyxl import load_workbook
        path = self.tmp / "out" / "batch.xlsx"
        self.assertEqual(export.to_xlsx(self.batch, path), path)
        ws = load_workbook(path).active
        self.assertEqual(ws.max_row, 21)
        self.assertEqual(ws.max_column, 14)
        self.assertEqual([c.value for c in ws[1]], COLUMNS)
        self.assertTrue(all(c.font.bold for c in ws[1]))
        self.assertEqual(ws.freeze_panes, "A2")
        rows = export.to_rows(self.batch)
        link_col, date_col, age_col = (COLUMNS.index(n) + 1 for n in ("Link", "Posted date", "Age on sourcing day"))
        for r in range(2, 22):
            link = ws.cell(row=r, column=link_col)
            self.assertEqual(link.value, rows[r - 1][link_col - 1])
            self.assertEqual(link.hyperlink.target, link.value)
            posted = ws.cell(row=r, column=date_col)
            self.assertTrue(posted.is_date, posted.value)
            self.assertEqual(posted.value.date().isoformat(), rows[r - 1][date_col - 1])
            self.assertEqual(posted.number_format, "yyyy-mm-dd")
            self.assertIs(type(ws.cell(row=r, column=age_col).value), int)
        widths = [ws.column_dimensions[chr(64 + c)].width for c in range(1, 15)]
        self.assertTrue(all(8 <= w <= 70 for w in widths), widths)
        self.assertGreater(widths[COLUMNS.index("Notes")], widths[COLUMNS.index("Level")])

        data = export.xlsx_bytes([self.nasty()], RULES)
        ws = load_workbook(io.BytesIO(data)).active
        self.assertEqual(ws.max_row, 2)
        for cell in ws[2]:
            self.assertNotEqual(cell.data_type, "f", f"{cell.coordinate} became a formula")
        self.assertEqual(ws.cell(row=2, column=1).value, "'=HYPERLINK(\"http://evil.example\",\"Acme\")")


# ---------------------------------------------------------------------------------------------- command line
class TestCli(Base):
    def run_cli(self, *args):
        env = dict(os.environ, MESA_DATA_DIR=str(self.tmp), PYTHONIOENCODING="utf-8")
        return subprocess.run([sys.executable, "-m", "mesa.batch", *args], cwd=str(ROOT), env=env, capture_output=True, text=True, encoding="utf-8", timeout=120)

    def test_build_show_list_export_ship(self):
        today = schema.today_ist()                  # the command line uses the real sourcing day
        boards = ["linkedin", "naukri", "wellfound", "cutshort", "ycombinator"]
        jobs = [make_job(i, boards[i % 5], today, age=i % 4) for i in range(25)] + [make_job(90, "naukri", today, verdict="rejected")]
        schema.write_json(self.tmp / schema.JOBS_FILE, {"generated_at": schema.now_iso(), "today": today.isoformat(), "jobs": jobs})
        bid = f"BATCH-{today.isoformat()}"

        r = self.run_cli("build")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(f"{bid}  draft  20 of 20  complete", r.stdout)
        self.assertIn("Test Co", r.stdout)
        self.assertNotIn("Traceback", r.stderr)

        r = self.run_cli("show", bid)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("Boards:", r.stdout)

        for flag, name in (("--csv", "b.csv"), ("--tsv", "b.tsv"), ("--xlsx", "b.xlsx")):
            r = self.run_cli("export", bid, flag, str(self.tmp / "x" / name))
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn("Wrote 20 rows", r.stdout)
        raw = (self.tmp / "x" / "b.csv").read_bytes()
        self.assertTrue(raw.startswith(b"\xef\xbb\xbfCompany,"))
        self.assertFalse(raw.startswith(b"\xef\xbb\xbf\xef\xbb\xbf"))
        self.assertEqual(raw.count(b"\r\n"), 21)
        self.assertNotIn(b"\r\r\n", raw)
        self.assertEqual(len((self.tmp / "x" / "b.tsv").read_text(encoding="utf-8").strip().split("\n")), 21)
        from openpyxl import load_workbook
        self.assertEqual(load_workbook(self.tmp / "x" / "b.xlsx").active.max_row, 21)

        r = self.run_cli("ship", bid)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("is marked as sent", r.stdout)
        self.assertEqual(len(schema.read_json(self.tmp / schema.LEDGER_FILE)["openings"]), 20)

        r = self.run_cli("build")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(f"{bid}-2  draft  5 of 20  INCOMPLETE", r.stdout)
        self.assertIn("Shortfall: Only 5 openings are ready to send; a full batch is 20. 20 others were already sent", r.stdout)

        r = self.run_cli("ship", bid + "-2")
        self.assertEqual(r.returncode, 1)
        self.assertIn("not complete", r.stderr)
        self.assertNotIn("Traceback", r.stderr)
        self.assertEqual(self.run_cli("ship", bid + "-2", "--allow-incomplete").returncode, 0)

        r = self.run_cli("list")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(len(r.stdout.strip().splitlines()), 2)
        r = self.run_cli("show", "../ledger")
        self.assertEqual(r.returncode, 1)
        self.assertIn("That batch name is not valid", r.stderr)


if __name__ == "__main__":
    unittest.main(verbosity=2)
