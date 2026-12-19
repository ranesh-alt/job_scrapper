"""No-API job collector: Y Combinator + Wellfound public pages (plain HTTP, no key, no login).

Both sites server-render their listings as JSON inside the page:
  - Wellfound: <script id="__NEXT_DATA__"> -> apolloState (JobListingSearchResult / StartupResult)
  - YC:        <div data-page="..."> (Inertia) -> props.jobPostings
Filters follow the Mesa MoM (17 Dec 2026): last 7 days, 4 role families, Tier-1 cities, no interns / finance /
design / engineering / HR, company-posted. Ambiguous cases are FLAGGED, not silently dropped.
"""
import html, json, re, time
import urllib.request, urllib.error
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone, timedelta

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"
MAX_AGE_DAYS = 10      # 0-7d is the main window; 8-10d is kept but flagged as an exception
PRIMARY_DAYS = 7
MIN_FOUNDED = 2008      # new-age companies (Zomato 2008 is the oldest named in the MoM)
MIN_LPA = 22           # Mesa: roles that pay >= 15 LPA when pay is listed
MAX_EXP_YEARS = 4      # Mesa students: drop roles asking for 5+ years
USD_INR = 85

# ---------- rules (edit here; every one maps to a line in the MoM) ----------
PROFILES = [  # (profile, family, title regex) - the target job profiles from the MoM, in priority order
    ("Founder's Office", "Founder's Office & CoS", r"founder.?s?\s+(office|associate)|founding\s+(generalist|associate|business)|office of the (ceo|founder)"),
    ("Chief of Staff", "Founder's Office & CoS", r"chief of staff"),
    ("Strategy", "Generalist", r"\bstrategy\b"),
    ("Product Manager", "Product", r"product\s+(manager|lead)|\btpm\b|technical program manager|head of product"),   # Product Owner is not in the brief
    ("Program / Business Ops", "Generalist", r"program(me)?\s+(manager|lead)|business operations|\bbizops\b|operations\s+(manager|lead)|strategy\s*(&|and)\s*operations|\bbusiness ops\b"),
    ("Growth", "Growth & Marketing", r"\bgrowth\b"),
    ("Performance Marketing", "Growth & Marketing", r"performance marketing|paid (media|acquisition|marketing)|user acquisition|\bua manager\b"),
    ("Brand Marketing", "Growth & Marketing", r"\bbrand\b"),
    ("GTM", "Growth & Marketing", r"\bgtm\b|go.to.market"),
    ("Partnerships", "Commercial", r"partnership|alliances"),
    ("Key Account Mgmt", "Commercial", r"key account|\bkam\b|strategic account"),
    ("Enterprise Sales", "Commercial", r"enterprise (sales|account)"),
    ("Business Development", "Commercial", r"business development|\bbd\b|bizdev"),
]
FAMILIES = {}
for _p, _f, _rx in PROFILES:
    FAMILIES[_f] = (FAMILIES[_f] + "|" + _rx) if _f in FAMILIES else _rx


def profiles_of(title):
    """-> [(profile, family), ...] matching this title, best first."""
    return [(p, f) for p, f, rx in PROFILES if re.search(rx, title or "", re.I)]


EXCLUDE_TITLE = re.compile(
    # internships / trainees
    r"\bintern(ship)?s?\b|\btrainee\b|\bapprentice|"
    # telecalling
    r"tele-?call|telesales|"
    # HR / people / recruiting
    r"\bhr\b|\bhrbp\b|human resources|recruit|talent (acqui|partner)|people (operations|ops|partner|and culture|&)|"
    # finance / accounts
    r"\bfinance\b|financ(e|ial)\s+(analyst|manager|controller)|accountant|\baccounts?\s+(payable|receivable|officer|assistant)|\bcfo\b|"
    # revenue-specific roles (RevOps etc.)
    r"\brevenue\b|rev\s?ops|"
    # APM
    r"associate product manager|\bapm\b|"
    # design / UI / UX
    r"design(er)?\b|\bui\b|\bux\b|"
    # engineering / tech leads
    r"engineer|engineering|developer|\bsde\b|devops|data scientist|tech(nical)? lead|architect|"
    r"\bexec\b|\bsocial\b|teacher|tutor|nurse|\bcontent\b|\bseo\b|social media|community manager|copywrit|influencer|\bvideo\b|public relations|\bpr\b manager|customer (success|support)", re.I)
