"""Shared plumbing for the board adapters: polite HTTP, budget + block handling, date and text helpers, search-term builders.

Every adapter runs through `run_fetch` / `run_details`, which turn the ways a board can stop early into an honest status:
    BudgetStop -> "partial"   (ctx.spend said no)
    Stalled    -> "partial"   (the board keeps answering with nothing new: see EMPTY_LIMIT / SAME_LIMIT)
    Blocked    -> "blocked"   (login wall, captcha, checkpoint, 'unusual activity', HTTP 429 / 403, or no usable answer QUIET_LIMIT
                               times in a row). Never retried, and remembered in cache/blocks.json for
                               rules.pacing.block_cooldown_hours: until then nothing at all is sent to that site, by any run.
    Cooldown   -> "blocked"   (that memory says the site is still to be left alone; nothing was sent)
    any other exception -> "error"
Nothing here retries around a block, rotates identities or hides what the client is.

For other modules (mesa/enrich): `blocked_until(site, ctx)`, `block_reason(site, ctx)`, `record_block(site, ctx, reason)` and
`pace(ctx, site, logged_in)` are the shared block memory and the pacing with long pauses. See docs/notes/B.md.
"""
import html as _html, json, os, random, re, time, urllib.error, urllib.request
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from .. import schema

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"
IST = timezone(timedelta(hours=5, minutes=30))
STATE_FILE = "sources_state.json"          # cache/: rotation cursors and role pages a board does not have
BLOCKS_FILE = "blocks.json"                # cache/: {site: {"at", "reason", "until"}}, shared by every run and process

# How quickly a board that has gone quiet is given up on (operational constants, documented in docs/notes/B.md)
QUIET_LIMIT = 3          # searches in a row with no usable answer at all (no data in the page / no API answer)  -> blocked
EMPTY_LIMIT = 6          # searches in a row that answered properly but with zero cards (or a role page the board lacks) -> partial
SAME_LIMIT = 3           # times in a row the very same list of cards came back for different searches             -> partial
TRANSIENT_LIMIT = 4      # job pages in a row that failed to open (network errors, timeouts)                       -> stop
NO_JD_LIMIT = 3          # job pages in a row that opened but showed no description                                 -> blocked
DEFAULT_COOLDOWN_HOURS = 12      # only used when rules.pacing.block_cooldown_hours is missing

MISSING_PAGE_FAILS = 2   # a role page is skipped only after it failed in this many runs in a row ...
MISSING_PAGE_DAYS = 7    # ... and is tried again after this many days
MISSING_PER_RUN = 2      # at most this many role pages can become 'skipped' in one run


class Blocked(Exception):
    """The board showed a wall (login, captcha, checkpoint, rate limit) or went quiet. Stop it and remember the block."""
    def __init__(self, msg="", status=None):
        super().__init__(msg)
        self.status = status               # the HTTP status when there was one


class Cooldown(Blocked):
    """cache/blocks.json says this site is still to be left alone. Nothing was sent; the block is not recorded again."""


class Refused(Blocked):
    """The adapter itself declined to act (e.g. a signed-in profile it cannot read safely). Nothing was sent; not a site block."""


class BudgetStop(Exception):
    """ctx.spend refused: the budget for this board is used up."""


class Stalled(Exception):
    """The board keeps answering with nothing new. Stop spending budget on it for this run."""


class Offline(Exception):
    """ctx.live is False: the network must not be touched."""


class NeedsLogin(Exception):
    """Not raised by any adapter today (every board is read logged-out); kept so the status exists when a board starts requiring sign-in."""


def read_json_safe(path, default=None):
    """schema.read_json that never raises on a damaged file."""
    try:
        d = schema.read_json(path, default)
    except (ValueError, OSError):
        return default
    return default if d is None else d


# ---------------------------------------------------------------- block memory across runs and processes (cache/blocks.json)
def _now():
    return datetime.now(IST)


def _cooldown(ctx):
    return timedelta(hours=float(ctx.rules.get("pacing", {}).get("block_cooldown_hours", DEFAULT_COOLDOWN_HOURS)))


