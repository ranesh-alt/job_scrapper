"""Tests for mesa/rules.py. Offline, stdlib only:  PYTHONIOENCODING=utf-8 python -m unittest tests.test_rules -v

Golden cases come from tests/cases.json (sections titles, title_review, business_analyst, locations, ctc, age, dedupe);
the rest are extra edge cases owned by agent A.
"""
import copy
import json
import unittest
from datetime import date, timedelta
from pathlib import Path

from mesa import rules as R
from mesa import schema
from mesa.context import Ctx

CASES = json.loads((Path(__file__).parent / "cases.json").read_text(encoding="utf-8"))
RULES = schema.load_rules()
TODAY = date(2026, 12, 19)


def ctx(rules=None):
    return Ctx(rules=rules or RULES, today=TODAY, log=lambda *a, **k: None, live=False)


def days_ago(n):
    return None if n is None else (TODAY - timedelta(days=n)).isoformat()


def job(title="Product Manager", company="Acme Labs", **kw):
    kw.setdefault("locations_raw", ["Bengaluru"])
    kw.setdefault("posted_at", days_ago(2))
    kw.setdefault("posted_precision", "exact")
    return schema.new_job("linkedin", "1", "https://example.com/job/1", title, company, **kw)


def whys(case):
    """'no_match_or_exclude' -> {'no_match', 'exclude'}."""
    return set(case["why"].split("_or_"))


# ------------------------------------------------------------------------------------------------ golden cases
class GoldenTitles(unittest.TestCase):
    def test_titles(self):
        self.assertGreater(len(CASES["titles"]), 80)
        for c in CASES["titles"]:
            with self.subTest(title=c["t"]):
                m = R.match_title(c["t"], RULES)
                if c["role"] is None and "role_any" not in c:
                    self.assertEqual(m["status"], "fail", m)
                    self.assertIsNone(m["role_id"])
                    self.assertIn(m["why"], whys(c), m)
                    self.assertTrue(m["detail"])
                else:
                    self.assertEqual(m["status"], "pass", m)
                    self.assertIn(m["role_id"], c.get("role_any") or [c["role"]], m)
                    self.assertIsNone(m["why"])
                    role = next(r for r in RULES["roles"] if r["id"] == m["role_id"])
                    self.assertEqual((m["role"], m["family"], m["n"]), (role["role"], role["family"], role["n"]))
                    if "level" in c:
                        self.assertEqual(R.level_of(c["t"], None, m["role_id"], RULES), c["level"])

    def test_title_review(self):
        for c in CASES["title_review"]:
            with self.subTest(title=c["t"]):
                m = R.match_title(c["t"], RULES)
                self.assertIn(m["status"], c.get("status_any") or [c["status"]], m)
                self.assertIn(m["role_id"], c.get("role_any") or [c["role"]], m)
                self.assertEqual(bool(m["review_flags"]), m["status"] == "review")

    def test_business_analyst(self):
        for c in CASES["business_analyst"]:
            with self.subTest(jd=c["jd"][:40]):
                j = job(c["t"], description=c["jd"], description_complete=bool(c["jd"]))
                R.apply_cheap_checks(j, ctx())
                self.assertEqual(schema.status_of(j, "title"), "review", "before the JD is read a Business Analyst is always for review")
                R.recheck_with_jd(j, ctx())
                self.assertIn(schema.status_of(j, "title"), c.get("status_any") or [c["status"]], j["checks"])
                if c.get("role"):
                    self.assertIn(j["role_id"], c.get("role_any") or [c["role"]])
                R.finalize(j)
                expect = {"pass": "qualified", "fail": "rejected", "review": "review"}[schema.status_of(j, "title")]
                self.assertEqual(j["verdict"], expect)


class GoldenLocations(unittest.TestCase):
    def test_locations(self):
        self.assertGreater(len(CASES["locations"]), 25)
        for c in CASES["locations"]:
            with self.subTest(raw=c["raw"]):
                r = R.locate(c["raw"], RULES)
                self.assertIn(r["status"], c.get("status_any") or [c["status"]], r)
                if "locations" in c:
                    self.assertEqual(r["locations"], c["locations"], r)
                if r["status"] != "pass":
                    self.assertEqual(r["locations"], [])
                if "work_mode" in c:
                    self.assertEqual(r["work_mode"], c["work_mode"])
                self.assertIn(r["work_mode"], ("Remote", "Hybrid", "On-site", "Not stated"))
                self.assertTrue(r["detail"])


class GoldenCtc(unittest.TestCase):
    def test_ctc(self):
        self.assertGreater(len(CASES["ctc"]), 15)
        for c in CASES["ctc"]:
            with self.subTest(text=c["text"], band=c.get("hidden_band")):
                p = R.parse_ctc(c["text"], RULES, c.get("hidden_band"))
                status, detail = R.ctc_check(p, RULES)
                self.assertIn(status, c.get("status_any") or [c["status"]], (p, detail))
                if "min" in c:
                    self.assertAlmostEqual(p["min_lpa"], c["min"], places=6, msg=str(p))
                if "max" in c:
                    self.assertAlmostEqual(p["max_lpa"], c["max"], places=6, msg=str(p))
                if "display" in c:
                    self.assertEqual(p["display"], c["display"])
                if c.get("display") == "Not listed":
                    self.assertEqual((p["listed"], p["min_lpa"], p["max_lpa"]), (False, None, None))
                # the same through the pipeline
                j = job(ctc_text=c["text"], ctc_hidden_band=c.get("hidden_band"))
                R.apply_cheap_checks(j, ctx())
                self.assertEqual(schema.status_of(j, "ctc"), status)


