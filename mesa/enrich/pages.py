"""Page fetching and the four company-page parsers (Wellfound, AmbitionBox, LinkedIn, Tracxn). Parsers are pure: html in, dict out.

All four sites answer a plain HTTP GET with a browser user agent (checked 19 Dec 2026), so no browser is needed here.
Nothing in this file decides anything about a job; it only reads what a page says.
"""
import html as _html
import json, re, urllib.error, urllib.parse, urllib.request
from datetime import datetime, timezone

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"
BLOCK_CODES = (401, 403, 407, 429, 999)       # the site is refusing us: stop that site for the run, record nothing


def http_get(url, timeout=30):
    """-> (status, final_url, body). status is None on a network error (body then holds the error text). Never raises."""
    try:
        req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept-Language": "en-US,en;q=0.9", "Accept": "text/html,application/xhtml+xml"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.geturl(), r.read(3_000_000).decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, url, ""
    except Exception as e:                                  # DNS, timeout, TLS, connection reset
        return None, url, f"{type(e).__name__}: {e}"[:200]


def text_of(page):
    t = _html.unescape(re.sub(r"<script.*?</script>|<style.*?</style>", " ", page or "", flags=re.S | re.I))
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", t)).strip()


def title_of(page):
    m = re.search(r"<title[^>]*>(.*?)</title>", page or "", re.S | re.I)
    return re.sub(r"\s+", " ", _html.unescape(m.group(1))).strip() if m else ""


# ---------------------------------------------------------------- Wellfound company page
WF_ROUNDS = {"SEED": "Seed", "PRE_SEED": "Pre-seed", "SERIES_A": "Series A", "SERIES_B": "Series B", "SERIES_C": "Series C", "SERIES_D": "Series D",
             "SERIES_E": "Series E", "SERIES_F": "Series F", "ANGEL": "Angel", "DEBT": "Debt", "GRANT": "Grant", "IPO": "IPO", "ACQUIRED": "Acquired"}


def parse_wellfound(page, slug=None):
    """Wellfound /company/<slug> -> {"name","slug","pitch","product","markets","raised_usd","size","rounds","website","linkedin_url","url"} or None."""
    m = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', page or "", re.S)
    if not m:
        return None
    try:
        st = json.loads(m.group(1))["props"]["pageProps"]["apolloState"]["data"]
    except (ValueError, KeyError, TypeError):
        return None
    startups = [x for k, x in st.items() if k.startswith("Startup:") and isinstance(x, dict)]
    su = next((x for x in startups if slug and x.get("slug") == slug), None) or next((x for x in startups if "highConcept" in x or "companySize" in x), None)
    if not su:
        return None
    ref = lambda r: st.get(r.get("__ref"), {}) if isinstance(r, dict) else {}
    rounds = []
    for e in ((su.get("startupRounds") or {}).get("edges") or []):
        r = ref(e.get("node") or {})
        ts = r.get("closedAt") or r.get("announcedAt")
        date = None
        try:
            date = (datetime.fromtimestamp(ts, timezone.utc).strftime("%b %Y") if isinstance(ts, (int, float)) else str(ts)[:10]) if ts else None
        except (ValueError, OSError, OverflowError):
            pass
        typ = str(r.get("roundType") or "")
        rounds.append({"type": WF_ROUNDS.get(typ.upper(), typ.replace("_", " ").strip()) or None,
                       "usd": int(float(r.get("raisedAmount") or r.get("amountRaised") or 0)) or None, "date": date, "_ts": ts if isinstance(ts, (int, float)) else 0})
    rounds.sort(key=lambda r: r["_ts"] or 0, reverse=True)
    for r in rounds:
        r.pop("_ts", None)
    markets = [ref(t).get("displayName") or ref(t).get("name") for t in (su.get("marketTaggings") or [])]
    try:
        raised = int(float(su.get("totalRaisedAmount") or 0)) or None
    except (TypeError, ValueError):
        raised = None
    return {"name": su.get("name"), "slug": su.get("slug"), "pitch": re.sub(r"\s+", " ", su.get("highConcept") or "").strip() or None,
            "product": re.sub(r"\s+", " ", su.get("productDescription") or "").strip()[:600] or None,
            "markets": [x for x in markets if x][:5], "raised_usd": raised, "size": su.get("companySize"), "rounds": rounds[:6],
            "website": su.get("companyUrl") or None, "linkedin_url": su.get("linkedInUrl") or None, "url": f"https://wellfound.com/company/{su.get('slug')}"}


# ---------------------------------------------------------------- AmbitionBox overview page
def _ab_num(s):
    m = re.match(r"\s*([\d.,]+)\s*(k|lakh|l|cr)?", s or "", re.I)
    if not m:
        return None
    mult = {"k": 1e3, "lakh": 1e5, "l": 1e5, "cr": 1e7}.get((m.group(2) or "").lower(), 1)
    try:
        return int(float(m.group(1).replace(",", "")) * mult)
    except ValueError:
        return None


