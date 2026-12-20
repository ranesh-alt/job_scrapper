"""Tests for mesa.enrich (agent C). Offline: every test runs with the network function replaced by one that fails the test if called,
unless the test installs its own fake pages.

    PYTHONIOENCODING=utf-8 python -m unittest tests.test_enrich -v
"""
import json, shutil, tempfile, unittest
from datetime import date
from pathlib import Path
from unittest import mock

from mesa import schema
from mesa.context import Ctx
from mesa.enrich import agency, company, education, names, pages
import mesa.enrich as enrich

ROOT = Path(__file__).resolve().parent.parent
CASES = json.loads((ROOT / "tests" / "cases.json").read_text(encoding="utf-8"))
FX = ROOT / "tests" / "fixtures" / "enrich"
RULES = schema.load_rules()


def fx(name):
    return (FX / name).read_text(encoding="utf-8")


def no_network(*a, **k):
    raise AssertionError(f"network call in an offline test: {a}")


class Base(unittest.TestCase):
    """Each test gets an empty cache folder and its own pacing budget file, so the real cache/ is never read or written."""
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="mesa-enrich-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.ctx = self.make_ctx(live=False)
        p = mock.patch.object(pages, "http_get", side_effect=no_network)
        p.start(); self.addCleanup(p.stop)

    def make_ctx(self, live):
        ctx = Ctx(rules=RULES, today=date(2026, 12, 19), log=lambda *a: None, live=live, sleep=lambda s: None)
        ctx.cache = self.tmp
        ctx._budget_file = self.tmp / "budget.json"
        return ctx

    def put(self, which, data):
        schema.write_json(self.tmp / company.CACHE_FILES[which], data)

    def job(self, name, source="linkedin", **kw):
        j = schema.new_job(source, "t1", "https://example.test/job/1", "Product Manager", name)
        j["company_hints"] = kw.pop("hints", {})
        j.update(kw)
        return j


# =============================================================== education
EXTRA_EDUCATION = [
    # (JD text, complete, expected outcome)  - sentences in the style of Indian startup JDs
    ("MBA from a Tier-1 B-school (IIM A/B/C, ISB, XLRI) is a must.", True, "masters_required"),
    ("Graduate from a Tier 1 college; MBA is a plus but not mandatory.", True, "masters_preferred"),
    ("2-4 years of experience in consulting, VC or a high-growth startup. Tier-1 MBA preferred.", True, "masters_preferred"),
    ("B.Tech/B.E. from IIT/NIT/BITS with 1-3 years of experience.", True, "bachelors_only"),
    ("Education: Bachelor's degree in Engineering and an MBA from a premier institute.", True, "bachelors_and_masters"),
    ("Undergraduate degree from a top-tier institution; a Master's degree is good to have.", True, "masters_preferred"),
    ("Founded by IIT and IIM alumni, we are backed by Peak XV and Accel.", True, "not_stated"),
    ("You will mentor Scrum Masters and own the master data for all SKUs.", True, "not_stated"),
    ("Ability to master new tools quickly and work in ambiguity.", True, "not_stated"),
    ("Post Graduate Diploma in Management (PGDM) or MBA in Marketing required.", True, "masters_required"),
    ("Any graduate / post graduate with 3+ years in B2B sales.", True, "masters_preferred"),
    ("Graduation in any stream is mandatory.", True, "bachelors_only"),
    ("MBA/PGDM from a reputed institute (preferred).", True, "masters_preferred"),
    ("Counsel working professionals on our online MBA and PGDM programmes and drive enrolments.", True, "not_stated"),
    ("Own campus hiring across IIMs and ISB for the strategy team.", True, "not_stated"),
    ("Qualification: CA / MBA (Finance) with 4-6 years of experience.", True, "masters_required"),
    ("Bachelor's or Master's degree in Business, Economics or a related field.", True, "masters_preferred"),
    ("Master's degree in Business Administration or equivalent is required.", True, "masters_required"),
    ("MBA freshers from the 2025 or 2026 batch can also apply.", True, "masters_preferred"),
    ("Minimum qualification: BBA or B.Com; candidates with an M.B.A. will be given preference.", True, "masters_preferred"),
    ("B.E./B.Tech + PGDM from a top b-school with 2-5 years of experience.", True, "bachelors_and_masters"),
    ("Strong problem-solving skills; ex-consulting or premier B-school background is a strong plus.", True, "masters_preferred"),
    ("We do not care about degrees - show us what you have built.", True, "not_stated"),
    ("A degree in Computer Science or a related technical field.", True, "bachelors_only"),
    ("Master of Business Administration (MBA) with specialisation in Marketing or Strategy.", True, "masters_required"),
    ("She is a master of spreadsheets and a great storyteller.", True, "not_stated"),
    ("Graduate with an MBA from a Tier 1 or Tier 2 institute.", True, "bachelors_and_masters"),
    ("Postgraduate degree preferred; undergraduate degree in any discipline required.", True, "masters_preferred"),
    ("M.Tech or MS degree in Computer Science is desirable.", True, "masters_preferred"),
    ("XLRI / IIM / MDI alumni preferred.", True, "masters_preferred"),
    ("Should hold a PGP from ISB or an equivalent programme.", True, "masters_required"),
    ("You will be the go-to person for the founders and must be comfortable with numbers.", True, "not_stated"),
    ("Sell our executive MBA courses to mid-career professionals across Bengaluru.", True, "not_stated"),
    ("Bachelor’s degree required; Master’s preferred.", True, "masters_preferred"),
    ("Hands-on experience with post-graduation admissions is not needed. BTech preferred.", True, "bachelors_only"),
    # three sentences from real LinkedIn JDs in cache/li_detail.json
    ("Bachelor's degree in Mechanical, Electrical, Electronics, Mechatronics, or a related Engineering discipline, and a full- time MBA or equivalent "
     "postgraduate qualification in Marketing, Strategy, or Business Administration.", True, "bachelors_and_masters"),
    ("Bachelor's degree from a Tier-1 institution (IITs, BITS, NITs, top commerce colleges) or an MBA from a leading business school.", True, "masters_preferred"),
    ("Bachelor's degree or equivalent practical experience.", True, "bachelors_only"),
    # partial JDs: a master's term still counts, anything else is 'not checked'
    ("Chief of Staff to the CEO. Requirements: B.Tech from a top engineering college and", False, "not_checked"),
    ("Looking for IIM/ISB graduates with 2 years of", False, "masters_required"),
    ("Any graduate can apply. We are a", False, "not_checked"),
]


REVIEW_EDUCATION = [
    # EDU-1: the company blurb, client lists and team descriptions are not the candidate's requirements
    ("LogIQids is an IIT-IIM alumni-led EdTech company. Requirements: Bachelor's degree required.", "bachelors_only"),
    ("About Masters India: Masters India is a leading GST Suvidha Provider. Requirements: Bachelor's degree in any discipline.", "bachelors_only"),
    ("Masters' Union is a business school in Gurugram. Qualification: Any graduate with 2 years of sales experience.", "bachelors_only"),
    ("Our clients include IIM Bangalore and ISB. Requirements: Bachelor's degree.", "bachelors_only"),
    ("Incubated at IIM Bangalore's NSRCEL, we build software for kirana stores. Qualification: Graduate in any stream.", "bachelors_only"),
    ("About us\nWe are a team of IIM and ISB alumni building for Bharat.\nOur investors include Peak XV.\n\nRequirements\nBachelor's degree in any field.", "bachelors_only"),
    ("About the company\nFounded by XLRI alumni in 2021.\nAbout the role\nMBA from a Tier 1 institute preferred.", "masters_preferred"),
    ("Masters India is a leading Indian technology and business solutions company focused on automating tax.", "not_stated"),
    ("Escholars provides online classes for CA foundation, Class 12, B.Com, BBA and CMA foundation at concessional prices.", "not_stated"),
    ("Over the years, we have facilitated admissions for various academic pursuits including undergraduate, postgraduate, IT, engineering and medicine.", "not_stated"),
    ("In the USA, We have a registered company in the same name of Revenue Masters Billing Solutions.", "not_stated"),
    ("Why join us: work with a leadership team of IIM alumni and get a sponsored executive MBA.", "not_stated"),
    ("In 2015, 3 graduates from IIT came together with a common vision.", "not_stated"),                                   # real Cutshort tagline
    ("Career counselling & guidance programs for school, college students & graduates.", "not_stated"),                   # real Cutshort tagline
    ("Open to : Fresh Graduates", "not_stated"),                                                                           # real LinkedIn snippet: seniority, not a degree
    ("We are hiring for an entry-level Chief of Staff track, designed for exceptionally sharp, fast-learning graduates.", "not_stated"),   # real Instahyre JD
    ("Recent graduates (Class of 2024, 2025 or 2026)", "not_stated"),                                                      # real Instahyre JD
    ("Graduate from a well-regarded institute, with a strong academic record.", "bachelors_only"),                         # real Instahyre JD
    ("You are a graduate from a Tier 1 institute.", "bachelors_only"),                                                     # real Instahyre JD
    # EDU-2 / J-11: a degree named only to say it is not asked, and Naukri's form block
    ("Any graduate. MBA not required.", "bachelors_only"),
    ("Bachelor's degree required. No MBA needed.", "bachelors_only"),
    ("Bachelor's degree. We do not need an MBA for this role.", "bachelors_only"),
    ("Graduation is a must; a Master's degree is not mandatory.", "bachelors_only"),
    ("An MBA is not required, though it is a plus.", "masters_preferred"),
    ("UG: Any Graduate PG: Post Graduation Not Required", "not_stated"),
    ("UG: Any Graduate PG: Any Postgraduate", "not_stated"),
    ("Education\nUG: Any Graduate\nPG: Any Postgraduate\nDoctorate: Doctorate Not Required", "not_stated"),
    ("UG: B.Tech/B.E. in Any Specialization PG: Any Postgraduate", "not_stated"),
    ("UG: B.Tech/B.E. in Any Specialization PG: Post Graduation Not Required", "bachelors_only"),
    ("Role: Program Manager\nUG: Any Graduate\nPG: MBA/PGDM in Any Specialization", "masters_required"),
    ("UG: Any Graduate PG: Any Postgraduate\nMBA from a Tier 1 institute preferred.", "masters_preferred"),
    ("We need a hustler. Bachelor's degree in any field is required.\nEducation\nUG: Any Graduate\nPG: Post Graduation Not Required", "bachelors_only"),
    ("Own the roadmap.\nUG: Any Graduate\nPG: Any Postgraduate\nKey Skills: product strategy, SQL", "not_stated"),
    # EDU-3: bachelor's-only statements written with graduate / undergrad
    ("Engineering graduate from a top college.", "bachelors_only"),
    ("Graduate from Tier 1 college (IIT/BITS/SRCC/Stephens).", "bachelors_only"),
    ("Undergrad from a Tier-1 institute.", "bachelors_only"),
    ("B.Tech from IIT.", "bachelors_only"),
    ("BS/MS in Computer Science or related field.", "masters_preferred"),
    ("BE/BTech from a premier engineering college.", "bachelors_only"),
    ("A degree from a leading institution in engineering, business or economics (an MBA from a top programme is a plus).", "masters_preferred"),
    # EDU-4: ordinary English
    ("You will own the graduation of features from beta to GA.", "not_stated"),
    ("Drive pilots to graduation and scale them across cities.", "not_stated"),
    ("A high degree in ownership and bias for action.", "not_stated"),
    ("Help customers graduate to the enterprise plan.", "not_stated"),
    ("You will master the art of selling and run a masterclass for the team.", "not_stated"),
    ("Own master data and work with our Scrum Master.", "not_stated"),
    ("Lead our Graduate Trainee programme.", "not_stated"),
    # EDU-5
    ("Tier-1 MBA (2022-2024 batch).", "masters_required"),
    ("PG Diploma in Management.", "masters_required"),
    ("Strong PGP encryption knowledge.", "not_stated"),
    ("Bachelor's degree required. Prior experience managing MBA graduates is a plus.", "bachelors_only"),
    ("We hire MBA graduates from top schools.", "masters_required"),
]


