"""Fill in a company's details from web search (one search per company, cached): what it does, website, founded, headcount band,
funding stage, industry, headquarters. Used for every company with a qualified or review job whose profile still has gaps.

Only fills what is MISSING in job['company_profile']; never overwrites a value another source gave. Every value it adds names its
source ('Google'), so the page and the sheet can say where it came from. Values are read only from:
  - the knowledge panel (Serper only): description, website, type, 'Founded', 'Headquarters', 'Number of employees', 'Founders';
  - result snippets that name the company: LinkedIn's '51-200 employees', 'Founded in 2019' / 'founded in 2019',
    funding rounds ('raised ... in a Series A', 'Seed round') on Tracxn / Crunchbase / Inc42 / Entrackr / YourStory / ET / VCCircle.
After filling, the company check is run again, so a company whose size was unknown can now pass (or fail, e.g. 5,000 employees).
"""
import re
from datetime import date
from pathlib import Path

from .. import schema
from ..sources import common, search_api
from . import company, names

CACHE = "web_company.json"
RECHECK_DAYS = 30
FUNDING_SITES = re.compile(r"tracxn|crunchbase|inc42|entrackr|yourstory|economictimes|vccircle|techcrunch|livemint|moneycontrol|business-standard|cbinsights|pitchbook", re.I)
STAGE = re.compile(r"\b(pre-?seed|seed|pre-?series[ -]a|series[ -]([a-h])\b|bootstrapped|unfunded)\b", re.I)
MONEY = re.compile(r"(?:\$|US\$|USD|INR|Rs\.?|₹)\s?\d[\d,.]*\s?(?:mn|million|m|bn|billion|b|cr|crore|lakh)?\b", re.I)
RAISED = re.compile(r"\b(raise[sd]?|raising|secures?|secured|bags?|bagged|funding|funded|investment|round)\b", re.I)
AGGREGATOR = re.compile(r"linkedin|tracxn|crunchbase|wikipedia|naukri|glassdoor|ambitionbox|wellfound|instahyre|iimjobs|cutshort|indeed|facebook|twitter|instagram|youtube|zaubacorp|tofler|economictimes|inc42|yourstory", re.I)
JUNK_ABOUT = re.compile(r"hire across|jobs? (at|in)|salar|interview|designation|reviews?|careers? at|apply|vacanc|openings", re.I)
EMP = re.compile(r"(\d[\d,]*\s*(?:-|–|to)\s*\d[\d,]*|\d[\d,]*\+)\s+employees", re.I)
FOUNDED = re.compile(r"\b(?:founded|established|started|incorporated)\s+(?:in\s+)?((?:19|20)\d\d)\b", re.I)
ORDER = ["Bootstrapped", "Pre-seed", "Seed", "Series A", "Series B", "Series C", "Series D", "Late stage", "Public"]


def _missing(p):
    return [k for k in ("about", "website", "founded", "headcount_band", "funding_stage", "industry") if not p.get(k)]


