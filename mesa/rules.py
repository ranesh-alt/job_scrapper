"""Mesa rules engine: checks 1-4 (title, age, location, CTC), the Business Analyst rule, the duplicate check and the verdict.

Every rule VALUE (role titles, excludes, cities, the CTC floor, the age cap ...) is read from the rules dict (rules.json).
What lives here is only the reading logic: how a title is split into words, how a salary string is parsed, how a
location string is read. The word lists that reading needs (what "per month" looks like, which words mean "up to" ...)
are in DEFAULTS below and are used only when rules.json does not carry the same key, so the owner can override any of them.
No network, no files (except the optional `python -m mesa.rules report` sanity report).
"""
import math
import re
from datetime import date, datetime, timedelta, timezone
from functools import lru_cache

from . import schema

# ============================================================================================================
# Reading vocabulary. Each key is a path into rules.json ("ctc.monthly_words" = rules["ctc"]["monthly_words"]);
# the value here is the fallback when rules.json has no such key. A trailing * on a word means "and its endings".
# ============================================================================================================
DEFAULTS = {
    "verdict.unknown_needs_review": [],
    "seniority.head_words": ["Head"],
    "seniority.head_exceptions": ["Head Office", "Head Quarters"],
    "quality_guards.ignore_phrases": ["on-site", "on site", "onsite", "off-site", "off site"],
    "post_age.future_tolerance_days": 1,
    "ctc.basis": "fixed",
    "ctc.max_plausible_lpa": None,
    "ctc.min_plausible_lpa": 0.1,
    "ctc.bare_number_min_rupees": 100000,
    "ctc.short_text_max_chars": 70,
    "ctc.units": {"k": 1e3, "l": 1e5, "lpa": 1e5, "lpm": 1e5, "lakh": 1e5, "lakhs": 1e5, "lac": 1e5, "lacs": 1e5,
                  "m": 1e6, "mn": 1e6, "cr": 1e7, "crore": 1e7, "crores": 1e7},
    "ctc.annual_units": ["lpa"],
    "ctc.monthly_units": ["lpm"],
    "ctc.monthly_words": ["per month", "a month", "/ month", "/ mo", "/ m", "pm", "p.m", "monthly", "per mth"],
    "ctc.in_hand_words": ["in hand", "in-hand", "take home", "take-home"],
    "ctc.annual_words": ["per annum", "per year", "a year", "/ yr", "/ year", "/ annum", "pa", "p.a", "annually", "yearly", "annual"],
    "ctc.other_period_words": ["per hour", "/ hr", "/ hour", "an hour", "hourly", "per day", "/ day", "a day", "daily", "per week", "/ week", "weekly"],
    "ctc.upto_words": ["up to", "upto", "max", "maximum", "max of", "maximum of", "till"],
    "ctc.below_words": ["less than", "below", "under", "<"],
    "ctc.atleast_words": ["min", "minimum", "above", "over", "at least", "more than", "starting at", "starting from", "starting", "from", ">"],
    "ctc.open_top_words": ["and above", "or more", "onwards"],
    "ctc.fixed_words": ["fixed", "base", "basic"],
    "ctc.variable_words": ["variable", "bonus", "incentive", "incentives", "performance pay", "commission"],
    "ctc.total_words": ["ote", "on target earnings", "on-target earnings", "total", "total ctc", "overall", "ctc"],
    "ctc.funding_words": ["fund*", "raised", "raise", "backed", "valuation", "series a", "series b", "series c", "series d", "series e",
                          "revenue*", "turnover", "invest*", "grant*"],
    "ctc.not_salary_words": ["budget*", "spend*", "gmv", "arr", "aum", "portfolio*", "ticket size", "deal size", "target", "targets", "quota*",
                             "book size", "p&l", "loan", "loans", "disburs*"],
    "ctc.candidate_pay_words": ["current ctc", "current salary", "current compensation", "current package", "current fixed", "present ctc",
                                "present salary", "existing ctc", "last drawn", "expected ctc", "expected salary", "cctc", "ectc"],
    "ctc.pay_words": ["ctc", "salary", "salaries", "compensation", "package", "pay", "pays", "remuneration", "lpa", "per annum", "stipend"],
    "ctc.foreign_currency_words": ["€", "£", "eur", "euro", "euros", "gbp", "aed", "sgd", "cad", "aud"],
    "locations.not_stated": "unknown",
    "locations.not_given": ["not specified", "not disclosed", "not mentioned", "not available", "not stated", "location not specified", "multiple locations",
                            "multiple cities", "various locations", "all locations", "anywhere", "flexible", "na", "n/a", "tbd", "to be decided"],
    "locations.foreign_places": ["united states", "usa", "u.s.a", "united kingdom", "uk", "canada", "pakistan", "bangladesh", "sri lanka", "nepal", "singapore",
                                 "uae", "united arab emirates", "dubai", "abu dhabi", "saudi arabia", "qatar", "kuwait", "bahrain", "oman", "australia",
                                 "new zealand", "germany", "france", "netherlands", "ireland", "spain", "italy", "sweden", "switzerland", "poland", "portugal",
                                 "japan", "china", "hong kong", "south korea", "malaysia", "indonesia", "thailand", "vietnam", "philippines", "egypt", "nigeria",
                                 "kenya", "south africa", "israel", "turkey", "brazil", "mexico", "europe", "emea", "apac", "latam", "north america",
                                 "middle east", "worldwide", "global"],
    "dedupe.company_suffixes": ["pvt", "private", "ltd", "limited", "llp", "inc", "llc", "corp", "corporation", "plc", "gmbh", "opc", "india",
                                "technologies", "technology", "software", "education"],
    "dedupe.tagline_min_words": 2,
    "dedupe.company_aliases": {},
    "dedupe.title_aliases": {"sr": "senior", "jr": "junior"},
    "dedupe.title_noise_words": ["hybrid", "onsite", "on", "site", "wfh", "wfo", "office", "based", "only", "location", "work", "from", "home", "in",
                                 "and", "or", "india"],
    "dedupe.placeholder_companies": ["Confidential", "Confidential Company", "Company Confidential", "Stealth", "Stealth Startup", "Stealth Mode",
                                     "Stealth Mode Startup", "Undisclosed", "Not Disclosed", "Anonymous", "Hidden", "Client", "Our Client", "NA", "N/A"],
}


def _v(rules, path):
    """The rules.json value at a dotted path, or the reading default above when rules.json does not carry it."""
    node = rules or {}
    for k in path.split("."):
        node = node.get(k) if isinstance(node, dict) else None
        if node is None:
            return DEFAULTS[path]
    return node


@lru_cache(maxsize=None)
def _default_rules():
    return schema.load_rules()


def _word_pattern(words, gap=r"\s+"):
    parts = []
    for w in sorted({str(x).lower() for x in words}, key=len, reverse=True):
        stem = w.rstrip("*")
        parts.append(gap.join(re.escape(x) for x in stem.split()) + (r"\w*" if w.endswith("*") else ""))
    return "(?:" + "|".join(parts) + ")" if parts else "(?!x)x"


@lru_cache(maxsize=512)
def _words_rx(words, mode="any"):
    """Whole-word matcher for a word list. mode: 'any' = anywhere, 'tail' = just before the end, 'lead' = right at the start."""
    if mode == "lead":
        return re.compile(r"\s*(?:inr\b\s*)?" + _word_pattern(words, r"\s*") + r"\.?(?![a-z0-9])", re.I)
    core = r"(?<![a-z0-9])" + _word_pattern(words) + r"(?![a-z0-9])"
    return re.compile(core + (r"(?:\s+of)?[^a-z0-9]*$" if mode == "tail" else ""), re.I)


def _rx(rules, path, mode="any"):
    return _words_rx(tuple(_v(rules, path)), mode)


# ============================================================================================================
# Title matching
# ============================================================================================================
SEP = "|"      # a break inside a title: " - ", ",", "(", ":", "/" ... A phrase never matches across a break.
_DASH = "-\u2010\u2011\u2012\u2013\u2014\u2015"