def _blocks(ctx):
    """The block file as a dict, or None when it exists but cannot be read."""
    try:
        d = schema.read_json(Path(ctx.cache) / BLOCKS_FILE, {})
    except (ValueError, OSError):
        return None
    return d if isinstance(d, dict) else None


def _entry(site, ctx):
    d = _blocks(ctx)
    if d is None:                                             # safe side: an unreadable memory means "leave everything alone"
        return {"reason": f"cache/{BLOCKS_FILE} cannot be read (delete the file to continue)", "until": _now() + _cooldown(ctx)}
    e = d.get(site)
    if not isinstance(e, dict):
        return None
    try:
        until = datetime.fromisoformat(e["until"])
        if until.tzinfo is None:
            until = until.replace(tzinfo=IST)
    except (KeyError, TypeError, ValueError):
        until = _now() + _cooldown(ctx)                       # safe side again
    return {"reason": str(e.get("reason") or "a block"), "until": until} if until > _now() else None


def blocked_until(site, ctx):
    """None when the site may be contacted; otherwise the time (aware datetime, India time) until which it must be left alone."""
    e = _entry(site, ctx)
    return e["until"] if e else None


def block_reason(site, ctx):
    """None when the site may be contacted; otherwise a sentence such as 'Left alone until 20 Dec 03:10 after: HTTP 429'."""
    e = _entry(site, ctx)
    return f"Left alone until {e['until'].astimezone(IST).strftime('%d %b %H:%M')} after: {e['reason']}" if e else None


def record_block(site, ctx, reason):
    """Remember that the site showed a wall. A block that is still running is kept as it is (the clock is not restarted)."""
    d = _blocks(ctx)
    if d is None or _entry(site, ctx):         # an unreadable memory already means "leave everything alone": do not overwrite it
        return
    now = _now()
    d[site] = {"at": now.isoformat(timespec="seconds"), "reason": _reason(reason), "until": (now + _cooldown(ctx)).isoformat(timespec="seconds")}
    schema.write_json(Path(ctx.cache) / BLOCKS_FILE, d)


def mark_blocked(ctx, key, reason):            # round-1 names, kept for callers that use them
    record_block(key, ctx, reason)


def blocked_this_run(ctx, key):
    return block_reason(key, ctx)


# ---------------------------------------------------------------- pacing with long pauses
def pace(ctx, site, logged_in=False):
    """ctx.pace plus rules.pacing.<site>.long_pause_every / long_pause_seconds: after every N page loads of a site (counted over
    the whole run, searches + job pages + company pages together) one long pause is taken before the next load."""
    lim = ctx.limits(site, logged_in)
    every = lim.get("long_pause_every")
    counts = getattr(ctx, "_sources_loads", None)
    if counts is None:
        counts = ctx._sources_loads = {}
    n = counts.get(site, 0)
    if every and n and n % int(every) == 0:
        lo, hi = lim.get("long_pause_seconds", [60, 150])
        getattr(ctx, "_sleep", time.sleep)(random.uniform(lo, hi))
    counts[site] = n + 1
    ctx.pace(site, logged_in)