class GoldenAge(unittest.TestCase):
    def test_age(self):
        for c in CASES["age"]:
            with self.subTest(case={k: v for k, v in c.items() if not k.startswith("_")}):
                j = job(posted_at=days_ago(c["posted_days_ago"]), is_repost=c.get("is_repost"),
                        original_posted_at=days_ago(c.get("original_days_ago")))
                R.apply_cheap_checks(j, ctx())
                self.assertIn(schema.status_of(j, "age"), c.get("status_any") or [c["status"]], j["checks"])
                self.assertEqual(j["age_days"], c["posted_days_ago"])
                R.finalize(j)
                if "note" in c:
                    self.assertTrue(any(c["note"].lower() in n.lower() for n in j["notes"]), j["notes"])
                if c["status"] == "fail":
                    self.assertEqual(j["verdict"], "rejected")
                    self.assertEqual([x["id"] for x in j["checks"]], ["title", "age"], "checks stop at the first fail")


class GoldenDedupe(unittest.TestCase):
    def test_dedupe(self):
        for c in CASES["dedupe"]:
            with self.subTest(a=c["a"], b=c["b"]):
                self.assertEqual(R.dedupe_key(*c["a"]) == R.dedupe_key(*c["b"]), c["same"], (R.dedupe_key(*c["a"]), R.dedupe_key(*c["b"])))


# ------------------------------------------------------------------------------------------------ extra title cases
# (title, expected role id or None, expected status, expected why)
EXTRA_TITLES = [
    # founder's office / chief of staff / EIR
    ("Founder’s Office – Strategy & Growth", "founders_office", "pass", None),
    ("Founders' Office Associate", "founders_office", "pass", None),
    ("FOUNDER'S OFFICE (GTM)", "founders_office", "pass", None),
    ("Manager, CEO's Office", "founders_office", "pass", None),
    ("Analyst - Founder's Office", "founders_office", "pass", None),
    ("Founder's Office Intern", None, "fail", "exclude"),
    ("Chief-of-Staff", "chief_of_staff", "pass", None),
    ("Chief of Staff to the CEO", "chief_of_staff", "pass", None),
    ("Chief Of Staff - Founder's Office", "founders_office", "pass", None),
    ("COS to Founder", "chief_of_staff", "pass", None),
    ("Chief of Staff, CTO Office", None, "fail", "above_range"),
    ("Chief Business Officer", None, "fail", "above_range"),
    ("Entrepreneur-in-Residence (EIR)", "eir", "pass", None),
    ("Entrepreneur In Residence - D2C", "eir", "pass", None),
    # strategy
    ("Strategy & Operations Manager", "strategy", "pass", None),
    ("Senior Manager - Strategy", "strategy", "pass", None),
    ("Manager, Strategy & Planning", "strategy", "pass", None),
    ("Biz Ops Lead", "strategy", "pass", None),
    ("Lead - Strategic Initiatives", "strategy", "pass", None),
    ("Corporate Strategy & M&A Associate", "strategy", "pass", None),
    ("VP - Strategy", None, "fail", "above_range"),
    ("Associate Director - Business Strategy", None, "fail", "above_range"),
    ("Strategy Intern", None, "fail", "exclude"),
    # program / operations / revenue
    ("Sr. Program Manager", "program_manager", "pass", None),
    ("Program Manager II", "program_manager", "pass", None),
    ("Technical Programme Manager", None, "fail", "exclude"),
    ("Programmatic Manager", None, "fail", "no_match"),
    ("Regional Operations Manager - North", "operations_manager", "pass", None),
    ("City Head - Hyderabad", "operations_manager", "pass", None),
    ("Category Manager - Electronics", "operations_manager", "pass", None),
    ("Assistant Manager - Operations", "operations_manager", "pass", None),
    ("Senior Manager, Operations", "operations_manager", "pass", None),
    ("Restaurant Operations Manager", "operations_manager", "review", None),
    ("Dark Stores Operations Manager", "operations_manager", "review", None),
    ("Fleet Program Manager", "program_manager", "review", None),
    ("Payroll Operations Manager", "operations_manager", "review", None),
    ("Finance Operations Manager", None, "fail", "exclude"),
    ("Operations Executive", None, "fail", "no_match"),
    ("Rev Ops Lead", "revenue", "pass", None),
    ("Head - Operations Manager", None, "fail", "above_range"),
    ("Revenue Operations Analyst", "revenue", "pass", None),
    ("Head of Revenue Operations", None, "fail", "above_range"),
    # product
    ("Product Manager II - Payments", "product_manager", "pass", None),
    ("Sr Product Manager (Growth)", "product_manager", "pass", None),
    ("Product Manager - Growth", "product_manager", "pass", None),
    ("Product Manager, Strategy", "product_manager", "pass", None),
    ("Product Lead - Lending", "product_manager", "pass", None),
    ("APM - Consumer", "product_manager", "pass", None),
    ("AI Product Manager", "product_manager", "pass", None),
    ("Staff Product Manager", "product_manager", "review", None),
    ("Principal Product Manager - Platform", "product_manager", "review", None),
    ("Product Manager - UX", None, "fail", "exclude"),
    ("Product Manager (Technical)", None, "fail", "exclude"),
    ("Product Analyst", None, "fail", "no_match"),
    ("Product Operations Manager", "operations_manager", "pass", None),
    ("Director, Product Management", None, "fail", "above_range"),
    ("VP of Product", None, "fail", "above_range"),
    ("Chief Product Officer", None, "fail", "above_range"),
    ("CPO", None, "fail", "above_range"),
    ("V.P. Product", None, "fail", "above_range"),
    ("Sr.Finance Executive", None, "fail", "exclude"),
    ("Sr.Product Manager", "product_manager", "pass", None),
    # growth and marketing
    ("Head of Marketing", "growth_marketing", "pass", None),
    ("Head of Growth & Partnerships", "growth_marketing", "pass", None),
    ("Performance Marketing Lead", "growth_marketing", "pass", None),
    ("Senior Brand Manager - D2C", "growth_marketing", "pass", None),
    ("Manager - Growth", "growth_marketing", "pass", None),
    ("Digital Marketing Manager", "growth_marketing", "pass", None),
    ("Marketing Manager Intern", None, "fail", "exclude"),
    ("Marketing Executive", None, "fail", "no_match"),
    ("Marketing Designer", None, "fail", "exclude"),
    ("Growth Hacker", None, "fail", "no_match"),
    ("Vice President - Marketing", None, "fail", "above_range"),
    ("CMO", None, "fail", "above_range"),
    # BD and partnerships
    ("Strategic Alliances Manager", "bd_partnerships", "pass", None),
    ("Manager - Business Development", "bd_partnerships", "pass", None),
    ("Partnership Manager - Fintech", "bd_partnerships", "pass", None),
    ("Regional Sales Manager", "bd_partnerships", "pass", None),
    ("Area Sales Manager - Field Sales", None, "fail", "exclude"),
    ("Key Accounts Manager - Finance", None, "fail", "exclude"),
    ("Strategic Accounts Manager - Enterprise Sales Manager", "bd_partnerships", "pass", None),
    ("Accounts Executive", None, "fail", "exclude"),
    ("Head of Partnerships Manager", None, "fail", "above_range"),
    ("Inside Sales Lead", None, "fail", "exclude"),
    ("Sales Development Representative", None, "fail", "no_match"),
    # whole-word traps
    ("Cosmetics Brand Manager", "growth_marketing", "pass", None),
    ("Costing Manager", None, "fail", "no_match"),
    ("Internal Communications Marketing Manager", "growth_marketing", "pass", None),
    ("Interns - Growth Manager", None, "fail", "exclude"),
    ("Developers Relations Program Manager", None, "fail", "exclude"),
    ("HRBP", None, "fail", "no_match"),
    ("Chronic Care Program Manager", "program_manager", "pass", None),
    ("Hiring Program Managers - Bangalore", "program_manager", "pass", None),
    ("Sales Manager - Head Office", "bd_partnerships", "pass", None),
    ("Guide - River Rafting", None, "fail", "no_match"),
    ("Vpn Support Specialist", None, "fail", "no_match"),
    ("Supervisor", None, "fail", "no_match"),
    ("Business Analyst Intern", None, "fail", "exclude"),
    ("Senior Business Analyst", "strategy", "review", None),
    ("", None, "fail", "no_match"),
]