class EducationTests(Base):
    def test_reviewer_cases(self):
        for jd, want in REVIEW_EDUCATION:
            with self.subTest(jd=jd):
                r = education.assess(jd, True, RULES)
                self.assertEqual(r["outcome"], want, r["evidence"])

    def test_company_name_marks_the_blurb(self):
        jd = "Zinka runs India's largest trucking platform with a team from IIM Calcutta.\nBachelor's degree in any stream."
        self.assertEqual(education.assess(jd, True, RULES, company="Zinka Logistics Solutions")["outcome"], "bachelors_only")
        j = self.job("Zinka Logistics Solutions", description=jd, description_complete=True)
        enrich.run([j], self.ctx)
        self.assertEqual((j["education"]["outcome"], schema.status_of(j, "education")), ("bachelors_only", "fail"))
        # a requirement that starts with the employer's name still counts
        self.assertEqual(education.assess("Zinka requires an MBA from a Tier 1 institute.", True, RULES, company="Zinka")["outcome"], "masters_required")

    def test_naukri_block_parsing(self):
        m_rx = education._compile(RULES["education"]["masters_terms"], education.EXTRA_MASTERS)
        rest, verdict, ev = education.naukri_block("Sell things.\nUG: Any Graduate\nPG: Any Postgraduate\nDoctorate: Doctorate Not Required\nKey Skills: sales", m_rx)
        self.assertEqual((verdict, ev), (None, "UG: Any Graduate PG: Any Postgraduate Doctorate: Doctorate Not Required"))
        self.assertNotIn("Postgraduate", rest)
        self.assertIn("Key Skills: sales", rest)
        self.assertEqual(education.naukri_block("UG: BBA in Management PG: MBA/PGDM in Marketing", m_rx)[1], "masters")
        self.assertEqual(education.naukri_block("UG: B.Com in Commerce PG: Post Graduation Not Required", m_rx)[1], "bachelors")
        self.assertEqual(education.naukri_block("Stage: PG: 13 film review required", m_rx)[1], None)       # not the form
        r = education.assess("UG: Any Graduate PG: MBA/PGDM in Any Specialization", False, RULES)         # a master's term in a partial JD still counts
        self.assertEqual((r["outcome"], r["evidence"]), ("masters_required", "UG: Any Graduate PG: MBA/PGDM in Any Specialization"))
        self.assertEqual(education.assess("UG: Any Graduate PG: Any Postgraduate", False, RULES)["outcome"], "not_checked")

    def test_extra_spellings_can_come_from_rules(self):
        rules = json.loads(json.dumps(RULES)); rules["education"]["bachelors_patterns"] = []; rules["education"]["masters_patterns"] = []
        self.assertEqual(education.assess("Undergrad from a Tier-1 institute.", True, rules)["outcome"], "not_stated")
        self.assertEqual(education.assess("PG Diploma in Management.", True, rules)["outcome"], "not_stated")
        self.assertEqual(education.assess("MBA preferred.", True, rules)["outcome"], "masters_preferred")

    def test_golden_cases(self):
        self.assertGreaterEqual(len(CASES["education"]), 14)
        for c in CASES["education"]:
            with self.subTest(jd=c["jd"]):
                r = education.assess(c["jd"], c["complete"], RULES)
                self.assertIn(r["outcome"], c.get("outcome_any", [c["outcome"]]))
                self.assertEqual(r["label"], education.LABELS[r["outcome"]])

    def test_extra_sentences(self):
        self.assertGreaterEqual(len(EXTRA_EDUCATION), 25)
        for jd, complete, want in EXTRA_EDUCATION:
            with self.subTest(jd=jd):
                self.assertEqual(education.assess(jd, complete, RULES)["outcome"], want)

    def test_labels_are_the_five_sheet_values(self):
        allowed = {"Master's/MBA required", "Master's/MBA preferred", "Bachelor's only", "Not stated", "Not checked"}
        self.assertEqual(set(education.LABELS.values()), allowed)
        self.assertEqual(set(education.LABELS), set(RULES["education"]["outcomes"]))

    def test_evidence_is_the_deciding_sentence(self):
        jd = ("About the role\nYou will run the founder's office.\n• 3+ years in consulting or a startup\n"
              "• MBA from a Tier 1 institute preferred\n• Comfortable with ambiguity")
        r = education.assess(jd, True, RULES)
        self.assertEqual((r["outcome"], r["evidence"]), ("masters_preferred", "MBA from a Tier 1 institute preferred"))
        r = education.assess("We move fast. Bachelor's degree in any field. Join us.", True, RULES)
        self.assertEqual((r["outcome"], r["evidence"]), ("bachelors_only", "Bachelor's degree in any field."))
        self.assertEqual(education.assess("We move fast.", True, RULES)["evidence"], "")

    def test_an_explicit_requirement_beats_a_softer_mention_elsewhere(self):
        jd = "Nice to have: MBA.\nMust have: MBA from IIM A/B/C is mandatory for this role."
        self.assertEqual(education.assess(jd, True, RULES)["outcome"], "masters_required")

    def test_status_comes_from_rules(self):
        for outcome, want in RULES["education"]["outcomes"].items():
            self.assertEqual(education.status(outcome, RULES), want)
        self.assertEqual(education.status("bachelors_only", RULES), "fail")
        self.assertEqual(education.status("not_checked", RULES), "unknown")

    def test_terms_come_from_rules(self):
        rules = json.loads(json.dumps(RULES))
        rules["education"]["masters_terms"] = ["CFA"]
        self.assertEqual(education.assess("MBA required.", True, rules)["outcome"], "not_stated")
        self.assertEqual(education.assess("PG Diploma required.", True, rules)["outcome"], "masters_required")      # the built-in extra spellings stay until rules replace them
        self.assertEqual(education.assess("CFA required.", True, rules)["outcome"], "masters_required")

    def test_empty_and_none(self):
        self.assertEqual(education.assess(None, False, RULES)["outcome"], "not_checked")
        self.assertEqual(education.assess("", True, RULES)["outcome"], "not_stated")


# =============================================================== names
class NameTests(Base):
    def test_legacy_list_traps(self):
        legacy = RULES["company"]["legacy_or_mnc"]
        for name, want in [("Amazon", "Amazon"), ("Amazon Web Services (AWS)", "Amazon"), ("Tata Consultancy Services", "Tata"), ("HDFC Bank", "HDFC"),
                           ("HDFC Bank Limited", "HDFC"), ("IndiGo (InterGlobe Aviation)", "IndiGo"), ("Infosys Limited", "Infosys"), ("Kotak Mahindra Bank", "Kotak"),
                           ("L&T Technology Services", "L&T"), ("Larsen and Toubro", "Larsen & Toubro"), ("EY", "EY"), ("SAP Labs India", "SAP"),
                           ("Reliance Retail", "Reliance"), ("Air India Limited", "Air India"), ("Adani Green Energy Ltd.", "Adani"), ("Capgemini Engineering", "Capgemini Engineering"),
                           ("Mahindra and Mahindra Limited [Automotive and Farm Equipment Business]", "Mahindra"), ("Walmart Global Tech India", "Walmart"), ("Google India Pvt. Ltd.", "Google"), ("The Bajaj Group", "Bajaj")]:
            with self.subTest(name=name):
                self.assertEqual(names.on_list(name, legacy, RULES), want)
                self.assertEqual(names.classify(name, RULES)[0], want)
        for name in ["Citizen Labs", "Hero Vired", "Targetbay", "Olatech Labs", "Metabase", "Visage AI", "Vian Labs", "Applegate", "Hero Electronix Vired",
                     "Air Technologies", "Intellect Design", "Bainbridge", "Acme Labs", "Unknown Startup", "Old Mills Pvt Ltd", "Jiofy", "Eyewear Labs", "Uberall"]:
            with self.subTest(name=name):
                self.assertIsNone(names.on_list(name, legacy, RULES))
                self.assertIsNone(names.classify(name, RULES)[0])

    def test_subsidiaries_and_units_match_the_legacy_list(self):       # CMP-1: the reviewer's cases, plus the integrator's
        for name, want in [("Syneos Health Commercial Solutions", "Syneos Health"), ("Reliance Jio Infocomm Pvt Ltd", "Reliance Jio"), ("Adani Ports and SEZ", "Adani Ports"),
                           ("KPMG Assurance and Consulting Services LLP", "KPMG"), ("JSW MG Motor India Pvt Ltd", "JSW"), ("Godrej Agrovet", "Godrej"),
                           ("Bosch Power Tools", "Bosch"), ("JPMorgan Chase & Co.", "JPMorgan Chase"), ("HCLTech", "HCLTech"), ("Citibank", "Citibank"),
                           ("Citibank N.A.", "Citibank"), ("Bharti Airtel", "Bharti Airtel"), ("Tata Elxsi", "Tata"), ("ICICI Lombard", "ICICI"), ("HDFC ERGO", "HDFC"),
                           ("Bank of America Continuum India", "Bank of America"), ("J.P. Morgan Services India", "JPMorgan"), ("Nestlé India", "Nestle"),
                           ("TÜV SÜD South Asia", "TÜV SÜD"), ("Tata 1mg", "Tata"), ("Hero MotoCorp", "Hero"), ("Titan Company Limited", "Titan"),
                           ("Meta Platforms", "Meta"), ("Vi (Vodafone Idea)", "Vodafone Idea"), ("Shell India Markets Private Limited", "Shell")]:
            with self.subTest(name=name):
                self.assertEqual(names.classify(name, RULES)[0], want)
                p = company.profile(self.job(name, hints={"headcount": 40}), self.ctx)        # a small scraped head count never rescues it
                self.assertTrue(p["legacy_or_mnc"])
                self.assertEqual(company.assess(p, RULES)[0], "fail")
        # ... without breaking the traps: an entry that is an ordinary word, or one or two letters, still needs generic words after it
        for name in ["Hero Vired", "Hero Electronix Vired", "Apple Leisure Group", "Intel 471", "Target Hunt Partners", "Maruti Techlabs", "LG Balakrishnan & Bros",
                     "Meta Stack Labs", "Citi Fresh Foods Co", "Targetbay", "Uberall", "Jiofy", "Tataplay"]:
            with self.subTest(name=name):
                self.assertEqual(names.classify(name, RULES), (None, None))
        # the strict rule (used for the scaled-startup list) is unchanged: a foreign word after the entry is a different company
        self.assertIsNone(names.on_list("Syneos Health Commercial Solutions", RULES["company"]["legacy_or_mnc"], RULES))
        self.assertIsNone(names.on_list("Zomato Hyperpure Kitchens", RULES["company"]["scaled_startups"], RULES))

    def test_more_specific_list_entry_wins(self):
        rules = json.loads(json.dumps(RULES))
        rules["company"]["scaled_startups"] = ["Tata 1mg", "Zomato"]; rules["company"]["legacy_or_mnc"] = ["Tata", "Zomato"]
        self.assertEqual(names.classify("Tata 1mg", rules), (None, "Tata 1mg"))          # the longer entry
        self.assertEqual(names.classify("Tata Steel", rules), ("Tata", None))
        self.assertEqual(names.classify("Zomato", rules), ("Zomato", None))              # a tie goes to the MNC / legacy list
        rules["company"]["strict_names"] = ["tata"]
        self.assertEqual(names.classify("Tata Elxsi", rules), (None, None))              # strict names are read from rules when given

    def test_scaled_list_traps(self):
        scaled = RULES["company"]["scaled_startups"]
        for name in ["Zomato", "Zomato Limited", "Ola", "Ola Electric", "Cult Fit", "cult.fit", "Physics Wallah", "PhysicsWallah Pvt Ltd", "Policy Bazaar",
                     "Urban Company", "Urban Company Pvt Ltd", "Pine Labs", "Infra Market", "Razorpay Software Private Limited", "CRED", "Swiggy (Bundl Technologies)"]:
            with self.subTest(name=name):
                self.assertIsNotNone(names.on_list(name, scaled, RULES))
        for name in ["Olatech Labs", "Olaplex", "Urban Ladder", "Urban Health", "Pine", "Credgenics", "Zeptonow Foods", "Portera", "Navigate Labs", "Dream Sports Fantasy League XYZ", "Slicepay"]:
            with self.subTest(name=name):
                self.assertIsNone(names.on_list(name, scaled, RULES))

    def test_cache_key_matches_v1(self):
        for name, want in [("Humyn Labs", "humyn"), ("Adopt AI", "adopt"), ("30 Sundays", "30sundays"), ("Acme Technologies Pvt. Ltd.", "acme"), ("SquadStack.ai", "squadstack")]:
            self.assertEqual(names.key(name), want)

    def test_same_company_guard(self):
        self.assertTrue(names.same_company("GoodScore", "GoodScore"))
        self.assertTrue(names.same_company("Leucine - AI for Pharma", "Leucine"))
        self.assertTrue(names.same_company("Tipstat", "Tipstat Infotech"))
        self.assertFalse(names.same_company("Dept", "Department of Posts"))
        self.assertFalse(names.same_company("Arth", "Arthmate"))
        self.assertFalse(names.same_company("Slate", "Slate Digital Media"))

    def test_mesa_list(self):
        self.put("mesa", {"companies": [{"name": "Adopt AI", "key": "adopt", "aliases": []}, {"name": "Zepto", "key": "zepto", "aliases": ["KiranaKart"]}], "dropped": []})
        self.assertTrue(company.profile(self.job("Adopt AI"), self.ctx)["on_mesa_list"])
        self.assertTrue(company.profile(self.job("KiranaKart Technologies Pvt Ltd"), self.ctx)["on_mesa_list"])
        self.assertTrue(company.profile(self.job("Zepto - Quick Commerce"), self.ctx)["on_mesa_list"])
        self.assertFalse(company.profile(self.job("Zeptonow Foods"), self.ctx)["on_mesa_list"])
        self.assertFalse(company.profile(self.job("Acme Labs"), self.ctx)["on_mesa_list"])


