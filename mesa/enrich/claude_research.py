"""Company research with Claude (Anthropic API + its web search tool): one call per company, cached.

For every company with a qualified or review job, Claude searches the web and returns one JSON record: what the company does,
sector, product, website, founded, headquarters, employees, funding (stage, total raised, latest round, investors), founders and
the colleges they studied at, plus the source links it used. The job itself (title, city, posting link, the board's company page,
the first lines of the job description) is given to Claude so it researches THE company that posted this job, not a namesake
('Cube' the Bengaluru startup is not cube.dev or Cube Software).

Rules for using the answer:
  - a field is used only when Claude names at least one source link for the record and marks the company as identified;
  - funding stage is mapped onto rules.funding_stages, headcount onto rules.headcount_bands; colleges go through the same
    institution list as founders.py (rules.json > founders.institutions), so only real top colleges count;
  - values from Claude replace values that came from Google snippets, and fill every empty field; values read from the
    company's own page on a job board (Wellfound, LinkedIn, Tracxn, AmbitionBox) are kept unless Claude gives a counted number
    of employees or a later funding round;
  - the company check is run again afterwards, so a verified size can move a job out of the review queue (or reject it: over 1,000 people).
Key: ANTHROPIC_API_KEY in .env (never logged). Budget: rules.json > pacing.claude (companies per run / per day).
"""
import json, re, time, urllib.error, urllib.request
from datetime import date
from pathlib import Path

from .. import schema
from ..sources import common, search_api
from . import company, founders, names

API = "https://api.anthropic.com/v1/messages"
CACHE = "claude_company.json"
VERSION = 3
SITE = "claude"

PROMPT = """You are researching one Indian (or India-hiring) company for a placement team. Use web search. Be accurate: if you cannot confirm a fact from a source, leave it null. Never guess.

The company posted this job:
- Company name on the posting: {company}
- Job title: {title}
- Job location: {location}
- Posting link: {url}
- Company page on the job board: {company_url}
- Known website (may be empty): {website}
- First lines of the job description: {jd}

Several companies can share a name. First make sure you are researching the company that posted THIS job (match the city, the product described in the job description, the website or the job-board page). If you cannot tell which company it is, set "identified" to false and leave the other fields null.

Return ONLY one JSON object, no other text:
{{
 "identified": true/false,
 "identity_note": "one short sentence: how you know it is this company",
 "legal_or_brand_name": str|null,
 "about": "one or two plain sentences: what the company does and for whom" | null,
 "sector": str|null,
 "product": "the main product or service in a few words" | null,
 "website": str|null,
 "founded_year": int|null,
 "headquarters": str|null,
 "employees": "a number like 180 or a range like 51-200" | null,
 "employees_source": str|null,
 "is_public_listed_company": true/false/null,
 "is_subsidiary_of": str|null,
 "funding_stage": "Bootstrapped | Pre-seed | Seed | Series A | Series B | Series C | Series D | Series E or later | Public | Acquired" | null,
 "total_raised_usd": number|null,
 "latest_round": {{"stage": str, "amount": str|null, "date": "YYYY-MM or YYYY", "lead_investors": [str]}} | null,
 "investors": [str],
 "founders": [{{"name": str, "role": str|null, "colleges": [str], "previous": "earlier companies and roles in a few words, e.g. 'ex-McKinsey, ex-Flipkart product lead'" | null}}],
 "sources": [str]
}}"""


def _key():
    return search_api._env("ANTHROPIC_API_KEY")


def _model(rules):
    return ((rules.get("pacing") or {}).get(SITE) or {}).get("model") or "claude-sonnet-5-5"


