"""Mesa rules engine: checks 1-4 (title, age, location, CTC), the Business Analyst rule, the duplicate check and the verdict.

Every rule VALUE (role titles, excludes, cities, the CTC floor, the age cap ...) is read from the rules dict (rules.json).
What lives here is only the reading logic: how a title is split into words, how a salary string is parsed, how a
location string is read. No network, no files (except the optional `python -m mesa.rules report` sanity report).
"""
import re
from datetime import date, datetime
from functools import lru_cache

from . import schema

# ============================================================================================================
# Title matching
# ============================================================================================================
SEP = "|"      # a break inside a title: " - ", ",", "(", ":" ... A phrase never matches across a break.
_DASH = "-\u2010\u2011\u2012\u2013\u2014\u2015"


@lru_cache(maxsize=50000)
def _tokens(text):
    """'Sr. Manager - Founder's Office (Strategy & Ops)' -> ('sr','manager','|','founders','office','|','strategy','and','ops').
    Case, apostrophes, dots and in-word hyphens are ignored ('V.P.' reads as 'vp'); '&' reads as 'and'; '/' is a space."""
    s = (text or "").lower()
    s = re.sub(r"[’'`´‘]", "", s)
    s = re.sub(r"(?<![a-z0-9])(?:[a-z]\.)+[a-z]?(?![a-z0-9])", lambda m: m.group(0).replace(".", ""), s)   # 'V.P.' -> 'vp'
    s = s.replace("&", " and ").replace(".", " ")                                                          # 'Sr.Finance' -> 'sr finance'
    s = re.sub(rf"\s[{_DASH}]+|[{_DASH}]+\s|[\u2012-\u2015]", " | ", s)      # a dash with a space beside it, or a long dash
    s = re.sub(r"[,;:()\[\]{}|•·]", " | ", s)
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

    # 2. above-range seniority (Director, VP, C-level) beats includes, except e.g. 'Chief of Staff', 'Office of the CEO'
    sen = rules.get("seniority", {})
    shields = [sp for e in sen.get("above_range_exceptions", []) for sp in _spans(T, e)]
    hit = None
    for term in sen.get("above_range_terms", []):
        if any(not _covered(sp, shields) for sp in _spans(T, term)) and (hit is None or _plen(term) > _plen(hit)):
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

    # 'Head of ...', 'Head - ...', 'Head, ...' - unless the words are part of the matched phrase itself (a listed title such as 'City Head')
    inside = best[3] if best else (0, 0)
    head = any(T[i] == "head" and i + 1 < len(T) and T[i + 1] in ("of", SEP) and not (inside[0] <= i < inside[1]) for i in range(len(T)))

    if best is None:
        ba = rules.get("business_analyst") or {}
        ba_phrase = next((p for p in ba.get("titles", []) if _spans(T, p)), None)
        role = _role_by_id(rules, ba.get("role_id")) if ba_phrase else None
        if role and not head:
            res.update(status="review", role_id=role["id"], role=role["role"], family=role["family"], n=role["n"], phrase=ba_phrase,
                       review_flags=["business_analyst"],
                       detail=f"'{ba_phrase}' counts as {role['role']} only when the job description shows strategy or operations work; "
                              f"the description has not been read yet")
            return res
        res.update(why="no_match", detail=f"Title does not match any of the {n_roles} Mesa roles")
        return res

    _, role, phrase, _span = best
    if head and role["id"] not in sen.get("head_of_allowed_role_ids", []):
        allowed = [r["role"] for r in rules["roles"] if r["id"] in sen.get("head_of_allowed_role_ids", [])]
        res.update(why="above_range", phrase="Head of",
                   detail=f"'Head of' titles qualify only in {_join_words(allowed) if allowed else 'no role'}; this one is a {role['role']} title")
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
        terms = [t for t in guard.get("frontline_ops_terms", []) if _spans(T, t, plural=True)]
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