# =============================================================== company
class CompanyTests(Base):
    def assess_case(self, c):
        hints = {k: c[k] for k in ("headcount", "founded", "company_type", "industry", "funding_stage") if c.get(k) is not None}
        p = company.profile(self.job(c["company"], hints=hints), self.ctx)
        if "on_mesa_list" in c:
            p["on_mesa_list"] = c["on_mesa_list"]
        return p, company.assess(p, RULES)

    def test_golden_cases(self):
        self.assertGreaterEqual(len(CASES["company"]), 29)
        for c in CASES["company"]:
            with self.subTest(case={k: v for k, v in c.items() if not k.startswith("_")}):
                p, (status, detail, notes) = self.assess_case(c)
                self.assertIn(status, c.get("status_any", [c.get("status")]))
                self.assertTrue(detail and isinstance(detail, str))
                if c.get("note"):
                    self.assertIn(c["note"], notes)
                if status == "unknown":
                    self.assertIn("Headcount not verified", notes)

    def test_profile_has_every_schema_key(self):
        p = company.profile(self.job("Unknown Startup"), self.ctx)
        doc = schema.EVALUATED_FIELDS["company_profile"]
        for k in company.PROFILE_KEYS:
            self.assertIn(f"'{k}'", doc)
        self.assertEqual(set(p), set(company.PROFILE_KEYS))
        self.assertEqual(doc.count("'"), 2 * len(company.PROFILE_KEYS))
        unknown = {k: v for k, v in p.items() if k not in ("name", "on_mesa_list", "scaled_startup", "legacy_or_mnc")}
        self.assertTrue(all(v is None for v in unknown.values()), unknown)

    def test_band_boundaries(self):
        for n, want in [(1, "1-10"), (10, "1-10"), (11, "11-50"), (50, "11-50"), (51, "51-200"), (200, "51-200"), (201, "201-500"), (500, "201-500"),
                        (501, "501-1,000"), (1000, "501-1,000"), (1001, "1,001-5,000"), (5000, "1,001-5,000"), (5001, "5,001-10,000"), (10000, "5,001-10,000"),
                        (10001, "10,001+"), (250000, "10,001+")]:
            self.assertEqual(company.band_for(n, RULES), want, n)
            self.assertIn(want, RULES["headcount_bands"])

    def test_cap_boundary_in_assess(self):
        for n, want in [(1000, "pass"), (1001, "fail")]:
            p = company.profile(self.job("Acme Labs", hints={"headcount": n}), self.ctx)
            status, detail, _ = company.assess(p, RULES)
            self.assertEqual(status, want)
            self.assertIn(f"{n:,} employees per LinkedIn (cap is 1,000)", detail)

    def test_size_text_from_other_boards(self):
        for raw, band in [("SIZE_51_200", "51-200"), ("51-200 employees", "51-200"), ("2-10 employees", "1-10"), ("10,001+ employees", "10,001+"),
                          ("SIZE_10001_PLUS", "10,001+"), ("1001-5000", "1,001-5,000"), ("501-1000", "501-1,000"), ("5000+", "5,001+"), ("1 employee", "1-10")]:
            p = company.profile(self.job("Acme Labs", source="cutshort", hints={"size_band": raw}), self.ctx)
            self.assertEqual(p["headcount_band"], band, raw)
            self.assertEqual(p["headcount_source"], "Cutshort")
        p = company.profile(self.job("Acme Labs", source="cutshort", hints={"size_band": "5000+"}), self.ctx)
        self.assertEqual(company.assess(p, RULES)[0], "fail")
        p = company.profile(self.job("Acme Labs", source="wellfound", hints={"size_band": "SIZE_51_200"}), self.ctx)
        self.assertEqual((p["headcount"], p["headcount_source"]), (None, "Wellfound"))
        status, detail, _ = company.assess(p, RULES)
        self.assertEqual((status, detail), ("pass", "51-200 employees per Wellfound (cap is 1,000)."))
        self.assertIsNone(company.parse_size("growing fast"))
        self.assertIsNone(company.parse_size(0))

    def test_ambitionbox_buckets(self):
        for lo, hi, band in [(51, 200, "51-200"), (1000, 5000, "1,001-5,000"), (5000, 10000, "5,001-10,000"), (10000, 50000, "10,001+"), (501, 1000, "501-1,000")]:
            self.assertEqual(company.band_for_range(lo, hi, RULES), band)
        self.assertEqual(company.band_for_range(50000, None, RULES), "10,001+")
        self.assertEqual(company.band_for_range(20, 100, RULES), "20-100")          # spans two bands: reported as it is, and still under the cap
        p = company.profile(self.job("Acme Labs", source="cutshort", hints={"size_band": "20-100"}), self.ctx)
        self.assertEqual(company.assess(p, RULES), ("pass", "20-100 employees per Cutshort (cap is 1,000).", []))

    def test_funding_stage_mapping(self):
        for raw, want in [("Seed", "Seed"), ("SEED", "Seed"), ("Pre-Seed", "Pre-seed"), ("PRE_SEED", "Pre-seed"), ("pre seed", "Pre-seed"), ("Series A", "Series A"),
                          ("SERIES_B", "Series B"), ("Series C", "Series C"), ("Series D", "Series D"), ("Series D1", "Series D"), ("Series E", "Late stage"),
                          ("Series F", "Late stage"), ("SERIES_H", "Late stage"), ("Pre-IPO", "Late stage"), ("Late Stage", "Late stage"), ("Unfunded", "Bootstrapped"),
                          ("Bootstrapped", "Bootstrapped"), ("Public", "Public"), ("IPO", "Public"), ("Pre-Series A", "Seed"), ("Pre Series B", "Series A"),
                          ("Angel", None), ("Acquired", None), ("Funding Raised", None), ("Conventional Debt", None), ("Grant (prize money)", None),
                          ("Private Equity", None), ("Deadpooled", None), ("", None), (None, None), ("Not found", None), ("Unlisted", None), ("Early Stage", None)]:
            with self.subTest(raw=raw):
                got = company.map_stage(raw, RULES)
                self.assertEqual(got, want)
                if got:
                    self.assertIn(got, RULES["funding_stages"])

    def test_funding_merge_and_sources(self):
        self.put("tx", {"goodscore": {"name": "Goodscore", "url": "https://tracxn.com/d/companies/goodscore/__x", "stage": "Unfunded", "raised_usd": None, "about": "Platform offering credit score management solutions", "founded": 2024, "employees": None},
                        "squadstack": {"name": "SquadStack", "url": "https://tracxn.com/d/companies/squadstack/__y", "stage": "Series B", "raised_usd": 24900000, "latest_round": "Series B", "latest_date": "Aug 08, 2025", "investors": "Bertelsmann", "founded": 2014, "employees": 187, "about": "Provider of AI-powered voice agents"},
                        "xoxoday": {"name": "Xoxoday", "url": "https://tracxn.com/d/companies/xoxoday/__z", "stage": "Acquired", "raised_usd": 101000000, "latest_round": "Series C", "latest_date": "Jan 14, 2026", "employees": 349, "about": "Rewards platform"},
                        "plainco": {"name": "PlainCo", "url": "https://tracxn.com/d/companies/plainco/__p", "stage": "Unfunded", "raised_usd": None, "about": "Maker of plain things"},
                        "angelco": {"name": "AngelCo", "url": "https://tracxn.com/d/companies/angelco/__a", "stage": "Angel", "raised_usd": 300000}})
        self.put("manual", {"_note": "hand-checked", "goodscore": {"raised_usd": 13000000, "source": "Business Standard", "url": "https://business-standard.com/x", "note": "Series A, Peak XV"}})
        p = company.profile(self.job("GoodScore"), self.ctx)        # a page saying 'unfunded' loses to a hand-checked round
        self.assertEqual((p["funding_stage"], p["raised_usd"], p["funding_source"], p["funding_url"]), ("Series A", 13000000, "Business Standard", "https://business-standard.com/x"))
        p = company.profile(self.job("SquadStack.ai"), self.ctx)
        self.assertEqual((p["funding_stage"], p["funding_source"], p["latest_round"], p["latest_round_date"], p["investors"]), ("Series B", "Tracxn", "Series B", "Aug 08, 2025", "Bertelsmann"))
        self.assertEqual((p["headcount"], p["headcount_band"], p["headcount_source"], p["founded"]), (187, "51-200", "Tracxn", 2014))
        self.assertEqual(p["about"], "Provider of AI-powered voice agents")
        p = company.profile(self.job("Xoxoday"), self.ctx)          # 'Acquired' is not a stage; the last round is
        self.assertEqual((p["funding_stage"], p["raised_usd"]), ("Series C", 101000000))
        p = company.profile(self.job("PlainCo"), self.ctx)
        self.assertEqual((p["funding_stage"], p["funding_source"]), ("Bootstrapped", "Tracxn"))
        p = company.profile(self.job("AngelCo"), self.ctx)          # money raised, but no stage we report: stage stays empty
        self.assertEqual((p["funding_stage"], p["raised_usd"], p["funding_source"]), (None, 300000, "Tracxn"))
        p = company.profile(self.job("Nobody Knows"), self.ctx)
        self.assertEqual((p["funding_stage"], p["raised_usd"], p["funding_source"], p["funding_url"]), (None, None, None, None))
        p = company.profile(self.job("Acme Labs", source="cutshort", url="https://cutshort.io/job/1", hints={"funding_stage": "Series E", "raised_usd": 90000000}), self.ctx)
        self.assertEqual((p["funding_stage"], p["funding_source"], p["funding_url"]), ("Late stage", "Cutshort", "https://cutshort.io/job/1"))

    def test_wellfound_zero_raised_is_not_bootstrapped(self):
        self.put("wff", {"zixflow": {"raised": 0, "size": "SIZE_51_200", "name": "Zixflow"}})
        p = company.profile(self.job("Zixflow", source="wellfound"), self.ctx)
        self.assertEqual((p["funding_stage"], p["raised_usd"], p["headcount_band"], p["headcount_source"]), (None, None, "51-200", "Wellfound"))

    def test_headcount_source_preference(self):
        url = "https://in.linkedin.com/company/acme-labs"
        li = {url: {"headcount": 698, "industry": "Software Development", "type": "Privately Held", "founded": 2019, "size": "201-500 employees", "v": 3}}
        tx = {"acme": {"name": "Acme Labs", "url": "https://tracxn.com/d/companies/acme/__a", "stage": "Seed", "employees": 410, "founded": 2018, "about": "Maker of rockets"}}
        ab = {"acme": {"name": "Acme Labs", "slug": "acme-labs", "hc_lo": 201, "hc_hi": 500, "founded": 2017}}
        wf = {"acme": {"name": "Acme Labs", "slug": "acme-labs", "pitch": "Rockets for everyone", "product": "Long text about rockets.", "size": "SIZE_11_50", "website": "https://acme.test", "url": "https://wellfound.com/company/acme-labs", "rounds": [{"type": "Series A", "usd": None, "date": "Feb 2022"}], "raised_usd": 5000000}}
        hints = {"headcount": 77, "about": "Board tagline"}
        self.put("wf", wf)
        p = company.profile(self.job("Acme Labs", source="cutshort", hints=hints), self.ctx)
        self.assertEqual((p["headcount"], p["headcount_band"], p["headcount_source"]), (None, "11-50", "Wellfound"))
        self.assertEqual((p["about"], p["about_long"], p["website"]), ("Rockets for everyone", "Long text about rockets.", "https://acme.test"))
        self.put("ab", ab)
        p = company.profile(self.job("Acme Labs", source="cutshort", hints=hints), self.ctx)
        self.assertEqual((p["headcount_band"], p["headcount_source"], p["founded"]), ("201-500", "AmbitionBox", 2017))
        self.put("tx", tx)
        p = company.profile(self.job("Acme Labs", source="cutshort", hints=hints), self.ctx)
        self.assertEqual((p["headcount"], p["headcount_source"], p["founded"]), (410, "Tracxn", 2018))
        self.assertEqual((p["funding_stage"], p["funding_source"]), ("Seed", "Tracxn"))
        self.put("li", li)
        p = company.profile(self.job("Acme Labs", source="linkedin", company_url=url + "?trk=public_jobs", hints=hints), self.ctx)
        self.assertEqual((p["headcount"], p["headcount_band"], p["headcount_source"], p["founded"]), (698, "501-1,000", "LinkedIn", 2019))
        self.assertEqual((p["industry"], p["company_type"]), ("Software Development", "Privately Held"))
        # with nothing cached, the board's own number is used and named
        self.tmp.joinpath(company.CACHE_FILES["wf"]).unlink(); self.tmp.joinpath(company.CACHE_FILES["ab"]).unlink()
        self.tmp.joinpath(company.CACHE_FILES["tx"]).unlink(); self.tmp.joinpath(company.CACHE_FILES["li"]).unlink()
        p = company.profile(self.job("Acme Labs", source="cutshort", hints=hints), self.ctx)
        self.assertEqual((p["headcount"], p["headcount_source"], p["about"]), (77, "Cutshort", "Board tagline"))

    def test_wrong_page_is_not_trusted(self):
        self.put("ab", {"slate": {"name": "Slate Digital Media Group", "slug": "slate", "hc_lo": 5000, "hc_hi": 10000, "founded": 1996}})
        self.put("tx", {"arth": {"name": "Arthmate", "url": "u", "stage": "Series B", "employees": 300}})
        self.put("wf", {"dept": {"name": "Department", "slug": "department", "pitch": "Something else", "size": "SIZE_1_10"}})
        for name in ("Slate", "Arth", "Dept"):
            p = company.profile(self.job(name), self.ctx)
            self.assertEqual((p["headcount_band"], p["funding_stage"], p["about"], p["founded"]), (None, None, None, None), name)

    def test_bad_v1_ambitionbox_records(self):
        self.put("ab", {"bigco": {"name": "BigCo", "hc_lo": 50000, "hc_hi": 1}, "hugeco": {"name": "HugeCo", "hc_lo": 1, "hc_hi": None}})
        self.assertEqual(company.profile(self.job("BigCo"), self.ctx)["headcount_band"], "10,001+")
        self.assertIsNone(company.profile(self.job("HugeCo"), self.ctx)["headcount_band"])      # '1 Lakh+' was stored as 1+: unusable

    def test_tiny_scraped_headcount_never_rescues_an_mnc(self):
        url = "https://www.linkedin.com/company/hewlett-packard-enterprise"
        self.put("li", {url: {"headcount": 1, "industry": "Software Development", "type": "Privately Held", "founded": 2015, "size": "1 employee", "v": 3}})
        self.put("mesa", {"companies": [{"name": "Hewlett Packard Enterprise", "key": names.key("Hewlett Packard Enterprise"), "aliases": []}]})
        p = company.profile(self.job("Hewlett Packard Enterprise", company_url=url), self.ctx)
        self.assertEqual((p["headcount"], p["legacy_or_mnc"], p["on_mesa_list"]), (1, True, True))
        status, detail, notes = company.assess(p, RULES)
        self.assertEqual(status, "fail")
        self.assertIn("MNC / legacy", detail)
        self.assertIn("On Mesa list", notes)

    def test_assess_rules(self):
        base = dict.fromkeys(company.PROFILE_KEYS)
        mk = lambda **kw: dict(base, **dict(dict(name="Acme Labs", on_mesa_list=False, scaled_startup=False, legacy_or_mnc=False), **kw))
        hc = dict(headcount=300, headcount_band="201-500", headcount_source="LinkedIn")
        self.assertEqual(company.assess(mk(**hc), RULES)[0], "pass")
        self.assertEqual(company.assess(mk(**hc, on_mesa_list=True), RULES), ("pass", "300 employees per LinkedIn (cap is 1,000).", ["On Mesa list"]))
        self.assertEqual(company.assess(mk(**hc, company_type="public company"), RULES)[0], "fail")
        self.assertEqual(company.assess(mk(**hc, company_type="Privately Held"), RULES)[0], "pass")
        self.assertEqual(company.assess(mk(**hc, company_type="Partnership"), RULES)[0], "pass")
        self.assertEqual(company.assess(mk(**hc, industry="Insurance"), RULES)[0], "fail")
        self.assertEqual(company.assess(mk(**hc, industry="Financial Services"), RULES)[0], "pass")
        self.assertEqual(company.assess(mk(**hc, industry="Investment Banking"), RULES)[0], "pass")
        self.assertEqual(company.assess(mk(**hc, industry="Software Development, IT Services and IT Consulting"), RULES)[0], "fail")
        self.assertEqual(company.assess(mk(**hc, founded=1999), RULES)[0], "fail")
        self.assertEqual(company.assess(mk(**hc, founded=2000), RULES)[0], "pass")
        st, detail, notes = company.assess(mk(headcount=4200, headcount_band="1,001-5,000", headcount_source="LinkedIn"), RULES)
        self.assertEqual((st, detail), ("fail", "4,200 employees per LinkedIn (cap is 1,000)."))
        # scaled startups: any size, any age, even when LinkedIn calls them a public company
        self.assertEqual(company.assess(mk(name="Zomato", scaled_startup=True, headcount=9000, headcount_source="LinkedIn", company_type="Public Company", founded=1999), RULES)[0], "pass")
        # ... but the MNC list wins over everything
        self.assertEqual(company.assess(mk(name="Amazon", legacy_or_mnc=True, scaled_startup=True, on_mesa_list=True, **hc), RULES)[0], "fail")
        # nothing verified
        st, detail, notes = company.assess(mk(funding_stage="Series A", funding_source="Tracxn", founded=2021, on_mesa_list=True), RULES)
        self.assertEqual((st, notes), ("unknown", ["Headcount not verified", "On Mesa list"]))
        self.assertEqual(detail, "Headcount not verified: no employee count for Acme Labs on LinkedIn, Tracxn, AmbitionBox or Wellfound. "
                                 "Known: founded 2021, funding stage Series A per Tracxn, on Mesa's company list.")
        # a bucket that straddles the cap proves nothing
        st, detail, notes = company.assess(mk(headcount_band="501-5,000", headcount_source="Naukri"), RULES)
        self.assertEqual((st, notes), ("unknown", ["Headcount not verified"]))

    def test_zero_headcount_is_not_a_size(self):                   # CMP-3
        p = dict.fromkeys(company.PROFILE_KEYS); p.update(name="Acme Labs", headcount=0, headcount_source="LinkedIn")
        st, detail, notes = company.assess(p, RULES)
        self.assertEqual(st, "unknown")
        self.assertNotIn("0 employees", detail)
        self.put("tx", {"acme": {"name": "Acme Labs", "url": "u", "stage": "Seed", "employees": 0}})
        self.assertIsNone(company.profile(self.job("Acme Labs"), self.ctx)["headcount"])

    def test_wellfound_bucket_near_the_cap_does_not_verify_on_its_own(self):
        mk = lambda **kw: dict(dict.fromkeys(company.PROFILE_KEYS), **dict(dict(name="Kidde Units", on_mesa_list=False, scaled_startup=False, legacy_or_mnc=False), **kw))
        st, detail, notes = company.assess(mk(headcount_band="501-1,000", headcount_source="Wellfound"), RULES)
        self.assertEqual((st, notes), ("unknown", ["Headcount not verified"]))
        self.assertIn("Wellfound lists 501-1,000 employees, a size the company declared itself", detail)
        # smaller buckets, counted sources, and Mesa's own list still pass
        self.assertEqual(company.assess(mk(headcount_band="201-500", headcount_source="Wellfound"), RULES)[0], "pass")
        self.assertEqual(company.assess(mk(headcount_band="501-1,000", headcount_source="AmbitionBox"), RULES)[0], "pass")
        self.assertEqual(company.assess(mk(headcount=800, headcount_band="501-1,000", headcount_source="LinkedIn"), RULES)[0], "pass")
        self.assertEqual(company.assess(mk(headcount_band="501-1,000", headcount_source="Wellfound", on_mesa_list=True), RULES)[0], "pass")
        rules = json.loads(json.dumps(RULES)); rules["company"]["self_declared_unverified_from"] = 201
        self.assertEqual(company.assess(mk(headcount_band="201-500", headcount_source="Wellfound"), rules)[0], "unknown")
        # end to end from a cache record: a unit of a big group that is not on any list
        self.put("wf", {"kiddeunits": {"name": "Kidde Units", "slug": "kidde-units", "pitch": "Fire safety", "size": "SIZE_501_1000", "url": "https://wellfound.com/company/kidde-units"}})
        j = self.job("Kidde Units", description="Kidde Units is hiring. MBA preferred.", description_complete=True)
        enrich.run([j], self.ctx)
        self.assertEqual(schema.status_of(j, "company"), "unknown")

    def test_scaled_startup_detail_does_not_quote_a_self_declared_size(self):      # CMP-2
        self.put("wf", {"cred": {"name": "CRED", "slug": "cred", "pitch": "Rewards", "size": "SIZE_1_10"}})
        st, detail, _ = company.assess(company.profile(self.job("CRED"), self.ctx), RULES)
        self.assertEqual((st, detail), ("pass", "CRED is on the scaled-startup list, which is kept at any size."))
        st, detail, _ = company.assess(company.profile(self.job("CRED", hints={"headcount": 1200}), self.ctx), RULES)
        self.assertEqual(detail, "CRED is on the scaled-startup list, which is kept at any size (1,200 employees per LinkedIn).")

    def test_unknown_detail_says_what_was_tried(self):
        li_url = "https://www.linkedin.com/company/acme-labs"
        self.put("ab", {"acme": {"miss": True, "checked": "2026-12-18"}})
        self.put("wf", {"acme": {"name": "Acme Labs", "slug": "acme-labs", "pitch": "Rockets", "size": None, "website": "https://acme.test"}})
        self.put("txu", {"Acme Labs": ["https://tracxn.com/d/companies/acme/__1"]})
        j = self.job("Acme Labs", company_url=li_url + "?trk=x", description="Acme Labs is hiring. MBA preferred.", description_complete=True)
        trail = company.lookup_trail(j, self.ctx)
        self.assertEqual(trail, f"LinkedIn: {li_url} not read yet; Tracxn: address known (https://tracxn.com/d/companies/acme/__1), not read yet; "
                                "AmbitionBox: no page found for this name (checked 2026-12-18); Wellfound: page read, no employee count on it")
        enrich.run([j], self.ctx)
        detail = next(c for c in j["checks"] if c["id"] == "company")["detail"]
        self.assertTrue(detail.startswith("Headcount not verified: no employee count for Acme Labs on LinkedIn, Tracxn, AmbitionBox or Wellfound."))
        self.assertIn("Known: website https://acme.test.", detail)
        self.assertIn("Tried: " + trail, detail)
        # nothing known at all, and a site in cooldown is named
        schema.write_json(self.tmp / "blocks.json", {"linkedin": {"at": "2026-12-19T10:00:00+05:30", "reason": "HTTP 429", "until": "2099-01-01T00:00:00+05:30"}})
        t2 = company.lookup_trail(self.job("Nobody Knows", company_url="https://www.linkedin.com/company/nobody"), self.ctx)
        self.assertIn("LinkedIn: https://www.linkedin.com/company/nobody not read yet (linkedin is left alone until 01 Jan 00:00 after: HTTP 429)", t2)
        self.assertIn("Tracxn: no page address found yet", t2)
        self.assertIn("AmbitionBox: not looked up yet", t2)
        self.assertIn("LinkedIn: no company page address known", company.lookup_trail(self.job("Nobody Knows", source="naukri"), self.ctx))

    def test_cap_and_year_come_from_rules(self):
        rules = json.loads(json.dumps(RULES)); rules["company"]["max_headcount"] = 200; rules["company"]["min_founded_year"] = 2010
        base = dict.fromkeys(company.PROFILE_KEYS)
        p = dict(base, name="Acme Labs", headcount=300, headcount_band="201-500", headcount_source="LinkedIn")
        self.assertEqual(company.assess(p, rules), ("fail", "300 employees per LinkedIn (cap is 200).", []))
        p = dict(base, name="Acme Labs", headcount=100, headcount_band="51-200", headcount_source="LinkedIn", founded=2005)
        self.assertEqual(company.assess(p, rules)[0], "fail")