FLAG_TITLE = {}   # RevOps and APM are now hard exclusions (confirmed brief)
SENIOR_TITLE = re.compile(
    r"\b(vp|svp|avp|vice president|director|head of|head\s*[-,]|principal|(?<!of )staff|president|general manager|"
    r"senior|sr\.?|group|executive)\b", re.I)
TIER1 = re.compile(r"bengaluru|bangalore|mumbai|navi mumbai|thane|hyderabad|delhi|gurgaon|gurugram|noida|ghaziabad|faridabad|\bpune\b", re.I)   # the 8 Tier-1 cities: Delhi-NCR, Mumbai, Bengaluru, Chennai, Kolkata, Hyderabad, Pune, Ahmedabad
UNCONFIRMED_CITY = re.compile(r"(?!x)x")   # nothing is "unconfirmed" any more: Pune and Ahmedabad are Tier-1 per the supplied list
AVOID_CITY = re.compile(r"indore|chandigarh|mohali|panchkula|chennai|kolkata|calcutta|ahmedabad", re.I)   # cities Mesa does not want
WORK_REMOTE = re.compile(r"\bremote\b|work from home|\bwfh\b|work from anywhere", re.I)
WORK_HYBRID = re.compile(r"\bhybrid\b", re.I)
WORK_ONSITE = re.compile(r"\bon-?site\b|work from office|\bwfo\b|in-office|in office|5 days (a week )?(in|from) (the )?office", re.I)


DESC_REMOTE = re.compile(r"(fully|100%|completely|permanent(ly)?) remote|remote[- ](first|only|role|position|job|opportunity|work\b)|\(remote\)|"
                         r"(location|work ?mode|workplace|work model|work type)\s*[:\-–]\s*\(?remote|this (is a|role is) remote|work from (home|anywhere)|\bwfh\b", re.I)
DESC_ONSITE = re.compile(r"\bon-?site\b|work from (the )?office|\bwfo\b|in-office|in office role|(5|five|6|six) days? (a week )?(in|from|at) (the )?office|"
                         r"(work ?mode|workplace|work model)\s*[:\-–]\s*\(?(office|in[- ]person)", re.I)


def work_mode_text(text):
    """Work mode stated in a full job description, or None. 'Remote' needs an explicit phrase (not just the word, e.g. 'remote teams')."""
    t = text or ""
    if WORK_HYBRID.search(t): return "Hybrid"
    if DESC_REMOTE.search(t): return "Remote"
    if DESC_ONSITE.search(t): return "On-site"
    return None


def work_mode(j):
    """Remote / Hybrid / On-site / Not stated. A mode found by the job board's own filter (work_mode_src) wins over text clues."""
    if j.get("work_mode_src"):
        return j["work_mode_src"]
    a = (j.get("ai_work_arrangement") or "")
    head = " | ".join([j.get("title") or "", " ".join(j.get("_locs_raw") or j.get("locations_normalized") or []), a])
    if WORK_HYBRID.search(head): return "Hybrid"
    if WORK_REMOTE.search(head): return "Remote"
    if WORK_ONSITE.search(head): return "On-site"
    return work_mode_text(j.get("snippet")) or "Not stated"