# ---------------------------------------------------------------- run bookkeeping
class Run:
    def __init__(self, key, ctx):
        self.key, self.ctx, self.logged_in = key, ctx, False
        self.jobs = {}
        self.stats = {"searches": 0, "pages": 0, "cards": 0, "logged_in": False, "seconds": 0.0, "skipped_cards": 0}
        self.notes = []                     # facts worth showing in run health (which query style worked, filters that failed ...)
        self.skipped = []                   # malformed cards that were left out (M15)
        self.loads = 0
        self.nonempty = 0                   # answers that carried at least one card
        self._quiet = self._empty = self._same = 0
        self._last_ids = None

    def log(self, msg):
        self.ctx.log(f"[{self.key}] {msg}")

    def load(self, kind="pages", search=True):
        """Call before every page load. Order: block memory, budget, pacing. Raises Cooldown / BudgetStop.
        kind: 'pages' (listing and search pages), 'searches' (LinkedIn searches), 'job_views', 'company_views'."""
        why = block_reason(self.key, self.ctx)
        if why:
            raise Cooldown(why)
        lim = self.ctx.limits(self.key, self.logged_in)
        has_cap = lambda k: f"max_{k}_per_day" in lim or f"max_{k}_per_run" in lim
        spend_as = kind
        if not has_cap(kind):               # never load pages without a ceiling: fall back to the page budget, else refuse
            if has_cap("pages"):
                spend_as = "pages"
            else:
                raise BudgetStop(f"no {kind} budget is set for {self.key} in rules.json > pacing")
        try:
            ok = self.ctx.spend(self.key, spend_as, 1, self.logged_in)
        except (ValueError, OSError) as e:  # damaged budget file: refuse (safe side)
            raise BudgetStop(f"the budget file cannot be read ({e.__class__.__name__}); no page was loaded")
        if not ok:
            raise BudgetStop(f"{spend_as} budget for {self.key} is used up (rules.json > pacing)")
        pace(self.ctx, self.key, self.logged_in)
        self.loads += 1
        name = "searches" if search else kind
        self.stats[name] = self.stats.get(name, 0) + 1

    def answer(self, ids, missing=False):
        """Tell the run what a search / listing page gave, so a board that has gone quiet is not asked until the budget is gone.
        ids: None = no usable answer at all; [] = a proper answer without cards; else the job ids on the page.
        missing=True: the board answered with its 'no such role page' fallback (counts like an empty answer)."""
        if ids is None and not missing:
            self._quiet += 1
            if self._quiet >= QUIET_LIMIT:
                raise Blocked(f"no usable answer {self._quiet} times in a row (quiet block or layout change)")
            return
        self._quiet = 0
        ids = sorted(set(ids or []))
        if not ids:
            self._empty += 1
            if self._empty >= EMPTY_LIMIT:
                raise Stalled(f"{self._empty} searches in a row returned no cards; stopped instead of spending the budget")
            return
        self._empty = 0
        self.nonempty += 1
        self._same = self._same + 1 if ids == self._last_ids else 1
        self._last_ids = ids
        if self._same >= SAME_LIMIT:
            raise Stalled(f"the same list of cards came back {self._same} times in a row for different searches; stopped")

    def add(self, job):
        """Keep one record per job id; a job seen again under another search only gains locations it did not have."""
        self.stats["cards"] += 1
        old = self.jobs.get(job["id"])
        if old is None:
            self.jobs[job["id"]] = job
        else:
            old["locations_raw"] += [l for l in job["locations_raw"] if l not in old["locations_raw"]]
        return self.jobs[job["id"]]

    def dump(self, name, body):
        """Developer aid: MESA_SOURCES_DUMP=<folder> saves raw responses so parsers can be tested offline. Never for a signed-in session."""
        d = os.environ.get("MESA_SOURCES_DUMP")
        if d and not self.logged_in:
            Path(d).mkdir(parents=True, exist_ok=True)
            (Path(d) / re.sub(r"[^\w.-]+", "_", name)[:120]).write_text(body if isinstance(body, str) else json.dumps(body, ensure_ascii=False), encoding="utf-8")

    def result(self, status, reason=""):
        self.stats["logged_in"] = bool(self.logged_in)
        self.stats["skipped_cards"] = len(self.skipped)
        if self.skipped:
            self.notes.append(f"{len(self.skipped)} malformed cards skipped, e.g. {self.skipped[0]}")
        if self.notes:
            self.stats["notes"] = self.notes
        return {"key": self.key, "status": status, "reason": reason, "jobs": list(self.jobs.values()), "stats": self.stats}


def _reason(e):
    return re.sub(r"\s+", " ", str(e) or e.__class__.__name__)[:300]


def run_fetch(key, ctx, impl):
    """Run an adapter's fetch body and turn early stops into a status. Jobs collected before the stop are kept."""
    run, t0 = Run(key, ctx), time.time()
    try:
        why = block_reason(key, ctx)
        if why:
            raise Cooldown(why)
        impl(run)
        if not run.loads:
            status, reason = "error", "Nothing was requested: the search plan is empty"
        elif not run.nonempty:
            status, reason = "error", f"No cards in {run.loads} pages read: the layout changed or the board answered with nothing"
        else:
            status, reason = "ok", ""
    except BudgetStop as e:
        status, reason = "partial", _reason(e)
    except Stalled as e:
        status, reason = "partial", _reason(e)
    except (Cooldown, Refused) as e:
        status, reason = "blocked", _reason(e)
    except Blocked as e:
        status, reason = "blocked", _reason(e)
        record_block(key, ctx, reason)
    except NeedsLogin as e:
        status, reason = "needs_login", str(e)
    except Exception as e:                                   # one board failing must never stop the others
        status, reason = "error", f"{e.__class__.__name__}: {_reason(e)}"
    run.stats["seconds"] = round(time.time() - t0, 1)
    if status != "ok":
        run.log(f"{status}: {reason}")
    return run.result(status, reason)