# =============================================================== page parsers (saved, trimmed real pages)
class ParserTests(Base):
    def test_wellfound_company_page(self):
        r = pages.parse_wellfound(fx("wellfound_mudrex.html"), "mudrex")
        self.assertEqual((r["name"], r["slug"], r["pitch"]), ("Mudrex", "mudrex", "Building the 'investing layer' for crypto"))
        self.assertTrue(r["product"].startswith("Mudrex is on a mission to democratise investing"))
        self.assertEqual((r["raised_usd"], r["size"], r["website"]), (9750000, "SIZE_51_200", "http://www.mudrex.com"))
        self.assertEqual([x["type"] for x in r["rounds"]], ["Series A", "Seed", "Pre-Seed"])       # newest first
        self.assertEqual(r["rounds"][0]["date"], "Feb 2022")
        self.assertIn("Blockchain / Cryptocurrency", r["markets"])
        self.assertEqual(li := company.li_slug(r["linkedin_url"]), "mudrex", li)
        self.assertEqual(pages.parse_wellfound(fx("wellfound_mudrex.html"))["slug"], "mudrex")     # picks the page's own company, not a 'similar companies' stub
        self.assertIsNone(pages.parse_wellfound("<html><body>Just a moment...</body></html>"))
        self.assertIsNone(pages.parse_wellfound(""))

    def test_wellfound_record_feeds_the_profile(self):
        self.put("wf", {"mudrex": pages.parse_wellfound(fx("wellfound_mudrex.html"), "mudrex")})
        p = company.profile(self.job("Mudrex", source="wellfound"), self.ctx)
        self.assertEqual((p["headcount_band"], p["headcount_source"], p["funding_stage"], p["funding_source"], p["funding_url"], p["raised_usd"]),
                         ("51-200", "Wellfound", "Series A", "Wellfound", "https://wellfound.com/company/mudrex", 9750000))
        self.assertEqual((p["latest_round"], p["latest_round_date"], p["about"]), ("Series A", "Feb 2022", "Building the 'investing layer' for crypto"))
        self.assertEqual(company.assess(p, RULES), ("pass", "51-200 employees per Wellfound (cap is 1,000); Series A.", []))

    def test_tracxn_funded_company(self):
        r = pages.parse_tracxn(fx("tracxn_arth.html"), "https://tracxn.com/d/companies/arth/__c7")
        self.assertEqual((r["name"], r["stage"], r["raised_usd"], r["rounds"]), ("Arth", "Seed", 5070000, 6))
        self.assertEqual((r["latest_round"], r["latest_date"], r["founded"], r["employees"], r["hq"]), ("Seed", "Mar 29, 2020", 2012, 416, "Singapore, Singapore"))
        self.assertEqual(r["about"], "Offers construction contracting and engineering services")
        self.assertEqual(r["investors"], "Tata Projects, Startup-O and Modak")
        self.assertEqual(r["url"], "https://tracxn.com/d/companies/arth/__c7")

    def test_tracxn_unfunded_company(self):
        r = pages.parse_tracxn(fx("tracxn_stepsai.html"), "u")
        self.assertEqual((r["name"], r["stage"], r["raised_usd"], r["latest_round"], r["investors"]), ("Steps AI", "Unfunded", None, None, None))
        self.assertEqual((r["founded"], r["employees"], r["about"]), (2024, 29, "Platform developing multiple AI tools"))
        self.assertEqual(company.map_stage(r["stage"], RULES), "Bootstrapped")
        self.assertIsNone(pages.parse_tracxn("<html><head><title>Too Many Requests</title></head><body>429</body></html>", "u"))

    def test_linkedin_company_page(self):
        r = pages.parse_linkedin(fx("linkedin_mudrex.html"))
        self.assertEqual((r["name"], r["headcount"], r["industry"], r["type"], r["founded"], r["size"]),
                         ("Mudrex", 170, "Financial Services", "Privately Held", 2018, "51-200 employees"))
        self.assertEqual(r["website"], "http://www.mudrex.com")
        self.assertTrue(r["about"].startswith("Access markets across the globe from India"))
        self.assertIsNone(pages.linkedin_wall(200, "https://www.linkedin.com/company/mudrex", fx("linkedin_mudrex.html")))

    def test_linkedin_wall_detection(self):      # synthetic: no real wall page was captured (see docs/notes/C.md)
        self.assertTrue(pages.linkedin_wall(999, "https://www.linkedin.com/company/x", ""))
        self.assertTrue(pages.linkedin_wall(429, "https://www.linkedin.com/company/x", ""))
        self.assertTrue(pages.linkedin_wall(200, "https://www.linkedin.com/authwall?trk=bf&sessionRedirect=x", "<html><title>LinkedIn</title></html>"))
        self.assertTrue(pages.linkedin_wall(200, "https://www.linkedin.com/company/x", "<html><head><title>Sign Up | LinkedIn</title></head><body><form></form></body></html>"))
        self.assertIsNone(pages.parse_linkedin("<html><head><title>Sign Up | LinkedIn</title></head><body></body></html>"))

    def test_ambitionbox_overview_page(self):
        r = pages.parse_ambitionbox(fx("ambitionbox_goodscore.html"))
        self.assertEqual(r, {"name": "GoodScore", "hc_lo": 51, "hc_hi": 200, "founded": 2023, "hq": "Bengaluru, Karnataka, India"})
        self.assertIsNone(pages.parse_ambitionbox("<html><head><title>Page not found</title></head></html>"))
        for raw, want in [("51-200", (51, 200)), ("1k-5k", (1000, 5000)), ("10k-50k", (10000, 50000)), ("50k-1 Lakh", (50000, 100000)), ("1 Lakh+", (100000, None)),
                          ("501-1k", (501, 1000)), ("1-10", (1, 10)), ("--", (None, None))]:
            self.assertEqual(pages.ab_range(raw), want, raw)

    def test_company_websites(self):
        a = agency.read_website(fx("website_agency.html"), RULES)
        self.assertIs(a["sells_hiring"], True)
        self.assertIn("executive search", a["terms"])
        p = agency.read_website(fx("website_product.html"), RULES)
        self.assertEqual((p["sells_hiring"], p["terms"]), (False, []))
        one = agency.read_website("<html><head><title>Acme payments</title></head><body><h1>Payments for India</h1><p>" + "We build rails. " * 30
                                  + "Beware of recruitment fraud.</p></body></html>", RULES)
        self.assertEqual((one["sells_hiring"], one["where"]), (None, "body"))
        head = agency.read_website("<html><head><title>Acme | Executive Search Firm</title></head><body><p>" + "Leaders. " * 40 + "</p></body></html>", RULES)
        self.assertEqual((head["sells_hiring"], head["where"]), (True, "headline"))
        shell = agency.read_website("<html><head></head><body><script>app()</script></body></html>", RULES)
        self.assertIsNone(shell["sells_hiring"])