def ask(job, prof, ctx, timeout=180):
    """One research call. -> (record dict or None, usage dict, error str)."""
    key = _key()
    if not key:
        return None, {}, "no ANTHROPIC_API_KEY in .env"
    jd = re.sub(r"\s+", " ", (job.get("description") or ""))[:900]
    prompt = PROMPT.format(company=job.get("company"), title=job.get("title"), location=", ".join(job.get("locations") or job.get("locations_raw") or []) or "not stated",
                           url=job.get("url"), company_url=job.get("company_url") or "", website=prof.get("website") or "", jd=jd or "(not available)")
    lim = ((ctx.rules.get("pacing") or {}).get(SITE) or {})
    body = {"model": _model(ctx.rules), "max_tokens": 2000, "messages": [{"role": "user", "content": prompt}],
            "tools": [{"type": "web_search_20250305", "name": "web_search", "max_uses": int(lim.get("max_searches_per_company", 5))}]}
    req = urllib.request.Request(API, data=json.dumps(body).encode(), headers={"x-api-key": key, "anthropic-version": "2023-06-01", "content-type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            d = json.loads(r.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as e:
        msg = e.read()[:300].decode("utf-8", "replace").replace(key, "<key>")
        if e.code in (401, 403):
            raise search_api.NotSetUp(f"Claude refused the key ({e.code})")
        if e.code in (429, 529):
            raise common.BudgetStop(f"Claude is rate-limiting or overloaded ({e.code})")
        return None, {}, f"HTTP {e.code}: {msg[:160]}"
    text = "".join(b.get("text", "") for b in d.get("content", []) if b.get("type") == "text")
    m = re.search(r"\{.*\}", text, re.S)
    usage = d.get("usage") or {}
    if not m:
        return None, usage, "no JSON in the answer"
    try:
        return json.loads(m.group(0)), usage, ""
    except ValueError:
        return None, usage, "the answer's JSON could not be read"


def to_profile(rec, rules):
    """Claude's record -> profile fields we trust, with their source. Pure (tested offline)."""
    if not isinstance(rec, dict) or not rec.get("identified") or not [s for s in rec.get("sources") or [] if str(s).startswith("http")]:
        return {}
    out = {}
    src = next(s for s in rec["sources"] if str(s).startswith("http"))
    if rec.get("about"):
        out["about"] = str(rec["about"]).strip()[:260]
        out["about_long"] = " ".join(x for x in (rec.get("about"), rec.get("product") and f"Product: {rec['product']}.") if x)[:600]
        out["about_source"] = "Claude research"
    if rec.get("sector"):
        out["industry"] = str(rec["sector"])[:80]
    site = str(rec.get("website") or "").strip()
    if site and not site.startswith("http") and re.match(r"^[\w.-]+\.[a-z]{2,}(/\S*)?$", site, re.I):
        site = "https://" + site                                     # 'delhivery.com' is a website too
    if site.startswith("http"):
        out["website"] = site
    if isinstance(rec.get("founded_year"), int) and 1900 < rec["founded_year"] <= date.today().year:
        out["founded"] = rec["founded_year"]
    if rec.get("headquarters"):
        out["hq"] = str(rec["headquarters"])[:80]
    sz = company.parse_size(str(rec.get("employees") or "").replace("employees", "").strip() or None)
    if sz:
        hc = company._hc(sz, "Claude research", rules)
        if hc:
            out.update(hc)
    stage = rec.get("funding_stage")
    if rec.get("is_public_listed_company") is True:
        stage = "Public"
    st = company.map_stage(stage, rules) if stage else None
    if stage and re.match(r"series [e-z]", str(stage), re.I):
        st = "Late stage"
    if st:
        out["funding_stage"] = st
    if isinstance(rec.get("total_raised_usd"), (int, float)) and rec["total_raised_usd"] > 0:
        out["raised_usd"] = int(rec["total_raised_usd"])
    lr = rec.get("latest_round") or {}
    if isinstance(lr, dict) and lr.get("stage"):
        amt = re.split(r"\s\(|:|;", str(lr.get("amount") or ""))[0].strip()[:24]
        stage_txt = re.split(r"\s\(", str(lr["stage"]))[0].strip()[:30]
        out["latest_round"] = " ".join(x for x in (stage_txt, amt and f"({amt})") if x)
        if lr.get("date"):
            out["latest_round_date"] = str(lr["date"])
        if lr.get("lead_investors"):
            out["lead_investors"] = ", ".join(lr["lead_investors"][:4])
    inv = [str(x) for x in rec.get("investors") or [] if x][:8]
    if inv:
        out["investors"] = ", ".join(inv)
    if out.get("funding_stage") or out.get("latest_round") or out.get("raised_usd"):
        fs = next((s for s in rec["sources"] if re.search(r"tracxn|crunchbase|inc42|entrackr|yourstory|economictimes|techcrunch|vccircle|livemint|moneycontrol", str(s), re.I)), src)
        out["funding_source"], out["funding_url"] = "Claude research", fs
    if rec.get("is_subsidiary_of"):
        out["parent_company"] = str(rec["is_subsidiary_of"])[:80]
    fl = [{"name": str(f["name"])[:60], "role": str(f.get("role") or "")[:40], "colleges": [str(c)[:60] for c in (f.get("colleges") or [])][:4],
           "previous": str(f.get("previous") or "")[:140]}
          for f in rec.get("founders") or [] if isinstance(f, dict) and f.get("name")][:5]
    if fl:
        out["founders_list"] = fl
    out["research_note"] = str(rec.get("identity_note") or "")[:200]
    out["research_sources"] = [s for s in rec["sources"] if str(s).startswith("http")][:6]
    return out


def founders_from(rec, rules):
    """-> founders.py result shape from Claude's founders list, colleges checked against rules.json > founders.institutions."""
    if not isinstance(rec, dict) or not rec.get("identified"):
        return None
    people, found = [], []
    for f in rec.get("founders") or []:
        if not isinstance(f, dict) or not f.get("name"):
            continue
        people.append(f["name"])
        for col in f.get("colleges") or []:
            for s, _ in founders.schools_in(str(col), rules, bio=True):
                if s not in [x for x, _ in found]:
                    found.append((s, f"{f['name']}: {col}"))
    src = next((s for s in rec.get("sources") or [] if str(s).startswith("http")), "")
    if found:
        return founders._result("found", found, "Claude research", src, people)
    if people:
        return founders._result("none_found", (), "Claude research", src, people)
    return None


GOOGLE_ONLY = ("about", "about_long")

FOUNDERS_PROMPT = """Find the founders of this company and, for each, their earlier work experience and where they studied. Use web search. Be accurate: leave a field null if you cannot confirm it from a source. Never guess.

Company: {company}
Website: {website}
What it does: {about}
Founders already known (may be incomplete): {known}

Return ONLY one JSON object:
{{"founders": [{{"name": str, "role": str|null, "colleges": [str], "previous": "earlier companies and roles in a few words, e.g. 'ex-McKinsey; ex-Flipkart product lead'" | null}}], "sources": [str]}}"""


def ask_founders(company, prof, known, ctx, model="claude-haiku-5-5", searches=2, timeout=120):
    """Cheap second pass (Haiku, at most 2 searches): founders' previous experience. -> (dict or None, usage, error)."""
    key = _key()
    if not key:
        return None, {}, "no ANTHROPIC_API_KEY in .env"
    prompt = FOUNDERS_PROMPT.format(company=company, website=prof.get("website") or "unknown", about=(prof.get("about") or "unknown")[:300],
                                    known=", ".join(f"{f.get('name')} ({f.get('role') or 'founder'})" for f in known) or "none")
    body = {"model": model, "max_tokens": 3000, "messages": [{"role": "user", "content": prompt}],
            "tools": [{"type": "web_search_20250305", "name": "web_search", "max_uses": searches}]}
    req = urllib.request.Request(API, data=json.dumps(body).encode(), headers={"x-api-key": key, "anthropic-version": "2023-06-01", "content-type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            d = json.loads(r.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as e:
        if e.code in (429, 529):
            raise common.BudgetStop(f"Claude is rate-limiting or overloaded ({e.code})")
        return None, {}, f"HTTP {e.code}"
    text = "".join(b.get("text", "") for b in d.get("content", []) if b.get("type") == "text")
    return _first_json(text), d.get("usage") or {}, "" if _first_json(text) is not None else "no JSON in the answer"


def _first_json(text):
    """The first complete JSON object in the text (answers sometimes add a sentence or a second block after it)."""
    dec = json.JSONDecoder()
    for m in re.finditer(r"\{", text or ""):
        try:
            obj, _ = dec.raw_decode(text[m.start():])
            if isinstance(obj, dict):
                return obj
        except ValueError:
            continue
    return None


def merge_founders(rec, extra):
    """Add 'previous' (and colleges/role/new founders) from the founders pass into a cached research record. Names matched loosely."""
    if not (isinstance(rec, dict) and isinstance(extra, dict)):
        return 0
    have = rec.setdefault("founders", [])
    key = lambda n: re.sub(r"[^a-z]", "", str(n).lower())
    n = 0
    for f in extra.get("founders") or []:
        if not isinstance(f, dict) or not f.get("name"):
            continue
        hit = next((x for x in have if key(x.get("name")) == key(f["name"]) or (key(f["name"]) and key(f["name"]) in key(x.get("name")))), None)
        if hit is None:
            if not have or len(have) < 5:
                have.append({"name": f["name"], "role": f.get("role"), "colleges": f.get("colleges") or [], "previous": f.get("previous")}); n += 1
            continue
        if f.get("previous") and not hit.get("previous"):
            hit["previous"] = f["previous"]; n += 1
        for c in f.get("colleges") or []:
            if c and c not in (hit.get("colleges") or []):
                hit.setdefault("colleges", []).append(c)
    if extra.get("sources"):
        rec["sources"] = list(dict.fromkeys((rec.get("sources") or []) + [s for s in extra["sources"] if str(s).startswith("http")]))[:10]
    return n


def dom(u):
    return re.sub(r"^https?://(www\.)?", "", str(u or "")).split("/")[0]


def run(jobs, ctx, max_companies=None):
    """Research every company of these jobs (cheapest first: qualified before review, most gaps first). Never raises. -> stats."""
    rules = ctx.rules
    lim = (rules.get("pacing") or {}).get(SITE) or {}
    left = max_companies if max_companies is not None else int(lim.get("max_companies_per_run", 60))
    path = Path(ctx.cache) / CACHE
    cache = common.read_json_safe(path, {}) or {}
    stats = {"companies": 0, "researched": 0, "from_cache": 0, "identified": 0, "not_identified": 0, "company_check_changed": 0,
             "input_tokens": 0, "output_tokens": 0, "web_searches": 0, "errors": [], "not_set_up": None}
    done, seen = {}, set()
    order = sorted(jobs, key=lambda j: (j.get("verdict") != "qualified", j.get("verdict") == "rejected"))
    for job in order:
        prof = job.setdefault("company_profile", {}) if isinstance(job.get("company_profile"), dict) or not job.get("company_profile") else job["company_profile"]
        k = names.key(job.get("company") or "")
        if not k:
            continue
        try:
            if k not in done:
                stats["companies"] += 1
                hit = cache.get(k)
                fresh = hit and hit.get("v") == VERSION and (date.today() - date.fromisoformat(hit.get("checked", "2000-01-01"))).days <= int(lim.get("recheck_days", 30))
                if fresh:
                    stats["from_cache"] += 1; done[k] = hit.get("record")
                elif ctx.live and left > 0 and not stats["not_set_up"] and _key():
                    if not ctx.spend(SITE, "companies"):
                        left = 0; done[k] = None; continue
                    rec, usage, err = ask(job, prof, ctx)
                    left -= 1; stats["researched"] += 1
                    stats["input_tokens"] += usage.get("input_tokens", 0); stats["output_tokens"] += usage.get("output_tokens", 0)
                    stats["web_searches"] += ((usage.get("server_tool_use") or {}).get("web_search_requests") or 0)
                    if err:
                        stats["errors"].append(f"{job.get('company')}: {err}")
                    if rec is not None:
                        cache[k] = {"record": rec, "checked": date.today().isoformat(), "v": VERSION, "for_job": job.get("id")}
                        schema.write_json(path, cache)                 # saved as we go: an interruption costs nothing
                    done[k] = rec
                    time.sleep(float(lim.get("delay_seconds", 1)))
                else:
                    done[k] = None
            rec = done[k]
            if not rec:
                continue
            got = to_profile(rec, rules)
            if k not in seen:
                seen.add(k)
                stats["identified" if got else "not_identified"] += 1
            for f, v in got.items():
                board_value = prof.get(f) and f"{prof.get(f + '_source') or prof.get('headcount_source') or ''}".find("Google") < 0
                if not prof.get(f) or f in GOOGLE_ONLY or f.startswith("research") or f == "founders_list" or f in ("funding_stage", "latest_round", "latest_round_date", "raised_usd", "investors", "funding_source", "funding_url", "lead_investors") \
                        or (f in ("headcount", "headcount_band", "headcount_source") and not board_value) or (f in ("headcount", "headcount_band", "headcount_source") and rec.get("employees") and re.match(r"^\d[\d,]*$", str(rec["employees"]))):
                    prof[f] = v
            fr = founders_from(rec, rules)
            if fr:
                job["founders"] = fr
                job["notes"] = [n for n in job.get("notes") or [] if not str(n).startswith("Founders from")]
                if fr["status"] == "found":
                    job["notes"].append(f"Founders from {', '.join(fr['schools'][:3])} (Claude research)")
            # 'no company website is known' was the only agency doubt: research identified the company and its website
            ag = next((c for c in job.get("checks") or [] if c.get("id") == "agency"), None)
            if ag and ag.get("status") in ("review", "unknown") and "no company website is known" in (ag.get("detail") or "") \
                    and got.get("website") and not re.search(r"recruit|staffing|placement|consult|talent|manpower|hr services", f"{rec.get('sector')} {rec.get('about')}", re.I):
                schema.check(job, "agency", "pass", f"Company identified by research: {dom(got['website'])}, {str(rec.get('sector') or 'own business')[:60]}")
                stats["agency_cleared"] = stats.get("agency_cleared", 0) + 1
            before = schema.status_of(job, "company")
            st, detail, _ = company.assess(prof, rules)
            if st != before and before in ("unknown", None) and job.get("verdict") != "rejected":
                schema.check(job, "company", st, detail + " (from Claude research)")
                stats["company_check_changed"] += 1
        except (search_api.NotSetUp,) as e:
            stats["not_set_up"] = str(e)
        except common.BudgetStop as e:
            left = 0; stats["errors"].append(str(e))
        except Exception as e:
            stats["errors"].append(f"claude research {job.get('company')}: {type(e).__name__}: {str(e)[:120]}")
    try:
        schema.write_json(path, cache)
    except OSError as e:
        stats["errors"].append(f"claude research cache not saved: {e}")
    return stats
