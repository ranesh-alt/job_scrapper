"""Google search: Boolean x-ray searches over startups' own careers pages, through Google's official Programmable Search API.

Why an API: reading google.com result pages directly is refused within a few searches (captcha), which would also put this
computer's address on a watch list. The Programmable Search JSON API is Google's supported way: free for 100 searches a day.

Set-up (owner, once): put two lines in the .env file next to rules.json
    GOOGLE_CSE_KEY=<API key from console.cloud.google.com, "Custom Search API" enabled>
    GOOGLE_CSE_CX=<search engine ID from programmablesearchengine.google.com, set to "Search the entire web">
The key is read from the environment or that file only; it is never logged, stored elsewhere or sent anywhere but Google.

Each query: (a few spec role titles) (site:jobs.lever.co OR site:boards.greenhouse.io ...) (India OR Bengaluru OR ...),
limited to pages Google saw in the last 7 days (rules.json > google_search). For every result:
  - a Lever / Greenhouse / Ashby job page -> that company's whole board is added to cache/ats_boards.json, and the
    'Company careers page' adapter (which runs right after this one) reads it through the board's own API, with exact dates;
  - any other careers page -> the page is opened once (budget kind 'job_views') and its published schema.org JobPosting
    (title, company, date posted, places, description, salary) becomes a job. A page without that data is skipped: no date is guessed.
"""
import json, os, re, time, urllib.error, urllib.parse, urllib.request
from pathlib import Path

from .. import schema
from . import common

KEY = "google_search"
API = "https://www.googleapis.com/customsearch/v1"
ATS = [  # (provider used by company_board, url pattern with the board slug as group 1)
    ("lever", re.compile(r"^https?://jobs\.lever\.co/([A-Za-z0-9._-]+)(?:/|$)")),
    ("greenhouse", re.compile(r"^https?://(?:boards|job-boards)(?:\.eu)?\.greenhouse\.io/(?:embed/job_board\?for=)?([A-Za-z0-9._-]+)(?:/|$|\?)")),
    ("ashby", re.compile(r"^https?://jobs\.ashbyhq\.com/([A-Za-z0-9._%-]+)(?:/|$)")),
]
NOT_A_JOB = re.compile(r"/(?:search|jobs/?$|careers/?$)|[?&](?:q|query)=", re.I)


class NotSetUp(common.NeedsLogin):
    pass


def credentials():
    """(key, cx) from the environment, else from the .env file next to rules.json. Never logged."""
    key, cx = os.environ.get("GOOGLE_CSE_KEY"), os.environ.get("GOOGLE_CSE_CX")
    if not (key and cx):
        f = Path(schema.ROOT) / ".env"
        try:
            for line in f.read_text(encoding="utf-8").splitlines():
                k, _, v = line.partition("=")
                k, v = k.strip(), v.strip().strip('"').strip("'")
                if k == "GOOGLE_CSE_KEY" and not key:
                    key = v
                elif k == "GOOGLE_CSE_CX" and not cx:
                    cx = v
        except OSError:
            pass
    return (key or None), (cx or None)


def queries(rules):
    """Every query of the plan, in a stable order: role phrases in small groups x one site group x the place group."""
    g = rules.get("google_search") or {}
    n = int(g.get("phrases_per_query", 6))
    phrases = []
    for _, q in common.boolean_queries(rules):
        for p in common.boolean_phrases(q):
            if p.lower() not in [x.lower() for x in phrases]:
                phrases.append(p)
    sites = " OR ".join(f"site:{s}" for s in g.get("sites", []))
    place = g.get("place", "India")
    out = []
    for i in range(0, len(phrases), n):
        group = " OR ".join(f'"{p}"' for p in phrases[i:i + n])
        out.append(f"({group}) ({sites}) {place}")
    return out


