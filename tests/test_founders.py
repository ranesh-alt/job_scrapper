"""Founders from top colleges (mesa/enrich/founders.py) and the batch preference. Offline."""
import copy, unittest
from datetime import timedelta

from mesa import schema, batch
from mesa.context import Ctx
from mesa.enrich import founders
from mesa.sources import google_search

R = schema.load_rules()


class Schools(unittest.TestCase):
    CASES = [
        ("LogIQids is an IIT-IIM alumni-led EdTech company.", ["IIT", "IIM"]),
        ("Founded in 2012 by three IIT Bombay alumni: Farooq Adam, Harsh Shah.", ["IIT Bombay"]),
        ("Founded by ex-BCG and ISB/ IIM alumni, Cashflo is backed by Elevation.", ["IIM", "ISB"]),
        ("NoBroker was founded by alumni from IIT Bombay, IIT Kanpur & IIM Ahmedabad in March 2014.", ["IIT Bombay", "IIT Kanpur", "IIM Ahmedabad"]),
        ("Synapsica was founded by alums from AIIMS Delhi, IIT - KGP & IIM - A.", ["IIT Kharagpur", "IIM Ahmedabad"]),
        ("Our co-founders studied at Stanford and the Wharton School.", ["Stanford", "Wharton"]),
        ("Our CEO is a Harvard Business School graduate.", ["Harvard"]),
        ("The founding team is from Columbia University and INSEAD.", ["Columbia", "INSEAD"]),
        # about the candidate, not the founders
        ("MBA from IIM preferred.", []),
        ("Founder's Office role: we are looking for IIT graduates.", []),
        ("The founder's office is hiring an IIM alumnus.", []),
        ("We use the MIT License for our SDK, built by founders.", []),
        ("Columbia Sportswear partnered with our founders.", []),
    ]

    def test_cases(self):
        for text, want in self.CASES:
            self.assertEqual(sorted(s for s, _ in founders.schools_in(text, R)), sorted(want), text)

    def test_founder_bio_needs_no_cue(self):
        self.assertEqual([s for s, _ in founders.schools_in("Co-founder at SigNoz. ex-Microsoft. IIT Madras alum", R, bio=True)], ["IIT Madras"])

    def test_yc_page(self):
        page = '<div data-page="{&quot;props&quot;:{&quot;company&quot;:{&quot;founders&quot;:[{&quot;full_name&quot;:&quot;A B&quot;,&quot;founder_bio&quot;:&quot;Stanford CS. ex-Google&quot;,&quot;title&quot;:&quot;CEO&quot;}]}}}"></div>'
        self.assertEqual(founders.parse_yc_founders(page)[0]["bio"], "Stanford CS. ex-Google")

    def test_run_offline_uses_text_and_never_the_network(self):
        ctx = Ctx(live=False, log=lambda m: None, sleep=lambda s: None)
        import tempfile, pathlib
        ctx.cache = pathlib.Path(tempfile.mkdtemp())
        j = schema.new_job("wellfound", "1", "https://e.com/1", "Product Manager", "NoBroker", description="")
        j["company_profile"] = {"about": "NoBroker was founded by alumni from IIT Bombay and IIM Ahmedabad."}
        k = schema.new_job("wellfound", "2", "https://e.com/2", "Product Manager", "Acme Labs")
        k["company_profile"] = {"about": "We build payments software."}
        st = founders.run([j, k], ctx)
        self.assertEqual(j["founders"]["schools"], ["IIT Bombay", "IIM Ahmedabad"])
        self.assertEqual(k["founders"]["status"], "not_checked")
        self.assertEqual(st["looked_up"], 0)
        self.assertIn("Founders from IIT Bombay, IIM Ahmedabad (company description)", j["notes"])


class BatchPreference(unittest.TestCase):
    def jobs(self, ctx):
        out = []
        for i in range(30):
            j = schema.new_job(["wellfound", "iimjobs", "linkedin", "cutshort", "ycombinator"][i % 5], f"t{i}", f"https://e.com/{i}", "Product Manager", f"Co {i}",
                               posted_at=(ctx.today - timedelta(days=i % 3)).isoformat(), posted_precision="exact")
            j.update(verdict="qualified", dedupe_key=f"co {i}|product manager", checks=[{"id": c, "status": "pass", "detail": ""} for c in schema.CHECK_IDS],
                     role_id="product_manager", level="Mid", locations=["Bengaluru"])
            j["founders"] = {"status": "found" if i >= 25 else "none_found", "schools": ["IIT Delhi"] if i >= 25 else []}
            out.append(j)
        return out

    def ctx(self, mode):
        import tempfile, pathlib
        rules = copy.deepcopy(R); rules["founders"]["mode"] = mode
        c = Ctx(rules=rules, live=False, log=lambda m: None)
        c.data = pathlib.Path(tempfile.mkdtemp()); c.cache = c.data
        return c

    def test_prefer_puts_top_founders_in_first(self):
        c = self.ctx("prefer")
        b = batch.build_batch(self.jobs(c), c, replace=True)
        self.assertEqual(sum(1 for j in b["jobs"] if j["founders"]["status"] == "found"), 5, "all 5 top-founder startups are picked")
        self.assertEqual(len(b["jobs"]), 20, "others still fill the batch")

    def test_require_keeps_only_top_founders(self):
        c = self.ctx("require")
        b = batch.build_batch(self.jobs(c), c, replace=True)
        self.assertTrue(all(j["founders"]["status"] == "found" for j in b["jobs"]))
        self.assertLessEqual(len(b["jobs"]), 5)


class GoogleSearch(unittest.TestCase):
    def test_queries_cover_roles_sites_and_places(self):
        qs = google_search.queries(R)
        self.assertTrue(qs)
        joined = " ".join(qs)
        for t in ("Founder's Office", "Chief of Staff", "Product Manager", "Growth Manager", "Key Account Manager"):
            self.assertIn(t, joined)
        for q in qs:
            self.assertIn("site:jobs.lever.co", q)
            self.assertIn("Bengaluru", q)
            self.assertNotIn("Chennai", q); self.assertNotIn("Kolkata", q); self.assertNotIn("Ahmedabad", q)

    def test_ats_board(self):
        self.assertEqual(google_search.ats_board("https://jobs.lever.co/acme/123-abc"), ("lever", "acme"))
        self.assertEqual(google_search.ats_board("https://job-boards.greenhouse.io/acme/jobs/456"), ("greenhouse", "acme"))
        self.assertEqual(google_search.ats_board("https://jobs.ashbyhq.com/Acme%20Labs/789"), ("ashby", "Acme Labs"))
        self.assertIsNone(google_search.ats_board("https://acme.keka.com/careers/jobdetails/1"))

    def test_job_from_jobposting_needs_a_date(self):
        ld = {"@type": "JobPosting", "title": "Founder's Office Associate", "hiringOrganization": {"name": "Acme"}, "datePosted": "2026-12-18",
              "jobLocation": {"address": {"addressLocality": "Bengaluru", "addressCountry": "IN"}}, "description": "<p>About the role</p>"}
        j = google_search.job_from_ld(ld, "https://acme.keka.com/careers/jobdetails/1")
        self.assertEqual((j["posted_at"], j["posted_precision"], j["locations_raw"]), ("2026-12-18", "exact", ["Bengaluru, IN"]))
        ld.pop("datePosted")
        self.assertIsNone(google_search.job_from_ld(ld, "https://x"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
