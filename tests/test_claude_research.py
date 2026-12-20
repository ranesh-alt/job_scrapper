"""Claude company research (mesa/enrich/claude_research.py): how an answer becomes profile fields and founders. Offline."""
import unittest

from mesa import schema
from mesa.enrich import claude_research as cr

R = schema.load_rules()
CUBE = {"identified": True, "identity_note": "cubehq.ai, Bengaluru postings", "about": "Cube is an AI-powered marketing startup for local businesses.",
        "sector": "Marketing technology", "product": "AI marketing platform", "website": "https://cubehq.ai", "founded_year": 2022,
        "headquarters": "Bengaluru", "employees": "51-200", "employees_source": "Crunchbase", "is_public_listed_company": False,
        "funding_stage": "Series A", "total_raised_usd": 12000000, "latest_round": {"stage": "Series A", "amount": "$10M", "date": "2025-03", "lead_investors": ["Peak XV"]},
        "investors": ["Peak XV", "Graph Ventures"], "founders": [{"name": "Suhail Abidi", "role": "CEO", "colleges": ["Stanford Graduate School of Business", "IIT Kanpur"]},
                                                                {"name": "A R", "role": "Founder", "colleges": ["Delhi University"]}],
        "sources": ["https://cubehq.ai/about/", "https://tracxn.com/d/companies/cube"]}


class ToProfile(unittest.TestCase):
    def test_fields(self):
        p = cr.to_profile(CUBE, R)
        self.assertEqual((p["website"], p["founded"], p["headcount_band"], p["funding_stage"], p["raised_usd"]), ("https://cubehq.ai", 2022, "51-200", "Series A", 12000000))
        self.assertEqual(p["latest_round"], "Series A ($10M)")
        self.assertEqual(p["funding_url"], "https://tracxn.com/d/companies/cube", "a funding site is preferred as the funding source")
        self.assertIn("Peak XV", p["investors"])

    def test_unidentified_or_unsourced_is_ignored(self):
        self.assertEqual(cr.to_profile(dict(CUBE, identified=False), R), {})
        self.assertEqual(cr.to_profile(dict(CUBE, sources=[]), R), {})

    def test_public_company(self):
        self.assertEqual(cr.to_profile(dict(CUBE, is_public_listed_company=True), R)["funding_stage"], "Public")

    def test_previous_experience_is_merged_and_shown(self):
        rec = {"identified": True, "founders": [{"name": "Suhail Abidi", "role": "CEO", "colleges": ["IIT Kanpur"]}], "sources": ["https://a.com"]}
        n = cr.merge_founders(rec, {"founders": [{"name": "suhail  abidi", "previous": "ex-McKinsey", "colleges": ["Stanford GSB"]},
                                                 {"name": "New Person", "role": "CTO", "colleges": [], "previous": "ex-Google"}], "sources": ["https://b.com"]})
        self.assertEqual(n, 2)
        self.assertEqual(rec["founders"][0]["previous"], "ex-McKinsey")
        self.assertEqual(rec["founders"][0]["colleges"], ["IIT Kanpur", "Stanford GSB"])
        fl = cr.to_profile(dict(rec, about="x"), R)["founders_list"]
        self.assertEqual([f["previous"] for f in fl], ["ex-McKinsey", "ex-Google"])
        self.assertEqual(cr._first_json('Here: {"a": 1} and {"b": 2}'), {"a": 1})

    def test_founders_only_top_colleges(self):
        f = cr.founders_from(CUBE, R)
        self.assertEqual((f["status"], f["schools"]), ("found", ["Stanford", "IIT Kanpur"]))
        g = cr.founders_from(dict(CUBE, founders=[{"name": "A R", "colleges": ["Delhi University"]}]), R)
        self.assertEqual(g["status"], "none_found")


if __name__ == "__main__":
    unittest.main(verbosity=2)