class ExtraTitles(unittest.TestCase):
    def test_extra_titles(self):
        self.assertGreaterEqual(len(EXTRA_TITLES), 40)
        for title, role, status, why in EXTRA_TITLES:
            with self.subTest(title=title):
                m = R.match_title(title, RULES)
                self.assertEqual((m["role_id"], m["status"], m["why"]), (role, status, why), m["detail"])
                self.assertTrue(m["detail"])

    def test_result_shape(self):
        m = R.match_title("Senior Product Manager", RULES)
        self.assertEqual(set(m), {"status", "role_id", "role", "family", "n", "phrase", "why", "detail", "review_flags"})
        self.assertEqual((m["role"], m["family"], m["n"], m["phrase"]), ("Product Manager", "Product", 8, "Senior Product Manager"))

    def test_longest_phrase_then_lower_row(self):
        self.assertEqual(R.match_title("Business Operations Manager", RULES)["phrase"], "Business Operations Manager")
        self.assertEqual(R.match_title("Product Marketing Manager", RULES)["phrase"], "Product Marketing Manager")
        rules = copy.deepcopy(RULES)
        rules["roles"][9]["titles"].append("Growth Manager")          # same phrase in rows 9 and 10: the lower row wins
        self.assertEqual(R.match_title("Growth Manager", rules)["role_id"], "growth_marketing")

    def test_extra_titles_switch(self):
        self.assertEqual(R.match_title("Product Lead", RULES)["role_id"], "product_manager")
        strict = copy.deepcopy(RULES)
        strict["use_extra_titles"] = False
        self.assertEqual(R.match_title("Product Lead", strict)["why"], "no_match")
        self.assertEqual(R.match_title("Founders Office", strict)["role_id"], "founders_office")

    def test_rule_values_come_from_rules(self):
        rules = copy.deepcopy(RULES)
        rules["exclude_title_terms"].append("Crypto")
        rules["seniority"]["head_of_allowed_role_ids"].append("strategy")
        rules["quality_guards"]["frontline_ops_terms"].append("mall")
        self.assertEqual(R.match_title("Crypto Product Manager", rules)["why"], "exclude")
        self.assertEqual(R.match_title("Head of Strategy and Operations", rules)["status"], "pass")
        self.assertEqual(R.match_title("Mall Operations Manager", rules)["status"], "review")
        self.assertEqual(R.match_title("Mall Operations Manager", RULES)["status"], "pass")

    def test_details_are_plain_sentences(self):
        self.assertIn("Intern", R.match_title("Growth Manager Intern", RULES)["detail"])
        self.assertIn("Director", R.match_title("Director of Product", RULES)["detail"])
        self.assertIn("Growth and Marketing", R.match_title("Head of Strategy and Operations", RULES)["detail"])
        self.assertIn("hotel", R.match_title("Hotel Operations Manager", RULES)["detail"])


class Levels(unittest.TestCase):
    def test_order_title_then_years_then_default(self):
        f = lambda t, y, r: R.level_of(t, y, r, RULES)
        self.assertEqual(f("Associate Product Manager", 8, "product_manager"), "Junior")      # title beats years
        self.assertEqual(f("Senior Product Manager", 1, "product_manager"), "Senior")
        self.assertEqual(f("Product Manager", 0, "product_manager"), "Junior")
        self.assertEqual(f("Product Manager", 2, "product_manager"), "Junior")
        self.assertEqual(f("Product Manager", 3, "product_manager"), "Mid")
        self.assertEqual(f("Product Manager", 5, "product_manager"), "Mid")
        self.assertEqual(f("Product Manager", 6, "product_manager"), "Senior")
        self.assertEqual(f("Product Manager", None, "product_manager"), "Mid")                 # role default
        self.assertEqual(f("Chief of Staff", None, "chief_of_staff"), "Senior")
        self.assertEqual(f("Chief of Staff", 2, "chief_of_staff"), "Junior")
        self.assertEqual(f("Sr. Program Manager", None, "program_manager"), "Senior")
        self.assertEqual(f("Assistant Manager - Operations", None, "operations_manager"), "Junior")
        self.assertEqual(f("Senior Associate - Strategy", None, "strategy"), "Mid")