AGENCY_CLUE = re.compile(r"consult(ing|ancy|ant)|placement|staffing|\btalent\b|hr solutions|manpower|recruit|headhunt", re.I)
# agency-like company names (MoM: company-posted roles only). Dropped with a visible reason so it can be audited.
AGENCY_STRICT = re.compile(r"consult(ing|ancy|ant)|placement|staffing|\btalent\b|hr solutions|manpower|recruit|headhunt|\bmedia\b|\bmarketing\b|advertis|\bagency\b|\bdigital\b|branding|creatives?\b|studios?\b|\bseo\b|\bhr\b|hiring|\bjobs?\b|careers|search firm|executive search|sourcing|resourcing|outsourc|placements?\b|solutions? (pvt|private)", re.I)
LOW_LEVEL = re.compile(r"\b(representative|assistant|coordinator|specialist|support|junior|jr\.?|fresher|telesales|tele-?caller|officer|clerk)\b", re.I)
BIG_BUCKETS = {"SIZE_1001_5000", "SIZE_5001_10000", "SIZE_10001_PLUS"}
HEADCOUNT_ALLOW = re.compile(r"zomato|blinkit", re.I)  # named exceptions in the MoM
# Wellfound/old pages can understate size for big companies (InMobi showed 201, Meesho 11). These are never "startups up to 1,000":
KNOWN_LARGE = re.compile(r"^(inmobi|meesho|paytm|one ?97|cred|swiggy|flipkart|phonepe|razorpay|zepto|ola|ola electric|byju|groww|dream ?11|"
                         r"nykaa|lenskart|upgrad|unacademy|policy ?bazaar|makemytrip|ola cabs|oyo|delhivery|freshworks|zoho|"
                         r"sharechat|mamaearth|honasa|pine ?labs|bharatpe|cars24|spinny|urban company|physicswallah|physics wallah|purplle|moneycontrol|"
                         r"yes bank|standard chartered|hdfc|icici|axis bank|kotak|emerson|copeland|smith ?\+ ?nephew|cfa institute|cognizant|adani|vois|"
                         r"vodafone|arcesium|tp|teleperformance|incred|lt foods|matrimony|r k swamy|jsw|"
                         r"hewlett|hpe|hp|oracle|sap|cisco|intel|adobe|salesforce|ibm|dell|nvidia|qualcomm|walmart|target|paypal|visa|mastercard|"
                         r"jpmorgan|j\.?p\.? morgan|goldman|morgan stanley|barclays|citi|hsbc|deutsche|siemens|bosch|philips|samsung|lg|"
                         r"amazon|google|microsoft|meta|uber|ibm|accenture|capgemini|deloitte|ey|kpmg|pwc|infosys|tcs|wipro)\b", re.I)
LATE_STAGE_USD = 250e6
# ---- role-quality rules from the full manual review (18 Dec) ----
FRONTLINE_OPS = re.compile(r"\b(hotel|store|restaurant|warehouse|plant|site|field|branch|facility|facilities|kitchen|clinic|hospital|housekeeping|"
                           r"payroll|employer of record|compliance|grc|risk|audit|customer service|call cent(er|re)|fleet|delivery|production|"
                           r"manufacturing|academy|property|shift)\b", re.I)
LOW_TICKET_DOMAIN = re.compile(r"franchise|daycare|dental|insurance|surety|\bloans?\b|lending|payday|credit cards?|real estate|properties|"
                               r"field sales|ultrasonic|plastics|pvc|additives|dell\b|presale|roads?\b", re.I)
JUNIOR_COMMERCIAL = re.compile(r"(business development|bd|gtm|partnerships?|growth|business)\s*(&\s*\w+\s*)?[-–]?\s*associate|associate\s*[-–,]\s*(business|state|gtm|growth|partnership)|"
                               r"^(bd|gtm|partnerships?) associate", re.I)
TITLE_PAY_CAP = re.compile(r"up\s*to\s*(\d{1,2})\s*(lacs?|lakhs?|lpa|l)\b", re.I)
SERVICES_ORG = re.compile(r"communications?\b|\bmarcom\b|collective|technolabs|business solutions|infotech|softech|web ?tech|appsquadz|"
                          r"\b(it|digital|software) services\b|\bfoundation\b|\btrust\b|\bngo\b|institute\b|\bholdings?\b|commission\b|"
                          r"avenues\b|\b8 views\b|integrations\b|\bgroup\b", re.I)
SERVICES_INDUSTRY = re.compile(r"advertising services|marketing services|it services|outsourcing|staffing|non-profit|government|"
                               r"banking|hospitality|insurance|real estate|education administration", re.I)
PUBLIC_LIMITED = re.compile(r"\b(limited|ltd\.?)\s*$", re.I)       # "X Limited" without Private/Pvt = listed or large company
# recruiters that hide the client (common on Naukri): tell-tale org names and titles
RECRUITER_ORG = re.compile(r"human resources?|people operations|management services|manpower|interview ?panel|skillventory|hr ?consult|"
                           r"talent|placement|staffing|recruit|search partners|dexter r\b|laksh\b|careernet|abc consultants|vishwa", re.I)
