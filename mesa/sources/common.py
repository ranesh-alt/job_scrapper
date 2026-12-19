"""Shared plumbing for the board adapters: polite HTTP, budget + block handling, date and text helpers, search-term builders.

Every adapter runs through `run_fetch` / `run_details`, which turn the three ways a board can stop early into an honest status:
    BudgetStop -> "partial"   (ctx.spend said no)
    Blocked    -> "blocked"   (login wall, captcha, checkpoint, 'unusual activity', HTTP 429 / 403). Never retried.
    any other exception -> "error"
Nothing here retries around a block, rotates identities or hides what the client is.
"""
import html as _html, json, os, re, time, urllib.error, urllib.request
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from .. import schema

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"
IST = timezone(timedelta(hours=5, minutes=30))
STATE_FILE = "sources_state.json"          # cache/: rotation cursors and slugs a board does not know


class Blocked(Exception):
    """The board showed a wall (login, captcha, checkpoint, rate limit). Stop this board for the run."""


class BudgetStop(Exception):
    """ctx.spend refused: today's budget for this board is used up."""


class Offline(Exception):
    """ctx.live is False: the network must not be touched."""


# ---------------------------------------------------------------- run bookkeeping
class Run:
    def __init__(self, key, ctx):
        self.key, self.ctx, self.logged_in = key, ctx, False
        self.jobs = {}
        self.stats = {"searches": 0, "pages": 0, "cards": 0, "logged_in": False, "seconds": 0.0}
        self.notes = []                     # facts worth showing in run health (which query style worked, filters that failed ...)

    def log(self, msg):
        self.ctx.log(f"[{self.key}] {msg}")

    def load(self, kind="pages", search=True):
        """Call before every page load: paces, then counts it against the budget. Raises BudgetStop when the budget is used up."""
        if not self.ctx.spend(self.key, kind, 1, self.logged_in):
            raise BudgetStop(f"{kind} budget for {self.key} is used up (rules.json > pacing)")
        self.ctx.pace(self.key, self.logged_in)
        if kind in ("pages", "searches"):
            self.stats["searches" if search else "pages"] += 1
        else:
            self.stats[kind] = self.stats.get(kind, 0) + 1

    def add(self, job):
        """Keep one record per job id; a job seen again under another search only gains locations it did not have."""
        self.stats["cards"] += 1
        old = self.jobs.get(job["id"])
        if old is None:
            self.jobs[job["id"]] = job
        else:
            old["locations_raw"] += [l for l in job["locations_raw"] if l not in old["locations_raw"]]
        return self.jobs[job["id"]]

    def result(self, status, reason=""):
        self.stats["logged_in"] = bool(self.logged_in)
        if self.notes:
            self.stats["notes"] = self.notes
        return {"key": self.key, "status": status, "reason": reason, "jobs": list(self.jobs.values()), "stats": self.stats}


def _reason(e):
    return re.sub(r"\s+", " ", str(e) or e.__class__.__name__)[:300]


def run_fetch(key, ctx, impl):
    """Run an adapter's fetch body and turn early stops into a status. Jobs collected before the stop are kept."""
    run, t0 = Run(key, ctx), time.time()
    try:
        if blocked_this_run(ctx, key):
            raise Blocked(blocked_this_run(ctx, key))
        impl(run)
        status, reason = "ok", ""
    except BudgetStop as e:
        status, reason = "partial", _reason(e)
    except Blocked as e:
        status, reason = "blocked", _reason(e)
        mark_blocked(ctx, key, reason)
    except NeedsLogin as e:
        status, reason = "needs_login", str(e)
    except Exception as e:                                   # one board failing must never stop the others
        status, reason = "error", f"{e.__class__.__name__}: {_reason(e)}"
    run.stats["seconds"] = round(time.time() - t0, 1)
    if status != "ok":
        run.log(f"{status}: {reason}")
    return run.result(status, reason)


class NeedsLogin(Exception):
    pass