class Years(unittest.TestCase):
    def test_parse_years(self):
        for text, want in [("3+ yrs", 3), ("1-5 Yrs", 1), ("0-2", 0), ("2-5", 2), ("0 - 0 years", 0), ("15-20 Yrs", 15), ("5 - 100 years", 5), ("0.6 - 1.5 years", 0), ("4 to 6 years", 4),
                           ("Fresher", 0), ("", None), (None, None), ("Not mentioned", None), ("8+", 8),
                           ("MBA from a Tier 1 institute required. 3-5 years of experience.", 3),
                           ("Bachelor's degree in any discipline. 2+ years in sales experience preferred.", 2),
                           ("We were founded 8 years ago and have grown 10x in the last 3 years. Join our rocket ship today and build with us.", None),
                           ("Minimum 4 years of relevant work experience in consulting or a startup.", 4),
                           ("You are 25 years old at heart. You bring 6+ years of experience in B2B SaaS.", 6)]:
            with self.subTest(text=text):
                self.assertEqual(R.parse_years(text), want)


class CtcExtra(unittest.TestCase):
    def test_v1_pay_golden(self):
        """benchmark.PAY_GOLDEN from v1, unchanged."""
        golden = {"Compensation: 25-40 LPA + equity + bonus": (25.0, 40.0), "CTC 20-28 lakhs per annum": (20.0, 28.0), "₹18L – ₹30L": (18.0, 30.0),
                  "₹400K - ₹600K INR": (4.0, 6.0), "Backed by ₹21M in pre-seed funding from StartupTN": (None, None)}
        for text, want in golden.items():
            with self.subTest(text=text):
                p = R.parse_ctc(text, RULES)
                self.assertEqual((p["min_lpa"], p["max_lpa"]), want)

    def test_parsing(self):
        for text, lo, hi in [("₹25L - ₹30 L", 25, 30), ("25-40 LPA", 25, 40), ("INR 18,00,000 - 24,00,000 per annum", 18, 24), ("Rs. 22 - 30 Lacs P.A.", 22, 30),
                             ("₹90L - ₹1.2Cr", 90, 120), ("₹50,000 - ₹80,000 per month", 6, 9.6), ("$120,000 - $150,000", 102, 127.5),
                             ("20 LPA + 10% bonus", 20, 20), ("30 LPA+", 30, None), ("₹25L+ (Naukri salary band, figure hidden)", 25, None),
                             ("Up to ₹35 LPA", None, 35), ("₹0L - ₹50L", None, 50), ("₹0.5L - ₹4L", None, 4), ("Minimum 22 LPA", 22, None), ("22 lakhs fixed", 22, 22)]:
            with self.subTest(text=text):
                p = R.parse_ctc(text, RULES)
                self.assertTrue(p["listed"], p)
                self.assertEqual(p["display"], text)
                for got, want in ((p["min_lpa"], lo), (p["max_lpa"], hi)):
                    if want is None:
                        self.assertIsNone(got, p)
                    else:
                        self.assertAlmostEqual(got, want, places=6, msg=str(p))

    def test_junk_is_not_listed(self):
        for text in ["₹20 - ₹25 / mo", "As per industry standards", "Best in industry", "20-28", "5 days working", "€60k - €80k", "0.5% - 1.0% equity",
                     "We raised ₹40 Cr - ₹50 Cr in Series A", "N/A", "-", "£50,000", "Negotiable"]:
            with self.subTest(text=text):
                p = R.parse_ctc(text, RULES)
                self.assertEqual(p, {"listed": False, "min_lpa": None, "max_lpa": None, "display": "Not listed"})
                self.assertEqual(R.ctc_check(p, RULES)[0], "pass")

    def test_floor_and_rate_come_from_rules(self):
        rules = copy.deepcopy(RULES)
        rules["ctc"]["min_lpa"] = 30
        rules["ctc"]["usd_inr"] = 100
        self.assertEqual(R.ctc_check(R.parse_ctc("₹15L - ₹25 L", rules), rules)[0], "fail")
        self.assertEqual(R.parse_ctc("$15k – $30k", rules)["max_lpa"], 30)
        self.assertEqual(R.ctc_check(R.parse_ctc("$15k – $30k", rules), rules)[0], "pass")

    def test_details_name_the_value(self):
        self.assertEqual(R.ctc_check(R.parse_ctc("8-14 LPA", RULES), RULES), ("fail", "Listed CTC tops out at 14 LPA (floor is 20)"))
        self.assertEqual(R.ctc_check(R.parse_ctc("19.5 LPA", RULES), RULES), ("fail", "Listed CTC tops out at 19.5 LPA (floor is 20)"))
        self.assertEqual(R.ctc_check(R.parse_ctc("", RULES), RULES), ("pass", "CTC is not listed on the post"))
        self.assertIn("25 to 35 LPA", R.ctc_check(R.parse_ctc("₹25L - ₹35L", RULES), RULES)[1])

    def test_hidden_band_only_when_text_has_no_figure(self):
        self.assertEqual(R.parse_ctc("₹30L - ₹40L", RULES, "25L+")["display"], "₹30L - ₹40L")
        self.assertEqual(R.parse_ctc("Not disclosed", RULES, "25L+")["min_lpa"], 25)

    def test_find_in_jd(self):
        jd = ("About us: we raised ₹40 Cr - ₹50 Cr last year. You will own a marketing budget of 10-15 lakhs a month and a team of 4. "
              "Compensation: 25-40 LPA + equity. Location: Bengaluru.")
        self.assertEqual(R.find_ctc_in_text(jd), "25-40 LPA")
        self.assertEqual(R.find_ctc_in_text("Manage a portfolio of ₹10L - ₹15L accounts and hit quarterly numbers for the region."), "")
        self.assertEqual(R.find_ctc_in_text("The CTC for this role is up to 18 LPA depending on experience."), "up to 18 LPA")
        self.assertEqual(R.find_ctc_in_text("We are a team of 20-28 people."), "")