@lru_cache(maxsize=50000)
def _tokens(text):
    """'Sr. Manager - Founder's Office (Strategy & Ops)' -> ('sr','manager','|','founders','office','|','strategy','and','ops').
    Case, apostrophes, dots and in-word hyphens are ignored ('V.P.' reads as 'vp'); '&' reads as 'and'; '/' is a break."""
    s = str(text or "").lower()
    s = re.sub(r"[’'`´‘]", "", s)
    s = re.sub(r"(?<![a-z0-9])(?:[a-z]\.)+[a-z]?(?![a-z0-9])", lambda m: m.group(0).replace(".", ""), s)   # 'V.P.' -> 'vp'
    s = s.replace("&", " and ").replace(".", " ")                                                          # 'Sr.Finance' -> 'sr finance'
    s = re.sub(rf"\s[{_DASH}]+|[{_DASH}]+\s|[\u2012-\u2015]", " | ", s)      # a dash with a space beside it, or a long dash
    s = re.sub(r"[,;:()\[\]{}|•·/\\]", " | ", s)
    s = re.sub(r"[^a-z0-9|]+", " ", s)
    out = []
    for t in s.split():
        if t == SEP and (not out or out[-1] == SEP):
            continue
        out.append(t)
    while out and out[-1] == SEP:
        out.pop()
    return tuple(out)


def _spans(T, phrase, plural=False):
    """Every (start, end) where the phrase's words occur in T as whole words, in order. plural=True also accepts a
    trailing 's' on the last word ('Interns', 'Designers')."""
    P = _tokens(phrase)
    n = len(P)
    if not n or n > len(T):
        return []
    out = []
    for i in range(len(T) - n + 1):
        if T[i:i + n] == P or (plural and T[i:i + n - 1] == P[:-1] and T[i + n - 1] == P[-1] + "s"):
            out.append((i, i + n))
    return out


def _covered(span, shields):
    return any(a <= span[0] and span[1] <= b for a, b in shields)


def _plen(phrase):
    return len(" ".join(t for t in _tokens(phrase) if t != SEP))


def _level_words(rules):
    lv = rules.get("level", {})
    return {t for term in lv.get("junior_terms", []) + lv.get("senior_terms", []) for t in _tokens(term)}


def _role_hits(T, phrase, level_words):
    """Like _spans, but a phrase that itself contains a break ('Manager - Strategy') must start its segment, apart from
    level words ('Senior Manager - Strategy'). Otherwise 'Product Manager - Growth' would read as 'Manager - Growth'."""
    hits = _spans(T, phrase, plural=True)           # 'Hiring Program Managers'
    if SEP not in _tokens(phrase):
        return hits
    ok = []
    for i, j in hits:
        k = i
        while k > 0 and T[k - 1] != SEP:
            k -= 1
        if all(w in level_words for w in T[k:i]):
            ok.append((i, j))
    return ok


def _role_phrases(role, rules):
    return list(role.get("titles", [])) + (list(role.get("extra_titles", [])) if rules.get("use_extra_titles") else [])


def _role_by_id(rules, role_id):
    return next((r for r in rules["roles"] if r["id"] == role_id), None)


def _join_words(items):
    items = list(items)
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + " and " + items[-1]


def _reporting_shields(T, role_ends):
    """Parts of a title that say who the role reports to or sits with, not what level it is:
    'Chief of Staff to the CTO', 'Chief of Staff to Founder & CEO', 'Product Manager, Office of the CTO', "Growth Manager (CMO's Office)".
    'to' counts only straight after a Mesa role phrase, so 'Manager to Director' (a seniority range) is not shielded."""
    shields, n, i = [], len(T), 0
    while i < n:
        if T[i] == "to" and i in role_ends:
            start = i + 1
        elif T[i] == "office" and i + 1 < n and T[i + 1] == "of":
            start = i + 2
        else:
            i += 1
            continue
        j = start
        while j < n and T[j] != SEP:
            j += 1
        shields.append((start, j))
        i = max(j, i + 1)
    for i, t in enumerate(T):
        if t == "office":                              # '<officer> Office': up to two words before it, inside the same segment
            k = i
            while k > 0 and T[k - 1] != SEP and i - k < 2:
                k -= 1
            shields.append((k, i))
    return shields


def match_title(title, rules):
    """Check 1. Returns {"status", "role_id", "role", "family", "n", "phrase", "why", "detail", "review_flags"}."""
    res = {"status": "fail", "role_id": None, "role": None, "family": None, "n": None, "phrase": None, "why": None,
           "detail": "", "review_flags": []}
    T = _tokens(title)
    n_roles = len(rules["roles"])
    if not T:
        res.update(why="no_match", detail="The post has no title")
        return res

    # 1. exclude terms beat everything (with their exceptions, e.g. 'Key Accounts')
    exceptions = rules.get("exclude_title_exceptions", {})
    hit = None
    for term in rules.get("exclude_title_terms", []):
        spans = _spans(T, term, plural=True)
        if not spans:
            continue
        exc = exceptions.get(term)
        shields = [sp for e in (exc if isinstance(exc, list) else []) for sp in _spans(T, e)]
        if any(not _covered(sp, shields) for sp in spans) and (hit is None or _plen(term) > _plen(hit)):
            hit = term
    if hit:
        res.update(why="exclude", phrase=hit, detail=f"Title contains the excluded term '{hit}'")
        return res

    # 2. above-range seniority (Director, VP, C-level) beats includes, except the listed exceptions ('Chief of Staff') and
    #    the officer a role reports to ('Chief of Staff to the CTO' is a Chief of Staff, not a CTO)
    sen = rules.get("seniority", {})
    shields = [sp for e in sen.get("above_range_exceptions", []) for sp in _spans(T, e)]
    role_ends = {sp[1] for role in rules["roles"] for ph in _role_phrases(role, rules) for sp in _spans(T, ph)} | {sp[1] for sp in shields}
    shields += _reporting_shields(T, role_ends)
    hit = None
    for term in sen.get("above_range_terms", []):
        if any(not _covered(sp, shields) for sp in _spans(T, term, plural=True)) and (hit is None or _plen(term) > _plen(hit)):
            hit = term
    if hit:
        res.update(why="above_range", phrase=hit, detail=f"Title is above Mesa's range ('{hit}' level)")
        return res

    # 3. the keyword map: longest phrase wins, then the lower row number
    lw = _level_words(rules)
    best = None
    for role in rules["roles"]:
        for phrase in _role_phrases(role, rules):
            hits = _role_hits(T, phrase, lw)
            if hits:
                key = (-_plen(phrase), role["n"], hits[0][0])
                if best is None or key < best[0]:
                    best = (key, role, phrase, hits[0])

    # 'Head' anywhere in the title ('Head of X', 'Head - X', 'Head X', 'X Head') - unless the word is part of the matched phrase
    # itself (a title listed in rules.json such as 'City Head') or of a listed exception ('Head Office')
    inside = best[3] if best else (0, 0)
    head_ok = [sp for e in _v(rules, "seniority.head_exceptions") for sp in _spans(T, e)] + [inside]
    head_word = next((w for w in _v(rules, "seniority.head_words")
                      if any(not _covered(sp, head_ok) for sp in _spans(T, w, plural=True))), None)

    if best is None:
        ba = rules.get("business_analyst") or {}
        ba_phrase = next((p for p in ba.get("titles", []) if _spans(T, p)), None)
        role = _role_by_id(rules, ba.get("role_id")) if ba_phrase else None
        if role and not head_word:
            res.update(status="review", role_id=role["id"], role=role["role"], family=role["family"], n=role["n"], phrase=ba_phrase,
                       review_flags=["business_analyst"],
                       detail=f"'{ba_phrase}' counts as {role['role']} only when the job description shows strategy or operations work; "
                              f"the description has not been read yet")
            return res
        res.update(why="no_match", detail=f"Title does not match any of the {n_roles} Mesa roles")
        return res

    _, role, phrase, _span = best
    if head_word and role["id"] not in sen.get("head_of_allowed_role_ids", []):
        allowed = [r["role"] for r in rules["roles"] if r["id"] in sen.get("head_of_allowed_role_ids", [])]
        res.update(why="above_range", phrase=head_word,
                   detail=f"'{head_word}' titles qualify only in {_join_words(allowed) if allowed else 'no role'}; this one is a {role['role']} title")
        return res

    res.update(status="pass", role_id=role["id"], role=role["role"], family=role["family"], n=role["n"], phrase=phrase,
               detail=f"Title matches the {role['role']} role ('{phrase}')")

    # 4. borderline titles go to the human review queue, with the role still assigned
    reasons = []
    for term in sen.get("review_terms", []):
        if _spans(T, term):
            res["review_flags"].append(f"seniority:{term}")
            reasons.append(f"'{term}' may be above Mesa's range")
    guard = rules.get("quality_guards") or {}
    guard_fail = False
    if role["id"] in guard.get("applies_to_role_ids", []):
        plain = _rx(rules, "quality_guards.ignore_phrases").sub(" ", str(title or ""))      # 'Operations Manager (on-site)' is a work mode, not a site job
        G = _tokens(plain)
        terms = [t for t in guard.get("frontline_ops_terms", []) if _spans(G, t, plural=True)]
        if terms:
            res["review_flags"].append("frontline_ops:" + ",".join(terms))
            reasons.append(f"it looks like a frontline operations job ('{terms[0]}')")
            guard_fail = guard.get("action") == "fail"
    if reasons:
        if guard_fail:
            res.update(status="fail", why="exclude", role_id=None, role=None, family=None, n=None,
                       detail=f"Title matches {role['role']} but {reasons[-1]}")
        else:
            res.update(status="review", detail=f"Title matches the {role['role']} role, but " + " and ".join(reasons) + "; needs a human look")
    return res