def ab_range(s):
    """'51-200' -> (51, 200); '1k-5k' -> (1000, 5000); '50k-1 Lakh' -> (50000, 100000); '1 Lakh+' -> (100000, None)."""
    s = (s or "").strip()
    m = re.match(r"([\d.,]+\s*(?:k|lakh|l|cr)?)\s*(?:-|–|to)\s*([\d.,]+\s*(?:k|lakh|l|cr)?)", s, re.I)
    if m:
        return _ab_num(m.group(1)), _ab_num(m.group(2))
    m = re.match(r"([\d.,]+\s*(?:k|lakh|l|cr)?)\s*\+", s, re.I)
    return (_ab_num(m.group(1)), None) if m else (None, None)


def parse_ambitionbox(page):
    """AmbitionBox /overview/<slug>-overview -> {"name","hc_lo","hc_hi","founded","hq"} or None when it is not a company overview page."""
    m = re.match(r"Life at (.+?)\s*:", title_of(page))
    if not m:
        return None
    t = text_of(page)
    emp = re.search(r"Global Employee Count\s+([\d.,]+\s*(?:k|Lakh|L|Cr)?\s*(?:\+|(?:-|–|to)\s*[\d.,]+\s*(?:k|Lakh|L|Cr)?)?)", t, re.I)
    lo, hi = ab_range(emp.group(1)) if emp else (None, None)
    fy = re.search(r"Founded in\s+((?:18|19|20)\d\d)\b", t)
    hq = re.search(r"Headquarters\s+(.{3,80}?)\s+(?:Office Locations|Website|Primary Industry|Other Industries)", t)
    return {"name": m.group(1).strip(), "hc_lo": lo, "hc_hi": hi, "founded": int(fy.group(1)) if fy else None, "hq": hq.group(1).strip() if hq else None}


# ---------------------------------------------------------------- LinkedIn public company page
def linkedin_wall(status, final_url, page):
    """Reason when LinkedIn answered with a wall instead of the company page, else None."""
    if status in BLOCK_CODES:
        return f"HTTP {status}"
    u = (final_url or "").lower()
    if any(x in u for x in ("authwall", "/login", "/signup", "/checkpoint", "/uas/")):
        return "redirected to the sign-in wall"
    if status == 200 and not re.search(r"<dt\b", page or "", re.I) and re.search(r"Sign Up|Sign In|Log In|Security Verification|Join LinkedIn", title_of(page), re.I):
        return "sign-in page instead of the company page"
    return None


def parse_linkedin(page):
    """LinkedIn /company/<slug> (logged out) -> {"name","headcount","industry","type","founded","size","about","website","v": 3} or None."""
    name = re.sub(r"\s*\|\s*LinkedIn.*$", "", title_of(page)).strip()
    fields = {}
    for k, v in re.findall(r"<dt[^>]*>(.*?)</dt>\s*<dd[^>]*>(.*?)</dd>", page or "", re.S | re.I):
        fields[text_of(k)] = text_of(v)
    org = {}
    for m in re.finditer(r'<script type="application/ld\+json"[^>]*>(.*?)</script>', page or "", re.S):
        try:
            d = json.loads(m.group(1))
        except ValueError:
            continue
        for o in (d.get("@graph") or [d]) if isinstance(d, dict) else []:
            if isinstance(o, dict) and o.get("@type") == "Organization" and not org:
                org = o
    if not name or (not fields and not org):
        return None
    n = None
    ne = org.get("numberOfEmployees")
    if isinstance(ne, dict) and isinstance(ne.get("value"), (int, float)):
        n = int(ne["value"])
    if n is None:
        m = re.search(r"View (?:all )?([\d,]+) employees", text_of(page))
        n = int(m.group(1).replace(",", "")) if m else None
    fy = re.search(r"(18|19|20)\d\d", fields.get("Founded", ""))
    site = re.sub(r"\s*External link.*$", "", fields.get("Website", "")).strip() or (org.get("sameAs") if isinstance(org.get("sameAs"), str) else None)
    return {"name": org.get("name") or name, "headcount": n, "industry": fields.get("Industry") or None, "type": fields.get("Type") or None,
            "founded": int(fy.group()) if fy else None, "size": fields.get("Company size") or None,
            "about": re.sub(r"\s+", " ", org.get("slogan") or "").strip() or None, "website": site or None, "v": 3}


# ---------------------------------------------------------------- Tracxn company page
TX_STAGES = r"Series [A-K]\d?|Pre-?Seed|Seed|Pre-?Series [A-D]|Angel|Public|Acquired|Unfunded|Funding Raised|Conventional Debt|Private Equity|Bootstrapped|Deadpooled|Grant"


