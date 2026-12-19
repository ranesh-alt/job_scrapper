"""Company-name handling shared by the enrichment checks.

Three jobs:
  key(name)                      the cache key v1 used (funding.norm), so the existing cache/*.json files keep working
  on_list(name, entries, rules)  whole-name matching against rules.company.scaled_startups / legacy_or_mnc
  same_company(a, b)             the name guard used before trusting a looked-up page

The word lists below are vocabulary for reading a company name (legal suffixes, generic and business-line words). They are not rule
values: the lists a company is matched against live in rules.json. rules.company.name_suffixes / name_descriptors, when
the integrator adds them, replace these defaults.
"""
import re

# legal form: never part of who the company is
LEGAL_SUFFIXES = {"pvt", "private", "ltd", "limited", "llp", "llc", "inc", "incorporated", "corp", "corporation", "plc", "gmbh"}
# words that may follow a listed name without making it a different company: geography, generic company words and business lines.
# "<listed name> <these...>" is still the listed company (HDFC Bank, Tata Consultancy Services, Amazon Web Services, SAP Labs India).
DESCRIPTORS = {"technologies", "technology", "india", "global", "international", "worldwide", "group", "holdings", "enterprises", "enterprise",
               "co", "company", "com", "in", "io", "the",
               "bank", "banking", "services", "service", "web", "consultancy", "consulting", "financial", "finance", "finserv", "fincorp", "capital",
               "securities", "insurance", "brokers", "broking", "life", "general", "mutual", "fund", "amc", "asset", "management", "motors",
               "motocorp", "steel", "power", "energy", "retail", "digital", "cloud", "pay", "payments", "business", "healthcare", "health",
               "consumer", "products", "electronics", "communications", "platforms", "industries", "infotech", "software", "solutions", "systems",
               "development", "centre", "center", "internet", "marketplace", "chemicals", "projects", "housing", "home", "cement", "ports",
               "airlines", "airways", "aviation", "telecom", "labs", "lab", "research", "care", "auto", "automotive", "foods", "hotels",
               "hospitality", "realty", "properties", "logistics", "entertainment", "media", "pharma", "agro", "defence", "aerospace",
               "engineering", "operations", "advertising", "electricity", "electricals", "solar", "green", "natural", "resources", "airport",
               "airports", "infrastructure", "tech", "card", "cards", "bpm", "semiconductor", "and", "of"}
_V1_STRIP = r"\b(pvt|private|ltd|limited|technologies|technology|labs|ai|india|inc|llp|solutions|co)\b"
_GUARD_STRIP = re.compile(r"\b(private|pvt\.?|limited|ltd\.?|llp|inc\.?|technologies|technology|tech|labs?|solutions|software|india|ai|hq|app|\.com|\.ai|\.io|\.co|\.in)\b", re.I)


def key(name):
    """Cache key, identical to v1's funding.norm (the caches under cache/ are keyed with it)."""
    n = re.sub(r"[^a-z0-9 ]", " ", (name or "").lower())
    n = re.sub(_V1_STRIP, " ", n)
    return re.sub(r"\s+", "", n)


def primary(name):
    """'Leucine - AI for Pharma' -> 'Leucine';  'IndiGo (InterGlobe Aviation)' -> 'IndiGo'."""
    n = re.sub(r"\s+", " ", name or "").strip()
    return re.split(r"\s+[-–—|]\s+|\s*[(\[:|]", n, maxsplit=1)[0].strip(" ,.") or n


def variants(name):
    """Every way the posting may be naming the company: the whole string, the part before a dash / bracket / comma, and bracketed aliases."""
    n = re.sub(r"\s+", " ", name or "").strip()
    out = [n, primary(n), re.sub(r"\s*\([^)]*\)", "", n).strip(), n.split(",")[0].strip()]
    out += [a.strip() for a in re.findall(r"\(([^)]{2,60})\)", n)]
    seen, res = set(), []
    for v in out:
        if v and v.lower() not in seen:
            seen.add(v.lower()); res.append(v)
    return res


def keys(name):
    """Cache keys to try for a company, best first."""
    out = []
    for v in variants(name):
        k = key(v)
        if len(k) >= 2 and k not in out:
            out.append(k)
    return out


def tokens(name):
    n = (name or "").lower().replace("’", "'").replace("&", " and ")
    n = re.sub(r"(?<=[a-z0-9])\.(?=[a-z0-9])", "", n)          # cult.fit -> cultfit, infra.market -> inframarket
    n = re.sub(r"'s\b", "s", n)
    return re.findall(r"[a-z0-9]+", n)