def level_of(title, years_min, role_id, rules):
    """Junior | Mid | Senior. Order (rules.level): title terms, then years asked, then the role's default_level."""
    lv = rules.get("level", {})
    T = _tokens(title)
    junior = any(_spans(T, t) for t in lv.get("junior_terms", []))
    senior = any(_spans(T, t) for t in lv.get("senior_terms", []))
    if junior and senior:
        return "Mid"                     # 'Senior Associate': both signals, so neither end of the scale
    if junior:
        return "Junior"
    if senior:
        return "Senior"
    if years_min is not None:
        y = lv.get("years", {})
        if y.get("junior_max") is not None and years_min <= y["junior_max"]:
            return "Junior"
        if y.get("mid_max") is not None and years_min <= y["mid_max"]:
            return "Mid"
        return "Senior"
    role = _role_by_id(rules, role_id)
    return (role or {}).get("default_level") or "Mid"


# ============================================================================================================
# Years of experience
# ============================================================================================================
_YEARS = re.compile(r"(?<![\d.])(\d{1,2})(?:\.\d)?\s*(?:\+|plus)?\s*(?:(?:-|–|—|to)\s*(\d{1,3})(?:\.\d)?\s*\+?\s*)?(?:years?|yrs?|yoe)\b", re.I)
_YEARS_BARE = re.compile(r"^\D{0,12}?(\d{1,2})\s*(?:\+|(?:-|–|—|to)\s*\d{1,3}\s*\+?)?\s*$", re.I)
_EXP_CONTEXT = re.compile(r"experience|\bexp\b|\byoe\b|worked|working in|background|track record", re.I)
_SENTENCE_END = re.compile(r"(?<![Rr]s)(?<![Pp]\.[Aa])(?<![Pp]\.[Mm])(?<![Ee]\.[Gg])(?<![Ii]\.[Ee])[.!?;]\s+|\n")


def parse_years(text):
    """Minimum years of experience asked: '3-5 Yrs' -> 3, '2+ years of experience' -> 2, 'Fresher' -> 0, nothing found -> None.
    In long text (a JD) a figure counts only when its own sentence is about experience ('10 years of legacy' is ignored)."""
    t = str(text if text is not None else "").strip()
    if not t:
        return None
    short = len(t) <= 40
    for m in _YEARS.finditer(t):
        if re.match(r"\s*old\b", t[m.end():], re.I):
            continue
        before = re.split(r"[.!?;]\s+", t[max(0, m.start() - 80):m.start()])[-1]
        after = re.split(r"[.!?;]\s+", t[m.end():m.end() + 80])[0]
        if (short and len(_YEARS.findall(t)) == 1) or _EXP_CONTEXT.search(before + m.group(0) + after):
            v = int(m.group(1))
            if v <= 40:
                return v
    if short:
        m = _YEARS_BARE.match(t)
        if m:
            return int(m.group(1))
        if re.search(r"\bfreshers?\b", t, re.I):
            return 0
    return None


# ============================================================================================================
# CTC  (started as a port of v1: collector.parse_pay, linkedin.find_pay, linkedin.clean_pay; golden cases in benchmark.PAY_GOLDEN)
# ============================================================================================================
_CUR = r"(?:₹|rs\.?|inr|\$|usd)"
_GAP_SPLIT = re.compile(r"[,+;()/|&]|\band\b|\bplus\b", re.I)


@lru_cache(maxsize=16)
def _amount_rx(units):
    alts = "|".join(re.escape(u) for u in sorted(units, key=len, reverse=True))
    return re.compile(rf"(?<![a-z\d.])(?:({_CUR})\s*)?(\d+(?:\.\d+)?)(?!\d)(?:\s*({alts})(?![a-z]))?", re.I)


def _num(v):
    """14.0 -> '14', 19.5 -> '19.5'. Cut, never rounded up: 19.99999 reads '19.99', not '20'."""
    if v is None:
        return ""
    return f"{math.floor(v * 100 + 1e-9) / 100:.2f}".rstrip("0").rstrip(".")