def mark_blocked(ctx, key, reason):
    """Remember, for the life of this Ctx (one run), that the board showed a wall: nothing else is asked of it afterwards."""
    d = getattr(ctx, "_sources_blocked", None)
    if d is None:
        d = ctx._sources_blocked = {}
    d.setdefault(key, reason)


def blocked_this_run(ctx, key):
    return (getattr(ctx, "_sources_blocked", None) or {}).get(key)


def needs_login_reason(site):
    return f"Sign-in needed: run  python -m mesa.login {site}"


def run_details(key, jobs, ctx, read_one, kind="job_views", opener=None):
    """Read the job page of each job that still lacks a complete JD. `read_one(job, run, handle)` fills the job in place.
    `opener(run)` is an optional context manager (a browser session) whose value is passed to read_one as `handle`."""
    run = Run(key, ctx)
    todo = [j for j in jobs if not j.get("description_complete")]
    out = {"read": 0, "skipped": len(jobs) - len(todo), "status": "ok", "reason": ""}
    if not todo:
        return out
    if blocked_this_run(ctx, key):                       # the board already showed a wall in this run: do not go back to it
        out.update(status="blocked", reason=f"not attempted: {blocked_this_run(ctx, key)}", skipped=len(jobs))
        return out
    done = 0
    try:
        def loop(handle):
            nonlocal done
            for j in todo:
                run.load(kind, search=False)
                read_one(j, run, handle)
                j["fetched_at"] = schema.now_iso()
                done += 1
        if opener:
            with opener(run) as handle:
                loop(handle)
        else:
            loop(None)
    except BudgetStop as e:
        out["status"], out["reason"] = "partial", _reason(e)
    except Blocked as e:
        out["status"], out["reason"] = "blocked", _reason(e)
        mark_blocked(ctx, key, out["reason"])
    except NeedsLogin as e:
        out["status"], out["reason"] = "needs_login", _reason(e)
    except Exception as e:
        out["status"], out["reason"] = "error", f"{e.__class__.__name__}: {_reason(e)}"
    out["read"] = done
    out["skipped"] += len(todo) - done
    if run.notes:
        out["notes"] = run.notes
    return out


def noop_details(jobs):
    """For boards whose listing already carries the whole JD."""
    return {"read": 0, "skipped": len(jobs), "status": "ok", "reason": "the listing already carried the full job description"}


# ---------------------------------------------------------------- state kept between runs (cache/sources_state.json)
def _state(ctx):
    return schema.read_json(Path(ctx.cache) / STATE_FILE, {}) or {}


def state_get(ctx, name, default=None):
    return _state(ctx).get(name, default)


def state_set(ctx, name, value):
    s = _state(ctx)
    s[name] = value
    schema.write_json(Path(ctx.cache) / STATE_FILE, s)


def rotating(run, items, fn):
    """Call fn(item) for every item, starting where the previous run stopped, so a board whose budget ends early
    covers the rest of its searches on the next run instead of always the same first ones."""
    items = list(items)
    if not items:
        return
    name = f"{run.key}.cursor"
    start = int(state_get(run.ctx, name, 0) or 0) % len(items)
    done = 0
    try:
        for k in range(len(items)):
            fn(items[(start + k) % len(items)])
            done += 1
    finally:
        state_set(run.ctx, name, (start + done) % len(items))


# ---------------------------------------------------------------- HTTP (plain, logged-out boards)
BLOCK_TEXT = re.compile(r"unusual activity|verify (that )?you are (a )?human|are you a robot|not a robot|complete the security check|security verification|"
                        r"too many requests|access denied|you don.t have permission to access|captcha|pardon our interruption|request (was )?blocked|"
                        r"checking your browser|just a moment\.\.\.|attention required", re.I)


def text_block_reason(body, limit=6000):
    """Reason when a (short) page body is a wall rather than content. Long pages are real content: a JD may say 'captcha'."""
    if body is None or len(body) > limit:
        return None
    m = BLOCK_TEXT.search(to_text(body))
    return f"block page ('{m.group(0)}')" if m else None