# =============================================================== agency
class AgencyTests(Base):
    def case_job(self, c):
        j = self.job(c["company"], description=c["jd"], description_complete=bool(c["jd"]))
        prof = company.profile(j, self.ctx)
        prof["industry"] = c.get("industry")
        return j, prof

    def test_golden_cases(self):
        self.assertGreaterEqual(len(CASES["agency"]), 9)
        for c in CASES["agency"]:
            with self.subTest(case={k: v for k, v in c.items() if not k.startswith("_")}):
                j, prof = self.case_job(c)
                if "website_sells_hiring" in c:
                    stub = {"checked": True, "sells_hiring": c["website_sells_hiring"],
                            "detail": "its website (stub) " + ("sells hiring services" if c["website_sells_hiring"] else "does not sell hiring services")}
                    with mock.patch.object(agency, "website_verdict", return_value=stub) as wv:
                        r = agency.assess(j, prof, self.ctx)
                    self.assertEqual(wv.call_count, 1)
                    self.assertEqual((r["website_checked"], r["website_sells_hiring"]), (True, c["website_sells_hiring"]))
                else:
                    r = agency.assess(j, prof, self.ctx)
                before_site = [s for s in r["signals"] if s["id"] != "website"]
                if "signals" in c:
                    self.assertEqual(len(before_site), c["signals"], r["signals"])
                self.assertGreaterEqual(len(r["signals"]), c.get("signals_min", 0))
                self.assertIn(r["status"], c.get("status_any", [c.get("status")]))
                for s in r["signals"]:
                    self.assertIn(s["id"], ("name", "industry", "jd", "many_roles", "website"))
                    self.assertIn(s["detail"], r["detail"])        # the detail lists every signal in plain words

    def test_name_terms_match_at_the_start_of_a_word(self):          # AGN-1, rules.agency.name_match = word_start
        self.assertEqual(RULES["agency"]["name_match"], "word_start")
        for name, hit in [("ABC Consultants", True), ("Michael Page Executive Search", True), ("Xpheno HR Solutions", True), ("Global Talent Partners", True),
                          ("ManpowerGroup India", True), ("TalentXO", True), ("Talentiser", True), ("talentumHR", True), ("Recruitmenturway", True),
                          ("Searchnet India", True), ("Talent500", True), ("Searchlight Health", True), ("SoTalent", True), ("Talentgigs", True),
                          ("Career Path HR Solution", False), ("Unsearchable Labs", False), ("Research Labs", False), ("Acme Labs", False),
                          ("Insearch of Flavours", False), ("Stalentis", False), ("Replacement Parts Co", False)]:
            self.assertEqual(bool(agency.name_signal(name, RULES)), hit, name)
        self.assertEqual(agency.name_signal("TalentXO", RULES)["detail"], "company name contains 'Talent'")

    def test_name_match_mode_comes_from_rules(self):
        whole = json.loads(json.dumps(RULES)); whole["agency"]["name_match"] = "whole_word"
        anywhere = json.loads(json.dumps(RULES)); anywhere["agency"]["name_match"] = "contains"
        self.assertIsNone(agency.name_signal("TalentXO", whole))
        self.assertTrue(agency.name_signal("Global Talent Partners", whole))
        self.assertIsNone(agency.name_signal("Unsearchable Labs", RULES))
        self.assertTrue(agency.name_signal("Unsearchable Labs", anywhere))

    def test_no_jd_no_industry_is_unknown_not_pass(self):            # AGN-2
        j = self.job("Zzyzx Unknown Co", description="", description_complete=False)
        r = agency.assess(j, company.profile(j, self.ctx), self.ctx)
        self.assertEqual((r["status"], r["signals"]), ("unknown", []))
        self.assertIn("no JD text and no industry", r["detail"])
        # ... but either a JD or an industry is enough to say 'no signals'
        j2 = self.job("Zzyzx Unknown Co", description="Zzyzx is hiring a PM.", description_complete=True)
        self.assertEqual(agency.assess(j2, company.profile(j2, self.ctx), self.ctx)["status"], "pass")
        p = company.profile(j, self.ctx); p["industry"] = "Software Development"
        self.assertEqual(agency.assess(j, p, self.ctx)["status"], "pass")
        # a readable website settles it when nothing else can be read
        ctx = self.make_ctx(live=True)
        p = company.profile(j, ctx); p["website"] = "https://zzyzx.test"
        with mock.patch.object(pages, "http_get", side_effect=lambda url, timeout=30: (200, url, fx("website_product.html"))):
            r = agency.assess(j, p, ctx)
        self.assertEqual((r["status"], r["website_checked"], r["website_sells_hiring"]), ("pass", True, False))
        p["website"] = "https://zzyzx-hr.test"
        with mock.patch.object(pages, "http_get", side_effect=lambda url, timeout=30: (200, url, fx("website_agency.html"))):
            r = agency.assess(j, p, ctx)
        self.assertEqual((r["status"], [x["id"] for x in r["signals"]]), ("review", ["website"]))

    def test_jd_phrases_come_from_rules(self):                       # J-9
        for jd, phrase in [("This role is for one of the Weekday's clients.", "for one of the"), ("This role is with one of Weekday’s clients", "weekday's clients"),
                           ("Our client is a Series B fintech.", "our client"), ("The client is a listed NBFC.", "client is a"), ("A client of ours needs a PM.", "client of ours"),
                           ("Role with a client company in Pune.", "client company"), ("Role with one of our clients in Pune.", "one of our clients")]:
            got = agency.jd_signal(self.job("Acme Labs", description=jd, description_complete=True), RULES)
            self.assertIsNotNone(got, jd)
            self.assertIn(phrase, RULES["agency"]["jd_phrases"])
            self.assertEqual(got["detail"], f"the JD says '{phrase}'", jd)
        rules = json.loads(json.dumps(RULES)); rules["agency"]["jd_phrases"] = ["mystery employer"]
        self.assertIsNone(agency.jd_signal(self.job("Acme Labs", description="Our client is a fintech.", description_complete=True), rules))
        self.assertTrue(agency.jd_signal(self.job("Acme Labs", description="A mystery employer needs a PM.", description_complete=True), rules))

    def test_confidential_about_pay_or_information_is_not_a_signal(self):      # AGN-3
        for jd in ("Salary: Confidential (based on experience)", "You will handle confidential information.", "CTC - confidential", "Maintain strictly confidential records."):
            self.assertIsNone(agency.jd_signal(self.job("Acme Labs", description="Acme Labs. " + jd, description_complete=True), RULES), jd)
        for jd in ("Company: Confidential. A leading unicorn is hiring.", "Confidential search for a CXO.", "Client name is confidential."):
            self.assertIsNotNone(agency.jd_signal(self.job("Acme Labs", description=jd, description_complete=True), RULES), jd)

    def test_placeholder_employer_name_is_a_signal(self):
        for name in ("Confidential", "Stealth Startup", "Hiring for Important Client"):
            got = agency.jd_signal(self.job(name, description="", description_complete=False), RULES)
            self.assertEqual(got["id"], "jd", name)
            self.assertIn("not named", got["detail"])
        self.assertIsNone(agency.jd_signal(self.job("ClientEarth Labs", description="", description_complete=False), RULES))

    def test_jd_that_never_names_the_company(self):
        self.assertEqual(RULES["agency"].get("min_jd_chars_for_name_signal", agency.DEFAULT_MIN_JD_CHARS), 600)
        para = "We are a fast-growing fintech hiring a Program Manager to run lending operations across India. "
        long_jd = para * 8                                      # 760 characters after whitespace is normalised
        j = self.job("Zinka Logistics Solutions", description=long_jd, description_complete=True)
        got = agency.jd_signal(j, RULES)
        self.assertEqual((got["id"], got["detail"]), ("jd", "the JD (760 characters) never names the company"))
        j["description_complete"] = False                       # a partial JD cannot prove that
        self.assertIsNone(agency.jd_signal(j, RULES))
        # the integrator's case: a short JD that simply does not repeat the name is not a signal
        short = self.job("Zinka Logistics Solutions", description=para * 3, description_complete=True)
        self.assertLess(len(para * 3), 600)
        self.assertIsNone(agency.jd_signal(short, RULES))
        r = agency.assess(short, company.profile(short, self.ctx), self.ctx)
        self.assertEqual((r["status"], r["signals"]), ("pass", []))
        # the threshold is read from rules
        rules = json.loads(json.dumps(RULES)); rules["agency"]["min_jd_chars_for_name_signal"] = 100
        self.assertIsNotNone(agency.jd_signal(short, rules))
        # every normalised form of the name counts as naming it
        for jd in ("At Zinka we move freight.", "Join ZINKA's strategy team.", "zinkalogistics.com is hiring.", "ZinkaLogistics is hiring."):
            self.assertIsNone(agency.jd_signal(self.job("Zinka Logistics Solutions", description=jd + " " + long_jd, description_complete=True), RULES), jd)
        for name, jd in [("Leucine - AI for Pharma", "Leucine is building the AI layer for pharma manufacturing."), ("Infra.Market", "About InfraMarket: we sell cement."),
                         ("Cult.fit", "At cultfit you will own growth."), ("Physics Wallah Pvt Ltd", "PhysicsWallah (PW) is India's largest edtech."),
                         ("Tata Consultancy Services", "TCS is hiring a Program Manager in Pune."), ("The Souled Store Private Limited", "the souled store sells merch.")]:
            self.assertIsNone(agency.jd_signal(self.job(name, description=jd + " " + long_jd, description_complete=True), RULES), name)
        j = self.job("Acme Labs", description="We sell rockets. Learn more at getrockets.com. " + long_jd, description_complete=True, hints={"website": "https://www.getrockets.com"})
        self.assertIsNone(agency.jd_signal(j, RULES))           # named through its website
        self.assertIsNone(agency.jd_signal(self.job("Acme Labs", description="", description_complete=True), RULES))

    def test_many_roles_signal(self):
        mk = lambda **h: self.job("Acme Labs", source="cutshort", hints=h)
        self.assertEqual(agency.many_roles_signal(mk(hiring_for_client=True), RULES)["id"], "many_roles")
        self.assertEqual(agency.jd_signal(self.job("Acme Labs", source="iimjobs", hints={"confidential": True}), RULES)["id"], "jd")
        self.assertTrue(agency.industry_signal({"industry": "Staffing & Recruiting"}, RULES))        # AGN-4
        self.assertIsNone(agency.many_roles_signal(mk(hiring_for_client=False, open_roles=3), RULES))
        self.assertIsNone(agency.many_roles_signal(mk(open_roles=40), RULES))        # a count alone is not 'unrelated'
        roles = [{"title": f"Role {i}", "location": c, "industry": "Fintech"} for i, c in enumerate(["Pune", "Mumbai", "Delhi", "Hyderabad", "Kochi"] * 3)]
        self.assertIn("5 cities", agency.many_roles_signal(mk(open_roles=roles), RULES)["detail"])
        self.assertIsNone(agency.many_roles_signal(mk(open_roles=roles[:14]), RULES))    # under min_open_roles
        same_city = [{"title": f"Role {i}", "location": "Pune"} for i in range(20)]
        self.assertIsNone(agency.many_roles_signal(mk(open_roles=same_city), RULES))
        self.assertIn("4 unrelated industries", agency.many_roles_signal(mk(open_roles=20, open_role_industries=["Pharma", "Fintech", "Retail", "Steel"]), RULES)["detail"])

    def test_two_signals_fail_without_opening_the_website(self):
        j = self.job("Recrew Talent", description="Our client is a Series B fintech.", description_complete=True, hints={"website": "https://recrew.test"})
        with mock.patch.object(agency, "website_verdict") as wv:
            r = agency.assess(j, {"name": "Recrew Talent", "industry": "Staffing and Recruiting", "website": "https://recrew.test"}, self.make_ctx(live=True))
        wv.assert_not_called()
        self.assertEqual((r["status"], len(r["signals"]), r["website_checked"]), ("fail", 3, False))
        self.assertEqual(r["detail"], "3 agency signals: company name contains 'Talent'; its industry is listed as Staffing and Recruiting; the JD says 'our client'.")

    def test_one_signal_website_paths(self):
        ctx = self.make_ctx(live=True)
        j = self.job("Bain Consulting Group", hints={"website": "https://www.bainconsulting.test/about"})
        prof = {"name": j["company"], "industry": None, "website": "https://www.bainconsulting.test/about"}
        calls = []

        def fake(html_or_status):
            def get(url, timeout=30):
                calls.append(url)
                return html_or_status if isinstance(html_or_status, tuple) else (200, url, html_or_status)
            return get
        # 1. site cannot be opened -> review, and the failure is not remembered as a verdict
        with mock.patch.object(pages, "http_get", side_effect=fake((None, "u", "URLError: connection reset"))):
            r = agency.assess(j, prof, ctx)
        self.assertEqual((r["status"], r["website_checked"], r["website_sells_hiring"]), ("review", False, None))
        self.assertIn("could not be opened", r["detail"])
        self.assertEqual(calls, ["https://www.bainconsulting.test/"])               # the homepage, once
        rec = schema.read_json(self.tmp / agency.WEBSITE_CACHE)["bainconsulting.test"]
        self.assertNotIn("sells_hiring", rec)
        with mock.patch.object(pages, "http_get", side_effect=fake(fx("website_product.html"))):
            agency.assess(j, prof, ctx)
        self.assertEqual(len(calls), 1)                                             # same day: not retried
        # 2. a later day: retried; sells something else -> pass with the reason
        ctx.today = date(2026, 12, 20)
        with mock.patch.object(pages, "http_get", side_effect=fake(fx("website_product.html"))):
            r = agency.assess(j, prof, ctx)
            r2 = agency.assess(j, prof, ctx)
        self.assertEqual(len(calls), 2)                                             # fetched once, then served from cache
        self.assertEqual((r["status"], r["website_checked"], r["website_sells_hiring"]), ("pass", True, False))
        self.assertEqual(r["detail"], "One agency signal (company name contains 'Consulting'), but its website (bainconsulting.test) does not sell hiring services, so it is kept.")
        self.assertEqual(r2["status"], "pass")
        # 3. sells hiring -> second signal -> fail
        j2 = self.job("Talentedge Search", hints={"website": "abcconsultants.test"})
        with mock.patch.object(pages, "http_get", side_effect=fake(fx("website_agency.html"))):
            r = agency.assess(j2, {"name": j2["company"], "industry": None, "website": "abcconsultants.test"}, ctx)
        self.assertEqual((r["status"], [s["id"] for s in r["signals"]], r["website_sells_hiring"]), ("fail", ["name", "website"], True))
        # 4. offline, or no website known -> review
        r = agency.assess(self.job("Orbit Consulting", hints={"website": "https://orbit.test"}), {"name": "Orbit Consulting", "website": "https://orbit.test"}, self.ctx)
        self.assertEqual((r["status"], r["website_checked"]), ("review", False))
        r = agency.assess(self.job("Orbit Consulting"), {"name": "Orbit Consulting", "website": None}, ctx)
        self.assertEqual(r["status"], "review")
        self.assertIn("no company website is known", r["detail"])
        # 5. fetch=False (job already rejected) never opens a site
        r = agency.assess(self.job("Orbit Consulting", hints={"website": "https://orbit2.test"}), {"name": "Orbit Consulting", "website": "https://orbit2.test"}, ctx, fetch=False)
        self.assertEqual(r["status"], "review")
        self.assertEqual(len(calls), 3)

    def test_industry_signal_uses_rules(self):
        for ind, hit in [("Staffing and Recruiting", True), ("Human Resources Services", True), ("human resources", True), ("Business Consulting and Services", False), (None, False),
                         ("Software Development, Staffing and Recruiting", True), ("Staffing and Recruiting and Human Resources Services", True), ("Technology, Information and Internet", False)]:
            self.assertEqual(bool(agency.industry_signal({"industry": ind}, RULES)), hit, ind)