def needs_login_reason(site):
    return f"Sign-in needed: run  python -m mesa.login {site}"


def run_details(key, jobs, ctx, read_one, kind="job_views", opener=None):
    """Read the job page of each job that still lacks a complete JD. `read_one(job, run, handle)` fills the job in place.
    `opener(run)` is an optional context manager (a browser session) whose value is passed to read_one as `handle`.
    Stops as 'blocked' when NO_JD_LIMIT pages in a row open but show no description."""
    run = Run(key, ctx)
    todo = [j for j in jobs if not j.get("description_complete")]
    out = {"read": 0, "skipped": len(jobs) - len(todo), "status": "ok", "reason": ""}
    if not todo:
        return out
    why = block_reason(key, ctx)
    if why:                                               # the site is being left alone: do not go back to it
        out.update(status="blocked", reason=f"not attempted: {why}", skipped=len(jobs))
        return out
    done = 0
    try:
        def loop(handle):
            nonlocal done
            no_jd = 0
            bad = 0
            for j in todo:
                run.load(kind, search=False)
                try:
                    read_one(j, run, handle)
                except (BudgetStop, Stalled, Cooldown, Refused, Blocked, NeedsLogin):
                    raise
                except Exception as e:                  # one page failing (network blip, timeout) must not abandon the rest
                    bad += 1
                    run.notes.append(f"{j.get('id')}: job page could not be opened ({e.__class__.__name__}: {_reason(e)[:80]})")
                    if bad >= TRANSIENT_LIMIT:
                        raise
                    continue
                bad = 0
                j["fetched_at"] = schema.now_iso()
                done += 1
                no_jd = 0 if (j.get("description_complete") or j.get("closed")) else no_jd + 1
                if no_jd >= NO_JD_LIMIT:
                    raise Blocked(f"{no_jd} job pages in a row showed no description (quiet block or layout change)")
        if opener:
            with opener(run) as handle:
                loop(handle)
        else:
            loop(None)
    except (BudgetStop, Stalled) as e:
        out["status"], out["reason"] = "partial", _reason(e)
    except (Cooldown, Refused) as e:
        out["status"], out["reason"] = "blocked", _reason(e)
    except Blocked as e:
        out["status"], out["reason"] = "blocked", _reason(e)
        record_block(key, ctx, out["reason"])
    except NeedsLogin as e:
        out["status"], out["reason"] = "needs_login", str(e)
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


def page_gone(job, run):
    """A job page that answers 404 / 410: the posting was taken down."""
    job["closed"] = True
    job["closed_reason"] = "the job page no longer exists (HTTP 404)"
    run.notes.append(f"{job['id']}: job page gone (404)")


# ---------------------------------------------------------------- state kept between runs (cache/sources_state.json)
def _state(ctx):
    d = read_json_safe(Path(ctx.cache) / STATE_FILE, {})
    return d if isinstance(d, dict) else {}


def state_get(ctx, name, default=None):
    return _state(ctx).get(name, default)


def state_set(ctx, name, value, drop=()):
    s = _state(ctx)
    s[name] = value
    for k in drop:
        s.pop(k, None)
    schema.write_json(Path(ctx.cache) / STATE_FILE, s)


def rotating(run, items, fn, name=None):
    """Call fn(item) for every item, starting where the previous run stopped, so a board whose budget ends early
    covers the rest of its searches on the next run instead of always the same first ones."""
    items = list(items)
    if not items:
        return
    name = name or f"{run.key}.cursor"
    try:
        start = int(state_get(run.ctx, name, 0) or 0) % len(items)
    except (TypeError, ValueError):
        start = 0
    done = 0
    try:
        for k in range(len(items)):
            fn(items[(start + k) % len(items)])
            done += 1
    finally:
        state_set(run.ctx, name, (start + done) % len(items))