RECRUITER_TITLE = re.compile(r"\bfor\s+(a|an|our|one of our)?\s*([\w-]+\s+){0,2}client|\(\s*for\s+(a|an|our)\b|unicorn startup|leading (startup|unicorn|company|brand)|"
                             r"well[- ]funded startup|series [a-d] (startup|company)\s*$", re.I)
NOT_STARTUP_ORG = re.compile(r"jio|hotstar|flutter entertainment|harvard business|winwire|praxis global|etg global|rocket learning|growqai|tipstat|midtronics|"
                             r"applied materials|redbus|safari industries|apollo|straive|payu|hero fincorp|r\.?k\.? bansal", re.I)

WF_ROLES = ["chief-of-staff", "founders-office", "product-manager", "operations-manager", "program-manager",
            "marketing-manager", "growth-marketing", "business-development", "partnerships-manager",
            "sales-manager", "strategy"]
WF_LOCS = ["bangalore", "mumbai", "hyderabad", "delhi", "pune", "india"]  # kolkata pages mostly 404 on Wellfound
YC_ROLES = ["operations", "product-manager", "marketing", "sales-manager"]
YC_LOCS = ["bengaluru", "mumbai", "hyderabad", "delhi", "india"]


def _get(url, tries=4):
    for i in range(tries):
        try:
            r = urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": UA, "Accept-Language": "en-US,en;q=0.9"}), timeout=30)
            return r.read().decode("utf8", "replace")
        except urllib.error.HTTPError as e:
            if e.code == 404:      # that role/location page does not exist on the site: just empty
                return ""
            if e.code in (429, 503) and i + 1 < tries:
                time.sleep(20 * (i + 1)); continue   # Wellfound rate-limits bursts: back off, then retry
            raise
    return ""


def _iso(ts):
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")


def _rel_days(text):
    """YC gives 'about 1 month', '12 days', 'about 5 hours' ... -> days (float)."""
    t = (text or "").lower()
    if "less than" in t:
        return 0.0
    m = re.search(r"(\d+|an?)\s*(minute|hour|day|week|month|year)", t)
    if not m:
        return None
    n = 1 if m.group(1) in ("a", "an") else int(m.group(1))
    return n * {"minute": 1/1440, "hour": 1/24, "day": 1, "week": 7, "month": 30, "year": 365}[m.group(2)]


# ---------- sources ----------
def fetch_wellfound(role, loc, page=1):
    b = _get(f"https://wellfound.com/role/l/{role}/{loc}" + (f"?page={page}" if page > 1 else ""))
    m = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', b, re.S)
    if not m:
        return []
    st = json.loads(m.group(1))["props"]["pageProps"]["apolloState"]["data"]
    owner = {}  # job ref -> startup
    for k, v in st.items():
        if k.startswith("StartupResult"):
            v = dict(v, _badges=[st[b["__ref"]].get("label") for b in (v.get("badges") or []) if b.get("__ref") in st])
            for ref in v.get("highlightedJobListings") or []:
                owner[ref["__ref"]] = v
    out = []
    for k, v in st.items():
        if not k.startswith("JobListingSearchResult"):
            continue
        co = owner.get(k) or {}
        locs = v.get("locationNames") or []
        out.append({
            "source": "wellfound", "id": f"wf-{v['id']}", "title": v.get("title"), "organization": co.get("name") or "",
            "organization_url": f"https://wellfound.com/company/{co['slug']}" if co.get("slug") else "", "tagline": co.get("highConcept"),
            "organization_logo": co.get("logoUrl"), "url": f"https://wellfound.com/jobs/{v['id']}-{v.get('slug','')}",
            "date_posted": _iso(v["liveStartAt"]) if v.get("liveStartAt") else None,
            "locations_normalized": locs + (["Remote"] if v.get("remote") else []),
            "ai_work_arrangement": "Remote OK" if v.get("remote") else None,
            "job_type": v.get("jobType"), "ctc": v.get("compensation") or "",
            "experience": (f"{v['yearsExperienceMin']}+ yrs" if v.get("yearsExperienceMin") is not None else ""),
            "exp_min": v.get("yearsExperienceMin"),
            "headcount": (co.get("companySize") or "").replace("SIZE_", "").replace("_PLUS", "+").replace("_", "-"),
            "_size_bucket": co.get("companySize"), "wf_badges": co.get("_badges") or [],
        })
    return out