def parse_years(text):
    """Minimum years of experience asked: '3-5 Yrs' -> 3, '2+ years of experience' -> 2, 'Fresher' -> 0, nothing found -> None.
    In long text (a JD) a figure counts only when the words around it are about experience ('founded 8 years ago' is ignored)."""
    t = (text or "").strip()
    if not t:
        return None
    short = len(t) <= 40
    for m in _YEARS.finditer(t):
        around = t[max(0, m.start() - 60):m.end() + 60]
        if re.match(r"\s*old\b", t[m.end():], re.I):
            continue
        if short or _EXP_CONTEXT.search(around):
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
# CTC  (ported from v1: collector.parse_pay, linkedin.find_pay, linkedin.clean_pay; golden cases in benchmark.PAY_GOLDEN)
# ============================================================================================================
_MULT = {"k": 1e3, "l": 1e5, "lpa": 1e5, "lakh": 1e5, "lac": 1e5, "m": 1e6, "mn": 1e6, "cr": 1e7, "crore": 1e7}
_CUR = r"(?:₹|rs\.?|inr|\$|usd)"
_AMT = rf"(?:{_CUR}\s*)?(\d+(?:\.\d+)?)\s*(lpa|lakhs?|lacs?|crores?|cr|mn|k|l|m)?(?![a-z\d])"
_PERIOD = r"(?:\s*(?:/\s*(?:yr|year|annum|month|mo)\b|per\s+(?:annum|year|month)|p\.?a\.?(?![a-z])|inr\b))?"
_AMOUNTS = re.compile(rf"{_AMT}(\+(?!\s*[a-z0-9]))?(?:{_PERIOD}\s*(?:-|–|—|\bto\b)\s*{_AMT})?", re.I)
_NOT_PAY = re.compile(r"funding|funded|raised|backed|valuation|series [a-e]\b|revenue|turnover|investment|\bgrant", re.I)
_NOT_PAY_JD = re.compile(r"budget|spend|\bgmv\b|\barr\b|\baum\b|portfolio|ticket size|deal size|\btargets?\b|quota|book size|p&l|\bloans?\b|disburs", re.I)
_PAY_MARK = re.compile(r"₹|\$|\busd\b|\binr\b|\brs\b\.?|lpa|lakh|\blacs?\b|\bctc\b|per annum|/\s*(?:yr|year|annum)|\bp\.a\b|\d\s?(?:l|k|cr)\b|crore", re.I)
_PAY_WORDS = re.compile(r"\bctc\b|salary|compensation|package|\bpay\b|remuneration|\blpa\b|per annum|stipend", re.I)
_FOREIGN_CUR = re.compile(r"€|£|\beur\b|\bgbp\b|\baed\b|\bsgd\b", re.I)
_MONTHLY = re.compile(r"/\s*(month|mo)\b|per month|monthly|a month", re.I)
_UPTO = re.compile(r"\b(up\s*to|upto|max(imum)?|below|under|less than)\W*$", re.I)
_ATLEAST = re.compile(r"\b(min(imum)?|above|over|at least|more than|starting( at| from)?|from)\W*$", re.I)
# pay ranges inside a job description (v1 linkedin.PAY_RANGE / PAY_RANGE_LPA), plus one single-figure form that needs a pay word
_JD_RANGE = re.compile(r"(?:₹|INR|Rs\.?)\s?[\d,.]+\s?(?:L|LPA|lakhs?|lacs?|k|cr)?\s?(?:-|–|to)\s?(?:₹|INR|Rs\.?)?\s?[\d,.]+\s?(?:L|LPA|lakhs?|lacs?|k|cr)?"
                       r"(?:\s?(?:LPA|per annum|p\.a\.|per month|/month))?", re.I)
_JD_RANGE_LPA = re.compile(r"\b\d{1,3}(?:\.\d+)?\s?(?:L|LPA|lakhs?|lacs?)?\s?(?:-|–|to)\s?\d{1,3}(?:\.\d+)?\s?(?:LPA|lakhs?|lacs?|L\b)(?:\s?(?:per annum|p\.a\.|CTC))?", re.I)
_JD_SINGLE = re.compile(r"\b(?:ctc|salary|compensation|package)\b[^.\n\d₹$]{0,25}?((?:up\s?to\s*)?(?:₹|INR|Rs\.?)?\s?\d{1,3}(?:\.\d+)?\s?(?:LPA|lakhs?|lacs?)\b\+?)", re.I)
_SENTENCE_END = re.compile(r"[.!?;]\s+|\n")
_SHORT_PAY = 70     # v1: a pay string is short; anything longer is prose and is searched for a pay range instead