class MissingPages:
    """Role pages a board does not have (it answers 200 with a fallback instead of a 404).
    One odd answer must not remove a page for good, so a page is skipped only after it failed in MISSING_PAGE_FAILS runs in a row,
    the memory expires after MISSING_PAGE_DAYS, at most MISSING_PER_RUN pages can become skipped in one run, and a run in which
    the board gave no cards at all proves nothing and changes nothing.
    Stored as cache/sources_state.json > '<board>.missing_pages': {slug: {"fails": n, "last": "YYYY-MM-DD"}}."""

    def __init__(self, run):
        self.run, self.name = run, f"{run.key}.missing_pages"
        self.today = run.ctx.today
        raw = state_get(run.ctx, self.name, {})
        self.mem = {}
        for slug, e in (raw.items() if isinstance(raw, dict) else []):
            try:
                age = (self.today - date.fromisoformat(e["last"])).days
                fails = int(e["fails"])
            except (KeyError, TypeError, ValueError):
                continue
            if age < MISSING_PAGE_DAYS:                       # older entries are forgotten: the page is tried again
                self.mem[slug] = {"fails": fails, "last": e["last"]}
        self.failed, self.worked = set(), set()

    def skip(self, slug):
        return slug in self.failed or self.mem.get(slug, {}).get("fails", 0) >= MISSING_PAGE_FAILS

    def skipped_now(self):
        return sorted(s for s, e in self.mem.items() if e["fails"] >= MISSING_PAGE_FAILS)

    def miss(self, slug):
        if slug not in self.worked:
            self.failed.add(slug)

    def hit(self, slug):
        self.worked.add(slug)
        self.failed.discard(slug)

    def save(self):
        legacy = f"{self.run.key}.unknown_slugs"                # round-1 list, filled on a single failure: dropped
        if self.run.nonempty:
            promoted = 0
            for slug in sorted(self.failed):
                fails = self.mem.get(slug, {}).get("fails", 0) + 1
                if fails >= MISSING_PAGE_FAILS:
                    if promoted >= MISSING_PER_RUN:
                        fails = MISSING_PAGE_FAILS - 1
                    else:
                        promoted += 1
                        self.run.notes.append(f"no role page '{slug}' on this board ({fails} runs in a row); skipped for {MISSING_PAGE_DAYS} days")
                self.mem[slug] = {"fails": fails, "last": self.today.isoformat()}
            for slug in self.worked:
                self.mem.pop(slug, None)
        state_set(self.run.ctx, self.name, self.mem, drop=(legacy,))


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
    """One polite GET. 404 -> ''. 429 / 403 / a captcha page -> Blocked (no retry). Call run.load() first.
    Sends the User-Agent in `UA` (a Chrome-like string; see docs/notes/B.md 'Who we say we are')."""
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
            raise Blocked(f"HTTP {e.code} from {host(url)}", status=e.code)
        raise
    why = text_block_reason(body)
    if why:
        raise Blocked(f"{host(url)}: {why}")
    return body


def host(url):
    return re.sub(r"^https?://([^/]+).*$", r"\1", url or "")


# ---------------------------------------------------------------- parsing helpers
def each_card(items, build, skipped=None):
    """build(item) for every item. A card that raises, or comes out without a title or an http link, is left out and described
    in `skipped` (a list) instead of stopping the board."""
    out = []
    if not isinstance(items, (list, tuple)):
        if items and skipped is not None:
            skipped.append(f"card list is a {type(items).__name__}, not a list")
        return out
    for x in items:
        try:
            j = build(x)
            if j is None:
                continue
            if not str(j.get("title") or "").strip():
                raise ValueError("card without a title")
            if not str(j.get("url") or "").startswith("http"):
                raise ValueError("card without a link")
        except Exception as e:
            if skipped is not None:
                skipped.append(f"{e.__class__.__name__}: {str(e)[:80]}")
            continue
        out.append(j)
    return out