def fetch_yc(role, loc):
    b = _get(f"https://www.ycombinator.com/jobs/role/{role}/{loc}")
    m = re.search(r'data-page="([^"]+)"', b)
    if not m:
        return []
    jobs = json.loads(html.unescape(m.group(1)))["props"]["jobPostings"]
    out = []
    for j in jobs:
        d = _rel_days(j.get("createdAt"))
        out.append({
            "source": "ycombinator", "id": f"yc-{j['id']}", "title": j.get("title"), "organization": j.get("companyName") or "",
            "organization_url": "https://www.ycombinator.com" + (j.get("companyUrl") or ""),
            "organization_logo": j.get("companyLogoUrl"), "url": "https://www.ycombinator.com" + (j.get("url") or ""),
            "date_posted": _iso((datetime.now(timezone.utc) - timedelta(days=d)).timestamp()) if d is not None else None,
            "locations_normalized": [x.strip() for x in (j.get("location") or "").split("/") if x.strip()],
            "ai_work_arrangement": "Remote OK" if "remote" in (j.get("location") or "").lower() else None,
            "job_type": (j.get("type") or "").lower(), "ctc": j.get("salaryRange") or "",
            "experience": j.get("minExperience") or "", "exp_min": (int(re.match(r"\d+", j["minExperience"]).group()) if re.match(r"\d+", j.get("minExperience") or "") else None),
            "headcount": "", "_size_bucket": None,
            "batch": j.get("companyBatchName"), "tagline": j.get("companyOneLiner"), "date_approx": True,
        })
    return out


# ---------- filtering ----------
def norm_locs(locs):
    """Wellfound lists 10+ sub-localities per city (Bangalore Urban, Benganur ...): collapse to canonical cities."""
    out = []
    for l in locs:
        c = ("Bengaluru" if re.search(r"bengaluru|bangalore|benganur", l, re.I) else
             "Mumbai" if re.search(r"mumbai", l, re.I) else "Hyderabad" if re.search(r"hyderabad", l, re.I) else
             "Kolkata" if re.search(r"kolkata|calcutta", l, re.I) else "Chennai" if re.search(r"chennai", l, re.I) else "Pune" if re.search(r"\bpune\b", l, re.I) else "Ahmedabad" if re.search(r"ahmedabad", l, re.I) else
             "Delhi NCR" if re.search(r"delhi|gurgaon|gurugram|noida|ghaziabad|faridabad", l, re.I) else re.sub(r",\s*(india|karnataka|maharashtra|telangana|west bengal)\b.*$", "", l.strip(), flags=re.I))
        if c and c not in out:
            out.append(c)
    return out


_MULT = {"k": 1e3, "l": 1e5, "lpa": 1e5, "lakh": 1e5, "lakhs": 1e5, "lac": 1e5, "m": 1e6, "cr": 1e7}


def parse_pay(text):
    """'₹10L – ₹20L', '₹400K - ₹600K INR', '$15k – $30k • 0.5% equity' -> (min_lpa, max_lpa) in INR lakh/yr, or (None, None)."""
    t = re.sub(r"(?<=\d),(?=\d)", "", (text or "").split("•")[0])
    if not t.strip():
        return None, None
    usd = bool(re.search(r"\$|usd", t, re.I)) and not re.search(r"₹|inr|lpa|lakh", t, re.I)
    if re.search(r"€|£|eur|gbp|aed|sgd", t, re.I):
        return None, None
    monthly = bool(re.search(r"/\s*(month|mo)\b|per month|monthly|a month", t, re.I))
    vals = []
    found = re.findall(r"(\d+(?:\.\d+)?)\s*(lpa|lakhs?|lacs?|cr|k|l|m)?\b", t, re.I)[:2]
    shared = next((u for _, u in reversed(found) if u), "")   # "25-40 LPA": the unit on 40 applies to 25 too
    for num, unit in found:
        v = float(num) * _MULT.get((unit or shared).lower().rstrip("s") if (unit or shared).lower() not in _MULT else (unit or shared).lower(), 1)
        v *= USD_INR if usd else 1
        v *= 12 if monthly else 1
        vals.append(v / 1e5)
    vals = [v for v in vals if v >= 1.0]
    if not vals:
        return None, None
    return min(vals), max(vals)