def _api_get(params, key, cx, ctx):
    """One API call. -> (items, total) ; raises Blocked on quota / refusal, NotSetUp on a bad key. The key never reaches a log line."""
    if not getattr(ctx, "live", True):
        raise common.Offline("ctx.live is False: no network in offline mode")
    url = API + "?" + urllib.parse.urlencode({**params, "key": key, "cx": cx})
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers={"Accept": "application/json"}), timeout=30) as r:
            d = json.loads(r.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as e:
        try:
            err = json.loads(e.read().decode("utf-8", "replace")).get("error", {})
        except Exception:
            err = {}
        reason = ",".join(x.get("reason", "") for x in err.get("errors", []) if isinstance(x, dict)) or err.get("status") or ""
        if e.code == 429 or "Exceeded" in reason or "quota" in reason.lower() or "rateLimit" in reason:
            raise common.BudgetStop(f"Google's daily search allowance is used up ({reason or e.code}); the next searches run tomorrow")
        if e.code in (400, 401, 403) and ("keyInvalid" in reason or "API_KEY" in (err.get("message") or "") or "accessNotConfigured" in reason or "forbidden" in reason.lower()):
            raise NotSetUp(f"Google search is set up wrongly ({reason or e.code}): check GOOGLE_CSE_KEY / GOOGLE_CSE_CX and that the Custom Search API is enabled")
        raise common.Blocked(f"HTTP {e.code} from Google search ({reason})", status=e.code)
    return d.get("items") or [], int((d.get("searchInformation") or {}).get("totalResults") or 0)


def ats_board(url):
    """(provider, slug) for a Lever / Greenhouse / Ashby page, else None."""
    for prov, rx in ATS:
        m = rx.match(url or "")
        if m and m.group(1).lower() not in ("embed", "v1", "api", "jobs"):
            return prov, urllib.parse.unquote(m.group(1))
    return None


def _company_from(item):
    meta = ((item.get("pagemap") or {}).get("metatags") or [{}])[0]
    for k in ("og:site_name", "twitter:site", "application-name"):
        v = (meta.get(k) or "").strip().lstrip("@")
        if v and not re.search(r"lever|greenhouse|ashby|workable|keka|darwinbox|zoho|freshteam", v, re.I):
            return v
    t = item.get("title") or ""
    m = re.search(r"(?:\bat\b|\s[-|–]\s)\s*([^|–-]{2,60})$", t)
    return m.group(1).strip() if m else ""


def register_boards(found, ctx):
    """Add Lever / Greenhouse / Ashby boards to cache/ats_boards.json. -> number of boards that were new."""
    path = Path(ctx.cache) / "ats_boards.json"
    d = common.read_json_safe(path, {}) or {}
    new = 0
    for (prov, slug), name in found.items():
        key = re.sub(r"[^a-z0-9]+", "", slug.lower())
        e = d.get(key)
        if not isinstance(e, dict):
            e = {"name": name or slug, "boards": []}
        if [prov, slug] not in [list(b) for b in e.get("boards") or []]:
            e["boards"] = (e.get("boards") or []) + [[prov, slug]]
            e["found_by"] = "google_search"
            e["checked"] = time.time()
            new += 1
        if name and (not e.get("name") or e.get("name") == slug):
            e["name"] = name
        d[key] = e
    if new:
        schema.write_json(path, d)
    return new


def job_from_ld(ld, url):
    """schema.org JobPosting -> raw job, or None when it lacks a title, a company or a readable date."""
    org = ld.get("hiringOrganization") or {}
    company = (org.get("name") if isinstance(org, dict) else str(org)) or ""
    posted = common.iso_day(ld.get("datePosted"))
    title = re.sub(r"\s+", " ", str(ld.get("title") or "")).strip()
    if not (title and company.strip() and posted):
        return None
    places = []
    locs = ld.get("jobLocation") or []
    for loc in locs if isinstance(locs, list) else [locs]:
        a = (loc or {}).get("address") if isinstance(loc, dict) else None
        if isinstance(a, dict):
            parts = [a.get("addressLocality"), a.get("addressRegion"), (a.get("addressCountry") or {}).get("name") if isinstance(a.get("addressCountry"), dict) else a.get("addressCountry")]
            s = ", ".join(str(p) for p in parts if p)
            if s:
                places.append(s)
        elif isinstance(a, str) and a.strip():
            places.append(a.strip())
    mode = "Remote" if str(ld.get("jobLocationType") or "").upper() == "TELECOMMUTE" else None
    if mode and not places:
        req = ld.get("applicantLocationRequirements") or {}
        places = [(req.get("name") if isinstance(req, dict) else str(req)) or "Remote"]
    pay = ""
    bs = ld.get("baseSalary") or {}
    if isinstance(bs, dict):
        v = bs.get("value") or {}
        if isinstance(v, dict) and (v.get("minValue") or v.get("value") or v.get("maxValue")):
            lo, hi = v.get("minValue") or v.get("value"), v.get("maxValue")
            pay = f"{bs.get('currency') or ''} {lo}{'-' + str(hi) if hi else ''} {v.get('unitText') or ''}".strip()
    desc = common.to_text(ld.get("description") or "")
    jid = re.sub(r"[^A-Za-z0-9]+", "-", url.split("://", 1)[-1])[-120:]
    return schema.new_job(KEY, jid, url, title, company.strip(), company_url=(org.get("sameAs") if isinstance(org, dict) else None),
                          locations_raw=places, posted_at=posted, posted_precision="exact", description=desc,
                          description_complete=len(desc) > 400, work_mode_hint=mode, ctc_text=pay,
                          logo=(org.get("logo") if isinstance(org, dict) and isinstance(org.get("logo"), str) else None))


def fetch(ctx):
    def impl(run):
        if not getattr(ctx, "live", True):
            raise common.Offline("ctx.live is False: no network in offline mode")
        from . import search_api
        prov, why = search_api.provider()
        if not prov:
            raise NotSetUp(why)
        g = ctx.rules.get("google_search") or {}
        boards, pages = {}, []
        seen_urls = set()

        def one(q):
            for page in range(int(g.get("pages_per_query", 1))):
                run.load("searches")
                try:
                    res = search_api.search(q, ctx, recent_days=7, count=False)
                except search_api.NotSetUp as e:
                    raise NotSetUp(str(e))
                items, total = res["organic"], len(res["organic"])
                run.answer([i.get("link") for i in items if i.get("link")])
                for it in items:
                    u = (it.get("link") or "").split("#")[0]
                    if not u or u in seen_urls:
                        continue
                    seen_urls.add(u)
                    b = ats_board(u)
                    if b:
                        boards.setdefault(b, _company_from(it))
                    elif not NOT_A_JOB.search(u):
                        pages.append(u)
                break                              # one page per query: the allowance is better spent on more queries
        common.rotating(run, queries(ctx.rules), one, name="google_search_queries")
        run.stats["boards_found"] = len(boards)
        run.stats["boards_new"] = register_boards(boards, ctx)
        if boards:
            run.notes.append(f"{len(boards)} company careers boards found ({run.stats['boards_new']} new); they are read by 'Company careers page' next")
        # other careers sites: read the page once for its JobPosting data
        for u in pages:
            try:
                run.load("job_views", search=False)
            except common.BudgetStop:
                run.notes.append(f"{len(pages)} other careers pages found; the daily page allowance stopped the rest")
                break
            try:
                body = common.http_get(u, ctx)
            except common.Blocked as e:            # one company's site refusing is not Google refusing
                run.skipped.append(f"{common.host(u)}: {e}")
                continue
            except Exception as e:
                run.skipped.append(f"{common.host(u)}: {type(e).__name__}")
                continue
            ld = common.ld_jobposting(body)
            j = job_from_ld(ld, u) if ld else None
            if j:
                run.add(j)
            else:
                run.skipped.append(f"{common.host(u)}: no published job data (title, company and date) on the page")
        if boards and not run.jobs:
            run.nonempty = max(run.nonempty, 1)     # found boards is a useful answer even when no page gave a job itself
    return common.run_fetch(KEY, ctx, impl)


def fetch_details(jobs, ctx):
    return common.noop_details(jobs)
