"""Pipeline tests with stub boards: offline, temporary data and cache folders, no real lock touched."""
import os, tempfile, unittest
from datetime import timedelta
from pathlib import Path
from unittest import mock

from mesa import schema, pipeline, sources
from mesa.context import Ctx

MBA_JD = "About Acme Labs: we build payments software. About the role: you will own the roadmap with the founders. MBA from a Tier 1 institute required. 3-5 years of experience. " * 3
BACH_JD = "About Acme Labs: we build payments software. Requirements: Bachelor's degree in any discipline. 2+ years of experience in sales. You will manage accounts. " * 3


def result(key, jobs, status="ok", reason=""):
    return {"key": key, "status": status, "reason": reason, "jobs": jobs, "stats": {"searches": 1, "pages": 1, "cards": len(jobs), "logged_in": False, "seconds": 0.1}}


class PipelineCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        root = Path(self.tmp.name)
        self.ctx = Ctx(live=False, log=lambda m: None, sleep=lambda s: None)
        self.ctx.data, self.ctx.cache = root / "data", root / "cache"
        self.ctx.data.mkdir(); self.ctx.cache.mkdir()
        self.ctx._budget_file = self.ctx.cache / "budget.json"
        self.lock = mock.patch.object(pipeline, "LOCKFILE", root / "cache" / "run.lock"); self.lock.start()
        self.quiet = mock.patch.object(pipeline, "_log", lambda m: None); self.quiet.start()
        self.day = self.ctx.today
        self.details_calls = []

    def tearDown(self):
        self.lock.stop(); self.quiet.stop(); self.tmp.cleanup()

    def job(self, n, board="wellfound", title="Product Manager", company=None, days=1, jd="", complete=False, **kw):
        return schema.new_job(board, f"t{n}", f"https://example.com/{board}/{n}", title, company or f"Acme Labs {n}", locations_raw=["Bengaluru"],
                              posted_at=(self.day - timedelta(days=days)).isoformat(), posted_precision="exact", description=jd, description_complete=complete,
                              company_hints=kw.pop("company_hints", {"headcount": 40, "founded": 2021, "industry": "Software Development", "company_type": "Privately Held"}), **kw)

    def run_with(self, results, jd_by_id=None, **kw):
        jd_by_id = jd_by_id or {}

        def details(jobs, ctx):
            self.details_calls.append(sorted(j["id"] for j in jobs))
            for j in jobs:
                if j["id"] in jd_by_id:
                    j["description"], j["description_complete"] = jd_by_id[j["id"]], True
            return {}
        with mock.patch.object(sources, "run", lambda ctx, only=None: {k: v for k, v in results.items() if not only or k in only}), \
             mock.patch.object(sources, "details", details):
            return pipeline.run(self.ctx, **kw)

    def published(self):
        return {j["id"]: j for j in schema.read_json(self.ctx.data / schema.JOBS_FILE)["jobs"]}

    # ------------------------------------------------------------------
    def test_publishes_and_builds_a_draft_batch(self):
        jobs = [self.job(i, jd=MBA_JD, complete=True) for i in range(3)] + [self.job(9, title="Software Engineer")]
        h = self.run_with({"wellfound": result("wellfound", jobs)})
        pub = self.published()
        self.assertEqual(sum(j["verdict"] == "qualified" for j in pub.values()), 3)
        self.assertEqual(pub["wellfound:t9"]["verdict"], "rejected")
        self.assertEqual(h["funnel"]["rejected_by_check"]["title"], 1)
        self.assertEqual(h["batch"]["count"], 3)
        self.assertFalse(h["batch"]["complete"])
        self.assertFalse((self.ctx.cache / pipeline.CHECKPOINT).exists(), "checkpoint must be cleared after publishing")
        self.assertFalse(pipeline.LOCKFILE.exists())

    def test_education_reject_does_not_come_back_when_board_is_blocked(self):
        j = self.job(1, board="iimjobs")
        self.run_with({"iimjobs": result("iimjobs", [j])}, jd_by_id={"iimjobs:t1": BACH_JD})
        first = self.published()["iimjobs:t1"]
        self.assertEqual(first["verdict"], "rejected")
        self.assertEqual(pipeline._first_fail(first), "education")
        # next run: the board is blocked and returns nothing; the page cannot be read again
        self.details_calls.clear()
        self.run_with({"iimjobs": result("iimjobs", [], status="blocked", reason="HTTP 429")})
        again = self.published()["iimjobs:t1"]
        self.assertEqual(again["verdict"], "rejected", "a job rejected on education must stay rejected")
        self.assertEqual(self.details_calls, [], "no job page may be opened on a blocked board")

    def test_jd_is_read_once_and_reused(self):
        j = self.job(1, board="iimjobs")
        self.run_with({"iimjobs": result("iimjobs", [j])}, jd_by_id={"iimjobs:t1": MBA_JD})
        self.assertEqual(self.details_calls, [["iimjobs:t1"]])
        self.details_calls.clear()
        self.run_with({"iimjobs": result("iimjobs", [self.job(1, board="iimjobs")])})       # the listing comes back without a JD
        self.assertEqual(self.details_calls, [], "the JD on file must be reused, not fetched again")
        self.assertEqual(self.published()["iimjobs:t1"]["education"]["outcome"], "masters_required")

    def test_closed_posting_is_rejected(self):
        j = self.job(1, jd=MBA_JD, complete=True); j["closed"] = True
        self.run_with({"wellfound": result("wellfound", [j])})
        p = self.published()["wellfound:t1"]
        self.assertEqual(p["verdict"], "rejected")
        self.assertIn("no longer accepting", p["reject_reason"])

    def test_only_does_not_open_other_boards_job_pages(self):
        a, b = self.job(1, board="linkedin"), self.job(2, board="cutshort", jd=MBA_JD, complete=True)
        self.run_with({"linkedin": result("linkedin", [a]), "cutshort": result("cutshort", [b])})
        self.details_calls.clear()
        self.run_with({"linkedin": result("linkedin", [a]), "cutshort": result("cutshort", [b])}, only=["cutshort"])
        opened = [i for call in self.details_calls for i in call]
        self.assertFalse([i for i in opened if i.startswith("linkedin:")], "--only cutshort must not open LinkedIn pages")
        self.assertIn("linkedin:t1", self.published(), "the LinkedIn job is carried over, not lost")

    def test_one_malformed_posting_does_not_stop_the_run(self):
        bad = self.job(1, jd=MBA_JD, complete=True); bad["posted_at"] = "2026-13-45"
        good = self.job(2, jd=MBA_JD, complete=True)
        h = self.run_with({"wellfound": result("wellfound", [bad, good])})
        pub = self.published()
        self.assertEqual(pub["wellfound:t2"]["verdict"], "qualified")
        self.assertEqual(pub["wellfound:t1"]["verdict"], "rejected")
        self.assertTrue(h["errors"] or pub["wellfound:t1"]["reject_reason"])

    def test_same_opening_on_two_boards_is_one_qualified_row(self):
        a = self.job(1, board="wellfound", company="Acme Labs", jd=MBA_JD, complete=True)
        b = self.job(2, board="cutshort", company="Acme Labs Pvt. Ltd.", jd=MBA_JD, complete=True)
        self.run_with({"wellfound": result("wellfound", [a]), "cutshort": result("cutshort", [b])})
        v = sorted(j["verdict"] for j in self.published().values())
        self.assertEqual(v, ["qualified", "rejected"])

    def test_old_carried_jobs_drop_out(self):
        j = self.job(1, days=7, jd=MBA_JD, complete=True)
        self.run_with({"wellfound": result("wellfound", [j])})
        self.assertEqual(self.published()["wellfound:t1"]["verdict"], "qualified")
        self.ctx.today = self.day + timedelta(days=1)
        self.run_with({"wellfound": result("wellfound", [], status="blocked", reason="wall")})
        self.assertNotIn("wellfound:t1", {k for k, v in self.published().items() if v["verdict"] == "qualified"})

    def test_resume_uses_the_checkpoint(self):
        jobs = [self.job(1, jd=MBA_JD, complete=True)]
        calls = []
        with mock.patch.object(sources, "run", lambda ctx, only=None: calls.append(1) or {"wellfound": result("wellfound", jobs)}), \
             mock.patch.object(sources, "details", lambda jobs, ctx: {}), \
             mock.patch.object(pipeline, "invariants", lambda jobs, ctx: ["forced failure"]):
            with self.assertRaises(RuntimeError):
                pipeline.run(self.ctx)
        self.assertTrue((self.ctx.cache / pipeline.CHECKPOINT).exists())
        self.assertFalse((self.ctx.data / schema.JOBS_FILE).exists(), "a run that fails the gate publishes nothing")
        with mock.patch.object(sources, "run", lambda ctx, only=None: calls.append(1) or {}), mock.patch.object(sources, "details", lambda jobs, ctx: {}):
            pipeline.run(self.ctx, resume=True)
        self.assertEqual(len(calls), 1, "resume must not read the boards again")
        self.assertEqual(self.published()["wellfound:t1"]["verdict"], "qualified")

    def test_lock(self):
        pipeline.LOCKFILE.write_text("999999", encoding="utf-8")          # a pid that does not exist: lock left by a killed run
        self.run_with({"wellfound": result("wellfound", [self.job(1, jd=MBA_JD, complete=True)])})
        pipeline.LOCKFILE.write_text(str(os.getppid()), encoding="utf-8")  # a live process holds it
        with self.assertRaises(RuntimeError):
            self.run_with({"wellfound": result("wellfound", [])})
        pipeline.LOCKFILE.unlink()

    def test_missing_ledger_with_shipped_batches_stops_the_run(self):
        self.run_with({"wellfound": result("wellfound", [self.job(i, jd=MBA_JD, complete=True) for i in range(2)])})
        from mesa import batch
        b = batch.list_batches(self.ctx)[0]
        batch.ship_batch(b["batch_id"], self.ctx, allow_incomplete=True)
        (self.ctx.data / schema.LEDGER_FILE).unlink()
        with self.assertRaises(Exception):
            self.run_with({"wellfound": result("wellfound", [self.job(i, jd=MBA_JD, complete=True) for i in range(2)])})


if __name__ == "__main__":
    unittest.main(verbosity=2)
