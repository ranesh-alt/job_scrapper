"""Founders from top colleges: does the startup have a founder from IIT, IIM, ISB, Harvard, Stanford, the Ivy League and similar?

Not one of the eight checks: it never rejects a job. It adds job["founders"] and, by rules.json > founders.mode, lets the daily
batch prefer such startups ('prefer'), require them ('require') or only show them ('tag').

Where it looks, cheapest first, stopping at the first source that names a top college:
  1. what we already have: the company description from Wellfound / Tracxn / LinkedIn / the board, and the job description;
  2. the company's Y Combinator page (founders' own bios), for YC companies;
  3. the company's own website: its About / Team pages (rules.json > founders.site_paths);
  4. Google search (official API, shared daily allowance): "<company>" founder (IIT OR IIM OR ...), reading only the result
     snippets, and only a snippet that names the company, a founder word and the college together.
A sentence counts only when it is about founders or the founding / leadership team (founders.founder_words) and not about the
candidate ("MBA from IIM preferred", "Founder's Office role for IIT graduates" do not count).
Results are cached per company (cache/founders.json): found for founders.recheck_days, nothing found for none_found_recheck_days.
"""
import html as _html, json, re, time, urllib.parse
from datetime import date, timedelta
from pathlib import Path

from .. import schema
from ..sources import common
from . import names, pages

CACHE = "founders.json"
SITE = "company_site"
CANDIDATE = re.compile(r"\b(you|your|candidate|applicant|we are looking|looking for|we're looking|hiring|preferred|required|must have|should have|"
                       r"eligib|qualification|requirement|apply|ideal|experience in|years of)\b", re.I)
STRONG = re.compile(r"\b(co-?founders?|founders?|co-?founded|founded|started by|promoters?|\bCEO\b|founding team)\b", re.I)
NOISE = re.compile(r"donat|ranking|tops the|fireside|alumni day|convocation|speaks at|keynote|campus visit|list of|entrepreneurs list|self-made", re.I)
FOUNDERS_OFFICE = re.compile(r"founder'?s?['’]?s?\s+office|office of (the )?(founder|ceo)", re.I)


def _rx(rules):
    f = rules.get("founders") or {}
    inst = [(label, re.compile("|".join(f"(?:{p})" for p in pats))) for label, pats in (f.get("institutions") or {}).items()]
    words = re.compile(f.get("founder_words") or r"founder|co-?founder|alumni", re.I)
    campus = {k: v for k, v in (f.get("campus_words") or {}).items()}
    return inst, words, campus


CAMPUS_NAME = {"A": "Ahmedabad", "B": "Bangalore", "C": "Calcutta", "L": "Lucknow", "K": "Kozhikode", "I": "Indore",
               "Bengaluru": "Bangalore", "Kolkata": "Calcutta", "KGP": "Kharagpur", "ISM": "Dhanbad"}


def _label(label, text, end, campus):
    """'IIT' -> 'IIT Bombay' when a campus name follows right after ('IIT Bombay', 'IIT-Delhi', 'IIM-A', 'IIT, Madras')."""
    tail = text[end:end + 18]
    for w in sorted(campus.get(label) or [], key=len, reverse=True):
        rx = rf"^[\s,\-–(]*{re.escape(w)}(?![A-Za-z])" if len(w) <= 3 else rf"^[\s,\-–(]*{re.escape(w)}\b"
        if re.match(rx, tail, 0 if len(w) <= 3 else re.I):
            return f"{label} {CAMPUS_NAME.get(w, w.title())}"
    return label


