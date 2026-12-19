"""Quality benchmark: a run is only published if it passes. Protects the standard the team agreed (MoM + follow-ups).

  golden(): fixed title -> keep/drop table (every rule in the brief). Runs before any scrape; a broken rule stops the run.
  check(jobs): invariants every published job must satisfy (role family, live window, metro city, company-posted, size,
               and for 'core' jobs: verified startup + pay-capacity evidence).
Run by hand:  python benchmark.py
"""
import re
from datetime import datetime, timezone
import collector

GOLDEN = {  # title -> expected to be KEPT by the role rules
    "Founder's Office Associate": True, "Chief of Staff": True, "Strategy Manager": True, "Program Manager": True, "Operations Manager": True,
    "Product Manager": True, "Product Lead": True, "Technical Program Manager": True, "Growth Manager": True, "Brand Manager": True,
    "Performance Marketing Manager": True, "GTM Strategist": True, "GTM Engineer": True, "Partnerships Manager": True, "Key Account Manager": True,
    "Enterprise Sales Manager": True, "Business Development Manager": True,
    "Finance Manager": False, "Accounts Payable Manager": False, "Revenue Operations Manager": False, "RevOps Lead": False, "Product Designer": False,
    "UI/UX Designer": False, "Software Engineer": False, "Engineering Manager": False, "Tech Lead": False, "HR Manager": False, "Telecaller": False,
    "Growth Intern": False, "Associate Product Manager": False, "APM": False, "People Operations Manager": False, "Social Media Growth Manager": False,
    "Enterprise Account Exec": False, "Digital Marketing Manager": False, "Content Marketing Manager": False,
    "VP Strategy": False, "Director of Product": False, "Senior Product Manager": False,
    "Hotel Operations Manager": False, "Employer of Record Operations Manager (Payroll)": False, "GRC Program Manager": False,
    "Business Development Associate": False, "GTM Associate": False, "Product Owner": False, "Business Development Manager (Upto 10 Lacs)": False,
    "Business Development Associate- Franchise": False, "Founder's Office - Strategy and Ops Associate": True, "Associate, Founder's Office": True,
    "Founders Office - Profitable Unicorn Startup": False, "Growth Strategy Manager - Hyderabad ( For a Client)": False,
    "Associate Program Manager – New Initiatives": False, "Associate Product Manager": False,
}


def _kept_by_title(title, org="Acme Labs", **extra):
    j = {"title": title, "organization": org, "source": "wellfound", "date_posted": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S"),
         "locations_normalized": ["Bengaluru"], "job_type": "full-time", "url": "x", "ctc": "", "headcount": "", "headcount_n": 100, **extra}
    return collector.classify(j)[0]


COMPANY_GOLDEN = [  # (org, extra fields, expected kept)
    ("InMobi", {}, False), ("Meesho", {"headcount_n": 11}, False), ("Zomato", {}, True), ("Bureau", {"raised_usd": 16.2e6}, True),
    ("Some Unicorn", {"raised_usd": 400e6}, False), ("Credgenics", {}, True), ("Olatech Labs", {}, True),
    ("Circle Communications", {}, False), ("YES BANK", {}, False), ("Matrimony.com Limited", {}, False), ("NationBuilding Foundation of India", {}, False),
    ("Acme Software Pvt Ltd", {}, True), ("Zoom Insurance Brokers Pvt Ltd", {}, False), ("Rocket Learning", {"org_industry": "Non-profit Organizations"}, False),
    ("AUM People Operations", {}, False), ("InterviewPanel", {}, False), ("JioHotstar", {}, False), ("Harvard Business Publishing", {}, False),
    ("Innefu Labs", {}, True), ("Big Co", {"ab_reviews": 412}, False), ("Small Co", {"ab_reviews": 40}, True),
]


RULES_GOLDEN = [  # (job fields, expected kept, description)
    ({"locations_normalized": ["Chennai"]}, False, "Chennai-only job"), ({"locations_normalized": ["Kolkata"]}, False, "Kolkata-only job"),
    ({"locations_normalized": ["Ahmedabad"]}, False, "Ahmedabad-only job"), ({"locations_normalized": ["Pune"]}, True, "Pune job"),
    ({"locations_normalized": ["Chennai", "Bengaluru"]}, True, "Chennai + Bengaluru job"),
    ({"ctc": "₹15L - ₹20L"}, False, "pay 15-20L (below the 22L benchmark)"), ({"ctc": "₹18L – ₹30L"}, True, "pay 18-30L (reaches 22L)"),
    ({"ctc": "₹25L - ₹35L"}, True, "pay 25-35L"), ({"ctc": ""}, True, "pay not disclosed"),
]