class LocationsExtra(unittest.TestCase):
    def test_more_locations(self):
        for raw, status, locs in [
            (["Bengaluru/Bangalore"], "pass", ["Bengaluru"]), (["Gurgaon/Gurugram"], "pass", ["Delhi NCR"]), (["Delhi / NCR"], "pass", ["Delhi NCR"]),
            (["Mumbai (All Areas)"], "pass", ["Mumbai"]), (["Pimpri-Chinchwad, Maharashtra"], "pass", ["Pune"]), (["Thane"], "pass", ["Mumbai"]),
            (["Bengaluru, Mumbai, Pune"], "pass", ["Bengaluru", "Mumbai", "Pune"]), (["Chennai, Bengaluru"], "pass", ["Bengaluru"]),
            (["Indore", "Hyderabad", "Jaipur"], "pass", ["Hyderabad"]), (["Bengaluru", "Remote"], "pass", ["Bengaluru", "Remote"]),
            (["India", "Miami", "United States", "Amsterdam", "Berlin", "Delhi NCR", "Mumbai", "Remote"], "pass", ["Delhi NCR", "Mumbai", "Remote"]),
            (["Work from home"], "pass", ["Remote"]), (["Anywhere in India"], "pass", ["Remote"]), (["Pan India"], "pass", ["Remote"]),
            (["Remote (India)"], "pass", ["Remote"]), (["Fully Remote"], "pass", ["Remote"]), (["WFH"], "pass", ["Remote"]),
            (["Remote", "United States"], "fail", []), (["Remote - EMEA"], "fail", []), (["Remote, Singapore"], "fail", []),
            (["Punjab, India"], "fail", []), (["Chandigarh"], "fail", []), (["Coimbatore, Tamil Nadu, India"], "fail", []), (["Gandhinagar"], "fail", []),
            (["London, United Kingdom"], "fail", []), (["India", "Indore"], "fail", []), (["Puneeth Nagar"], "fail", []), (["Delhivery Hub"], "fail", []),
            (["India"], "unknown", []), ([""], "unknown", []), (None, "unknown", []), (["Hybrid"], "unknown", []),
        ]:
            with self.subTest(raw=raw):
                r = R.locate(raw, RULES)
                self.assertEqual((r["status"], r["locations"]), (status, locs), r["detail"])

    def test_a_single_string_is_accepted(self):
        self.assertEqual(R.locate("Pune", RULES)["locations"], ["Pune"])

    def test_india_plus_explicit_remote_marker(self):
        self.assertEqual(R.locate(["India"], RULES, work_mode_hint="Remote")["locations"], ["Remote"])
        self.assertEqual(R.locate(["India"], RULES, extra_text="Product Manager (Remote)")["status"], "pass")
        self.assertEqual(R.locate(["India"], RULES, extra_text="Manage remote teams across APAC")["status"], "unknown")
        self.assertEqual(R.locate([], RULES, work_mode_hint="Remote")["status"], "unknown")

    def test_work_mode(self):
        self.assertEqual(R.locate(["Bengaluru"], RULES)["work_mode"], "Not stated")
        self.assertEqual(R.locate(["Bengaluru (On-site)"], RULES)["work_mode"], "On-site")
        self.assertEqual(R.locate(["Remote"], RULES)["work_mode"], "Remote")
        self.assertEqual(R.locate(["Pan India"], RULES)["work_mode"], "Remote")
        self.assertEqual(R.locate(["Bengaluru"], RULES, work_mode_hint="Hybrid")["work_mode"], "Hybrid")
        self.assertEqual(R.locate(["Remote"], RULES, work_mode_hint="On-site")["work_mode"], "On-site")
        self.assertEqual(R.locate(["Mumbai"], RULES, extra_text="This is a hybrid role, 3 days a week.")["work_mode"], "Hybrid")
        self.assertEqual(R.locate(["Mumbai"], RULES, extra_text="You will manage remote teams.")["work_mode"], "Not stated")

    def test_work_mode_from_text(self):
        for text, want in [("Hybrid - Hyderabad", "Hybrid"), ("Location: Remote (India)", "Remote"), ("Manage remote teams across APAC", None),
                           ("Experience with hybrid cloud deployments and remote sensing", None), ("Work mode: Hybrid", "Hybrid"),
                           ("This is a fully remote position.", "Remote"), ("5 days a week from the office in Koramangala", "On-site"),
                           ("Work from office", "On-site"), ("", None), (None, None), ("Product Manager (Remote)", "Remote")]:
            with self.subTest(text=text):
                self.assertEqual(R.work_mode_from_text(text), want)

    def test_cities_come_from_rules(self):
        rules = copy.deepcopy(RULES)
        rules["locations"]["allowed"]["Jaipur"] = ["jaipur"]
        rules["locations"]["excluded_by_mesa"].append("pune")
        del rules["locations"]["allowed"]["Pune"]
        self.assertEqual(R.locate(["Jaipur"], rules)["locations"], ["Jaipur"])
        self.assertEqual(R.locate(["Pune"], rules)["status"], "fail")


