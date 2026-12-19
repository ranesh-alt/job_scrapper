"""Check 7: is the poster a staffing / recruiting agency rather than the hiring company?

The spec's rule, exactly: five signals (rules.agency); two or more -> drop. Exactly one -> open the company website once:
it sells hiring -> drop; it sells something else -> keep, with a note; it cannot be opened -> human review queue. None -> keep.

assess(job, profile, ctx) -> {"signals": [{"id", "detail"}], "website_checked", "website_sells_hiring", "status", "detail"}
"""
import re
from urllib.parse import urlparse

from .. import schema
from . import names, pages

WEBSITE_CACHE = "company_website.json"        # {host: {"url","sells_hiring": True|False|None,"terms","where","title","checked"} | {"error","checked"}}


DEFAULT_MIN_JD_CHARS = 600      # used when rules.agency.min_jd_chars_for_name_signal is absent
PLACEHOLDER_NAME = re.compile(r"(?<![A-Za-z])(?:confidential|stealth|undisclosed|anonymous|clients?)(?![A-Za-z])", re.I)
# 'confidential' about pay or information is not about who the employer is
CONFIDENTIAL_NOT_BEFORE = re.compile(r"(?:salary|ctc|compensation|pay|package|stipend|remuneration|budget|strictly|highly|kept|keep|keeps|remain|remains|treated|maintain\w*|handle\w*|handling|sensitive(?:\s+(?:and|or|&))?)\W*(?:is\s+|are\s+|as\s+)?$", re.I)
CONFIDENTIAL_NOT_AFTER = re.compile(r"^\W*(?:information|data|documents?|matters?|records?|files?|materials?|basis|nature|\(?based|and\s+sensitive|correspondence|issues?|details)", re.I)


def _phrase_rx(terms, mode="whole_word"):
    """whole_word: the term stands alone.  word_start: a word starts with it ('TalentXO', 'Searchnet'; not 'Unsearchable').
    contains: anywhere."""
    terms = sorted(set(t for t in terms if t), key=len, reverse=True)
    body = "|".join(re.escape(t).replace(r"\ ", r"[\s-]+").replace("'", "['’`]?") for t in terms)
    if not terms:
        return None
    head = "" if mode == "contains" else r"(?<![A-Za-z0-9])"
    tail = r"(?![A-Za-z0-9])" if mode == "whole_word" else ""
    return re.compile(r"%s(?:%s)%s" % (head, body, tail), re.I)


def _norm_text(s):
    return re.sub(r"\s+", " ", (s or "").replace("’", "'").replace("‘", "'"))


def _name_words(company):
    """The company name with camel-case humps opened up, so 'SoTalent' and 'ManpowerGroup' show the words inside them."""
    n = _norm_text(company)
    return re.sub(r"(?<=[a-z])(?=[A-Z])", " ", n)


# ---------------------------------------------------------------- the five signals
def name_signal(company, rules):
    """rules.agency.name_match decides how a name term must sit in the name: 'word_start' (a word, or a camel-case hump, starts with it),
    'whole_word' or 'contains'."""
    mode = rules["agency"].get("name_match", "whole_word")
    rx = _phrase_rx(rules["agency"]["name_terms"], mode)
    name = _norm_text(company)
    m = rx.search(name) if rx else None
    if not m and rx and mode == "word_start":
        m = rx.search(_name_words(company))
    return {"id": "name", "detail": f"company name contains '{m.group()}'"} if m else None


def industry_signal(profile, rules):
    hit = names.in_list(profile.get("industry"), rules["agency"]["industries"])
    return {"id": "industry", "detail": f"its industry is listed as {hit}"} if hit else None


def jd_phrase(jd, rules):
    """The first rules.agency.jd_phrases hit that is about the employer, or None."""
    rx = _phrase_rx(rules["agency"]["jd_phrases"])
    for m in (rx.finditer(jd) if rx else []):
        if m.group().lower() == "confidential" and (CONFIDENTIAL_NOT_BEFORE.search(jd[:m.start()]) or CONFIDENTIAL_NOT_AFTER.match(jd[m.end():])):
            continue                                  # 'Salary: Confidential', 'confidential information'
        return m.group().lower()
    return None