def schools_in(text, rules, bio=False, strict=False, company=None):
    """-> [(school label, evidence sentence)] for sentences about founders. bio=True: the text is a founder's own bio (no cue needed)."""
    inst, words, campus = _rx(rules)
    out, seen = [], set()
    t = _html.unescape(re.sub(r"\s+", " ", text or ""))
    for sent in re.split(r"(?<=[.!?•|])\s+|\n+", t):
        if len(sent) < 6:
            continue
        s = FOUNDERS_OFFICE.sub(" ", sent)
        if not bio and (not words.search(s) or CANDIDATE.search(s)):
            continue
        if strict and (not STRONG.search(s) or NOISE.search(s) or (company and names.key(company) not in names.key(s))):
            continue
        for label, rx in inst:
            for m in rx.finditer(s):
                lab = _label(label, s, m.end(), campus)
                if lab not in seen:
                    seen.add(lab)
                    out.append((lab, sent.strip()[:240]))
    # 'IIT' alone is redundant when 'IIT Bombay' was also found
    labs = {l for l, _ in out}
    return [(l, e) for l, e in out if not (l in ("IIT", "IIM") and any(x.startswith(l + " ") for x in labs))]


def _result(status, found=(), source="", url="", people=()):
    return {"status": status, "schools": [s for s, _ in found], "evidence": found[0][1] if found else "", "source": source,
            "url": url, "people": list(people)[:4], "checked": date.today().isoformat()}


def _fresh(entry, rules):
    f = rules.get("founders") or {}
    try:
        age = (date.today() - date.fromisoformat(entry.get("checked"))).days
    except (TypeError, ValueError):
        return False
    return age <= (f.get("recheck_days", 30) if entry.get("status") == "found" else f.get("none_found_recheck_days", 14))


# ---------------------------------------------------------------- sources
def from_texts(job, rules):
    p = job.get("company_profile") or {}
    h = job.get("company_hints") or {}
    for label, text in (("company description", " ".join(str(x or "") for x in (p.get("about_long"), p.get("about"), h.get("about"), h.get("tagline")))),
                        ("job description", job.get("description") or "")):
        found = schools_in(text, rules)
        if found:
            return _result("found", found, label, job.get("url") or "")
    return None


def _yc_slug(company, ctx):
    rows = common.read_json_safe(Path(ctx.cache) / "yc_oss.json", []) or []
    k = names.key(company)
    for r in rows if isinstance(rows, list) else []:
        if isinstance(r, dict) and r.get("slug") and names.key(r.get("name") or "") == k:
            return r["slug"]
    return None


def parse_yc_founders(page):
    m = re.search(r'data-page="([^"]+)"', page or "")
    if not m:
        return []
    try:
        d = json.loads(_html.unescape(m.group(1)))
    except ValueError:
        return []
    comp = (d.get("props") or {}).get("company") or {}
    return [{"name": f.get("full_name"), "bio": f.get("founder_bio") or "", "title": f.get("title")} for f in comp.get("founders") or [] if isinstance(f, dict)]


def _get(url, ctx, site, budget):
    """One paced, counted GET for founder lookups. -> body or None. A block is remembered and stops that site."""
    if common.block_reason(site, ctx) or budget["left"] <= 0 or not ctx.spend(SITE, "pages"):
        return None
    budget["left"] -= 1
    common.pace(ctx, SITE)
    status, final, body = pages.http_get(url)
    why = pages.block_page(status, final, body, site=None)
    if why:
        if site != SITE:
            common.record_block(site, ctx, why)
        return None
    return body if status == 200 else None


def from_yc(job, ctx, budget):
    slug = _yc_slug(job.get("company") or "", ctx)
    if not slug:
        return None
    url = f"https://www.ycombinator.com/companies/{slug}"
    body = _get(url, ctx, "ycombinator", budget)
    fs = parse_yc_founders(body) if body else []
    found, people = [], []
    for f in fs:
        people.append(f["name"])
        for s, e in schools_in(f["bio"], ctx.rules, bio=True):
            if s not in [x for x, _ in found]:
                found.append((s, f"{f['name']}: {e}"))
    if found:
        return _result("found", found, "Y Combinator founder profile", url, people)
    return _result("none_found", (), "Y Combinator founder profile", url, people) if fs else None