def _num(v):
    """14.0 -> '14', 19.5 -> '19.5'."""
    return f"{v:.2f}".rstrip("0").rstrip(".") if v is not None else ""


def find_ctc_in_text(text, strict=True):
    """A pay phrase inside prose (a JD), or ''. Skips funding / revenue sentences. With strict=True (a full JD) the figure
    must also sit next to a pay word (CTC, salary, LPA ...) and not next to a budget / target / portfolio word."""
    text = text or ""
    for rx in (_JD_RANGE, _JD_RANGE_LPA, _JD_SINGLE):
        for m in rx.finditer(text):
            snippet = m.group(1) if rx is _JD_SINGLE else m.group(0)
            before = _SENTENCE_END.split(text[max(0, m.start() - 80):m.start()])[-1]      # same sentence only
            after = _SENTENCE_END.split(text[m.end():m.end() + 30])[0]
            if _NOT_PAY.search(before + m.group(0)):
                continue
            if strict and (not _PAY_WORDS.search(before + m.group(0) + after) or _NOT_PAY_JD.search(before + after)):
                continue
            return snippet.strip()
    return ""


def _clean_pay(t):
    """v1 clean_pay: must be short, carry a digit and a money marker, and not be a funding / revenue sentence."""
    t = re.sub(r"\s+", " ", (t or "").strip())
    if not t or len(t) > _SHORT_PAY or _NOT_PAY.search(t):
        return ""
    return t if (re.search(r"\d", t) and _PAY_MARK.search(t)) else ""


def _amounts(text, usd_inr):
    """(min_lpa, max_lpa) from a cleaned pay string; either side may be None ('Upto 10 Lacs' -> (None, 10), '25L+' -> (25, None))."""
    t = re.sub(r"(?<=\d),(?=\d)", "", (text or "").split("•")[0])
    if not t.strip() or _FOREIGN_CUR.search(t):
        return None, None
    usd = bool(re.search(r"\$|\busd\b", t, re.I)) and not re.search(r"₹|\binr\b|lpa|lakh", t, re.I)
    if usd and not usd_inr:
        return None, None
    monthly = bool(_MONTHLY.search(t))

    def lakhs(num, unit):
        v = float(num) * _MULT.get((unit or "").lower().rstrip("s") if (unit or "").lower() not in _MULT else (unit or "").lower(), 1)
        return v * (usd_inr if usd else 1) * (12 if monthly else 1) / 1e5

    for m in _AMOUNTS.finditer(t):
        n1, u1, plus, n2, u2 = m.groups()
        if n2 is not None:
            a, b = lakhs(n1, u1 or u2), lakhs(n2, u2 or u1)       # '25-40 LPA': the unit on 40 applies to 25 too
            lo, hi = min(a, b), max(a, b)
            if hi < 1.0:                                          # below 1 LPA is not an annual salary (v1 rule)
                continue
            return (lo if lo >= 1.0 else None), hi                # '₹0L - ₹50L' is really 'up to 50'

        v = lakhs(n1, u1)
        if v < 1.0:
            continue
        before = t[:m.start()]
        if _UPTO.search(before):
            return None, v
        if plus or re.match(r"\s*(\+(?!\s*[a-z0-9])|and above|or more|onwards)", t[m.end():], re.I) or _ATLEAST.search(before):
            return v, None
        return v, v
    return None, None


def parse_ctc(text, rules, hidden_band=None):
    """Salary exactly as listed -> {"listed", "min_lpa", "max_lpa", "display"}. Nothing readable = Not listed (never guessed)."""
    usd_inr = (rules.get("ctc") or {}).get("usd_inr")
    raw = re.sub(r"\s+", " ", (text or "").strip())
    cand = ""
    if raw:
        head = raw.split("•")[0].strip()
        if len(head) <= _SHORT_PAY:
            cand = _clean_pay(find_ctc_in_text(head, strict=False)) if _NOT_PAY.search(head) else _clean_pay(head)
        else:
            cand = _clean_pay(find_ctc_in_text(raw, strict=True))
    lo, hi = _amounts(cand, usd_inr) if cand else (None, None)
    if lo is not None or hi is not None:
        return {"listed": True, "min_lpa": lo, "max_lpa": hi, "display": raw if len(raw) <= _SHORT_PAY else cand}
    band = re.sub(r"\s+", " ", (hidden_band or "").strip())
    if band:
        lo, hi = _amounts(band if _PAY_MARK.search(band) else "", usd_inr)
        if lo is not None or hi is not None:
            return {"listed": True, "min_lpa": lo, "max_lpa": hi, "display": f"{band} (salary band, exact figure hidden)"}
    return {"listed": False, "min_lpa": None, "max_lpa": None, "display": "Not listed"}