def company_named(company, jd, rules, website=None):
    """Does the JD name the company in any normalised form: a distinctive word of the name, the brand without its legal suffix,
    the name written without spaces, its initials, or its website's domain name?"""
    words = names.distinctive(company, rules)
    low = jd.lower()
    squashed_jd = re.sub(r"[^a-z0-9]", "", low)
    forms = set()
    for v in names.variants(company):
        t = names.core(v, rules)
        forms.add("".join(t))                                                   # brand without the legal suffix, no spaces
        forms.add("".join(w for w in t if w not in names._descriptors(rules)))  # ... and without generic words
        forms.add(names.key(v))                                                 # the v1 cache key form
    host = _host(website)
    if host:
        forms.add(re.sub(r"[^a-z0-9]", "", host.split(".")[0]))
    if any(len(f) >= 4 and f in squashed_jd for f in forms):
        return True
    initials = "".join(w[0] for w in names.tokens(names.primary(company)))             # 'TCS is hiring' names Tata Consultancy Services
    if len(initials) >= 3 and re.search(r"(?<![a-z0-9])%s(?![a-z0-9])" % re.escape(initials), low):
        return True
    return any(re.search(r"(?<![a-z0-9])%s(?![a-z0-9])" % re.escape(w), low) or (len(w) >= 5 and w in squashed_jd) for w in words)


def jd_signal(job, rules):
    jd = _norm_text(job.get("description"))
    company = job.get("company") or ""
    if (job.get("company_hints") or {}).get("confidential") is True:
        return {"id": "jd", "detail": "the board marks the employer as confidential"}
    ph = PLACEHOLDER_NAME.search(company)
    if ph:
        return {"id": "jd", "detail": f"the employer is not named (posted as '{company.strip()}')"}
    if not jd.strip():
        return None
    hit = jd_phrase(jd, rules)
    if hit:
        return {"id": "jd", "detail": f"the JD says '{hit}'"}
    # 'the JD never names the company' needs a complete JD that is long enough to judge: a short JD often just does not repeat the name
    min_chars = rules["agency"].get("min_jd_chars_for_name_signal", DEFAULT_MIN_JD_CHARS)
    if not job.get("description_complete") or len(jd) < min_chars:
        return None
    if not names.distinctive(company, rules):
        return None                                   # the name is all generic words: cannot tell
    if company_named(company, jd, rules, (job.get("company_hints") or {}).get("website")):
        return None
    return {"id": "jd", "detail": f"the JD ({len(jd):,} characters) never names the company"}


def _count(v):
    if isinstance(v, bool) or v is None:
        return None
    if isinstance(v, (int, float)):
        return int(v)
    if isinstance(v, (list, tuple, set)):
        return len(v)
    m = re.match(r"\s*(\d+)", str(v))
    return int(m.group(1)) if m else None


def _distinct(roles, hints, field, alt):
    vals = set()
    for r in roles if isinstance(roles, (list, tuple)) else []:
        if isinstance(r, dict):
            v = r.get(field) or r.get(alt)
            for x in (v if isinstance(v, (list, tuple)) else [v]):
                if x:
                    vals.add(str(x).split(",")[0].strip().lower())
    extra = hints.get(f"open_role_{alt}")
    if isinstance(extra, (list, tuple, set)):
        vals |= {str(x).strip().lower() for x in extra if x}
        return len(vals)
    return max(len(vals), _count(extra) or 0)


def many_roles_signal(job, rules):
    hints = job.get("company_hints") or {}
    if hints.get("hiring_for_client") is True:
        return {"id": "many_roles", "detail": "the board marks this post as hiring for a client"}
    cfg = rules["agency"]["many_roles"]
    roles = hints.get("open_roles")
    n = _count(roles)
    if n is None or n < cfg["min_open_roles"]:
        return None
    cities, inds = _distinct(roles, hints, "location", "cities"), _distinct(roles, hints, "industry", "industries")
    need = cfg["min_unrelated_cities_or_industries"]
    if inds >= need:
        return {"id": "many_roles", "detail": f"{n} open roles across {inds} unrelated industries"}
    if cities >= need:
        return {"id": "many_roles", "detail": f"{n} open roles across {cities} cities"}
    return None                                       # a count alone says nothing about 'unrelated': not a signal