def http_get(url, ctx, accept=None, timeout=30):
    """One polite GET. 404 -> ''. 429 / 403 / a captcha page -> Blocked (no retry). Call run.load() first."""
    if not getattr(ctx, "live", True):
        raise Offline("ctx.live is False: no network in offline mode")
    hdr = {"User-Agent": UA, "Accept-Language": "en-US,en;q=0.9"}
    if accept:
        hdr["Accept"] = accept
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=hdr), timeout=timeout) as r:
            body = r.read().decode("utf8", "replace")
    except urllib.error.HTTPError as e:
        if e.code in (404, 410):
            return ""
        if e.code in (429, 403, 401, 999):
            raise Blocked(f"HTTP {e.code} from {host(url)}")
        raise
    why = text_block_reason(body)
    if why:
        raise Blocked(f"{host(url)}: {why}")
    return body


def host(url):
    return re.sub(r"^https?://([^/]+).*$", r"\1", url or "")


def dump(name, body):
    """Developer aid: MESA_SOURCES_DUMP=<folder> saves raw responses so parsers can be tested offline."""
    d = os.environ.get("MESA_SOURCES_DUMP")
    if d:
        Path(d).mkdir(parents=True, exist_ok=True)
        (Path(d) / re.sub(r"[^\w.-]+", "_", name)[:120]).write_text(body if isinstance(body, str) else json.dumps(body, ensure_ascii=False), encoding="utf-8")


# ---------------------------------------------------------------- parsing helpers
def next_data(body):
    m = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', body or "", re.S)
    return json.loads(m.group(1)) if m else None


def ld_jobposting(body):
    """The schema.org JobPosting block a job page publishes for search engines, or None."""
    for m in re.finditer(r'<script[^>]*type="application/ld\+json"[^>]*>(.*?)</script>', body or "", re.S):
        try:
            d = json.loads(m.group(1), strict=False)
        except ValueError:
            continue
        for x in (d if isinstance(d, list) else [d]):
            if isinstance(x, dict) and x.get("@type") == "JobPosting":
                return x
    return None


def to_text(markup):
    """HTML -> readable text (keeps paragraph and list breaks)."""
    t = re.sub(r"(?is)<(script|style)\b.*?</\1>", " ", markup or "")
    t = re.sub(r"(?i)<br\s*/?>|</(p|div|li|h[1-6]|ul|ol|tr)>", "\n", t)
    t = re.sub(r"(?i)<li[^>]*>", "- ", t)
    t = _html.unescape(re.sub(r"<[^>]+>", " ", t)).replace("\xa0", " ")
    t = re.sub(r"[ \t\r\f\v]+", " ", t)
    return re.sub(r"\n\s*\n\s*", "\n", re.sub(r" *\n *", "\n", t)).strip()


def day(d):
    return d.isoformat() if isinstance(d, date) else None


def epoch_day(ts):
    """Unix seconds or milliseconds -> the calendar day in India time."""
    try:
        ts = float(ts)
    except (TypeError, ValueError):
        return None
    if ts <= 0:
        return None
    if ts > 1e11:
        ts /= 1000
    return datetime.fromtimestamp(ts, IST).date().isoformat()


def iso_day(s):
    """'2026-12-11T10:53:47.318Z' / '2026-12-04T14:37:02-05:00' / '2026-12-17' -> the calendar day in India time."""
    s = (s or "").strip()
    if not s:
        return None
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", s):
        return s
    try:
        d = datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        m = re.match(r"(\d{4}-\d{2}-\d{2})", s)
        return m.group(1) if m else None
    return (d.astimezone(IST) if d.tzinfo else d).date().isoformat()


_UNIT_DAYS = {"second": 0, "minute": 0, "min": 0, "hour": 0, "hr": 0, "day": 1, "week": 7, "month": 30, "year": 365}