def _suffixes(rules):
    return set(w.lower() for w in (rules or {}).get("company", {}).get("name_suffixes", [])) or LEGAL_SUFFIXES


def _descriptors(rules):
    return set(w.lower() for w in (rules or {}).get("company", {}).get("name_descriptors", [])) or DESCRIPTORS


def core(name, rules=None):
    """Name tokens with the legal form stripped from the end ('Acme Labs Pvt. Ltd.' -> acme, labs)."""
    suf = _suffixes(rules)
    t = tokens(name)
    while len(t) > 1 and t[-1] in suf:
        t.pop()
    return t


def _entry_match(t, entries_tok, rules, depth=0):
    """t = core tokens of a company name. Returns the index of the list entry it is, or None."""
    desc = _descriptors(rules) | _suffixes(rules)
    squashed = "".join(t)
    for i, e in enumerate(entries_tok):
        if not e:
            continue
        if t == e or (squashed == "".join(e) and len(squashed) >= 4):          # 'Cult Fit' = 'Cult.fit', 'Policy Bazaar' = 'PolicyBazaar'
            return i
        if len(t) > len(e) and t[:len(e)] == e:
            rest = t[len(e):]
            if all(w in desc for w in rest):
                return i
            if depth == 0:                                   # 'Kotak Mahindra Bank' = Kotak + (Mahindra + bank); 'Mahindra and Mahindra'
                inner = [w for w in rest if w not in desc]
                if _entry_match(rest, entries_tok, rules, 1) is not None or (inner and _entry_match(inner, entries_tok, rules, 1) is not None):
                    return i
    return None


def on_list(name, entries, rules=None):
    """The list entry this company is, or None. Whole-name match at word boundaries: the name equals the entry, or starts with it and
    continues only with generic words. 'Ola' is not 'Olatech Labs', 'Hero' is not 'Hero Vired', 'Target' is not 'Targetbay';
    'Amazon Web Services (AWS)' is Amazon, 'Tata Consultancy Services' is Tata, 'HDFC Bank' is HDFC."""
    entries_tok = [core(e, rules) for e in entries]
    for v in variants(name):
        t = core(v, rules)
        if t and t[0] == "the" and len(t) > 1:
            t = t[1:]
        if not t:
            continue
        i = _entry_match(t, entries_tok, rules)
        if i is not None:
            return entries[i]
    return None


def _guard(s):
    return re.sub(r"[^a-z0-9]", "", _GUARD_STRIP.sub(" ", (s or "").lower()))


def same_company(wanted, found):
    """Guard before trusting a looked-up page: exact normalised name, or one is a prefix of the other with at least 6 characters
    (generic short names mis-match: v1 saw an MNC page with 1 employee this way)."""
    for v in variants(wanted):
        a, b = _guard(v), _guard(primary(found or ""))
        if not a or not b:
            continue
        short, long_ = sorted((a, b), key=len)
        if a == b or (len(short) >= 6 and long_.startswith(short)):
            return True
    return False


def in_list(value, options):
    """The option a free-text field names, or None. Exact match, or the option as one item of a list such as LinkedIn's
    'Staffing and Recruiting, Human Resources Services' ('Banking' is not found inside 'Investment Banking')."""
    v = re.sub(r"\s+", " ", value or "").strip()
    if not v:
        return None
    for o in options:
        if o.lower() == v.lower() or re.search(r"(?:^|[,;/|]\s*|\band\s+)%s(?:$|\s*[,;/|]|\s+and\b)" % re.escape(o), v, re.I):
            return o
    return None


def slugs(name):
    """URL slug guesses for a company page: 'acme-labs', 'acmelabs'."""
    n = re.sub(r"[^a-z0-9 ]", " ", primary(name).lower()).split()
    out = []
    for s in ("-".join(n), "".join(n)):
        if s and s not in out:
            out.append(s)
    return out


def distinctive(name, rules=None):
    """Tokens that identify the company in running text (used to see whether a JD names it)."""
    generic = _suffixes(rules) | _descriptors(rules) | {"ai", "tech", "app", "hq", "studio", "studios", "works", "ventures"}
    out = []
    for v in variants(name):
        for w in tokens(v):
            if len(w) >= 3 and w not in generic and w not in out:
                out.append(w)
    return out