def ctc_check(ctc, rules):
    """Check 4 -> (status, detail). Fails only when the listed figure / top of the range is below the floor."""
    r = rules.get("ctc") or {}
    floor = r.get("min_lpa")
    if not ctc or not ctc.get("listed"):
        status = r.get("not_listed", "pass")
        return (status if status in schema.STATUSES else "pass"), "CTC is not listed on the post"
    lo, hi = ctc.get("min_lpa"), ctc.get("max_lpa")
    top_rule = r.get("rule", "top_of_range") == "top_of_range"
    figure = (hi if top_rule else lo)
    if floor is None:
        return "pass", f"Listed CTC is {ctc['display']}"
    if figure is not None and figure < floor:
        if top_rule:
            return "fail", f"Listed CTC tops out at {_num(hi)} LPA (floor is {_num(floor)})"
        return "fail", f"Listed CTC starts at {_num(lo)} LPA (floor is {_num(floor)})"
    if lo is not None and hi is not None and lo != hi:
        return "pass", f"Listed CTC is {_num(lo)} to {_num(hi)} LPA (floor is {_num(floor)})"
    if hi is None:
        return "pass", f"Listed CTC is {_num(lo)} LPA or more (floor is {_num(floor)})"
    if lo is None:
        return "pass", f"Listed CTC goes up to {_num(hi)} LPA (floor is {_num(floor)})"
    return "pass", f"Listed CTC is {_num(hi)} LPA (floor is {_num(floor)})"


# ============================================================================================================
# Post age
# ============================================================================================================
def _to_date(v):
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    try:
        return date.fromisoformat(str(v).strip()[:10])
    except (ValueError, TypeError):
        return None


def _ago(days):
    return "today" if days == 0 else "1 day ago" if days == 1 else f"{days} days ago"


def age_check(job, today, rules):
    """Check 2 -> {"status", "detail", "age_days"}. age_days = sourcing day minus posted_at."""
    cap = rules["post_age"]["max_days"]
    posted = _to_date(job.get("posted_at")) if job.get("posted_at") else None
    if posted is None:
        return {"status": "fail", "age_days": None, "detail": f"The post shows no readable post date, so the {cap}-day cap cannot be confirmed"}
    age = (today - posted).days
    if age < -1:
        return {"status": "fail", "age_days": None, "detail": f"The post date {posted.isoformat()} is in the future, so it cannot be trusted"}
    age = max(age, 0)        # a post dated 'tomorrow' is a time-zone artefact
    if age > cap:
        return {"status": "fail", "age_days": age, "detail": f"Posted {_ago(age)} (cap is {cap})"}
    original = _to_date(job.get("original_posted_at")) if job.get("original_posted_at") else None
    if original is not None and original < posted:
        o_age = (today - original).days
        if o_age > cap:
            return {"status": "fail", "age_days": age, "detail": f"Reposted {_ago(age)}, but first posted {_ago(o_age)} (cap is {cap})"}
        return {"status": "pass", "age_days": age, "detail": f"Reposted {_ago(age)}, first posted {_ago(o_age)} (cap is {cap})"}
    if job.get("is_repost"):
        return {"status": "pass", "age_days": age, "detail": f"Reposted {_ago(age)}; the original post date is not shown (cap is {cap})"}
    return {"status": "pass", "age_days": age, "detail": f"Posted {_ago(age)} (cap is {cap})"}


# ============================================================================================================
# Location and work mode
# ============================================================================================================
_LOC_FILLER = {"fully", "100", "job", "jobs", "role", "position", "based", "work", "working", "only", "first", "option", "optional", "available",
               "ok", "friendly", "or", "and", "in", "the", "from", "anywhere", "location", "locations", "hybrid", "onsite", "on", "site", "office",
               "all", "areas", "wfo", "flexible", "of", "across", "within", "mode"}