def _money(t):
    m = re.search(r"\$\s*([\d.,]+)\s*([KMB])", t or "")
    return int(float(m.group(1).replace(",", "")) * {"K": 1e3, "M": 1e6, "B": 1e9}[m.group(2)]) if m else None


def parse_tracxn(page, url):
    """Tracxn /d/companies/<slug>/__<id> -> stage, total funding, latest round, investors, founded, employees and the 'operates as' one-liner.
    A field the page does not show stays None."""
    t = text_of(page)
    name = title_of(page).split(" - ")[0].strip()
    g = lambda rx: (re.search(rx, t) or [None, None])[1]
    about = g(r"It operates as (?:an? |the )?([^.]{8,240}?) ?\.")
    km = g(r"Key Metrics (.{0,600})") or ""
    stage = (re.search(r"Stage (" + TX_STAGES + r")\b", km) or re.search(r" is an? (" + TX_STAGES + r") company", t, re.I) or [None, None])[1]
    if re.search(r" is an? unfunded company", t, re.I):
        stage = "Unfunded"
    tot = re.search(r"Total Funding (\$[\d.,]+[KMB])(?: in (\d+) rounds?)?", km)
    latest = re.search(r"Latest Funding Round ((?:" + TX_STAGES + r")[^,]{0,20}), ([A-Z][a-z]{2} \d{1,2}, \d{4})", km)
    inv = g(r"has raised \$ ?[\d.,]+ ?[KMB]? in funding from (?:investors like )?([^.]{3,160}?) ?\.")
    emp = re.search(r"Employee Count ([\d,]+)", km)
    fy = g(r"Founded Year (\d{4})")
    if not name or not (km or about):
        return None
    return {"name": name, "url": url, "stage": stage.title() if stage else None,
            "raised_usd": _money(tot.group(1)) if tot else None, "rounds": int(tot.group(2)) if tot and tot.group(2) else None,
            "latest_round": latest.group(1).strip() if latest else None, "latest_date": latest.group(2) if latest else None,
            "investors": re.sub(r"\s+,", ",", inv).strip() if inv else None, "founded": int(fy) if fy else None,
            "hq": g(r"Location ([A-Za-z .\-]+, [A-Za-z .\-]+?) Stage"), "employees": int(emp.group(1).replace(",", "")) if emp else None,
            "about": (about[0].upper() + about[1:]).strip() if about else None}


CHALLENGE_TITLE = re.compile(r"just a moment|attention required|access denied|security (?:check|verification)|captcha|too many requests|are you a robot|"
                             r"unusual (?:activity|traffic)|pardon our interruption|request blocked|verify you are human|bot detection", re.I)


def block_page(status, final_url, page, site=None):
    """Reason when a site answered with a refusal instead of a page (rate limit, wall, captcha, challenge), else None.
    Looks at the HTTP status and the page title only, so an ordinary page that merely mentions a captcha is not mistaken for one."""
    if status in BLOCK_CODES:
        return f"HTTP {status}"
    if site == "linkedin":
        wall = linkedin_wall(status, final_url, page)
        if wall:
            return wall
    if status == 200 and CHALLENGE_TITLE.search(title_of(page)):
        return f"challenge page ('{title_of(page)[:60]}')"
    return None


DDG_CHALLENGE = re.compile(r"bots use duckduckgo|complete the following challenge|anomaly|unusual traffic|captcha", re.I)


def tracxn_search(name):
    """Tracxn page addresses for a company name via DuckDuckGo's HTML page. -> (urls, state, why) with state 'ok' | 'blocked' | 'error'.
    'ok' with no urls means the search worked and found nothing. 'blocked' is a bot challenge or a refusal (the caller must stop searching and
    remember the block). Unreliable unattended by nature (a challenge appears after a few queries)."""
    q = urllib.parse.quote(f"site:tracxn.com/d/companies {name}")
    status, final, body = http_get(f"https://html.duckduckgo.com/html/?q={q}")
    wall = block_page(status, final, body)
    if wall or (status in (200, 202) and DDG_CHALLENGE.search(body[:20000]) and "uddg=" not in body):
        return [], "blocked", wall or "bot challenge instead of results"
    if status != 200:
        return [], "error", (body[:80] if status is None else f"HTTP {status}")
    if "uddg=" not in body and "No results" not in body and "no results" not in body:
        return [], "error", "the answer had neither results nor a 'no results' message"
    out = []
    for u in re.findall(r"uddg=([^\"&]+)", body):
        m = re.match(r"(https://tracxn\.com/d/companies/[^/]+/__[A-Za-z0-9_\-]+)", urllib.parse.unquote(u))
        if m and m.group(1) not in out:
            out.append(m.group(1))
    return out, "ok", ""