def _read_pay(text, rules):
    """Read one pay statement. Returns None when it holds no figure at all, {"readable": False} when it holds figures that
    cannot be turned into an annual amount, else {"readable": True, "lo", "hi", "below", "total", "usd", "span"} in lakh per year."""
    r = rules.get("ctc") or {}
    usd_inr = r.get("usd_inr")
    t = re.sub(r"(?<=\d),(?=\d)", "", str(text or "").split("•")[0])
    pct = [float(m.group(1)) for m in re.finditer(r"(\d+(?:\.\d+)?)\s*%\s*(?:of\s+\w+\s+)?(?:as\s+|annual\s+|performance\s+)?" + _word_pattern(_v(rules, "ctc.variable_words")) + r"(?![a-z])", t, re.I)]
    t = re.sub(r"\d+(?:\.\d+)?\s*%", lambda m: " " * len(m.group(0)), t)            # percentages are not amounts ('0.5% equity'); a '% variable' is added below
    units = {str(k).lower(): v for k, v in _v(rules, "ctc.units").items()}
    raw = []
    for m in _amount_rx(tuple(units)).finditer(t):
        rest = t[m.end():]
        period, pe = None, m.end()
        for name, path in (("month", "ctc.monthly_words"), ("year", "ctc.annual_words"), ("other", "ctc.other_period_words"), ("hand", "ctc.in_hand_words")):
            pm = _rx(rules, path, "lead").match(rest)
            if pm:
                period, pe = name, m.end() + pm.end()
                break
        raw.append({"cur": bool(m.group(1)), "num": float(m.group(2)), "unit": (m.group(3) or "").lower(), "s": m.start(), "e": m.end(), "period": period, "pe": pe})
    if not raw:
        return None
    if _rx(rules, "ctc.foreign_currency_words").search(t):
        return {"readable": False}
    usd = bool(re.search(r"\$|\busd\b", t, re.I)) and not re.search(r"₹|\binr\b|lpa|lakh", t, re.I)
    if usd and not usd_inr:
        return {"readable": False}
    annual_units, monthly_units = set(_v(rules, "ctc.annual_units")), set(_v(rules, "ctc.monthly_units"))
    bare_min, low = _v(rules, "ctc.bare_number_min_rupees"), _v(rules, "ctc.min_plausible_lpa")

    def lakhs(num, unit, period):
        if period == "other":
            return None                                             # hourly / daily / weekly pay is not converted
        rupees = num * units.get(unit, 1) * (usd_inr if usd else 1)
        small = not usd and rupees < bare_min and units.get(unit, 1) < bare_min      # '50k' or '45,000'; '0.8L' is plainly a yearly figure
        monthly = unit in monthly_units or (unit not in annual_units and (period == "month" or (period == "hand" and small)))
        if small and not monthly and unit not in annual_units:
            return None                                             # '45,000' or '25k' with no 'per month': month or year? not guessed
        v = rupees * (12 if monthly else 1) / 1e5
        return v if v >= low else 0.0                               # 0.0 = 'nothing' ('₹0L'), None = cannot be read

    # amounts -> items (a range 'A - B' is one item)
    items, i = [], 0
    while i < len(raw):
        a = raw[i]
        b = raw[i + 1] if i + 1 < len(raw) and re.fullmatch(r"\s*(?:-|–|—|to)\s*", t[a["pe"]:raw[i + 1]["s"]], re.I) else None
        it = {"s": a["s"], "e": (b or a)["pe"], "unit": a["unit"] or (b["unit"] if b else ""), "num": (b or a)["num"], "below": False, "upto": False, "labels": set()}
        if b:
            period = b["period"] or a["period"]
            x, y = lakhs(a["num"], a["unit"] or b["unit"], period), lakhs(b["num"], b["unit"] or a["unit"], period)   # '25-40 LPA': the unit on 40 applies to 25 too
            if x is None or y is None or not (x or y):
                it["lo"], it["hi"] = None, None
            elif x and y:
                it["lo"], it["hi"] = min(x, y), max(x, y)
            else:
                it["lo"], it["hi"] = None, max(x, y)                # '₹0L - ₹50L' is really 'up to 50'
            i += 2
        else:
            v = lakhs(a["num"], a["unit"], a["period"]) or None
            before, after = t[:a["s"]], t[a["pe"]:]
            q = _rx(rules, "ctc.below_words", "tail").search(before)
            if q:
                it.update(lo=None, hi=v, below=True, s=q.start())
            else:
                q = _rx(rules, "ctc.upto_words", "tail").search(before)
                if q:
                    it.update(lo=None, hi=v, upto=True, s=q.start())
                elif re.match(r"\s*max(?:imum)?\b", after, re.I):
                    it.update(lo=None, hi=v, upto=True, e=a["pe"] + re.match(r"\s*max(?:imum)?\b", after, re.I).end())
                elif re.match(r"\+(?!\s*[a-z0-9])", t[a["e"]:], re.I) or _rx(rules, "ctc.open_top_words", "lead").match(after) \
                        or _rx(rules, "ctc.atleast_words", "tail").search(before):
                    plus = re.match(r"\+(?!\s*[a-z0-9])", t[a["e"]:])
                    it.update(lo=v, hi=None, e=max(a["pe"], a["e"] + (plus.end() if plus else 0)))
                else:
                    it.update(lo=v, hi=v)
            i += 1
        items.append(it)

    # labels: 'fixed', 'variable', 'OTE' ... written just before or just after an amount
    kinds = (("fixed", "ctc.fixed_words"), ("variable", "ctc.variable_words"), ("total", "ctc.total_words"))
    for k, it in enumerate(items):
        prev_end = items[k - 1]["e"] if k else 0
        next_start = items[k + 1]["s"] if k + 1 < len(items) else len(t)
        gap_before, gap_after = t[prev_end:it["s"]], t[it["e"]:next_start]
        before = _GAP_SPLIT.split(gap_before)[-1] if (k == 0 or _GAP_SPLIT.search(gap_before)) else ""
        if k + 1 < len(items) and not _GAP_SPLIT.search(gap_after):
            after = "" if before.strip() else gap_after                 # an unbroken gap belongs to one neighbour only
            it["_gave_after"] = bool(after)
        else:
            after = _GAP_SPLIT.split(gap_after)[0]
        if k and not _GAP_SPLIT.search(gap_before) and not items[k - 1].get("_gave_after"):
            before = gap_before
        for name, path in kinds:
            rx = _rx(rules, path)
            if rx.search(before):
                it["labels"].add(name)
            am = rx.search(after[:30])
            if am:
                it["labels"].add(name)
                it["label_end"] = it["e"] + am.end()

    def usable(it):
        return it.get("hi") is not None or it.get("lo") is not None

    base = next((it for it in items if usable(it)), None)
    if base is None:
        return {"readable": False}
    lo, hi, below, total, used = base["lo"], base["hi"], base["below"], False, [base]
    if _v(rules, "ctc.basis") == "total":
        fixed_like = lambda it: "fixed" in it["labels"]
        totals = [it for it in items if usable(it) and "total" in it["labels"] and not fixed_like(it) and "variable" not in it["labels"] and it is not base]
        variables = [it for it in items if usable(it) and "variable" in it["labels"] and not fixed_like(it) and it is not base]
        if "total" in base["labels"] and not fixed_like(base):
            pass                                                        # 'CTC 30 LPA (24 fixed + 6 variable)': the first figure already is the total
        elif totals:
            top = max(totals, key=lambda it: it["hi"] if it["hi"] is not None else it["lo"])
            lo, hi, below, total, used = top["lo"], top["hi"], top["below"], True, [base, top]
        elif variables and "variable" not in base["labels"]:
            add_lo = sum((it["lo"] if it["lo"] is not None else it["hi"]) for it in variables)
            add_hi = sum((it["hi"] if it["hi"] is not None else it["lo"]) for it in variables)
            lo = None if lo is None else lo + add_lo
            hi = None if hi is None else hi + add_hi
            total, used = True, [base] + variables
        elif pct and len(pct) == 1 and pct[0] <= 100 and "variable" not in base["labels"]:
            lo = None if lo is None else lo * (1 + pct[0] / 100)          # '18 LPA fixed + 20% variable'
            hi = None if hi is None else hi * (1 + pct[0] / 100)
            total = True
        # 'negotiable up to 22' after the main figure raises the top
        for it in items:
            if it is base or it in used or not it["upto"]:
                continue
            top = it["hi"]
            if top is None and not it["unit"] and base["unit"] in units and hi is not None:
                top = it["num"] * units[base["unit"]] / 1e5            # a bare number after 'up to' takes the unit of the main figure
            if top is not None and hi is not None and top > hi:
                hi, used = top, used + [it]
    high = _v(rules, "ctc.max_plausible_lpa")
    top = hi if hi is not None else lo
    if high is not None and top is not None and max(x for x in (lo, hi) if x is not None) > high:
        return {"readable": False}                                      # a board data error, e.g. '₹700000L'
    s, e = min(it["s"] for it in used), max(max(it["e"], it.get("label_end", 0) if total else 0) for it in used)
    return {"readable": True, "lo": lo, "hi": hi, "below": below, "total": total, "usd": usd, "span": t[s:e].strip(" ,;:(")}


def _scan_pay(text, rules, strict=True):
    """Look for the offered pay inside prose. Returns (snippet, reading) or ("", None). Sentences about funding or revenue, and
    sentences about the candidate's own current / expected pay, are skipped. With strict=True (a full JD) the sentence must also
    carry a pay word (CTC, salary, LPA ...) and the figure must not be a budget / target / portfolio figure."""
    text = str(text or "")
    prev = ""
    for sent in _SENTENCE_END.split(text):
        context, prev = (prev + " " + sent if len(prev) <= 40 else sent), sent
        if not re.search(r"\d", sent):
            continue
        if _rx(rules, "ctc.funding_words").search(sent) or _rx(rules, "ctc.candidate_pay_words").search(sent):
            continue
        got = _read_pay(sent, rules)
        if not got or not got["readable"]:
            continue
        if strict:
            annual_unit = any(re.search(rf"\d\s*{re.escape(u)}(?![a-z])", got["span"], re.I) for u in _v(rules, "ctc.annual_units"))
            if not _rx(rules, "ctc.pay_words").search(context):
                continue
            if _rx(rules, "ctc.not_salary_words").search(sent) and not annual_unit:
                continue
        return got["span"], got
    return "", None


def find_ctc_in_text(text, strict=True, rules=None):
    """A pay phrase inside prose (a JD), or ''. See _scan_pay."""
    return _scan_pay(text, rules or _default_rules(), strict)[0]


def _ctc_dict(got, display, text):
    r6 = lambda v: None if v is None else round(v, 6)                # 21.599999999999998 -> 21.6; 19.99999 stays below 20
    out = {"listed": True, "min_lpa": r6(got["lo"]), "max_lpa": r6(got["hi"]), "display": display, "text": text}
    if got.get("below"):
        out["top_exclusive"] = True
    if got.get("total"):
        out["basis"] = "total"
    if got.get("usd"):
        out["currency"] = "USD"
    return out