PAY_GOLDEN = {  # description text -> (min, max) LPA we must read from it
    "Compensation: 25-40 LPA + equity + bonus": (25.0, 40.0), "CTC 20-28 lakhs per annum": (20.0, 28.0), "₹18L – ₹30L": (18.0, 30.0),
    "₹400K - ₹600K INR": (4.0, 6.0), "Backed by ₹21M in pre-seed funding from StartupTN": (None, None),
}


def golden():
    import linkedin
    bad = [f"title rule broke: '{t}' expected {'KEEP' if exp else 'DROP'}" for t, exp in GOLDEN.items() if _kept_by_title(t) != exp]
    for text, exp in PAY_GOLDEN.items():
        p = linkedin.clean_pay(linkedin.find_pay(text)) or linkedin.clean_pay(text)
        if collector.parse_pay(p) != exp:
            bad.append(f"pay parsing broke: '{text}' -> {collector.parse_pay(p)}, expected {exp}")
    for org, extra, exp in COMPANY_GOLDEN:
        if _kept_by_title("Product Manager", org, **extra) != exp:
            bad.append(f"company rule broke: '{org}' expected {'KEEP' if exp else 'DROP'}")
    for extra, exp, what in RULES_GOLDEN:   # city list and the 22L compensation benchmark
        if _kept_by_title("Product Manager", **extra) != exp:
            bad.append(f"rule broke: {what} expected {'KEEP' if exp else 'DROP'}")
    for title, prof in (("Chief of Staff", "Chief of Staff"), ("Founder's Office Associate", "Founder's Office")):
        j = {"title": title, "organization": "Acme Labs", "source": "wellfound", "date_posted": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S"),
             "locations_normalized": ["Bengaluru"], "job_type": "full-time", "url": "x", "ctc": "", "headcount": "", "headcount_n": 100}
        collector.classify(j)
        if j.get("profile") != prof or j.get("family") != "Founder's Office & CoS":
            bad.append(f"role group broke: '{title}' -> {j.get('profile')} / {j.get('family')}")
    for text, exp in (("Hybrid - Hyderabad", "Hybrid"), ("Location: Remote (India)", "Remote"), ("Manage remote teams across APAC", None)):
        if collector.work_mode_text(text) != exp:
            bad.append(f"work mode broke: '{text}' -> {collector.work_mode_text(text)}")
    return bad


def check(jobs, fit_gate=None):
    v = []
    now = datetime.now(timezone.utc)
    for j in jobs:
        tag = f"{j.get('title')} @ {j.get('organization')}"
        ok, why, _ = collector.classify(dict(j))
        if not ok:
            v.append(f"fails current rules ({why}): {tag}")
            continue
        if not j.get("profile"):
            v.append(f"no job profile: {tag}")
        if j.get("date_posted"):
            age = (now - datetime.fromisoformat(j["date_posted"]).replace(tzinfo=timezone.utc)).total_seconds() / 86400
            if age > collector.MAX_AGE_DAYS + 0.5:
                v.append(f"older than {collector.MAX_AGE_DAYS} days: {tag}")
        if not collector.TIER1.search(" | ".join(j.get("locations_normalized") or [])):
            v.append(f"not in a Tier-1 city: {tag}")
        if collector.AGENCY_STRICT.search(j.get("organization") or "") and not collector.HEADCOUNT_ALLOW.search(j.get("organization") or ""):
            v.append(f"agency-like employer: {tag}")
        if j.get("headcount_n") and j["headcount_n"] > 1000 and not collector.HEADCOUNT_ALLOW.search(j.get("organization") or ""):
            v.append(f"company over 1,000 people: {tag}")
        if j.get("fit") == "core":
            if fit_gate and fit_gate(j)[0] != "core":
                v.append(f"core job no longer meets the core gate: {tag}")
            if not (j.get("in_universe") or j.get("source") in ("wellfound", "ycombinator") or j.get("headcount_n")):
                v.append(f"core job without a verified company: {tag}")
    return v


if __name__ == "__main__":
    g = golden()
    print("golden title rules:", "OK" if not g else g)