def classify(j):
    """Return (kept: bool, reason, job-with-family/flags). Missing data never excludes; it only adds a flag."""
    title, org = j["title"] or "", j["organization"] or ""
    j["locations_normalized"] = norm_locs(j["locations_normalized"])
    if EXCLUDE_TITLE.search(re.sub(r"(gtm|go.to.market)\s+engineer\w*", "GTM", title, flags=re.I)):
        return False, "excluded role type (intern/finance/revenue/APM/design/engineering/HR/telecalling)", j
    if j.get("closed"):
        return False, "posting closed (no longer accepting applications)", j
    if LOW_LEVEL.search(title):
        return False, "junior/low-pay title (representative/specialist/coordinator/...)", j
    if AGENCY_STRICT.search(org) and not HEADCOUNT_ALLOW.search(org):
        return False, "agency-like company name", j
    if SENIOR_TITLE.search(title):
        return False, "too senior for Mesa students (VP/Director/Head/Principal/Senior)", j
    if j.get("job_type") and j["job_type"] not in ("full-time", "full time", "fulltime"):
        return False, f"not full-time ({j['job_type']})", j
    if (j.get("seniority") or "").lower() in ("director", "executive", "internship"):
        return False, f"LinkedIn seniority: {j['seniority']}", j
    profs = profiles_of(title)
    fams = list(dict.fromkeys(f for _, f in profs))
    # ---- role quality (manual review, 18 Dec): only roles a Mesa graduate should target ----
    if profs and profs[0][0] == "Program / Business Ops" and FRONTLINE_OPS.search(title):
        return False, "frontline / back-office operations role (hotel, store, payroll, compliance ...)", j
    if LOW_TICKET_DOMAIN.search(org) or (fams[:1] != ["Product"] and LOW_TICKET_DOMAIN.search(title)):   # low-ticket rule is for sales/BD roles; a lending PM at a fintech is fine
        return False, "low-ticket / traditional sales domain (franchise, insurance, lending, real estate ...)", j
    if JUNIOR_COMMERCIAL.search(title):
        return False, "junior commercial associate role", j
    if re.search(r"\bassociate\s+(product|program)\s+manager|\bapm\b", title, re.I):
        return False, "APM-level role (below Mesa pay bar)", j
    mcap = TITLE_PAY_CAP.search(title)
    if mcap and int(mcap.group(1)) < MIN_LPA:
        return False, f"title caps pay at {mcap.group(1)} lakh", j
    if SERVICES_ORG.search(org) or SERVICES_INDUSTRY.search(j.get("org_industry") or ""):
        return False, "agency / IT-services / nonprofit / bank employer, not a product startup", j
    if j.get("agency"):
        return False, "posted by a recruiter for a client (agency)", j
    if RECRUITER_ORG.search(org) or RECRUITER_TITLE.search(title):
        return False, "posted by a recruiter hiding the client (agency)", j
    if NOT_STARTUP_ORG.search(org):
        return False, "not a startup (large company, MNC, consulting or nonprofit)", j
    if (j.get("cs_type") or "") == "Services":
        return False, "services company (Cutshort type), not a product startup", j
    if PUBLIC_LIMITED.search(org.strip()) and not re.search(r"private|pvt", org, re.I):
        return False, "listed / public limited company", j
    if not fams:
        return False, "title outside the 4 role families", j
    age = None
    if j["date_posted"]:
        age = (datetime.now(timezone.utc) - datetime.fromisoformat(j["date_posted"]).replace(tzinfo=timezone.utc)).total_seconds() / 86400
        if age > MAX_AGE_DAYS:
            return False, f"older than {MAX_AGE_DAYS} days", j
    locs = " | ".join(j["locations_normalized"])
    flags = []
    if AVOID_CITY.search(locs) and not TIER1.search(locs):
        return False, "city not on Mesa's list (Chennai, Kolkata, Ahmedabad, Indore, Chandigarh)", j
    if not TIER1.search(locs):
        if UNCONFIRMED_CITY.search(locs):
            flags.append("Pune/Ahmedabad: not a metro per MoM, confirm")
        elif re.search(r"india", locs, re.I):
            flags.append("India-wide/remote: check city rule")
        else:
            return False, "outside India Tier-1", j
    j.setdefault("_locs_raw", list(j["locations_normalized"]))
    j["work_mode"] = work_mode(j)
    j["locations_normalized"] = [l for l in j["locations_normalized"] if not AVOID_CITY.search(l)]   # a Bengaluru + Chennai role is shown as Bengaluru
    hc = j.get("headcount_n")
    if hc is None and j.get("_size_bucket"):
        m = re.search(r"SIZE_(\d+)", j["_size_bucket"]); hc = int(m.group(1)) if m else None
    if hc is not None and hc > 1000 and not HEADCOUNT_ALLOW.search(org):
        return False, "headcount > 1000", j
    if KNOWN_LARGE.search(org.strip()) and not HEADCOUNT_ALLOW.search(org):
        return False, "known large company (over 1,000 people)", j
    if (j.get("ab_reviews") or 0) >= 300 and not HEADCOUNT_ALLOW.search(org):   # 300+ AmbitionBox reviews ~ 1,000+ employees
        return False, f"large employer ({j['ab_reviews']:,} AmbitionBox reviews)", j
    if (j.get("raised_usd") or 0) >= LATE_STAGE_USD and not HEADCOUNT_ALLOW.search(org):
        return False, f"late-stage company (raised ${j['raised_usd'] / 1e6:,.0f}M; likely over 1,000 people)", j
    if j.get("exp_min") is not None and j["exp_min"] > MAX_EXP_YEARS:
        return False, f"asks {j['exp_min']}+ years of experience", j
    # ---- startup gate: new-age private companies only
    if (j.get("org_type") or "") and re.search(r"public|government|nonprofit|self-employed|educational|partnership", j["org_type"], re.I):
        return False, f"not a startup ({j['org_type']})", j
    if j.get("org_founded") and j["org_founded"] < MIN_FOUNDED and not HEADCOUNT_ALLOW.search(org):
        return False, f"established company (founded {j['org_founded']})", j
    if re.search(r"staffing|recruit|human resources|outsourc|government|armed forces", j.get("org_industry") or "", re.I):
        return False, f"agency/staffing industry ({j['org_industry']})", j
    lo, hi = parse_pay(j.get("ctc"))
    if j.get("ctc") and (hi is None or hi < 3):   # "₹1000–1500", "CTC: ₹ 8": not an annual salary -> treat as not listed
        j["ctc"] = ""; lo = hi = None
    if hi is not None and hi < MIN_LPA:
        return False, f"listed pay below {MIN_LPA} LPA", j
    j["pay_min_lpa"], j["pay_max_lpa"] = (round(lo, 1) if lo else None), (round(hi, 1) if hi else None)
    j["pay_status"] = "unlisted" if hi is None else (f"≥{MIN_LPA}L" if lo is not None and lo >= MIN_LPA else f"reaches {MIN_LPA}L")
    if hi is None:
        flags.append("CTC not listed")
    for name, rx in FLAG_TITLE.items():
        if rx.search(title):
            flags.append(name)
    if AGENCY_CLUE.search(org):
        flags.append("Agency-name clue")
    if hc is None:
        flags.append("Headcount unknown")
    if age is not None and age > PRIMARY_DAYS:
        flags.append("8-10 days old (exception)")
    j["categories"] = fams
    j["family"] = fams[0]
    j["profile"] = profs[0][0]
    j["profiles"] = [p for p, _ in profs]
    j["flags"] = flags
    j["age_days"] = None if age is None else round(age, 1)
    return True, "", j