def parse_ctc(text, rules, hidden_band=None):
    """Salary exactly as listed -> {"listed", "min_lpa", "max_lpa", "display", "text"}. Nothing stated = "Not listed" (never guessed).
    Something stated that cannot be read = listed False, "readable" False, and the employer's own words kept in "text" / "display"."""
    short = _v(rules, "ctc.short_text_max_chars")
    raw = re.sub(r"\s+", " ", str(text if text is not None else "").strip())
    got, shown = None, raw
    if raw:
        head = raw.split("•")[0].strip()
        if len(head) > short:
            shown, got = _scan_pay(raw, rules, strict=True)             # prose: look for a pay sentence in it
        elif _rx(rules, "ctc.funding_words").search(head):
            shown, got = _scan_pay(head, rules, strict=False)           # 'Backed by ₹21M in funding' is not a salary
        else:
            got = _read_pay(head, rules)
            if got and not got["readable"] and re.match(r"\s*(?:₹|rs\b|inr\b)", head, re.I) and re.fullmatch(r"(?:₹|rs\.?|inr|[\s\d.,\-–—])*", head, re.I):
                nums = [float(x) for x in re.findall(r"\d+(?:\.\d+)?", re.sub(r"(?<=\d),(?=\d)", "", head))]
                if nums and max(nums) < _v(rules, "ctc.min_plausible_lpa") * 1e5:
                    got = None                                          # '₹1000–1500': bare, and too small to be a year's pay -> not a salary, not listed
    if got and got["readable"]:
        return _ctc_dict(got, raw if len(raw) <= short else shown, raw)
    band = re.sub(r"\s+", " ", str(hidden_band or "").strip())
    if band:
        b = _read_pay(band, rules)
        if b and b["readable"]:
            return _ctc_dict(b, f"{band} (salary band, exact figure hidden)", raw)
    if got:                                                             # figures are there but could not be read
        return {"listed": False, "readable": False, "min_lpa": None, "max_lpa": None, "display": raw, "text": raw}
    return {"listed": False, "min_lpa": None, "max_lpa": None, "display": "Not listed", "text": raw if len(raw) <= short else ""}


def ctc_check(ctc, rules):
    """Check 4 -> (status, detail). Fails only when the listed figure / top of the range is below the floor."""
    r = rules.get("ctc") or {}
    floor = r.get("min_lpa")
    if ctc and ctc.get("readable") is False:
        said = str(ctc.get("text") or ctc.get("display") or "")
        return "unknown", f'CTC is on the post but could not be read: "{said[:80]}"'
    if not ctc or not ctc.get("listed"):
        status = r.get("not_listed", "pass")
        return (status if status in schema.STATUSES else "pass"), "CTC is not listed on the post"
    lo, hi = ctc.get("min_lpa"), ctc.get("max_lpa")
    top_rule = r.get("rule", "top_of_range") == "top_of_range"
    figure = (hi if top_rule else lo)
    if floor is None:
        return "pass", f"Listed CTC is {ctc['display']}"
    what = "Listed CTC in total (fixed plus variable)" if ctc.get("basis") == "total" else "Listed CTC"
    tail = (f", converted from US dollars at {_num(r.get('usd_inr'))} rupees to the dollar" if ctc.get("currency") == "USD" else "") + f" (floor is {_num(floor)})"
    if ctc.get("top_exclusive") and hi is not None:
        if hi <= floor:
            return "fail", f"{what} is below {_num(hi)} LPA{tail}"
        return "pass", f"{what} is below {_num(hi)} LPA, which can still reach the floor{tail}"
    if figure is not None and figure < floor:
        if top_rule:
            return "fail", f"{what} tops out at {_num(hi)} LPA{tail}"
        return "fail", f"{what} starts at {_num(lo)} LPA{tail}"
    if lo is not None and hi is not None and lo != hi:
        return "pass", f"{what} is {_num(lo)} to {_num(hi)} LPA{tail}"
    if hi is None:
        if lo is not None and lo < floor:
            return "pass", f"{what} starts at {_num(lo)} LPA with no top figure stated, so it is not shown to be below the floor{tail}"
        return "pass", f"{what} is {_num(lo)} LPA or more{tail}"
    if lo is None:
        return "pass", f"{what} goes up to {_num(hi)} LPA{tail}"
    return "pass", f"{what} is {_num(hi)} LPA{tail}"


# ============================================================================================================
# Post age
# ============================================================================================================
IST = timezone(timedelta(hours=5, minutes=30))      # the sourcing day is an India day (schema.today_ist)


def _to_date(v):
    """A date, or the India-time date of a timestamp: '2026-12-11T20:30:00Z' is 12 Dec in India."""
    if isinstance(v, datetime):
        return v.astimezone(IST).date() if v.tzinfo else v.date()
    if isinstance(v, date):
        return v
    s = str(v).strip()
    if len(s) > 10:
        try:
            d = datetime.fromisoformat(s.replace("Z", "+00:00").replace("z", "+00:00"))
            return d.astimezone(IST).date() if d.tzinfo else d.date()
        except ValueError:
            pass
    try:
        return date.fromisoformat(s[:10])
    except (ValueError, TypeError):
        return None


def _ago(days):
    return "today" if days == 0 else "1 day ago" if days == 1 else f"{days} days ago"


def age_check(job, today, rules):
    """Check 2 -> {"status", "detail", "age_days"}. age_days = sourcing day minus posted_at (both as India dates)."""
    cap = rules["post_age"]["max_days"]
    posted = _to_date(job.get("posted_at")) if job.get("posted_at") else None
    if posted is None:
        return {"status": "fail", "age_days": None, "detail": f"The post shows no readable post date, so the {cap}-day cap cannot be confirmed"}
    age = (today - posted).days
    if age < -_v(rules, "post_age.future_tolerance_days"):
        return {"status": "fail", "age_days": None, "detail": f"The post date {posted.isoformat()} is in the future, so it cannot be trusted"}
    age = max(age, 0)        # a post dated 'tomorrow' is a time-zone artefact
    if age > cap:
        return {"status": "fail", "age_days": age, "detail": f"Posted {_ago(age)} (cap is {cap})"}
    # a date the board gave only roughly ('1 week ago' covers 7 to 13 days) cannot prove a post is inside the cap once it reaches the cap
    coarse = bool(job.get("posted_at_coarse"))
    if age >= cap and (coarse or job.get("posted_precision") == "relative"):
        about = "about a week ago" if cap == 7 else f"about {cap} days ago"
        return {"status": "fail", "age_days": age, "detail": f"Board says {about} or older; exact date not shown"}
    original = _to_date(job.get("original_posted_at")) if job.get("original_posted_at") else None
    if original is not None and original < posted:
        o_age = (today - original).days
        if o_age > cap:
            return {"status": "fail", "age_days": age, "detail": f"Reposted {_ago(age)}, but first posted {_ago(o_age)} (cap is {cap})"}
        return {"status": "pass", "age_days": age, "detail": f"Reposted {_ago(age)}, first posted {_ago(o_age)} (cap is {cap})"}
    if job.get("is_repost"):
        return {"status": "pass", "age_days": age, "detail": f"Reposted {_ago(age)}; the original post date is not shown (cap is {cap})"}
    if coarse:
        return {"status": "pass", "age_days": age, "detail": f"Posted about {_ago(age)}; the board gave only an approximate date (cap is {cap})"}
    return {"status": "pass", "age_days": age, "detail": f"Posted {_ago(age)} (cap is {cap})"}


# ============================================================================================================
# Location and work mode
# ============================================================================================================
_LOC_FILLER = {"fully", "100", "job", "jobs", "role", "position", "based", "work", "working", "only", "first", "option", "optional", "available",
               "ok", "friendly", "or", "and", "in", "the", "from", "anywhere", "location", "locations", "hybrid", "onsite", "on", "site", "office",
               "all", "areas", "wfo", "flexible", "of", "across", "within", "mode"}