def relative_day(text, today):
    """'3 days ago', 'Posted today', 'about 1 month', '22 hours ago', 'Reposted 2 weeks ago', '30+ days ago' -> YYYY-MM-DD, else None.
    The result is only as precise as the text: callers must mark it posted_precision='relative'."""
    t = (text or "").lower()
    if not t.strip():
        return None
    if re.search(r"\b(today|just now|just posted|moments? ago|few (minutes|hours) ago|less than)\b", t):
        return today.isoformat()
    if "yesterday" in t:
        return (today - timedelta(days=1)).isoformat()
    m = re.search(r"(\d+|an?|one)\s*\+?\s*(second|minute|min|hour|hr|day|week|month|year)s?\b", t)
    if not m:
        return None
    n = 1 if m.group(1) in ("a", "an", "one") else int(m.group(1))
    return (today - timedelta(days=n * _UNIT_DAYS[m.group(2)])).isoformat()


def is_repost_text(text):
    return bool(re.search(r"\breposted\b", text or "", re.I))


# ---------------------------------------------------------------- what to search for (all from rules.json)
def role_titles(rules, extras=False):
    """Every search title of the 10 roles, in role order, without duplicates."""
    out = []
    for r in rules["roles"]:
        for t in r["titles"] + (r.get("extra_titles", []) if extras else []):
            if t.lower() not in [o.lower() for o in out]:
                out.append(t)
    return out


def _norm(s):
    return re.sub(r"[^a-z0-9& ]+", "", (s or "").lower().replace("-", " ")).strip()


def search_titles(rules):
    """Titles to search one at a time on boards without boolean search. A title that contains another title as a phrase
    is left out ('Senior Product Manager' is found by searching 'Product Manager')."""
    all_t, seen = [], set()
    for t in role_titles(rules):                      # "Founder's Office" and "Founders Office" are one search
        if _norm(t) not in seen:
            seen.add(_norm(t))
            all_t.append(t)
    out = []
    for t in all_t:
        if not any(_norm(o) != _norm(t) and re.search(rf"(^| ){re.escape(_norm(o))}( |$)", _norm(t)) for o in all_t):
            out.append(t)
    return out


def boolean_queries(rules):
    """The spec's four boolean strings, plus one built from the role titles the four strings do not cover
    (EIR, Office of the CEO, City Manager, RevOps, Sales Manager ...), so all 10 roles are searched."""
    out = [(fam, q) for fam, q in rules["boolean_strings"].items() if not fam.startswith("_")]
    phrases = [_norm(p) for _, q in out for p in re.findall(r'"([^"]+)"', q.split(" NOT ")[0])]
    rest = [t for t in role_titles(rules) if not any(p and re.search(rf"(^| ){re.escape(p)}( |$)", _norm(t)) for p in phrases)]
    if rest:
        out.append(("Other spec titles", "(" + " OR ".join(f'"{t}"' for t in rest) + ")"))
    return out


def boolean_phrases(query):
    """The quoted include-phrases of a boolean string (the fallback for boards that reject boolean syntax)."""
    return re.findall(r'"([^"]+)"', query.split(" NOT ")[0])


def allowed_cities(rules):
    """Canonical allowed city groups from rules.json (never Chennai, Kolkata or Ahmedabad: they are not in 'allowed')."""
    return [c for c in rules["locations"]["allowed"] if not c.startswith("_")]


def excluded_city_terms(rules):
    return [c.lower() for c in rules["locations"].get("excluded_by_mesa", [])]


def title_wanted(title, rules):
    """Loose pre-filter (does the title contain any role title phrase?). Used only to decide which job pages are worth a view;
    the real title check belongs to mesa.rules."""
    t = _norm(title)
    return any(re.search(rf"(^| ){re.escape(_norm(p))}( |$)", t) for p in role_titles(rules, extras=bool(rules.get("use_extra_titles"))))


def india_or_remote(text, rules):
    """Loose pre-filter for global company boards: the location names India, an allowed city alias or a remote pattern."""
    t = (text or "").lower()
    names = ["india"] + [a for al in rules["locations"]["allowed"].values() if isinstance(al, list) for a in al] + rules["locations"]["remote_india"]["patterns"]
    return any(re.search(rf"(?<![a-z]){re.escape(n)}(?![a-z])", t) for n in names)