class AgeExtra(unittest.TestCase):
    def test_details(self):
        j = R.apply_cheap_checks(job(posted_at=days_ago(11)), ctx())
        self.assertEqual(j["checks"][-1], {"id": "age", "status": "fail", "detail": "Posted 11 days ago (cap is 7)"})
        self.assertEqual(R.age_check({"posted_at": days_ago(0)}, TODAY, RULES)["detail"], "Posted today (cap is 7)")
        self.assertEqual(R.age_check({"posted_at": days_ago(1)}, TODAY, RULES)["detail"], "Posted 1 day ago (cap is 7)")
        self.assertIn("first posted 20 days ago", R.age_check({"posted_at": days_ago(2), "is_repost": True, "original_posted_at": days_ago(20)}, TODAY, RULES)["detail"])

    def test_odd_dates(self):
        self.assertEqual(R.age_check({"posted_at": "2026-12-16T09:30:00"}, TODAY, RULES)["age_days"], 3)
        self.assertEqual(R.age_check({"posted_at": "3 days ago"}, TODAY, RULES)["status"], "fail")
        self.assertEqual(R.age_check({"posted_at": ""}, TODAY, RULES)["status"], "fail")
        self.assertEqual(R.age_check({"posted_at": days_ago(-1)}, TODAY, RULES)["age_days"], 0)        # time-zone artefact
        self.assertEqual(R.age_check({"posted_at": days_ago(-5)}, TODAY, RULES)["status"], "fail")
        # an original date without the repost flag still counts
        self.assertEqual(R.age_check({"posted_at": days_ago(1), "original_posted_at": days_ago(30)}, TODAY, RULES)["status"], "fail")

    def test_cap_comes_from_rules(self):
        rules = copy.deepcopy(RULES)
        rules["post_age"]["max_days"] = 3
        self.assertEqual(R.age_check({"posted_at": days_ago(4)}, TODAY, rules)["status"], "fail")
        self.assertEqual(R.age_check({"posted_at": days_ago(3)}, TODAY, rules)["status"], "pass")


class Dedupe(unittest.TestCase):
    def test_norm_company(self):
        for a, want in [("Acme Labs Pvt. Ltd.", "acme labs"), ("ACME LABS", "acme labs"), ("Leucine - AI for Pharma", "leucine"), ("Acme Labs Private Limited", "acme labs"),
                        ("IndiGo (InterGlobe Aviation)", "indigo"), ("Uber India", "uber"), ("  Zepto  ", "zepto"), ("Coca-Cola", "coca cola"),
                        ("Infra.Market", "inframarket"), ("Procter & Gamble", "procter and gamble"), ("", ""), (None, ""), ("India", "india")]:
            with self.subTest(a=a):
                self.assertEqual(R.norm_company(a), want)

    def test_key(self):
        self.assertEqual(R.dedupe_key("Acme Labs", "Sr. Product Manager"), R.dedupe_key("Acme Labs Pvt Ltd", "Senior Product Manager"))
        self.assertEqual(R.dedupe_key("Acme", "Founder's Office"), R.dedupe_key("Acme", "Founders Office"))
        self.assertNotEqual(R.dedupe_key("Acme", "Growth Manager"), R.dedupe_key("Acme", "Growth Lead"))

    def test_check_duplicate(self):
        c = ctx()
        seen = set()
        a = R.apply_cheap_checks(job("Product Manager", "Acme Labs"), c)
        b = R.apply_cheap_checks(job("Product Manager (Payments)", "Acme Labs Pvt. Ltd."), c)
        a2 = R.apply_cheap_checks(job("product manager", "ACME LABS"), c)
        R.check_duplicate(a, seen, {})
        R.check_duplicate(b, seen, {})
        R.check_duplicate(a2, seen, {})
        self.assertEqual([schema.status_of(x, "duplicate") for x in (a, b, a2)], ["pass", "pass", "fail"])
        self.assertEqual(seen, {"acme labs|product manager", "acme labs|product manager payments"})
        self.assertEqual(R.finalize(a2)["verdict"], "rejected")
        self.assertIn("already", a2["reject_reason"])

    def test_ledger(self):
        j = R.apply_cheap_checks(job("Product Manager", "Acme Labs"), ctx())
        ledger = {"acme labs|product manager": {"batch_id": "BATCH-2026-12-18", "company": "Acme Labs", "title": "Product Manager"}}
        R.check_duplicate(j, set(), ledger)
        self.assertEqual(schema.status_of(j, "duplicate"), "fail")
        self.assertIn("BATCH-2026-12-18", j["checks"][-1]["detail"])

    def test_a_rejected_job_does_not_claim_the_key(self):
        seen = set()
        old = R.apply_cheap_checks(job(posted_at=days_ago(30)), ctx())
        R.check_duplicate(old, seen, {})
        self.assertEqual(seen, set())
        self.assertIsNone(schema.status_of(old, "duplicate"))
        fresh = R.check_duplicate(R.apply_cheap_checks(job(), ctx()), seen, {})
        self.assertEqual(schema.status_of(fresh, "duplicate"), "pass")

    def test_no_company_is_unknown(self):
        j = R.check_duplicate(R.apply_cheap_checks(job(company=""), ctx()), set(), {})
        self.assertEqual(schema.status_of(j, "duplicate"), "unknown")


