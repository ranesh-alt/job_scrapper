"""Web-search company details (mesa/enrich/websearch.py) and the search provider switch. Offline."""
import unittest
from unittest import mock

from mesa import schema
from mesa.context import Ctx
from mesa.enrich import websearch
from mesa.sources import search_api

R = schema.load_rules()

SERPER = {
    "provider": "serper",
    "knowledge": {"title": "Cashflo", "type": "Financial technology company", "website": "https://www.cashflo.io/",
                  "description": "Cashflo is a working-capital platform for Indian businesses. It connects buyers, suppliers and lenders.",
                  "attributes": {"Founded": "2016", "Headquarters": "Mumbai", "Founders": "Sriram Natarajan, Kiran Rao"}},
    "organic": [
        {"title": "Cashflo | LinkedIn", "link": "https://in.linkedin.com/company/cashflo", "snippet": "Cashflo | 25,000 followers on LinkedIn. Financial Services. 51-200 employees."},
        {"title": "Cashflo raises $10 Mn in Series B led by ...", "link": "https://inc42.com/buzz/cashflo-raises", "snippet": "Cashflo has raised $10 Mn in its Series B funding round; it raised a Series A in 2020."},
        {"title": "Other Co raises Series D", "link": "https://inc42.com/x", "snippet": "Some other company raised a Series D."},
    ],
}


class Extract(unittest.TestCase):
    def test_knowledge_panel_and_snippets(self):
        got = websearch.extract(SERPER, "Cashflo", R)
        self.assertEqual(got["website"], "https://www.cashflo.io/")
        self.assertEqual(got["founded"], 2016)
        self.assertEqual(got["headcount_band"], "51-200")
        self.assertEqual(got["funding_stage"], "Series B", "the highest stage named in a snippet about this company")
        self.assertTrue(got["about"].startswith("Cashflo is a working-capital platform"))

    def test_other_company_snippets_are_ignored(self):
        res = {"knowledge": None, "organic": [{"title": "Acme raises Series D", "link": "https://inc42.com/a", "snippet": "Acme raised a Series D."}]}
        self.assertEqual(websearch.extract(res, "Cashflo", R), {})

    def test_fills_only_gaps_and_rechecks_company(self):
        ctx = Ctx(live=True, log=lambda m: None, sleep=lambda s: None)
        import tempfile, pathlib
        ctx.cache = pathlib.Path(tempfile.mkdtemp()); ctx._budget_file = ctx.cache / "b.json"
        j = schema.new_job("wellfound", "1", "https://e.com/1", "Product Manager", "Cashflo")
        j["company_profile"] = {"name": "Cashflo", "about": "Our own words.", "website": None}
        schema.check(j, "company", "unknown", "Headcount not verified")
        with mock.patch.object(search_api, "search", lambda q, ctx, **k: SERPER), mock.patch.object(websearch, "homepage_about", lambda u, c: None):
            st = websearch.run([j], ctx)
        p = j["company_profile"]
        self.assertEqual(p["about"], "Our own words.", "never overwrites")
        self.assertEqual((p["website"], p["headcount_band"], p["funding_stage"]), ("https://www.cashflo.io/", "51-200", "Series B"))
        self.assertEqual(schema.status_of(j, "company"), "pass")
        self.assertEqual(st["company_check_changed"], 1)


class Provider(unittest.TestCase):
    def test_no_engine_id_is_reported(self):
        with mock.patch.object(search_api, "_env", lambda n: "x" if n == "GOOGLE_CSE_KEY" else None):
            self.assertEqual(search_api.provider()[0], None)
            self.assertIn("search engine ID", search_api.provider()[1])
        with mock.patch.object(search_api, "_env", lambda n: "x" if n == "SERPER_API_KEY" else None):
            self.assertEqual(search_api.provider()[0], "serper")

    def test_offline_never_searches(self):
        with self.assertRaises(Exception):
            search_api.search("x", Ctx(live=False, log=lambda m: None))


if __name__ == "__main__":
    unittest.main(verbosity=2)