_W_HYBRID = re.compile(r"\bhybrid\b", re.I)
_W_REMOTE = re.compile(r"\bremote\b|work from home|\bwfh\b|work from anywhere", re.I)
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
    t = text or ""
    if _D_HYBRID.search(t) or (len(t) <= 60 and re.match(r"\W*hybrid\b", t, re.I)) or re.search(r"[-–,(]\s*hybrid\s*\)?\s*$", t, re.I):
        return "Hybrid"
    if _D_REMOTE.search(t):
        return "Remote"
    if _D_ONSITE.search(t):
        return "On-site"
    return None


def _loc_norm(s):
    return " " + re.sub(r"[^a-z0-9]+", " ", (s or "").lower()).strip() + " "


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
    if isinstance(locations_raw, str):
        locations_raw = [locations_raw]
    raws = [str(x).strip() for x in (locations_raw or []) if x and str(x).strip()]

    cities, excluded, others, india_only = [], [], [], False
    remote_india, remote_bare, any_india = False, False, False
    for raw in raws:
        norm = _loc_norm(raw)
        got_alias, norm = _take_all(norm, alias_to_city)
        got_excl, norm = _take_all(norm, L.get("excluded_by_mesa", []))
        got_remote, norm = _take_all(norm, L.get("remote_india", {}).get("patterns", []))
        has_india = " india " in norm
        norm = norm.replace(" india ", " ")
        residual = [w for w in norm.split() if w not in _LOC_FILLER]
        for a in sorted(got_alias, key=lambda a: raw.lower().find(a.lower()) if a.lower() in raw.lower() else 999):
            if alias_to_city[a] not in cities:
                cities.append(alias_to_city[a])
        for e in got_excl:
            if e.title() not in excluded:
                excluded.append(e.title())
        any_india = any_india or has_india or bool(got_alias) or bool(got_excl)
        if got_remote:
            if has_india:
                remote_india = True
            elif not residual:
                remote_bare = True                 # 'Remote' with no place named: decided below, once every string is read
            elif not got_alias and not got_excl:
                others.append(raw)                 # remote, but tied to somewhere that is not India
        elif not got_alias and not got_excl:
            if residual:
                others.append(raw)
            elif has_india:
                india_only = True
    if remote_bare and (any_india or not others):
        remote_india = True
    elif remote_bare:
        others.append("Remote (outside India)")

    # work mode: the board's structured field, then the location strings, then explicit phrases in the extra text
    loc_text = " | ".join(raws)
    mode = work_mode_hint if work_mode_hint in _WORK_MODES else None
    if not mode:
        mode = ("Hybrid" if _W_HYBRID.search(loc_text) else "Remote" if _W_REMOTE.search(loc_text) or (remote_india and not cities)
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
        if excluded:
            parts.append(f"{_join_words(excluded)} {'is' if len(excluded) == 1 else 'are'} excluded by Mesa")
        if others:
            parts.append(f"{_join_words(others)} {'is' if len(others) == 1 else 'are'} not an allowed city or remote across India")
        return {**out, "status": "fail", "detail": "Location: " + "; ".join(parts)}
    if india_only:
        return {**out, "status": "unknown", "detail": "Location says only 'India', with no city and no remote marker"}
    return {**out, "status": "unknown", "detail": "The post shows no location"}


# ============================================================================================================
# Duplicates
# ============================================================================================================
_LEGAL = {"pvt", "private", "ltd", "limited", "llp", "inc", "llc", "corp", "corporation", "co", "company", "plc", "gmbh", "opc", "india"}
_TITLE_ALIASES = {"sr": "senior", "jr": "junior"}


def norm_company(name):
    """'Acme Labs Pvt. Ltd.' -> 'acme labs', 'Leucine - AI for Pharma' -> 'leucine'."""
    s = (name or "").lower().strip()
    full = " ".join(re.sub(r"[^a-z0-9]+", " ", s).split())
    s = re.sub(r"\([^)]*\)", " ", s)
    s = re.split(r"\s+[-–—:]\s+|\s*[|•]\s*", s.strip())[0]         # drop a tagline after ' - ', ' | ', ': '
    s = re.sub(r"[’'`.]", "", s.replace("&", " and "))
    toks = re.sub(r"[^a-z0-9]+", " ", s).split()
    while len(toks) > 1 and toks[-1] in _LEGAL:
        toks.pop()
    return " ".join(toks) or full


def _norm_title(title):
    s = re.sub(r"[’'`.]", "", (title or "").lower().replace("&", " and "))
    return " ".join(_TITLE_ALIASES.get(t, t) for t in re.sub(r"[^a-z0-9]+", " ", s).split())


def dedupe_key(company, title):
    """Same company + same title = same opening, whichever board it came from."""
    return f"{norm_company(company)}|{_norm_title(title)}"


def _has_fail(job):
    return any(c["status"] == "fail" for c in job.get("checks", []))


def check_duplicate(job, seen_keys, ledger_openings):
    """Check 8. Same dedupe_key earlier in this run or in the ledger of shipped batches -> fail. A passing job claims its key."""
    if _has_fail(job):
        return job                                   # checks stop at the first failure
    key = job.get("dedupe_key") or dedupe_key(job.get("company"), job.get("title"))
    job["dedupe_key"] = key
    company, title = key.split("|", 1)
    if not company or not title:
        return schema.check(job, "duplicate", "unknown", "Company or title is missing, so duplicates could not be checked")
    if ledger_openings and key in ledger_openings:
        entry = ledger_openings[key] if isinstance(ledger_openings, dict) and isinstance(ledger_openings[key], dict) else {}
        where = f"batch {entry['batch_id']}" if entry.get("batch_id") else "an earlier batch"
        return schema.check(job, "duplicate", "fail", f"Same company and title was already sent in {where}")
    if key in seen_keys:
        return schema.check(job, "duplicate", "fail", "Same company and title already appears earlier in this run (found on another board or posted twice)")
    seen_keys.add(key)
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
    job["dedupe_key"] = dedupe_key(job.get("company"), job.get("title"))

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
    text = " ".join(re.sub(r"[^a-z0-9&]+", " ", (jd or "").lower()).split())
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
    jd = job.get("description") or ""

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
        found = find_ctc_in_text(jd, strict=True)
        if found:
            ctc = parse_ctc(found, rules)
            if ctc["listed"]:
                job["ctc"] = ctc
                status, detail = ctc_check(ctc, rules)
                schema.check(job, "ctc", status, detail + ", as stated in the job description")
    return job


NOTE_CTC = "CTC not listed"
NOTE_RELATIVE = "Post date is approximate (the board showed a relative date such as '3 days ago')"
NOTE_REPOST_UNKNOWN = "Repost: the original post date is not shown"
_NOTE_PREFIXES = ("Repost: ", "Needs review: ", "Not checked yet: ")


def finalize(job):
    """Verdict, reject_reason and notes. Safe to call again after more checks have run."""
    checks = job.get("checks", [])
    fails = [c for c in checks if c["status"] == "fail"]
    reviews = [c for c in checks if c["status"] == "review"]
    unknowns = [c for c in checks if c["status"] == "unknown"]
    job["verdict"] = "rejected" if fails else "review" if reviews else "qualified"
    job["reject_reason"] = fails[0]["detail"] if fails else ""

    mine = []
    if not fails:
        for c in reviews:
            mine.append("Needs review: " + c["detail"])
        for c in unknowns:
            mine.append(c["detail"])
        ran = {c["id"] for c in checks}
        missing = [cid for cid in schema.CHECK_IDS if cid not in ran]
        if missing:
            mine.append("Not checked yet: " + ", ".join(missing))
        if "ctc" in ran and not (job.get("ctc") or {}).get("listed"):
            mine.append(NOTE_CTC)
    if job.get("posted_at"):
        if job.get("is_repost") or job.get("original_posted_at"):
            orig = _to_date(job.get("original_posted_at")) if job.get("original_posted_at") else None
            mine.append(f"Repost: first posted {orig.isoformat()}" if orig else NOTE_REPOST_UNKNOWN)
        if job.get("posted_precision") == "relative":
            mine.append(NOTE_RELATIVE)

    kept = [n for n in (job.get("notes") or [])
            if n not in (NOTE_CTC, NOTE_RELATIVE, NOTE_REPOST_UNKNOWN) and not n.startswith(_NOTE_PREFIXES)]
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