def from_site(job, ctx, budget):
    site = (job.get("company_profile") or {}).get("website") or (job.get("company_hints") or {}).get("website")
    if not site or not str(site).startswith("http"):
        return None
    base = re.match(r"^(https?://[^/]+)", site.strip())
    if not base:
        return None
    tried = 0
    for path in (ctx.rules.get("founders") or {}).get("site_paths", ["/about"]):
        if tried >= (ctx.rules.get("founders") or {}).get("max_site_pages_per_company", 3):
            break
        tried += 1
        body = _get(base.group(1) + path, ctx, SITE, budget)
        if not body:
            continue
        found = schools_in(pages.text_of(body), ctx.rules)
        if found:
            return _result("found", found, "company website", base.group(1) + path)
    return None


def from_google(job, ctx, budget):
    from ..sources import search_api
    if not search_api.provider()[0] or budget["searches"] <= 0 or common.block_reason("google_search", ctx):
        return None
    budget["searches"] -= 1
    company = names.primary(job.get("company") or "") or job.get("company") or ""
    schools = "(" + " OR ".join(["IIT", "IIM", "ISB", "Stanford", "Harvard", "Wharton", "INSEAD", "BITS Pilani", "XLRI", "MIT"]) + ")"
    try:
        items = search_api.search(f'"{company}" (founder OR co-founder OR founded) {schools}', ctx)["organic"]
    except (common.BudgetStop, search_api.NotSetUp, common.Cooldown):
        budget["searches"] = 0
        return None
    except Exception as e:
        if isinstance(e, common.Blocked):
            common.record_block("google_search", ctx, str(e))
        return None
    for it in items:
        # strict: a sentence of the snippet itself must name the company, say founder / co-founder / founded / CEO and name the college
        found = schools_in(it.get("snippet") or "", ctx.rules, strict=True, company=company)
        if found:
            return _result("found", found, "Google search result", it.get("link") or "")
    return _result("none_found", (), "Google search", "")


# ---------------------------------------------------------------- run
def run(jobs, ctx):
    """Fill job['founders'] for every job given (normally the qualified and review jobs). Never raises. -> stats."""
    rules = ctx.rules
    f = rules.get("founders") or {}
    path = Path(ctx.cache) / CACHE
    cache = common.read_json_safe(path, {}) or {}
    budget = {"left": (ctx.limits(SITE).get("max_pages_per_run") or 60), "searches": f.get("max_searches_per_run", 20)}
    stats = {"jobs": len(jobs), "found": 0, "none_found": 0, "not_checked": 0, "from_cache": 0, "looked_up": 0, "errors": []}
    done = {}
    # cheapest first: companies we know most about, so the budget goes where a lookup can succeed
    for job in sorted(jobs, key=lambda j: (j.get("verdict") != "qualified", not (j.get("company_profile") or {}).get("website"))):
        k = names.key(job.get("company") or "")
        try:
            if k in done:
                res = done[k]
            else:
                res = from_texts(job, rules)
                if not res and k in cache and _fresh(cache[k], rules):
                    res = cache[k]; stats["from_cache"] += 1
                if not res and ctx.live:
                    stats["looked_up"] += 1
                    for fn in (from_yc, from_site, from_google):
                        r = fn(job, ctx, budget)
                        if r and (r["status"] == "found" or not res):
                            res = r
                        if res and res["status"] == "found":
                            break
                if res and res["status"] in ("found", "none_found") and k:
                    cache[k] = res
                done[k] = res
        except Exception as e:
            res = None
            stats["errors"].append(f"founders {job.get('company')}: {type(e).__name__}: {str(e)[:120]}")
        res = res or _result("not_checked")
        job["founders"] = res
        stats[res["status"]] = stats.get(res["status"], 0) + 1
        if res["status"] == "found":
            note = f"Founders from {', '.join(res['schools'][:3])} ({res['source']})"
            if note not in (job.get("notes") or []):
                job.setdefault("notes", []).append(note)
    try:
        schema.write_json(path, cache)
    except OSError as e:
        stats["errors"].append(f"founders cache not saved: {e}")
    return stats


def top(job):
    return (job.get("founders") or {}).get("status") == "found"