def extract(res, name, rules):
    """search result -> {field: value} with 'source' notes. Pure (tested offline)."""
    out = {}
    kg = res.get("knowledge") or {}
    k = names.key(name)
    if kg and names.key(kg.get("title") or "") and (names.key(kg.get("title")) == k or k in names.key(kg.get("title") or "")):
        attrs = {str(a).lower(): v for a, v in (kg.get("attributes") or {}).items()}
        if kg.get("description"):
            out["about_long"] = kg["description"]
            out["about"] = re.split(r"(?<=\.)\s", kg["description"])[0][:220]
        if kg.get("website"):
            out["website"] = kg["website"]
        if kg.get("type"):
            out["industry"] = kg["type"]
        y = re.search(r"(19|20)\d\d", str(attrs.get("founded") or ""))
        if y:
            out["founded"] = int(y.group(0))
        if attrs.get("headquarters"):
            out["hq"] = attrs["headquarters"]
        if attrs.get("founders") or attrs.get("founder"):
            out["founders_named"] = attrs.get("founders") or attrs.get("founder")
        sz = company.parse_size(attrs.get("number of employees"))
        if sz:
            hc = company._hc(sz, "Google", rules)
            if hc:
                out.update(hc)
    stages = []
    for o in res.get("organic") or []:
        text = f"{o.get('title') or ''}. {o.get('snippet') or ''}"
        if k and k not in names.key(text):
            continue
        link = o.get("link") or ""
        if "headcount_band" not in out and "linkedin.com/company" in link:
            m = EMP.search(text)
            sz = company.parse_size(m.group(0)) if m else None
            hc = company._hc(sz, "Google (LinkedIn)", rules) if sz else None
            if hc:
                out.update(hc)
        if "founded" not in out:
            m = FOUNDED.search(text)
            if m:
                out["founded"] = int(m.group(1))
        if FUNDING_SITES.search(link) or re.search(r"\braise[sd]?\b|\bfunding\b|\bround\b", text, re.I):
            for m in STAGE.finditer(text):
                st = company.map_stage(m.group(0), rules)
                if st:
                    stages.append((st, link))
        host = link.split("/")[2] if link.count("/") >= 2 else ""
        own = bool(k[:6]) and k[:6] in names.key(host) and not AGGREGATOR.search(host)
        if "about" not in out and o.get("snippet") and not JUNK_ABOUT.search(o["snippet"]):
            if "linkedin.com/company" in link:
                tag = re.sub(r"^.*?followers on LinkedIn\.?\s*", "", o["snippet"]).strip()
                if len(tag) > 30:
                    out["about"] = tag[:220]
            elif own:
                out["about"] = o["snippet"][:220]                          # the company's own site describing itself
        root = re.match(r"^https?://[^/]+", link)
        if "website" not in out and root and k[:6] and k[:6] in names.key(re.sub(r"^https?://(www\.)?", "", root.group(0))) \
                and not re.search(r"linkedin|tracxn|crunchbase|wikipedia|naukri|glassdoor|ambitionbox|wellfound|instahyre|iimjobs|cutshort|facebook|twitter|x\.com|instagram|youtube", root.group(0)):
            out["website"] = root.group(0)
    if stages:
        best = max(stages, key=lambda s: ORDER.index(s[0]) if s[0] in ORDER else -1)
        out["funding_stage"], out["funding_source"], out["funding_url"] = best[0], _site(best[1]), best[1]
    return out


def _site(link):
    h = re.sub(r"^https?://(www\.)?", "", link or "").split("/")[0]
    return h.split(".")[-2].title() if h.count(".") >= 1 else (h or "Google")


def extract_funding(res, name, rules):
    """'<company> funding' results -> {"funding_stage", "latest_round", "funding_source", "funding_url"}. Only snippets that name the
    company and talk about raising money count; the latest-stage round named wins, with its amount when the same snippet gives one."""
    k = names.key(name)
    best = None
    for o in res.get("organic") or []:
        text = f"{o.get('title') or ''}. {o.get('snippet') or ''}"
        if not k or k not in names.key(text) or not RAISED.search(text):
            continue
        for m in STAGE.finditer(text):
            st = company.map_stage(m.group(0), rules)
            if not st:
                continue
            money = MONEY.search(text)
            rank = ORDER.index(st) if st in ORDER else -1
            if best is None or rank > best[0]:
                best = (rank, st, money.group(0).strip() if money else "", o.get("link") or "", o.get("date") or "")
    if not best:
        return {}
    _, st, money, link, when = best
    return {"funding_stage": st, "latest_round": " ".join(x for x in (st, money and f"({money})", when and f"· {when}") if x),
            "funding_source": _site(link), "funding_url": link}