_W_HYBRID = re.compile(r"\bhybrid\b", re.I)
_W_ONSITE = re.compile(r"\bon-?site\b|work from office|\bwfo\b|in-office|in office", re.I)
_LABEL = r"(?:location|work ?mode|workplace|work model|work type|work arrangement|job type)\s*[:\-–]\s*\(?"
_D_HYBRID = re.compile(rf"\(hybrid\)|{_LABEL}hybrid|\bhybrid[- ](role|position|job|work|working|model|mode|set-?up|arrangement|schedule|policy|culture|opportunity)\b|"
                       r"\bhybrid (from|in|out of|at)\b|this (is a|role is) hybrid", re.I)
_D_REMOTE = re.compile(rf"(fully|100%|completely|permanent(ly)?) remote|remote[- ](first|only|role|position|job|opportunity|work\b)|\(remote\)|"
                       rf"{_LABEL}remote|this (is a|role is) remote|work from (home|anywhere)|\bwfh\b", re.I)
_D_ONSITE = re.compile(rf"\bon-?site\b|work from (the )?office|\bwfo\b|in-office|in office role|(5|five|6|six) days? (a week )?(in|from|at) (the )?office|"
                       rf"{_LABEL}(office|in[- ]person)", re.I)
_WORK_MODES = ("Remote", "Hybrid", "On-site")


def work_mode_from_text(text):
    """Work mode stated in free text, or None. Explicit phrases only: 'Manage remote teams' and 'hybrid cloud' are not work modes.
    A short location-style string ('Hybrid - Hyderabad') may carry the bare word Hybrid."""
    t = str(text or "")
    if _D_HYBRID.search(t) or (len(t) <= 60 and re.match(r"\W*hybrid\b", t, re.I)) or re.search(r"[-–,(]\s*hybrid\s*\)?\s*$", t, re.I):
        return "Hybrid"
    if _D_REMOTE.search(t):
        return "Remote"
    if _D_ONSITE.search(t):
        return "On-site"
    return None


def _loc_norm(s):
    return " " + re.sub(r"[^a-z0-9]+", " ", str(s or "").lower()).strip() + " "


def _take_all(norm, phrases):
    found = []
    for ph in sorted(phrases, key=len, reverse=True):
        p = " " + re.sub(r"[^a-z0-9]+", " ", ph.lower()).strip() + " "
        if not p.strip():
            continue
        hit = False
        while p in norm:
            norm = norm.replace(p, "  ", 1)
            norm = " " + " ".join(norm.split()) + " "
            hit = True
        if hit:
            found.append(ph)
    return found, norm


def locate(locations_raw, rules, extra_text="", work_mode_hint=None):
    """Check 3 -> {"status", "locations", "work_mode", "detail"}.
    extra_text (title / JD) is used only for explicit work-mode phrases; work_mode_hint is the board's structured field."""
    L = rules["locations"]
    label = L.get("remote_india", {}).get("label", "Remote")
    alias_to_city = {a: city for city, aliases in L["allowed"].items() for a in list(aliases) + [city]}
    not_given = {_loc_norm(x) for x in _v(rules, "locations.not_given")}
    if isinstance(locations_raw, str):
        locations_raw = [locations_raw]
    raws = [str(x).strip() for x in (locations_raw or []) if x and str(x).strip()]

    cities, excluded, others, tied, vague, india_only = [], [], [], [], [], False
    remote_india, remote_bare, any_india, any_remote = False, False, False, False
    for raw in raws:
        norm = _loc_norm(raw)
        if norm in not_given:
            vague.append(raw)                      # 'Not specified', 'Multiple locations': the post does not say
            continue
        got_alias, norm = _take_all(norm, alias_to_city)
        got_excl, norm = _take_all(norm, L.get("excluded_by_mesa", []))
        got_remote, norm = _take_all(norm, L.get("remote_india", {}).get("patterns", []))
        got_foreign, norm = _take_all(norm, _v(rules, "locations.foreign_places"))
        has_india = " india " in norm
        norm = norm.replace(" india ", " ")
        residual = [w for w in norm.split() if w not in _LOC_FILLER]
        any_remote = any_remote or bool(got_remote)
        if got_foreign and not has_india:
            others.append(raw)                     # 'Hyderabad, Sindh, Pakistan': the country decides, not a city of the same name
            continue
        excl_names = [e.title() for e in got_excl]
        for e in excl_names:
            if e not in excluded:
                excluded.append(e)
        if got_remote and got_excl and not got_alias:
            tied.append(f"{_join_words(excl_names)}")      # 'Remote (Chennai)': remote, but tied to a city Mesa excludes
            continue
        for a in sorted(got_alias, key=lambda a: raw.lower().find(a.lower()) if a.lower() in raw.lower() else 999):
            if alias_to_city[a] not in cities:
                cities.append(alias_to_city[a])
        any_india = any_india or has_india or bool(got_alias) or bool(got_excl)
        if got_remote:
            if has_india:
                remote_india = True
            elif got_alias: pass                   # 'Remote (Pune)': remote, tied to that city; the city is the location
            elif not residual:
                remote_bare = True                 # 'Remote' with no place named: decided below, once every string is read
            elif not got_alias and not got_excl:
                others.append(raw)                 # remote, but tied to somewhere that is not India
        elif not got_alias and not got_excl:
            if residual:
                others.append(raw)
            elif has_india:
                india_only = True
            else:
                vague.append(raw)                  # 'Hybrid', 'Office': words, but no place
    if remote_bare and (any_india or not others):
        remote_india = True
    elif remote_bare:
        others.append("Remote (outside India)")

    # work mode: the board's structured field, then the location strings, then explicit phrases in the extra text
    loc_text = " | ".join(raws)
    mode = work_mode_hint if work_mode_hint in _WORK_MODES else None
    if not mode:
        mode = ("Hybrid" if _W_HYBRID.search(loc_text) else "Remote" if any_remote or (remote_india and not cities)
                else "On-site" if _W_ONSITE.search(loc_text) else None)
    if not mode:
        mode = work_mode_from_text(extra_text)
    remote_marker = work_mode_hint == "Remote" or work_mode_from_text(extra_text) == "Remote"
    if india_only and not cities and not remote_india and not others and not excluded and remote_marker:
        remote_india = True                        # 'India' + an explicit remote marker = remote across India
        mode = "Remote"

    allowed = cities + ([label] if remote_india else [])
    out = {"locations": allowed, "work_mode": mode or "Not stated"}
    rejected = excluded + others
    if allowed:
        detail = f"{_join_words(allowed)} is an allowed location" if len(allowed) == 1 else f"Open in {_join_words(allowed)}, all allowed locations"
        if rejected:
            detail = f"Also listed in {_join_words(rejected)}, but {_join_words(allowed)} {'is' if len(allowed) == 1 else 'are'} allowed"
        return {**out, "status": "pass", "detail": detail}
    if rejected:
        parts = []
        if tied:
            parts.append(f"remote, but tied to {_join_words(tied)}, which Mesa excludes")
        loose = [e for e in excluded if not any(e in x for x in tied)]
        if loose:
            parts.append(f"{_join_words(loose)} {'is' if len(loose) == 1 else 'are'} excluded by Mesa")
        if others:
            parts.append(f"{_join_words(others)} {'is' if len(others) == 1 else 'are'} not an allowed city or remote across India")
        return {**out, "status": "fail", "detail": "Location: " + "; ".join(parts)}
    status = _v(rules, "locations.not_stated")
    status = status if status in schema.STATUSES else "unknown"
    if india_only:
        return {**out, "status": status, "detail": "Location says only 'India', with no city and no remote marker"}
    if vague:
        return {**out, "status": status, "detail": f"Location says only '{vague[0]}', which names no city"}
    return {**out, "status": status, "detail": "The post shows no location"}


# ============================================================================================================
# Duplicates
# ============================================================================================================
UNNAMED = "#"      # in a dedupe key: the company is a placeholder ('Confidential'), so the key is tied to one posting


def _squash(s):
    return re.sub(r"[^a-z0-9]+", "", str(s or "").lower())