# ---------------------------------------------------------------- the website
def _host(url):
    if not url or not isinstance(url, str):
        return None
    u = url.strip()
    if not re.match(r"https?://", u, re.I):
        u = "http://" + u
    try:
        h = (urlparse(u).hostname or "").lower()
    except ValueError:
        return None
    h = re.sub(r"^www\.", "", h)
    return h if "." in h else None


def read_website(page, rules):
    """Homepage html -> {"sells_hiring": True|False|None, "terms": [...], "where": "headline"|"body"|None, "title"}.
    True  = a hiring-services term in the page title, meta description or a heading (what the site says it sells),
            or two or more different terms in the page text.
    None  = a single term, only in the body text (could be a 'beware of recruitment fraud' footer): unclear, a person should look.
    False = no term at all: the site sells something else."""
    rx = _phrase_rx(rules["agency"]["website_terms"])
    title = pages.title_of(page)
    metas = " ".join(re.findall(r'<meta[^>]+(?:name|property)=["\'](?:description|og:description|og:title|twitter:description)["\'][^>]*content=["\']([^"\']*)', page or "", re.I)
                     + re.findall(r'<meta[^>]+content=["\']([^"\']*)["\'][^>]*(?:name|property)=["\'](?:description|og:description|og:title|twitter:description)["\']', page or "", re.I))
    heads = " ".join(pages.text_of(h) for h in re.findall(r"<h[1-3][^>]*>(.*?)</h[1-3]>", page or "", re.S | re.I))
    headline = _norm_text(" . ".join([title, pages._html.unescape(metas), heads]))
    body = pages.text_of(page)
    top = sorted({m.group().lower() for m in rx.finditer(headline)}) if rx else []
    anywhere = sorted({m.group().lower() for m in rx.finditer(body)}) if rx else []
    if top:
        return {"sells_hiring": True, "terms": top, "where": "headline", "title": title[:120]}
    if len(anywhere) >= rules["agency"].get("website_min_body_terms", 2):       # several different hiring terms in the text: it is what the site is about
        return {"sells_hiring": True, "terms": anywhere, "where": "body", "title": title[:120]}
    if anywhere:
        return {"sells_hiring": None, "terms": anywhere, "where": "body", "title": title[:120]}
    if len(body) < 200 and not title:
        return {"sells_hiring": None, "terms": [], "where": None, "title": ""}        # an empty shell (script-only page): nothing was actually read
    return {"sells_hiring": False, "terms": [], "where": None, "title": title[:120]}


def website_verdict(url, ctx):
    """Fetch the company homepage once (plain HTTP GET, cached in cache/company_website.json) and read it.
    -> {"checked": bool, "sells_hiring": True|False|None, "detail": str}. checked is False when there is no website, we are offline, or the fetch failed."""
    host = _host(url)
    if not host:
        return {"checked": False, "sells_hiring": None, "detail": "no company website is known"}
    path = ctx.cache / WEBSITE_CACHE
    cache = schema.read_json(path, {}) or {}
    rec = cache.get(host)
    today = ctx.today.isoformat()
    if rec and "error" in rec and rec.get("checked") == today:
        return {"checked": False, "sells_hiring": None, "detail": f"the company website ({host}) could not be opened"}
    if not rec or "error" in rec:
        if not ctx.live:
            return {"checked": False, "sells_hiring": None, "detail": f"the company website ({host}) has not been checked"}
        target = url.strip() if re.match(r"https?://", url.strip(), re.I) else "https://" + host
        status, final, body = pages.http_get(re.sub(r"^(https?://[^/]+).*$", r"\1/", target), timeout=20)
        if status != 200 or not body:
            rec = {"error": f"HTTP {status}" if status else body[:120], "checked": today}        # remembered for today only; retried on a later day
        else:
            rec = dict(read_website(body, ctx.rules), url=final, checked=today)
        cache = schema.read_json(path, {}) or {}
        cache[host] = rec
        schema.write_json(path, cache)
        if "error" in rec:
            return {"checked": False, "sells_hiring": None, "detail": f"the company website ({host}) could not be opened"}
    sells, terms = rec.get("sells_hiring"), rec.get("terms") or []
    if sells is True:
        return {"checked": True, "sells_hiring": True, "detail": f"its website ({host}) sells hiring services ('{terms[0]}')"}
    if sells is None:
        why = f"mentions '{terms[0]}' only in passing" if terms else "showed no readable text"
        return {"checked": True, "sells_hiring": None, "detail": f"its website ({host}) {why}"}
    return {"checked": True, "sells_hiring": False, "detail": f"its website ({host}) does not sell hiring services"}