def score(j, funded_match=None):
    """Capacity-to-pay signals -> tier A (strong) / B (some) / C (unverified startup)."""
    sig, sc = [], 0
    if j["source"] == "ycombinator" or j.get("yc_batch"):
        sc += 3; sig.append(f"YC-backed {j.get('batch') or j.get('yc_batch') or ''}".strip())
    b = j.get("wf_badges") or []
    if "Top Investors" in b: sc += 3; sig.append("Top investors")
    if "Recently Funded" in b: sc += 3; sig.append("Recently funded")
    if j.get("target"):
        sc += 2; sig.append("On Mesa target list")
    if j.get("cs_stage") == "Raised funding":
        sc += 3; sig.append("Raised funding (Cutshort)")
    elif j.get("cs_stage") == "Profitable":
        sc += 3; sig.append("Profitable (Cutshort)")
    r = j.get("raised_usd") or 0
    if r >= 2e6:
        sc += 3 if r >= 5e6 else 2
        src = j.get("funding_source") or "Wellfound"
        sig.append(f"Raised ${r / 1e6:.1f}M ({src})" if r < 1e9 else f"Raised ${r / 1e9:.1f}B ({src})")
    if funded_match: sc += 3; sig.append(f"Raised {funded_match['amount']} (Inc42 {funded_match['date'][5:11].strip()})")
    if (j.get("pay_status") or "").startswith("≥"): sc += 3; sig.append(f"Pay ≥{MIN_LPA}L listed")
    elif (j.get("pay_status") or "").startswith("reaches"): sc += 2; sig.append(f"Pay range reaches {MIN_LPA}L")
    hc = j.get("headcount_n")
    if hc is None and j.get("_size_bucket"):
        m = re.search(r"SIZE_(\d+)", j["_size_bucket"]); hc = int(m.group(1)) if m else None
    if hc is not None and 11 <= hc <= 1000: sc += 1
    if j.get("org_founded") and j["org_founded"] >= 2012: sc += 1; sig.append(f"Founded {j['org_founded']}")
    j["score"], j["signals"] = sc, sig
    j["tier"] = "A" if sc >= 4 else "B" if sc >= 2 else "C"