def norm_company(name, rules=None):
    """'Acme Labs Pvt. Ltd.' -> 'acmelabs', 'Razorpay Software Private Limited' -> 'razorpay', 'Physics Wallah' -> 'physicswallah',
    'Leucine - AI for Pharma' -> 'leucine'. Case, spacing, punctuation and trailing legal words do not make a different company."""
    rules = rules or _default_rules()
    s = str(name or "").lower().strip()
    full = _squash(s)
    s = re.sub(r"\([^)]*\)", " ", s)
    parts = [p for p in re.split(r"\s+[-–—:]\s+|\s*[|•]\s*", s.strip()) if p.strip()]
    if len(parts) > 1 and len(parts[1].split()) < _v(rules, "dedupe.tagline_min_words"):
        s = " ".join(parts[:2])                    # 'Info Edge - Naukri': a one-word tail is a unit name, not a tagline
    else:
        s = parts[0] if parts else ""              # 'Leucine - AI for Pharma': drop the tagline
    s = re.sub(r"[’'`.]", "", s.replace("&", " and "))
    toks = re.sub(r"[^a-z0-9]+", " ", s).split()
    suffixes = {str(x).lower() for x in _v(rules, "dedupe.company_suffixes")}
    while len(toks) > 1 and toks[-1] in suffixes:
        toks.pop()
    key = "".join(toks) or full
    aliases = {_squash(k): _squash(v) for k, v in _v(rules, "dedupe.company_aliases").items()}
    return aliases.get(key) or aliases.get(full) or key


def _norm_title(title, rules=None):
    """Lower-case words of the title. A bracket that holds only a place or a work mode ('(Remote)', '(Pune)', '[Hybrid - Mumbai]') is dropped;
    a bracket that names the team ('(Payments)') stays."""
    rules = rules or _default_rules()
    L = rules.get("locations") or {}
    noise = {w for x in _v(rules, "dedupe.title_noise_words") for w in _loc_norm(x).split()}
    for group in (list(L.get("allowed", {})), [a for v in L.get("allowed", {}).values() for a in v], L.get("excluded_by_mesa", []),
                  (L.get("remote_india") or {}).get("patterns", [])):
        noise |= {w for x in group for w in _loc_norm(x).split()}

    def drop(m):
        inner = _loc_norm(m.group(1)).split()
        return " " if inner and all(w in noise for w in inner) else m.group(0)
    s = re.sub(r"[(\[]([^()\[\]]*)[)\]]", drop, str(title or "").lower())
    s = re.sub(r"[’'`.]", "", s.replace("&", " and "))
    aliases = _v(rules, "dedupe.title_aliases")
    return " ".join(aliases.get(t, t) for t in re.sub(r"[^a-z0-9]+", " ", s).split())


def is_placeholder_company(name, rules=None):
    """True when the 'company' is not a name at all: empty, 'Confidential', 'Stealth Startup' ..."""
    rules = rules or _default_rules()
    return _squash(name) in {_squash(x) for x in _v(rules, "dedupe.placeholder_companies")} | {""}


def dedupe_key(company, title, rules=None, job_id=None):
    """Same company + same title = same opening, whichever board it came from. A posting whose company is not named
    ('Confidential') is keyed by its own id instead, so two different confidential employers are never merged."""
    rules = rules or _default_rules()
    c = norm_company(company, rules)
    if job_id and is_placeholder_company(company, rules):
        c = f"{c or 'unnamed'}{UNNAMED}{_squash(job_id)}"
    return f"{c}|{_norm_title(title, rules)}"


def _has_fail(job):
    return any(c["status"] == "fail" for c in job.get("checks", []))


_LEDGER_CACHE = {}


def _ledger_lookup(ledger, key):
    """The ledger entry for this opening, or None. Entries written before the key format changed are found too: every entry
    carries its company and title, so its key is worked out again with today's rules."""
    if not ledger:
        return None
    if key in ledger:
        return ledger[key] if isinstance(ledger[key], dict) else {}
    if not isinstance(ledger, dict):
        return None
    stamp = (id(ledger), len(ledger))
    if _LEDGER_CACHE.get("stamp") != stamp:
        table = {}
        for old, e in ledger.items():
            if isinstance(e, dict) and e.get("company") and e.get("title") and not is_placeholder_company(e["company"]):
                table.setdefault(dedupe_key(e["company"], e["title"]), e)
        _LEDGER_CACHE.update(stamp=stamp, table=table)
    return _LEDGER_CACHE["table"].get(key)


def check_duplicate(job, seen_keys, ledger_openings):
    """Check 8. Same dedupe_key earlier in this run or in the ledger of shipped batches -> fail. A passing job claims its key."""
    if _has_fail(job):
        return job                                   # checks stop at the first failure
    key = job.get("dedupe_key") or dedupe_key(job.get("company"), job.get("title"), job_id=job.get("id"))
    job["dedupe_key"] = key
    company, title = key.split("|", 1)
    if not company.strip() or not title.strip():
        return schema.check(job, "duplicate", "unknown", "Company or title is missing, so duplicates could not be checked")
    entry = _ledger_lookup(ledger_openings, key)
    if entry is not None:
        where = f"batch {entry['batch_id']}" if entry.get("batch_id") else "an earlier batch"
        return schema.check(job, "duplicate", "fail", f"Same company and title was already sent in {where}")
    if key in seen_keys:
        return schema.check(job, "duplicate", "fail", "Same company and title already appears earlier in this run (found on another board or posted twice)")
    seen_keys.add(key)
    if UNNAMED in company or is_placeholder_company(job.get("company")):
        return schema.check(job, "duplicate", "unknown", f"The company is not named on the post ('{job.get('company') or 'no name'}'), so duplicates could not be checked")
    return schema.check(job, "duplicate", "pass", "Not seen before in this run or in an earlier batch")


# ============================================================================================================
# Checks 1-4, the JD recheck and the verdict
# ============================================================================================================
def _set_level(job, rules):
    job["level"] = level_of(job.get("title"), job.get("years_min"), job["role_id"], rules) if job.get("role_id") else None


def apply_cheap_checks(job, ctx):
    """Checks title, age, location, CTC in that order and stops recording at the first fail. Needs only what a search card gives."""
    rules = ctx.rules
    job["checks"] = [c for c in job.get("checks", []) if c["id"] not in schema.CHEAP_CHECKS]
    job["dedupe_key"] = dedupe_key(job.get("company"), job.get("title"), rules, job.get("id"))

    m = match_title(job.get("title"), rules)
    job.update(role_id=m["role_id"], role=m["role"], family=m["family"])
    job["years_min"] = parse_years(job.get("experience_text"))
    _set_level(job, rules)

    age = age_check(job, ctx.today, rules)
    job["age_days"] = age["age_days"]

    loc = locate(job.get("locations_raw"), rules, extra_text=job.get("title") or "", work_mode_hint=job.get("work_mode_hint"))
    job["locations"], job["work_mode"] = loc["locations"], loc["work_mode"]

    job["ctc"] = parse_ctc(job.get("ctc_text"), rules, job.get("ctc_hidden_band"))
    ctc_status, ctc_detail = ctc_check(job["ctc"], rules)
    # 'Remote' with no place named and pay in US dollars: usually a US role. Never a silent pass: a person checks it is open in India.
    if (loc["status"] == "pass" and job["locations"] == [(rules["locations"].get("remote_india") or {}).get("label", "Remote")]
            and (job["ctc"] or {}).get("currency") == "USD" and not re.search(r"\bindia\b|\bIST\b", " ".join(job.get("locations_raw") or []), re.I)):
        loc = dict(loc, status="review", detail="Remote, paid in US dollars, and the post never says India: check the role is open to people in India")

    for cid, status, detail in (("title", m["status"], m["detail"]), ("age", age["status"], age["detail"]),
                                ("location", loc["status"], loc["detail"]), ("ctc", ctc_status, ctc_detail)):
        schema.check(job, cid, status, detail)
        if status == "fail":
            break
    return job


def _has_term(text_norm, term):
    """Whole-word term in normalised JD text; a trailing 's' is accepted ('founders', 'dashboards')."""
    t = " ".join(re.sub(r"[^a-z0-9&]+", " ", term.lower()).split())
    return bool(re.search(rf"(?<![a-z0-9]){re.escape(t)}s?(?![a-z0-9])", text_norm))