# ---------------------------------------------------------------- the rule
def signals(job, profile, rules):
    out = [name_signal(job.get("company") or profile.get("name") or "", rules), industry_signal(profile, rules), jd_signal(job, rules), many_roles_signal(job, rules)]
    return [s for s in out if s]


def assess(job, profile, ctx, fetch=True):
    """fetch=False skips the website visit (used when the job has already failed an earlier check, so the page load would be wasted)."""
    rules = ctx.rules
    sig = signals(job, profile, rules)
    drop_at = rules["agency"]["drop_at_signals"]
    res = {"signals": sig, "website_checked": False, "website_sells_hiring": None}
    listed = "; ".join(s["detail"] for s in sig)
    if not sig:
        has_jd = bool((job.get("description") or "").strip())
        if has_jd or (profile.get("industry") or "").strip():
            seen = " and ".join(x for x in ("the JD" if has_jd else "", "the industry" if (profile.get("industry") or "").strip() else "") if x)
            return dict(res, status="pass", detail=f"No agency signals in the company name, {seen}.")
        # nothing but the name could be looked at: 'could not check' is unknown, never pass. A readable website can still settle it.
        site = website_verdict(profile.get("website") or (job.get("company_hints") or {}).get("website"), ctx) if fetch else {"checked": False, "sells_hiring": None, "detail": "the company website was not checked"}
        res["website_checked"], res["website_sells_hiring"] = bool(site["checked"]), site["sells_hiring"]
        if site["checked"] and site["sells_hiring"] is True:
            sig.append({"id": "website", "detail": site["detail"]})
            return dict(res, status="review", detail=f"One agency signal ({site['detail']}); the JD and the industry could not be read: a person should look.")
        if site["checked"] and site["sells_hiring"] is False:
            return dict(res, status="pass", detail=f"No agency signal in the company name, and {site['detail']} (the JD and the industry could not be read).")
        return dict(res, status="unknown", detail=f"Agency not checked: no JD text and no industry for this company, and {site['detail']}. Only the name was looked at (no agency term in it).")
    if len(sig) >= drop_at:
        return dict(res, status="fail", detail=f"{len(sig)} agency signals: {listed}.")
    # fewer signals than the drop line: the spec says open the company website
    if not fetch:
        return dict(res, status="review", detail=f"One agency signal ({listed}); the company website was not checked.")
    site = website_verdict(profile.get("website") or (job.get("company_hints") or {}).get("website"), ctx)
    res["website_checked"], res["website_sells_hiring"] = bool(site["checked"]), site["sells_hiring"]
    if site["checked"] and site["sells_hiring"] is True:
        sig.append({"id": "website", "detail": site["detail"]})
        return dict(res, status="fail", detail=f"{len(sig)} agency signals: {'; '.join(s['detail'] for s in sig)}.")
    if site["checked"] and site["sells_hiring"] is False:
        return dict(res, status="pass", detail=f"One agency signal ({listed}), but {site['detail']}, so it is kept.")
    return dict(res, status="review", detail=f"One agency signal ({listed}) and {site['detail']}: a person should look.")