def next_data(body):
    m = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', body or "", re.S)
    try:
        return json.loads(m.group(1)) if m else None
    except ValueError:
        return None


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
    t = re.sub(r"(?is)<(script|style)\b.*?</\1>", " ", str(markup or ""))
    t = re.sub(r"(?i)<br\s*/?>|</(p|div|li|h[1-6]|ul|ol|tr)>", "\n", t)
    t = re.sub(r"(?i)<li[^>]*>", "- ", t)
    t = _html.unescape(re.sub(r"<[^>]+>", " ", t)).replace("\xa0", " ")
    t = re.sub(r"[ \t\r\f\v]+", " ", t)
    return re.sub(r"\n\s*\n\s*", "\n", re.sub(r" *\n *", "\n", t)).strip()


def valid_day(s):
    """'YYYY-MM-DD' when it is a real calendar day in a believable year, else None. No adapter may emit a date that fails this."""
    try:
        d = date.fromisoformat(str(s))
    except (TypeError, ValueError):
        return None
    return d.isoformat() if 2000 <= d.year <= 2100 else None


def epoch_day(ts):
    """Unix seconds or milliseconds -> the calendar day in India time; None when it is not a believable timestamp."""
    try:
        ts = float(ts)
        if ts <= 0:
            return None
        if ts > 1e11:
            ts /= 1000
        return valid_day(datetime.fromtimestamp(ts, IST).date().isoformat())
    except (TypeError, ValueError, OverflowError, OSError):
        return None


def iso_day(s):
    """'2026-12-11T10:53:47.318Z' / '2026-12-04T14:37:02-05:00' / '2026-12-17' -> the calendar day in India time.
    Anything that is not a real date ('2026-02-30', '07-12-2026', 'soon') -> None."""
    s = str(s or "").strip()
    if not s:
        return None
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", s):
        return valid_day(s)
    try:
        d = datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        m = re.match(r"(\d{4}-\d{2}-\d{2})", s)
        return valid_day(m.group(1)) if m else None
    try:
        return valid_day((d.astimezone(IST) if d.tzinfo else d).date().isoformat())
    except (OverflowError, OSError, ValueError):
        return None


_UNIT_DAYS = {"second": 0, "minute": 0, "min": 0, "hour": 0, "hr": 0, "day": 1, "week": 7, "month": 30, "year": 365}
_COARSE_UNITS = ("week", "month", "year")


def relative_parts(text, today):
    """'3 days ago' -> ('2026-12-16', False); '1 week ago' -> ('2026-12-12', True); unreadable -> (None, False).
    The day is today minus the stated amount (never a later guess). coarse=True when the unit is a week or longer, or the text
    is open-ended ('30+ days'): the real post day can be up to one unit older than the day returned."""
    t = str(text or "").lower()
    if not t.strip():
        return None, False
    if re.search(r"\b(today|just now|just posted|moments? ago|few (minutes|hours) ago|less than)\b", t):
        return today.isoformat(), False
    if "yesterday" in t:
        return (today - timedelta(days=1)).isoformat(), False
    m = re.search(r"(\d+|an?|one)\s*(\+?)\s*(second|minute|min|hour|hr|day|week|month|year)s?\b", t)
    if not m:
        return None, False
    try:
        n = 1 if m.group(1) in ("a", "an", "one") else int(m.group(1))
        d = valid_day((today - timedelta(days=n * _UNIT_DAYS[m.group(3)])).isoformat())
    except (OverflowError, ValueError):
        return None, False
    return d, bool(d) and (m.group(3) in _COARSE_UNITS or bool(m.group(2)))


def relative_day(text, today):
    """The day part of relative_parts. Callers must mark the job posted_precision='relative'."""
    return relative_parts(text, today)[0]


def set_relative_date(job, text, today):
    """Fill posted_at / posted_precision from a relative text; adds job['posted_at_coarse'] = True for 'N weeks / months / years'."""
    d, coarse = relative_parts(text, today)
    job["posted_at"], job["posted_precision"] = d, "relative" if d else "unknown"
    if coarse:
        job["posted_at_coarse"] = True
    return job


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


def role_gap_stats(run, gaps):
    """Record in stats which of the 10 roles (rules.json role ids) this board cannot search, so run health can show it (M7)."""
    if gaps:
        run.stats["roles_not_searched"] = sorted(gaps)