def process(raw, funded=None):
    """raw jobs (any source) -> (kept list, excluded list). Merges the same role in several cities."""
    kept, excluded = {}, []
    for j in raw:
        ok, why, _ = classify(j)
        if ok:
            import funding
            score(j, funding.match(funded, j["organization"]) if funded else None)
            key = ((j["organization"] or "").lower().strip(), (j["title"] or "").lower().strip())
            if key in kept:
                m = kept[key]
                m["locations_normalized"] += [x for x in j["locations_normalized"] if x not in m["locations_normalized"]]
                if (j["date_posted"] or "") > (m["date_posted"] or ""):
                    m["date_posted"], m["age_days"] = j["date_posted"], j["age_days"]
                m.setdefault("also_on", []).append(j["source"])
            else:
                kept[key] = j
        else:
            excluded.append({"title": j["title"], "organization": j["organization"], "source": j["source"], "url": j["url"], "reason": why})
    return sorted(kept.values(), key=lambda j: j["date_posted"] or "", reverse=True), excluded


def scrape_wf_yc(log=print):
    tasks = [("wf", r, l) for r in WF_ROLES for l in WF_LOCS] + [("yc", r, l) for r in YC_ROLES for l in YC_LOCS]
    errors = {}

    def run_group(group, delay):
        res = []
        for t in group:   # sequential per site, polite pacing
            kind, r, l = t
            try:
                res += (fetch_wellfound if kind == "wf" else fetch_yc)(r, l)
            except Exception as e:
                errors[f"{kind}/{r}/{l}"] = str(e)[:120]
            time.sleep(delay)
        log(f"{group[0][0]} done: {len(res)} listings")
        return res

    with ThreadPoolExecutor(max_workers=2) as ex:  # the two sites in parallel, each one request at a time
        fw = ex.submit(run_group, [t for t in tasks if t[0] == "wf"], 2.5)
        fy = ex.submit(run_group, [t for t in tasks if t[0] == "yc"], 1.0)
        raw = fw.result() + fy.result()
    return list({j["id"]: j for j in raw}.values()), errors



if __name__ == "__main__":
    raw, err = scrape_wf_yc()
    kept, exc = process(raw)
    print(f"raw={len(raw)} kept={len(kept)} errors={len(err)}")
    for j in kept:
        print(f"{j['source'][:2]} | {j['family']:<18} | {j['title'][:46]:<46} | {j['organization'][:20]:<20} | {', '.join(j['locations_normalized'])[:22]:<22} | {j['age_days']}d | {j['ctc'] or '-'} | {j['pay_status']}")