def homepage_about(url, ctx):
    """The company's own one-line description: <meta name=description> / og:description of its homepage. One paced GET."""
    from . import pages
    if not url or common.block_reason("company_site", ctx) or not ctx.spend("company_site", "pages"):
        return None
    common.pace(ctx, "company_site")
    status, final, body = pages.http_get(url, timeout=20)
    if status != 200 or not body:
        return None
    for pat in (r'<meta[^>]+property=["\']og:description["\'][^>]+content=["\']([^"\']{30,400})', r'<meta[^>]+name=["\']description["\'][^>]+content=["\']([^"\']{30,400})',
                r'<meta[^>]+content=["\']([^"\']{30,400})["\'][^>]+(?:name|property)=["\'](?:og:)?description'):
        m = re.search(pat, body, re.I)
        if m:
            import html as _h
            t = re.sub(r"\s+", " ", _h.unescape(m.group(1))).strip()
            if not JUNK_ABOUT.search(t):
                return t


def run(jobs, ctx, max_searches=None):
    """Fill gaps for these jobs' companies. Never raises. -> stats."""
    rules = ctx.rules
    path = Path(ctx.cache) / CACHE
    cache = common.read_json_safe(path, {}) or {}
    stats = {"companies": 0, "searched": 0, "from_cache": 0, "filled": 0, "company_check_changed": 0, "errors": [], "not_set_up": None}
    left = max_searches if max_searches is not None else (ctx.limits("google_search").get("max_searches_per_run") or 24)
    done = {}
    for job in sorted(jobs, key=lambda j: (j.get("verdict") != "qualified", -len(_missing(j.get("company_profile") or {})))):
        prof = job.get("company_profile")
        if not isinstance(prof, dict):
            continue
        k = names.key(job.get("company") or "")
        if not k or not _missing(prof):
            continue
        try:
            if k not in done:
                stats["companies"] += 1
                hit = cache.get(k)
                fresh = hit and hit.get("v", 1) >= 2 and (date.today() - date.fromisoformat(hit.get("checked", "2000-01-01"))).days <= RECHECK_DAYS
                if fresh:
                    stats["from_cache"] += 1; done[k] = hit.get("found") or {}
                elif ctx.live and left > 0 and not stats["not_set_up"]:
                    q = f'"{names.primary(job.get("company")) or job.get("company")}" company India'
                    try:
                        res = search_api.search(q, ctx)
                    except search_api.NotSetUp as e:
                        stats["not_set_up"] = str(e); done[k] = {}; continue
                    except (common.BudgetStop, common.Cooldown):
                        left = 0; done[k] = {}; continue
                    left -= 1; stats["searched"] += 1
                    found = extract(res, job.get("company") or "", rules)
                    found.pop("funding_stage", None); found.pop("funding_source", None); found.pop("funding_url", None)
                    if left > 0 and not (prof.get("funding_stage") and prof.get("latest_round")):
                        try:
                            fres = search_api.search(f'"{names.primary(job.get("company")) or job.get("company")}" raises funding round', ctx)
                            left -= 1; stats["searched"] += 1
                            found.update(extract_funding(fres, job.get("company") or "", rules))
                        except (common.BudgetStop, common.Cooldown, search_api.NotSetUp):
                            left = 0
                    site = prof.get("website") or found.get("website")
                    if site and not prof.get("about_long"):
                        try:
                            a = homepage_about(site, ctx)
                            if a:
                                found["about"] = a; found["about_long"] = a
                        except Exception:
                            pass
                    cache[k] = {"found": found, "checked": date.today().isoformat(), "provider": res.get("provider"), "v": 2}
                    done[k] = found
                else:
                    done[k] = {}
            found = done[k]
            added = [f for f, v in found.items() if v and (not prof.get(f) or (f in ("about", "about_long") and f"{prof.get('about_source')}" == "Google"))]
            for f in added:
                prof[f] = found[f]
            if added:
                stats["filled"] += 1
                before = schema.status_of(job, "company")
                st, detail, _ = company.assess(prof, rules)
                if st != before and before in ("unknown", None):
                    schema.check(job, "company", st, detail + " (details found by web search)")
                    stats["company_check_changed"] += 1
        except Exception as e:
            stats["errors"].append(f"web details {job.get('company')}: {type(e).__name__}: {str(e)[:120]}")
    try:
        schema.write_json(path, cache)
    except OSError as e:
        stats["errors"].append(f"web details cache not saved: {e}")
    return stats