def business_analyst_check(jd, rules, complete=True):
    """The spec's edge case -> (status, detail). Strategy / ops work passes, SQL / reporting work fails, anything unclear is for a human."""
    ba = rules.get("business_analyst") or {}
    text = " ".join(re.sub(r"[^a-z0-9&]+", " ", str(jd or "").lower()).split())
    name = (ba.get("titles") or ["This"])[0]
    if not text:
        return "review", f"{name} title, and the job description could not be read to see whether it is strategy or reporting work"
    keep = [t for t in ba.get("keep_jd_terms", []) if _has_term(text, t)]
    drop = [t for t in ba.get("drop_jd_terms", []) if _has_term(text, t)]
    if keep and not drop:
        return "pass", f"{name} title, and the job description describes strategy or operations work ('{keep[0]}')"
    if drop and not keep:
        return "fail", f"{name} title, and the job description describes SQL or reporting work ('{drop[0]}')"
    if keep and drop:
        return "review", (f"{name} title, and the job description mentions both strategy or operations work ('{keep[0]}') "
                          f"and SQL or reporting work ('{drop[0]}')")
    return "review", f"{name} title, and the job description shows neither strategy or operations work nor SQL or reporting work"


def recheck_with_jd(job, ctx):
    """After the JD is fetched: the Business Analyst rule, years asked + level, a CTC found in the JD text, the work mode."""
    rules = ctx.rules
    if _has_fail(job):
        return job
    jd = str(job.get("description") or "")

    m = match_title(job.get("title"), rules)
    if "business_analyst" in m["review_flags"]:
        status, detail = business_analyst_check(jd, rules, job.get("description_complete"))
        schema.check(job, "title", status, detail)
        if status == "fail":
            job["role_id"] = job["role"] = job["family"] = job["level"] = None
            return job

    if job.get("years_min") is None:
        job["years_min"] = parse_years(job.get("experience_text"))
    if job.get("years_min") is None:
        job["years_min"] = parse_years(jd)
    _set_level(job, rules)

    if job.get("work_mode") in (None, "", "Not stated") or schema.status_of(job, "location") == "unknown":
        loc = locate(job.get("locations_raw"), rules, extra_text=f"{job.get('title') or ''} | {jd}", work_mode_hint=job.get("work_mode_hint"))
        if job.get("work_mode") in (None, "", "Not stated"):
            job["work_mode"] = loc["work_mode"]
        if schema.status_of(job, "location") == "unknown" and loc["status"] == "pass":
            job["locations"], job["work_mode"] = loc["locations"], loc["work_mode"]
            schema.check(job, "location", "pass", "Location says only 'India' and the job description says the role is remote")

    if not (job.get("ctc") or {}).get("listed"):
        snippet, got = _scan_pay(jd, rules, strict=True)
        if got:
            job["ctc"] = _ctc_dict(got, snippet, snippet)
            status, detail = ctc_check(job["ctc"], rules)
            schema.check(job, "ctc", status, detail + ", as stated in the job description")
    return job


NOTE_CTC = "CTC not listed"
NOTE_RELATIVE = "Post date is approximate (the board showed a relative date such as '3 days ago')"
NOTE_COARSE = "Board gave only an approximate date"
NOTE_REPOST_UNKNOWN = "Repost: the original post date is not shown"
MISSING_CHECKS = "Not every check was run: "
_NOTE_PREFIXES = ("Repost: ", "Needs review: ", "Not checked yet: ")


def finalize(job, rules=None):
    """Verdict, reject_reason and notes. Safe to call again after more checks have run.
    rejected = a check failed. review = a check asked for a human, or a check listed in rules.verdict.unknown_needs_review could
    not be done, or one of the eight checks never ran. qualified = everything else."""
    rules = rules or _default_rules()
    needs = set(_v(rules, "verdict.unknown_needs_review"))
    checks = job.get("checks", [])
    ran = {c["id"] for c in checks}
    fails = [c for c in checks if c["status"] == "fail"]
    unknowns = [c for c in checks if c["status"] == "unknown"]
    reasons = [c["detail"] for c in checks if c["status"] == "review"] + [c["detail"] for c in unknowns if c["id"] in needs]
    missing = [cid for cid in schema.CHECK_IDS if cid not in ran]
    if missing and not fails:
        reasons.append(MISSING_CHECKS + ", ".join(missing))
    job["verdict"] = "rejected" if fails else "review" if reasons else "qualified"
    job["reject_reason"] = fails[0]["detail"] if fails else ""

    mine = []
    if not fails:
        mine += ["Needs review: " + r for r in reasons]
        mine += [c["detail"] for c in unknowns if c["id"] not in needs]
        ctc = job.get("ctc") or {}
        if "ctc" in ran and not ctc.get("listed") and ctc.get("readable") is not False:
            mine.append(NOTE_CTC)
    if job.get("posted_at"):
        if job.get("is_repost") or job.get("original_posted_at"):
            orig = _to_date(job.get("original_posted_at")) if job.get("original_posted_at") else None
            mine.append(f"Repost: first posted {orig.isoformat()}" if orig else NOTE_REPOST_UNKNOWN)
        if job.get("posted_at_coarse"):
            mine.append(NOTE_COARSE)
        elif job.get("posted_precision") == "relative":
            mine.append(NOTE_RELATIVE)

    written_before = set(job.get("auto_notes") or []) | {c["detail"] for c in checks}
    kept = [n for n in (job.get("notes") or [])
            if n not in (NOTE_CTC, NOTE_RELATIVE, NOTE_COARSE, NOTE_REPOST_UNKNOWN) and not n.startswith(_NOTE_PREFIXES) and n not in written_before]
    job["auto_notes"] = [n for n in mine if n]          # what this function wrote, so the next call can replace it
    notes = []
    for n in kept + mine:
        if n and n not in notes:
            notes.append(n)
    job["notes"] = notes
    return job


# ============================================================================================================
# Sanity report over the titles v1 collected:  python -m mesa.rules report [sample size] [seed]
# ============================================================================================================
def _real_titles():
    seen, out = set(), []
    for name, key in (("jobs.json", "jobs"), ("naukri_raw.json", None), ("cutshort_raw.json", None)):
        data = schema.read_json(schema.CACHE / name, [])
        rows = data.get(key, []) if isinstance(data, dict) else data
        for r in rows:
            t = " ".join(str(r.get("title") or "").split())
            if t and t.lower() not in seen:
                seen.add(t.lower())
                out.append(t)
    return out


def report(sample=40, seed=7):
    import random
    from collections import Counter
    rules = schema.load_rules()
    titles = _real_titles()
    res = [(t, match_title(t, rules)) for t in titles]
    matched = [(t, m) for t, m in res if m["role_id"]]
    lines = [f"{len(titles)} distinct titles in cache/jobs.json + naukri_raw.json + cutshort_raw.json", "", "Matched per role:"]
    by_role = Counter(m["role_id"] for _, m in matched)
    by_review = Counter(m["role_id"] for _, m in matched if m["status"] == "review")
    for role in rules["roles"]:
        lines.append(f"  {role['n']:>2}. {role['role']:<26} {by_role.get(role['id'], 0):>5}   (of which review: {by_review.get(role['id'], 0)})")
    lines.append(f"  matched in total: {len(matched)}")
    why = Counter(m["why"] for _, m in res if not m["role_id"])
    lines += ["", "Not matched: " + ", ".join(f"{k} {v}" for k, v in why.most_common())]
    rnd = random.Random(seed)
    lines += ["", f"{sample} random matched titles:"]
    lines += [f"  - {t}  ->  {m['role']}{' [REVIEW]' if m['status'] == 'review' else ''}" for t, m in rnd.sample(matched, min(sample, len(matched)))]
    unmatched = [(t, m) for t, m in res if not m["role_id"]]
    lines += ["", f"{sample} random unmatched titles:"]
    lines += [f"  - {t}  ->  {m['why']}{' (' + m['phrase'] + ')' if m['phrase'] else ''}" for t, m in rnd.sample(unmatched, min(sample, len(unmatched)))]
    return "\n".join(lines)


if __name__ == "__main__":
    import sys
    args = sys.argv[1:]
    if args[:1] == ["report"]:
        print(report(int(args[1]) if len(args) > 1 else 40, int(args[2]) if len(args) > 2 else 7))
    else:
        print("usage: python -m mesa.rules report [sample size] [seed]")