# ------------------------------------------------------------------------------------------------ round trips
class RoundTrip(unittest.TestCase):
    def run_all(self, j, seen=None):
        c = ctx()
        R.apply_cheap_checks(j, c)
        R.recheck_with_jd(j, c)
        for cid in ("education", "company", "agency"):          # stand-ins for agent C's checks
            if not any(x["status"] == "fail" for x in j["checks"]):
                schema.check(j, cid, "pass", "ok")
        R.check_duplicate(j, set() if seen is None else seen, {})
        return R.finalize(j)

    def test_clean_job_qualifies(self):
        j = self.run_all(job("Senior Product Manager - Payments", "Acme Labs", locations_raw=["Bengaluru, Karnataka, India"], ctc_text="₹35L - ₹50L",
                             experience_text="5-8 Yrs", work_mode_hint="Hybrid"))
        self.assertEqual(j["verdict"], "qualified")
        self.assertEqual(j["reject_reason"], "")
        self.assertEqual(j["notes"], [])
        self.assertEqual([c["id"] for c in j["checks"]], schema.CHECK_IDS)
        self.assertEqual((j["role_id"], j["role"], j["family"], j["level"]), ("product_manager", "Product Manager", "Product", "Senior"))
        self.assertEqual((j["locations"], j["work_mode"], j["age_days"], j["years_min"]), (["Bengaluru"], "Hybrid", 2, 5))
        self.assertEqual(j["ctc"], {"listed": True, "min_lpa": 35.0, "max_lpa": 50.0, "display": "₹35L - ₹50L"})
        self.assertEqual(j["dedupe_key"], "acme labs|senior product manager payments")
        json.dumps(j)                                            # stays a plain JSON-able dict

    def test_cheap_checks_then_finalize(self):
        j = R.finalize(R.apply_cheap_checks(job(), ctx()))
        self.assertEqual([c["id"] for c in j["checks"]], schema.CHEAP_CHECKS)
        self.assertEqual(j["verdict"], "qualified")
        self.assertIn("CTC not listed", j["notes"])
        self.assertIn("Not checked yet: education, company, agency, duplicate", j["notes"])
        self.assertEqual(j["level"], "Mid")
        self.assertEqual(j["work_mode"], "Not stated")
        self.assertEqual(j["ctc"]["display"], "Not listed")

    def test_stops_at_first_fail(self):
        for kw, failed, ran in [({"title": "Software Engineer"}, "title", ["title"]),
                                ({"posted_at": days_ago(11)}, "age", ["title", "age"]),
                                ({"locations_raw": ["Indore"]}, "location", ["title", "age", "location"]),
                                ({"ctc_text": "8-14 LPA"}, "ctc", ["title", "age", "location", "ctc"])]:
            with self.subTest(failed=failed):
                j = self.run_all(job(**kw))
                self.assertEqual([c["id"] for c in j["checks"]], ran)
                self.assertEqual(j["checks"][-1]["status"], "fail")
                self.assertEqual(j["verdict"], "rejected")
                self.assertEqual(j["reject_reason"], j["checks"][-1]["detail"])
        self.assertEqual(self.run_all(job(ctc_text="8-14 LPA"))["reject_reason"], "Listed CTC tops out at 14 LPA (floor is 20)")
        self.assertEqual(self.run_all(job(posted_at=days_ago(11)))["reject_reason"], "Posted 11 days ago (cap is 7)")
        self.assertIsNone(self.run_all(job("Software Engineer"))["role_id"])

    def test_several_problems_report_the_first(self):
        j = self.run_all(job("Growth Manager Intern", posted_at=None, locations_raw=["Patna"], ctc_text="3 LPA"))
        self.assertEqual([c["id"] for c in j["checks"]], ["title"])
        self.assertIn("Intern", j["reject_reason"])

    def test_review_title(self):
        j = self.run_all(job("Hotel Operations Manager"))
        self.assertEqual(j["verdict"], "review")
        self.assertEqual(j["role_id"], "operations_manager")
        self.assertTrue(any(n.startswith("Needs review: ") and "hotel" in n for n in j["notes"]), j["notes"])

    def test_unknown_location_qualifies_with_a_note(self):
        j = self.run_all(job(locations_raw=["India"]))
        self.assertEqual(schema.status_of(j, "location"), "unknown")
        self.assertEqual(j["verdict"], "qualified")
        self.assertIn("Location says only 'India', with no city and no remote marker", j["notes"])

    def test_notes_relative_date_and_repost(self):
        j = self.run_all(job(posted_precision="relative", is_repost=True, ctc_text="Competitive"))
        self.assertEqual(j["verdict"], "qualified")
        self.assertEqual(j["notes"], [R.NOTE_CTC, R.NOTE_REPOST_UNKNOWN, R.NOTE_RELATIVE])
        j = self.run_all(job(is_repost=True, original_posted_at=days_ago(5), ctc_text="25 LPA"))
        self.assertEqual(j["notes"], [f"Repost: first posted {days_ago(5)}"])

    def test_finalize_keeps_other_agents_notes_and_is_repeatable(self):
        j = R.apply_cheap_checks(job(), ctx())
        j["notes"] = ["Headcount not verified"]
        schema.check(j, "company", "unknown", "Company size could not be verified")
        R.finalize(j)
        first = list(j["notes"])
        self.assertEqual(first[0], "Headcount not verified")
        self.assertIn("Company size could not be verified", first)
        self.assertEqual(R.finalize(j)["notes"], first)
        # a later fail turns the verdict and drops the stale 'not checked yet' line
        schema.check(j, "agency", "fail", "Two agency signals: name and industry")
        R.finalize(j)
        self.assertEqual((j["verdict"], j["reject_reason"]), ("rejected", "Two agency signals: name and industry"))
        self.assertFalse(any(n.startswith("Not checked yet") for n in j["notes"]))

    def test_verdict_order(self):
        j = R.apply_cheap_checks(job("Hotel Operations Manager"), ctx())
        schema.check(j, "agency", "review", "One agency signal and the website could not be opened")
        self.assertEqual(R.finalize(j)["verdict"], "review")
        schema.check(j, "education", "fail", "The JD asks only for a bachelor's degree")
        self.assertEqual(R.finalize(j)["verdict"], "rejected")
        self.assertEqual(j["reject_reason"], "The JD asks only for a bachelor's degree")

    def test_recheck_reads_the_jd(self):
        jd = ("About the role: you will run growth for our D2C brand. Requirements: 6+ years of experience in growth or performance marketing. "
              "Compensation: 12-16 LPA plus ESOPs. This is a fully remote position.")
        j = job("Growth Manager", description=jd, description_complete=True)
        c = ctx()
        R.apply_cheap_checks(j, c)
        self.assertEqual((j["level"], j["years_min"], j["work_mode"], j["ctc"]["listed"]), ("Mid", None, "Not stated", False))
        R.recheck_with_jd(j, c)
        self.assertEqual((j["level"], j["years_min"], j["work_mode"]), ("Senior", 6, "Remote"))
        self.assertEqual((j["ctc"]["min_lpa"], j["ctc"]["max_lpa"], j["ctc"]["display"]), (12, 16, "12-16 LPA"))
        self.assertEqual(schema.status_of(j, "ctc"), "fail")
        self.assertEqual(R.finalize(j)["reject_reason"], "Listed CTC tops out at 16 LPA (floor is 20), as stated in the job description")

    def test_recheck_keeps_the_listed_ctc_and_board_work_mode(self):
        jd = "Salary: 10-12 LPA. Work mode: Remote. 2+ years of experience."
        j = job("Growth Manager", description=jd, ctc_text="₹25L - ₹30L", work_mode_hint="On-site", experience_text="4-6 Yrs")
        c = ctx()
        R.recheck_with_jd(R.apply_cheap_checks(j, c), c)
        self.assertEqual((j["ctc"]["display"], j["work_mode"], j["years_min"], j["level"]), ("₹25L - ₹30L", "On-site", 4, "Mid"))
        self.assertEqual(schema.status_of(j, "ctc"), "pass")

    def test_recheck_india_plus_remote_jd(self):
        j = job(locations_raw=["India"], description="Location: Remote. Join us to build payments.")
        c = ctx()
        R.apply_cheap_checks(j, c)
        self.assertEqual(schema.status_of(j, "location"), "unknown")
        R.recheck_with_jd(j, c)
        self.assertEqual((schema.status_of(j, "location"), j["locations"], j["work_mode"]), ("pass", ["Remote"], "Remote"))

    def test_recheck_does_nothing_after_a_fail(self):
        j = job("Business Analyst", locations_raw=["Patna"], description="strategy and operations")
        c = ctx()
        R.apply_cheap_checks(j, c)
        before = copy.deepcopy(j)
        self.assertEqual(R.recheck_with_jd(j, c), before)

    def test_business_analyst_mixed_and_empty(self):
        self.assertEqual(R.business_analyst_check("Own strategy projects and build SQL dashboards.", RULES)[0], "review")
        self.assertEqual(R.business_analyst_check("Great culture, free lunch.", RULES)[0], "review")
        self.assertEqual(R.business_analyst_check("We have a mission.", RULES)[0], "review", "'mis' must not match inside 'mission'")
        self.assertEqual(R.business_analyst_check("Own the P&L with the founders.", RULES)[0], "pass")
        j = job("Business Analyst", description="Write SQL queries and MIS reporting.")
        c = ctx()
        R.finalize(R.recheck_with_jd(R.apply_cheap_checks(j, c), c))
        self.assertEqual((j["verdict"], j["role_id"]), ("rejected", None))

    def test_rerunning_cheap_checks_is_clean(self):
        c = ctx()
        j = R.apply_cheap_checks(job(posted_at=days_ago(11)), c)
        j["posted_at"] = days_ago(1)
        R.apply_cheap_checks(j, c)
        self.assertEqual([(x["id"], x["status"]) for x in j["checks"]], [("title", "pass"), ("age", "pass"), ("location", "pass"), ("ctc", "pass")])

    def test_every_detail_is_one_readable_sentence(self):
        jobs = [job(), job("Software Engineer"), job(posted_at=None), job(locations_raw=["Chennai"]), job(locations_raw=[]), job(ctc_text="₹5L - ₹8L"),
                job("Hotel Operations Manager"), job("Business Analyst"), job(locations_raw=["Chennai", "Pune"]), job(ctc_hidden_band="25L+")]
        for j in jobs:
            for chk in R.apply_cheap_checks(j, ctx())["checks"]:
                with self.subTest(detail=chk["detail"]):
                    self.assertTrue(10 < len(chk["detail"]) < 220)
                    self.assertNotIn("\n", chk["detail"])
                    self.assertNotIn("None", chk["detail"])
                    self.assertNotIn("_", chk["detail"])