# =============================================================== lookups (fake network)
class FakeWeb:
    """Stands in for pages.http_get: {url prefix: (status, body)}; records every call."""
    def __init__(self, routes, default=(404, "")):
        self.routes, self.default, self.calls = routes, default, []

    def __call__(self, url, timeout=30):
        self.calls.append(url)
        for prefix, (status, body) in self.routes.items():
            if url.startswith(prefix):
                return status, url, body
        return self.default[0], url, self.default[1]


class LookupTests(Base):
    def web(self, routes, default=(404, "")):
        w = FakeWeb(routes, default)
        p = mock.patch.object(pages, "http_get", side_effect=w)
        p.start(); self.addCleanup(p.stop)
        return w

    def test_offline_makes_no_calls(self):
        stats = company.lookup([self.job("Mudrex")], self.ctx)        # http_get raises if touched
        self.assertEqual((stats["live"], stats["companies"], stats["wellfound"]), (False, 1, None))

    def test_full_chain_fills_the_profile_and_resumes_from_cache(self):
        ctx = self.make_ctx(live=True)
        self.put("txu", {"Mudrex": ["https://tracxn.com/d/companies/mudrex/__abc"]})
        tx_page = fx("tracxn_arth.html").replace("Arth", "Mudrex")
        w = self.web({"https://wellfound.com/company/mudrex": (200, fx("wellfound_mudrex.html")),
                      "https://www.linkedin.com/company/mudrex": (200, fx("linkedin_mudrex.html")),
                      "https://tracxn.com/d/companies/mudrex/__abc": (200, tx_page)})
        jobs = [self.job("Mudrex", source="iimjobs"), self.job("Mudrex", source="naukri")]
        stats = company.lookup(jobs, ctx)
        self.assertEqual(stats["companies"], 1)
        self.assertEqual(stats["wellfound"], {"pages": 1, "found": 1, "not_found": 0, "stopped": None})
        # Wellfound gave size, stage and pitch, so AmbitionBox and Tracxn had nothing left to look up. Its size bucket is self-declared, so it
        # was confirmed on the LinkedIn page whose address the Wellfound page gave.
        self.assertEqual((stats["ambitionbox"]["pages"], stats["linkedin"]["pages"], stats["tracxn"]["pages"], stats["lookups_made"]), (0, 1, 0, 2))
        p = company.profile(jobs[0], ctx)
        self.assertEqual((p["headcount"], p["headcount_band"], p["headcount_source"]), (170, "51-200", "LinkedIn"))
        self.assertEqual((p["funding_stage"], p["about"]), ("Series A", "Building the 'investing layer' for crypto"))
        n = len(w.calls)
        stats = company.lookup(jobs, ctx)                               # second run: everything is cached
        self.assertEqual((len(w.calls), stats["lookups_made"]), (n, 0))
        self.assertEqual((ctx.used("wellfound", "company_views"), ctx.used("wellfound", "pages")), (1, 0))      # its own budget, not the listing pages (R2 M5)
        self.assertEqual(stats["errors"], [])

    def test_order_and_fallthrough(self):
        ctx = self.make_ctx(live=True)
        self.put("txu", {"GoodScore": ["https://tracxn.com/d/companies/goodscore/__1"]})
        li_url = "https://in.linkedin.com/company/goodscoreapp"
        w = self.web({"https://www.ambitionbox.com/overview/goodscore-overview": (200, fx("ambitionbox_goodscore.html")),
                      "https://tracxn.com/d/companies/goodscore/__1": (200, fx("tracxn_stepsai.html").replace("Steps AI", "GoodScore"))})
        job = self.job("GoodScore", company_url=li_url)
        stats = company.lookup([job], ctx)
        self.assertEqual([u.split("/")[2] for u in w.calls], ["wellfound.com", "www.ambitionbox.com", "in.linkedin.com", "tracxn.com"])
        self.assertTrue(schema.read_json(self.tmp / "li_company.json")[li_url]["miss"])       # 404: that page does not exist
        self.assertEqual((stats["wellfound"]["not_found"], stats["ambitionbox"]["found"], stats["tracxn"]["found"]), (1, 1, 1))
        self.assertTrue(schema.read_json(self.tmp / "wf_company.json")["goodscore"]["miss"])
        p = company.profile(job, ctx)
        self.assertEqual((p["headcount"], p["headcount_band"], p["headcount_source"]), (29, "11-50", "Tracxn"))           # Tracxn outranks AmbitionBox
        self.assertEqual((p["funding_stage"], p["funding_source"], p["about"]), ("Bootstrapped", "Tracxn", "Platform developing multiple AI tools"))

    def test_network_failure_is_never_recorded_as_not_found(self):
        ctx = self.make_ctx(live=True)
        self.put("txu", {"Acme Labs": ["https://tracxn.com/d/companies/acme/__1"]})
        w = self.web({}, default=(None, "URLError: timed out"))
        stats = company.lookup([self.job("Acme Labs", company_url="https://www.linkedin.com/company/acme-labs")], ctx, search=False)
        self.assertGreater(len(w.calls), 0)
        for f in ("wf_company.json", "ab_company.json", "li_company.json", "tracxn.json"):
            self.assertFalse((self.tmp / f).exists(), f)
        self.assertEqual(stats["wellfound"]["not_found"], 0)

    def test_tracxn_429_stops_and_records_nothing(self):
        ctx = self.make_ctx(live=True)
        self.put("wf", {"aaa": {"miss": True}, "bbb": {"miss": True}}); self.put("ab", {"aaa": {"miss": True}, "bbb": {"miss": True}})
        self.put("txu", {"Aaa": ["https://tracxn.com/d/companies/aaa/__1"], "Bbb": ["https://tracxn.com/d/companies/bbb/__1"]})
        w = self.web({"https://tracxn.com/": (429, "")})
        stats = company.lookup([self.job("Aaa"), self.job("Bbb")], ctx, search=False)
        self.assertEqual(len(w.calls), 1)                               # stopped at the first 429: the second company was not tried
        self.assertEqual(stats["tracxn"]["stopped"], "blocked (HTTP 429)")
        self.assertFalse((self.tmp / "tracxn.json").exists())

    def blocks_file(self):
        return schema.read_json(self.tmp / "blocks.json", {})

    def test_after_a_429_from_linkedin_nothing_more_is_sent_to_it(self):            # R2 H5
        ctx = self.make_ctx(live=True)
        ks = ["aaa", "bbb", "ccc", "ddd"]
        for f in ("wf", "ab", "tx"):
            self.put(f, {k: {"miss": True} for k in ks})
        w = self.web({"https://www.linkedin.com/company/": (429, "")})
        jobs = [self.job(k.capitalize(), company_url=f"https://www.linkedin.com/company/{k}") for k in ks]
        stats = company.lookup(jobs, ctx)
        li_calls = [u for u in w.calls if "linkedin.com" in u]
        self.assertEqual(len(li_calls), 1)                              # the 429 itself; exactly zero after it
        self.assertEqual(stats["linkedin"]["stopped"], "blocked (HTTP 429)")
        self.assertFalse((self.tmp / "li_company.json").exists())      # a block is never recorded as 'not found'
        entry = self.blocks_file()["linkedin"]
        self.assertEqual(set(entry), {"at", "reason", "until"})
        self.assertIn("429", entry["reason"])
        from datetime import datetime
        hours = (datetime.fromisoformat(entry["until"]) - datetime.fromisoformat(entry["at"])).total_seconds() / 3600
        self.assertEqual(hours, RULES["pacing"]["block_cooldown_hours"])
        self.assertTrue(any("linkedin: blocked (HTTP 429)" in e for e in stats["errors"]))
        # the same run again, a brand-new Ctx (another process, another run), and enrich.run: still zero requests
        for c in (ctx, self.make_ctx(live=True)):
            stats = company.lookup(jobs, c)
            self.assertEqual(len([u for u in w.calls if "linkedin.com" in u]), 1)
            self.assertEqual(stats["linkedin"]["pages"], 0)
            self.assertIn("not attempted: linkedin is left alone until", stats["linkedin"]["stopped"])
            self.assertTrue(any("companies were not looked up there" in e for e in stats["errors"]))
        for j in jobs:
            j.update(description=f"{j['company']} is hiring. MBA preferred.", description_complete=True)
        out = enrich.run(jobs, self.make_ctx(live=True))
        self.assertEqual(len([u for u in w.calls if "linkedin.com" in u]), 1)
        self.assertTrue(any(e.startswith("lookup: linkedin: not attempted") for e in out["errors"]), out["errors"])
        detail = next(c for c in jobs[0]["checks"] if c["id"] == "company")["detail"]
        self.assertIn("linkedin is left alone until", detail)             # the reviewer sees why the head count is missing

    def test_a_block_recorded_by_a_board_stops_enrichment_before_the_first_request(self):   # R2 H5, the other direction
        ctx = self.make_ctx(live=True)
        self.put("wf", {"aaa": {"miss": True}}); self.put("ab", {"aaa": {"miss": True}}); self.put("tx", {"aaa": {"miss": True}})
        schema.write_json(self.tmp / "blocks.json", {"linkedin": {"at": "2026-12-19T10:00:00+05:30", "reason": "HTTP 429 on the 3rd search", "until": "2099-01-01T00:00:00+05:30"}})
        w = self.web({"https://www.linkedin.com/company/": (200, fx("linkedin_mudrex.html"))})
        stats = company.lookup([self.job("Aaa", company_url="https://www.linkedin.com/company/aaa")], ctx)
        self.assertEqual(w.calls, [])
        self.assertIn("HTTP 429 on the 3rd search", stats["linkedin"]["stopped"])
        # an expired block no longer stops anything
        schema.write_json(self.tmp / "blocks.json", {"linkedin": {"at": "2020-01-01T00:00:00+05:30", "reason": "old", "until": "2020-01-01T12:00:00+05:30"}})
        company.lookup([self.job("Aaa", company_url="https://www.linkedin.com/company/aaa")], self.make_ctx(live=True))
        self.assertEqual(len(w.calls), 1)
        # an unreadable block file means 'leave everything alone'
        (self.tmp / "blocks.json").write_text("{not json", encoding="utf-8")
        stats = company.lookup([self.job("Bbb", company_url="https://www.linkedin.com/company/bbb")], self.make_ctx(live=True))
        self.assertEqual(len(w.calls), 1)
        self.assertTrue(all((stats[s] or {}).get("pages", 0) == 0 for s in ("wellfound", "ambitionbox", "linkedin", "tracxn")))

    def test_block_memory_works_without_the_shared_helper(self):
        from mesa.enrich import blocks
        ctx = self.make_ctx(live=True)
        with mock.patch.object(blocks, "_common", return_value=None):          # as if mesa.sources.common had no block functions
            self.assertIsNone(blocks.reason(ctx, "tracxn"))
            blocks.record(ctx, "tracxn", "HTTP 429")
            self.assertEqual(set(self.blocks_file()["tracxn"]), {"at", "reason", "until"})
            self.assertIn("after: HTTP 429", blocks.reason(self.make_ctx(live=True), "tracxn"))
            self.assertIsNone(blocks.reason(self.make_ctx(live=True), "linkedin"))

    def test_walls_and_challenges_on_other_sites_are_recorded_too(self):
        cases = [("wellfound", "https://wellfound.com/", (403, "")),
                 ("ambitionbox", "https://www.ambitionbox.com/", (200, "<html><head><title>Just a moment...</title></head><body></body></html>")),
                 ("linkedin", "https://www.linkedin.com/", (200, "<html><head><title>Sign Up | LinkedIn</title></head><body><form></form></body></html>")),
                 ("tracxn", "https://tracxn.com/", (429, ""))]
        for site, prefix, answer in cases:
            with self.subTest(site=site):
                shutil.rmtree(self.tmp); self.tmp.mkdir()
                ctx = self.make_ctx(live=True)
                self.put("txu", {"Aaa": ["https://tracxn.com/d/companies/aaa/__1"], "Bbb": ["https://tracxn.com/d/companies/bbb/__1"]})
                for f in ("wf", "ab", "tx"):
                    if f != {"wellfound": "wf", "ambitionbox": "ab", "tracxn": "tx"}.get(site):
                        self.put(f, {"aaa": {"miss": True}, "bbb": {"miss": True}})
                w = self.web({prefix: answer})
                jobs = [self.job(n, company_url=f"https://www.linkedin.com/company/{n.lower()}") for n in ("Aaa", "Bbb")]
                stats = company.lookup(jobs, ctx, search=False)
                self.assertEqual(len([u for u in w.calls if u.startswith(prefix)]), 1, w.calls)
                self.assertIn(site, self.blocks_file())
                self.assertTrue(stats[site]["stopped"].startswith("blocked ("), stats[site])
                self.assertEqual(stats[site]["found"] + stats[site]["not_found"], 0)

    def test_duckduckgo_searches_are_budgeted_and_a_challenge_is_remembered(self):  # R2 M17
        from mesa.enrich import blocks
        ctx = self.make_ctx(live=True)
        n = company.DEFAULT_SEARCHES_PER_RUN + 5
        names_ = [f"Zq{chr(97 + i // 26)}{chr(97 + i % 26)}x Robotics" for i in range(n)]
        self.put("wf", {names.key(x): {"miss": True} for x in names_}); self.put("ab", {names.key(x): {"miss": True} for x in names_})
        w = self.web({"https://html.duckduckgo.com/": (200, "<html><body>No results.</body></html>")})
        stats = company.lookup([self.job(x) for x in names_], ctx)
        cap = ctx.limits("duckduckgo").get("max_searches_per_run", company.DEFAULT_SEARCHES_PER_RUN)
        self.assertEqual(len(w.calls), cap)
        self.assertEqual((stats["tracxn"]["searches"], ctx.used("duckduckgo", "searches")), (cap, cap))
        self.assertEqual(stats["tracxn"]["search_stopped"], "search budget for this run is used up")
        self.assertEqual(len(schema.read_json(self.tmp / "tracxn_urls.json")), cap)        # 'searched, nothing found' is remembered; the rest are left for later
        # the limit is read from rules when the key exists
        rules = json.loads(json.dumps(RULES)); rules["pacing"]["duckduckgo"] = {"max_searches_per_run": 2, "delay_seconds": [0, 0]}
        shutil.rmtree(self.tmp); self.tmp.mkdir()
        ctx2 = self.make_ctx(live=True); ctx2.rules = rules
        self.put("wf", {names.key(x): {"miss": True} for x in names_}); self.put("ab", {names.key(x): {"miss": True} for x in names_})
        w.calls.clear()
        company.lookup([self.job(x) for x in names_], ctx2)
        self.assertEqual(len(w.calls), 2)
        # a bot challenge: one request, remembered, and the next run does not search at all
        shutil.rmtree(self.tmp); self.tmp.mkdir()
        ctx3 = self.make_ctx(live=True)
        self.put("wf", {names.key(x): {"miss": True} for x in names_}); self.put("ab", {names.key(x): {"miss": True} for x in names_})
        w.routes = {"https://html.duckduckgo.com/": (202, "<html>Unfortunately, bots use DuckDuckGo too. Please complete the following challenge</html>")}
        w.calls.clear()
        stats = company.lookup([self.job(x) for x in names_], ctx3)
        self.assertEqual(len(w.calls), 1)
        self.assertIn("duckduckgo", self.blocks_file())
        self.assertTrue(any(e.startswith("duckduckgo: blocked") for e in stats["errors"]))
        self.assertFalse((self.tmp / "tracxn_urls.json").exists())
        stats = company.lookup([self.job(x) for x in names_], self.make_ctx(live=True))
        self.assertEqual(len(w.calls), 1)
        self.assertIn("not attempted: duckduckgo is left alone until", stats["tracxn"]["search_stopped"])

    def test_every_lookup_failure_is_reported_and_one_bad_company_never_stops_the_rest(self):
        ctx = self.make_ctx(live=True)
        self.put("txu", {"Goodco": ["https://tracxn.com/d/companies/goodco/__1"], "Badco": ["https://tracxn.com/d/companies/badco/__1"]})
        real = pages.parse_wellfound

        def touchy(page, slug=None):
            if slug and "badco" in slug:
                raise ValueError("boom")
            return real(page, slug)
        self.web({"https://wellfound.com/company/badco": (200, "<html>x</html>"),
                  "https://wellfound.com/company/goodco": (200, fx("wellfound_mudrex.html").replace("Mudrex", "Goodco").replace("mudrex", "goodco")),
                  "https://www.ambitionbox.com/": (None, "URLError: timed out"),
                  "https://tracxn.com/d/companies/badco": (500, ""),
                  "https://tracxn.com/d/companies/goodco": (200, fx("tracxn_arth.html").replace("Arth", "Goodco"))})
        jobs = [self.job("Badco", description="Badco is hiring. MBA preferred.", description_complete=True),
                self.job("Goodco", description="Goodco is hiring. MBA preferred.", description_complete=True)]
        with mock.patch.object(pages, "parse_wellfound", side_effect=touchy):
            out = enrich.run(jobs, ctx)                                         # must not raise
        errs = out["errors"]
        self.assertTrue(any("wellfound: lookup failed for 'Badco' (ValueError: boom)" in e for e in errs), errs)
        self.assertTrue(any("ambitionbox:" in e and "could not be read" in e and "nothing recorded" in e for e in errs), errs)
        self.assertTrue(any("tracxn:" in e and "HTTP 500" in e for e in errs), errs)
        self.assertTrue(all(e.startswith("lookup: ") for e in errs))
        self.assertEqual(out["lookups"]["errors"], [e[len("lookup: "):] for e in errs])
        # the good company was still looked up and both jobs have all three checks
        self.assertEqual(jobs[1]["company_profile"]["funding_stage"], "Series A")
        for j in jobs:
            self.assertEqual([c["id"] for c in j["checks"]], ["education", "company", "agency"])
        # failed requests are never stored as 'not found'
        self.assertNotIn("badco", schema.read_json(self.tmp / "wf_company.json", {}))
        self.assertFalse((self.tmp / "ab_company.json").exists())
        self.assertNotIn("badco", schema.read_json(self.tmp / "tracxn.json", {}))

    def test_run_survives_a_broken_profile_or_lookup(self):
        ctx = self.make_ctx(live=True)
        self.web({}, default=(404, ""))
        j1 = self.job("Acme Labs", hints={"headcount": 50}, description="Acme Labs. MBA required.", description_complete=True)
        j2 = self.job("Other Co", hints={"headcount": 60}, description="Other Co. MBA required.", description_complete=True)
        real = company.profile

        def flaky(job, c):
            if job["company"] == "Acme Labs":
                raise KeyError("bad record")
            return real(job, c)
        with mock.patch.object(company, "profile", side_effect=flaky):
            out = enrich.run([j1, j2], ctx)
        self.assertEqual((schema.status_of(j1, "company"), schema.status_of(j2, "company")), ("unknown", "pass"))
        self.assertTrue(any("company" in e and "KeyError" in e for e in out["errors"]))
        with mock.patch.object(company, "lookup", side_effect=RuntimeError("disk full")):
            out = enrich.run([j2], ctx)
        self.assertTrue(any(e.startswith("lookup stopped: RuntimeError: disk full") for e in out["errors"]))
        self.assertEqual(schema.status_of(j2, "company"), "pass")

    def test_tracxn_budget_from_rules(self):
        ctx = self.make_ctx(live=True)
        cap = RULES["pacing"]["tracxn"]["max_pages_per_run"]
        names_ = [f"Zq{chr(97 + i)}{chr(97 + i)}x Robotics" for i in range(cap + 4)]
        self.put("wf", {names.key(n): {"miss": True} for n in names_}); self.put("ab", {names.key(n): {"miss": True} for n in names_})
        self.put("txu", {n: [f"https://tracxn.com/d/companies/{names.key(n)}/__1"] for n in names_})
        w = self.web({}, default=(404, ""))
        stats = company.lookup([self.job(n) for n in names_], ctx, search=False)
        self.assertEqual((len(w.calls), stats["tracxn"]["pages"], stats["tracxn"]["not_found"]), (cap, cap, cap))
        self.assertIn("pacing budget", stats["tracxn"]["stopped"])

    def test_tracxn_search_failure_leaves_company_for_later(self):
        ctx = self.make_ctx(live=True)
        self.put("wf", {"acme": {"miss": True}}); self.put("ab", {"acme": {"miss": True}})
        w = self.web({"https://html.duckduckgo.com/": (200, "<html>Unfortunately, bots use DuckDuckGo too. Please complete the following challenge</html>")})
        stats = company.lookup([self.job("Acme Labs")], ctx)
        self.assertEqual((stats["tracxn"]["searches"], stats["tracxn"]["searches_failed"], stats["tracxn"]["pages"]), (1, 1, 0))
        self.assertEqual(ctx.used("duckduckgo", "searches"), 1)
        self.assertFalse((self.tmp / "tracxn.json").exists())
        self.assertFalse((self.tmp / "tracxn_urls.json").exists())

    def test_tracxn_search_finds_and_remembers_the_address(self):
        ctx = self.make_ctx(live=True)
        self.put("wf", {"arth": {"miss": True}}); self.put("ab", {"arth": {"miss": True}})
        ddg = '<a class="result__a" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Ftracxn.com%2Fd%2Fcompanies%2Farth%2F__c7LlZb&amp;rut=1">Arth</a>'
        self.web({"https://html.duckduckgo.com/": (200, ddg), "https://tracxn.com/d/companies/arth/__c7LlZb": (200, fx("tracxn_arth.html"))})
        company.lookup([self.job("Arth")], ctx)
        self.assertEqual(schema.read_json(self.tmp / "tracxn_urls.json"), {"Arth": ["https://tracxn.com/d/companies/arth/__c7LlZb"]})
        p = company.profile(self.job("Arth"), ctx)
        self.assertEqual((p["funding_stage"], p["raised_usd"], p["headcount"], p["funding_url"]), ("Seed", 5070000, 416, "https://tracxn.com/d/companies/arth/__c7LlZb"))

    def test_linkedin_stops_at_the_first_wall(self):
        ctx = self.make_ctx(live=True)
        self.put("wf", {"aaa": {"miss": True}, "bbb": {"miss": True}}); self.put("ab", {"aaa": {"miss": True}, "bbb": {"miss": True}})
        self.put("tx", {"aaa": {"miss": True}, "bbb": {"miss": True}})
        w = self.web({"https://www.linkedin.com/company/": (999, "")})
        jobs = [self.job("Aaa", company_url="https://www.linkedin.com/company/aaa"), self.job("Bbb", company_url="https://www.linkedin.com/company/bbb")]
        stats = company.lookup(jobs, ctx)
        self.assertEqual(len(w.calls), 1)
        self.assertIn("999", stats["linkedin"]["stopped"])
        self.assertFalse((self.tmp / "li_company.json").exists())

    def test_linkedin_page_is_cached_by_its_address(self):
        ctx = self.make_ctx(live=True)
        self.put("wf", {"mudrex": {"miss": True}}); self.put("ab", {"mudrex": {"miss": True}}); self.put("tx", {"mudrex": {"miss": True}})
        self.web({"https://www.linkedin.com/company/mudrex": (200, fx("linkedin_mudrex.html"))})
        job = self.job("Mudrex", company_url="https://www.linkedin.com/company/mudrex?trk=public_jobs_topcard-org-name")
        stats = company.lookup([job], ctx)
        self.assertEqual((stats["linkedin"]["pages"], stats["linkedin"]["found"]), (1, 1))
        self.assertEqual(schema.read_json(self.tmp / "li_company.json")["https://www.linkedin.com/company/mudrex"]["headcount"], 170)
        p = company.profile(job, ctx)
        self.assertEqual((p["headcount"], p["headcount_band"], p["headcount_source"], p["founded"], p["industry"]), (170, "51-200", "LinkedIn", 2018, "Financial Services"))
        self.assertEqual(ctx.used("linkedin", "company_views"), 1)

    def test_wrong_wellfound_page_is_not_accepted(self):
        ctx = self.make_ctx(live=True)
        self.web({"https://wellfound.com/company/dept": (200, fx("wellfound_mudrex.html").replace('"slug": "mudrex"', '"slug": "dept"'))})
        company.lookup([self.job("Dept")], ctx, max_pages={"ambitionbox": 0, "tracxn": 0}, search=False)
        self.assertTrue(schema.read_json(self.tmp / "wf_company.json")["dept"]["miss"])      # the page was Mudrex's, not Dept's