class NoRuleConstants(unittest.TestCase):
    def test_no_rule_value_is_a_string_literal_in_the_code(self):
        """Every city, role title, exclude term and above-range term must come from rules.json, not from a literal in mesa/rules.py."""
        import ast
        tree = ast.parse(Path(R.__file__).read_text(encoding="utf-8"))
        docstrings = {id(n.body[0].value) for n in ast.walk(tree)
                      if isinstance(n, (ast.Module, ast.FunctionDef, ast.ClassDef)) and n.body and isinstance(n.body[0], ast.Expr)
                      and isinstance(n.body[0].value, ast.Constant)}
        literals = " \n ".join(n.value.lower() for n in ast.walk(tree)
                               if isinstance(n, ast.Constant) and isinstance(n.value, str) and id(n) not in docstrings)
        words = [a for aliases in RULES["locations"]["allowed"].values() for a in aliases if a != "ncr"] + RULES["locations"]["excluded_by_mesa"]
        words += [t for r in RULES["roles"] for t in r["titles"] + r["extra_titles"] if len(t) > 3]
        words += [t for t in RULES["exclude_title_terms"] + RULES["seniority"]["above_range_terms"] if len(t) > 4]
        words += RULES["business_analyst"]["titles"] + RULES["quality_guards"]["frontline_ops_terms"][:3]
        self.assertGreater(len(words), 100)
        for word in words:
            self.assertNotIn(word.lower(), literals, f"rule value '{word}' is hard-coded in mesa/rules.py")

    def test_known_tie_is_documented(self):
        """'longest phrase, then lower row' sends these two to row 6, not row 7 (see docs/notes/A.md, 'For the integrator')."""
        self.assertEqual(R.match_title("Revenue Operations Manager", RULES)["role_id"], "operations_manager")
        self.assertEqual(R.match_title("Rev Ops Manager", RULES)["role_id"], "operations_manager")


if __name__ == "__main__":
    unittest.main(verbosity=2)