# =============================================================== run
class RunTests(Base):
    def test_run_sets_fields_and_checks_in_order(self):
        self.put("li", {"https://in.linkedin.com/company/acme-labs": {"headcount": 120, "industry": "Software Development", "type": "Privately Held", "founded": 2019, "size": "51-200 employees", "v": 3},
                        "https://in.linkedin.com/company/abc-consultants": {"headcount": 900, "industry": "Staffing and Recruiting", "type": "Privately Held", "founded": 2005, "size": "501-1,000 employees", "v": 3}})
        self.put("mesa", {"companies": [{"name": "Acme Labs", "key": "acme", "aliases": []}]})
        good = self.job("Acme Labs", company_url="https://in.linkedin.com/company/acme-labs", description="Join Acme Labs. MBA from a Tier 1 institute preferred.", description_complete=True)
        good["checks"] = [{"id": c, "status": "pass", "detail": "ok"} for c in schema.CHEAP_CHECKS]
        good["notes"] = ["CTC not listed"]
        bach = self.job("Acme Labs", company_url="https://in.linkedin.com/company/acme-labs", description="Acme Labs needs a seller. Any graduate can apply.", description_complete=True)
        agent = self.job("ABC Consultants", company_url="https://in.linkedin.com/company/abc-consultants", description="Our client is hiring.", description_complete=False)
        blank = self.job("Unknown Startup", source="naukri")
        mnc = self.job("Tata Consultancy Services", description="TCS is hiring. MBA required.", description_complete=True)
        jobs = [good, bach, agent, blank, mnc]
        stats = enrich.run(jobs, self.ctx)
        for j in jobs:
            self.assertEqual([c["id"] for c in j["checks"]][-3:], ["education", "company", "agency"])
            self.assertEqual(set(j["education"]), {"outcome", "label", "evidence"})
            self.assertEqual(set(j["company_profile"]), set(company.PROFILE_KEYS))
            self.assertEqual(set(j["agency"]), {"signals", "website_checked", "website_sells_hiring"})
            for c in j["checks"]:
                self.assertIn(c["status"], schema.STATUSES)
                self.assertTrue(c["detail"])
            json.dumps(j)                                              # still plain JSON
        st = lambda j: [schema.status_of(j, c) for c in ("education", "company", "agency")]
        self.assertEqual([c["id"] for c in good["checks"]], schema.CHECK_IDS[:7])
        self.assertEqual(st(good), ["pass", "pass", "pass"])
        self.assertEqual(good["notes"], ["CTC not listed", "On Mesa list"])
        self.assertTrue(schema.status_of(blank, "company") == "unknown" and next(c for c in blank["checks"] if c["id"] == "company")["detail"].startswith("Headcount not verified"))
        self.assertEqual(st(bach), ["fail", "pass", "pass"])
        self.assertEqual(st(agent), ["unknown", "pass", "fail"])       # partial JD, no master's term: education not checked
        self.assertEqual(st(blank), ["unknown", "unknown", "unknown"])     # no JD, no industry, no website: nothing could be checked (AGN-2)
        self.assertEqual(blank.get("notes", []), [])                   # mesa.rules.finalize turns the unknown check's detail into the note
        self.assertEqual(blank["education"]["label"], "Not checked")
        self.assertEqual(st(mnc), ["pass", "fail", "review"])          # 'Consultancy' in the name is one signal; the site is not visited for a rejected job
        self.assertEqual(stats["jobs"], 5)
        self.assertEqual(stats["education"], {"masters_preferred": 1, "bachelors_only": 1, "masters_required": 1, "not_checked": 2})
        self.assertEqual(stats["company"], {"pass": 3, "unknown": 1, "fail": 1})
        self.assertEqual(stats["agency"], {"pass": 2, "fail": 1, "review": 1, "unknown": 1})
        self.assertEqual((stats["companies"], stats["headcount_found"], stats["lookups_made"], stats["cache_hits"], stats["errors"]), (4, 2, 0, 2, []))
        json.dumps(stats)

    def test_run_offline_never_touches_the_network(self):
        j = self.job("Orbit Consulting", hints={"website": "https://orbit.test"}, description="Orbit Consulting builds dashboards.", description_complete=True)
        enrich.run([j], self.ctx)                                      # http_get raises if touched
        self.assertEqual(schema.status_of(j, "agency"), "review")
        self.assertIn("One agency signal (company name contains 'Consulting')", next(c for c in j["checks"] if c["id"] == "agency")["detail"])

    def test_run_live_skips_lookups_and_site_visits_for_jobs_already_rejected(self):
        ctx = self.make_ctx(live=True)
        w = FakeWeb({}, default=(404, ""))
        with mock.patch.object(pages, "http_get", side_effect=w):
            j = self.job("Orbit Consulting", hints={"website": "https://orbit.test"}, description="Orbit Consulting. Any graduate can apply.", description_complete=True)
            stats = enrich.run([j], ctx)
        self.assertEqual(w.calls, [])
        self.assertEqual((schema.status_of(j, "education"), schema.status_of(j, "agency"), stats["lookups_made"]), ("fail", "review", 0))

    def test_notes_do_not_go_stale_on_a_rerun(self):
        self.put("mesa", {"companies": [{"name": "Acme Labs", "key": "acme", "aliases": []}]})
        j = self.job("Acme Labs", hints={"headcount": 50}, description="Acme Labs. MBA required.", description_complete=True)
        j["notes"] = ["CTC not listed"]
        enrich.run([j], self.ctx); enrich.run([j], self.ctx)
        self.assertEqual(j["notes"], ["CTC not listed", "On Mesa list"])
        self.put("mesa", {"companies": []})
        enrich.run([j], self.ctx)
        self.assertEqual(j["notes"], ["CTC not listed"])

    def test_long_board_description_becomes_one_line(self):
        long = ("Acme builds reusable rockets for small satellites. Founded in 2019, the team of 80 engineers works out of Bengaluru and Hyderabad "
                "and has flown four missions so far with customers across three continents and counting.")
        p = company.profile(self.job("Acme Labs", source="cutshort", hints={"about": long}), self.ctx)
        self.assertEqual(p["about"], "Acme builds reusable rockets for small satellites.")
        self.assertEqual(p["about_long"], long)

    def test_rerun_replaces_checks(self):
        j = self.job("Acme Labs", hints={"headcount": 50}, description="Acme Labs. MBA required.", description_complete=True)
        enrich.run([j], self.ctx); enrich.run([j], self.ctx)
        self.assertEqual([c["id"] for c in j["checks"]], ["education", "company", "agency"])
        self.assertEqual(j.get("notes", []), [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
