"""Daily batch builder, the permanent record of openings already sent (the ledger), and the link check.

    python -m mesa.batch build [--check-links] [--replace]
    python -m mesa.batch ship <id> [--allow-incomplete]
    python -m mesa.batch unship <id>                       (undo "sent", same day only)
    python -m mesa.batch replace <id> <job id> [--reason "..."]
    python -m mesa.batch show <id>
    python -m mesa.batch list
    python -m mesa.batch export <id> --csv|--tsv|--xlsx <path>
    python -m mesa.batch rebuild-ledger                    (repair: adds every opening of every sent batch file to ledger.json)

A batch is never padded and no limit is ever relaxed: when rules.json > batch cannot be met the batch comes back with
complete=False and a shortfall_reason that names the limit in the way.  All limits are read from ctx.rules.
The only network use in this module is check_links(), and only when ctx.live is true.

Wording: every sentence that can reach the dashboard (shortfall_reason, board_report[..]["why"], str(error)) is written for a placement
officer: no status codes, file names, commands or batch ids.  The engineer's version is in the "detail" field / the error's .detail.
"""
import argparse, copy, re, socket, sys, threading, time
import urllib.error, urllib.request
from collections import Counter, deque
from datetime import date, datetime, timedelta
from pathlib import Path
from urllib.parse import urlsplit

from . import schema

# ---- operational settings for the link check (not sourcing rules) ----
LINK_TIMEOUT_SECONDS = 15
LINK_DELAY_SECONDS = 0.6            # pause between two requests: never more than 2 a second
LINK_MAX_BYTES = 1_500_000
USER_AGENT = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
              "Chrome/131.0.0.0 Safari/537.36 Edg/131.0.0.0")
CLOSED_PHRASES = ("no longer accepting applications", "job has expired", "position has been filled", "job is no longer available",
                  "position is no longer available", "job posting has expired", "job has been closed", "this job is closed")
DEAD_STATUSES = (404, 410)
_WALL_URL = re.compile(r"/(login|log-in|signin|sign-in|signup|sign-up|authwall|checkpoint|uas/login|captcha)\b", re.I)
_WALL_TITLE = re.compile(r"\b(sign in|sign up|log in|login|security check|security verification|just a moment|access denied|captcha|are you a human)\b", re.I)
LINK_NOTE = "Link not verified"
CHANGED_MESSAGE = "The batch changed since this page was loaded; reload and check it again"

_ID = re.compile(r"BATCH-[A-Za-z0-9]+(?:-[A-Za-z0-9]+)*")
_DAY_ID = re.compile(r"BATCH-(\d{4}-\d\d-\d\d)(?:-(\d+))?")
_LOCK = threading.RLock()            # the dashboard server may call build / ship from several threads
_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


class BatchError(Exception):
    """Base class. str(e) is a plain sentence for the placement officer; e.detail is for engineers (files, ids, commands)."""
    def __init__(self, message, detail=""):
        super().__init__(message)
        self.detail = detail

class InvalidBatchId(BatchError, ValueError): pass
class BatchNotFound(BatchError, LookupError): pass
class BatchIncomplete(BatchError): pass
class BatchShipped(BatchError): pass
class BatchConflict(BatchError): pass
class LedgerError(BatchError): pass


# ------------------------------------------------------------------ plain words
def _day_words(day):
    """'2026-12-19' or a date -> '19 Dec'."""
    try:
        d = day if isinstance(day, date) else date.fromisoformat(str(day)[:10])
    except ValueError:
        return str(day)
    return f"{d.day} {_MONTHS[d.month - 1]}"


def _batch_words(batch_id):
    """'BATCH-2026-12-19-2' -> 'the second 19 Dec batch'. Never the raw id."""
    m = _DAY_ID.fullmatch(str(batch_id or ""))
    if not m:
        return "that batch"
    n = int(m.group(2) or 1)
    nth = {1: "", 2: "second ", 3: "third "}.get(n, f"number {n} ")
    return f"the {nth}{_day_words(m.group(1))} batch"


def _plural(n, word, many=None):
    return f"{n} {word if n == 1 else (many or word + 's')}"


def _is(n):
    return "is" if n == 1 else "are"


# ------------------------------------------------------------------ files
def _data(ctx):
    return Path(getattr(ctx, "data", None) or schema.DATA)


def _batch_dir(ctx):
    return _data(ctx) / schema.BATCH_DIR


def valid_id(batch_id):
    """Returns the id when it is a plain 'BATCH-...' name; raises InvalidBatchId otherwise (no dots, slashes, drive letters)."""
    if not isinstance(batch_id, str) or len(batch_id) > 64 or not _ID.fullmatch(batch_id):
        raise InvalidBatchId("That batch name is not valid.", detail=f"not a plain BATCH-... name: {batch_id!r}")
    return batch_id


def _read_batch_file(path):
    try:
        b = schema.read_json(path)
    except (ValueError, OSError) as e:
        raise BatchError("One saved batch cannot be read. Nothing was changed.", detail=f"{Path(path).name}: {e}") from e
    if not isinstance(b, dict) or not isinstance(b.get("jobs"), list):
        raise BatchError("One saved batch cannot be read. Nothing was changed.", detail=f"{Path(path).name} does not look like a batch")
    return b


def load_batch(batch_id, ctx):
    path = _batch_dir(ctx) / f"{valid_id(batch_id)}.json"
    if not path.exists():
        raise BatchNotFound("That batch does not exist.", detail=f"no file {path.name}")
    return _read_batch_file(path)


_SUMMARY_SKIP = ("jobs", "reserve", "board_report", "link_check", "removed")


def list_batches(ctx):
    """Summaries (everything except the jobs and the long per-board report), newest first.
    Each summary also says "stale": True for a draft made on an earlier day (it can no longer be sent)."""
    out = []
    folder = _batch_dir(ctx)
    today = ctx.today.isoformat()
    for path in sorted(folder.glob("BATCH-*.json")) if folder.exists() else []:
        if not _ID.fullmatch(path.stem):
            continue
        try:
            b = _read_batch_file(path)
        except BatchError as e:
            ctx.log(f"batch: skipped in the list: {e} ({e.detail})")
            continue
        s = {k: v for k, v in b.items() if k not in _SUMMARY_SKIP}
        s["stale"] = b.get("status") != "shipped" and b.get("sourcing_day") != today
        s["removed_count"] = len(b.get("removed") or [])
        out.append(s)
    out.sort(key=lambda b: (b.get("sourcing_day") or "", b.get("created_at") or "", b.get("batch_id") or ""), reverse=True)
    return out


def _read_published(ctx):
    """data/jobs.json, or a BatchError that says why it cannot be used. Never an empty list in place of an unreadable file."""
    path = _data(ctx) / schema.JOBS_FILE
    try:
        published = schema.read_json(path)
    except (ValueError, OSError) as e:
        raise BatchError("The list of jobs from the last refresh cannot be read, so nothing was built. Run a refresh, then try again.",
                         detail=f"{path}: {type(e).__name__}: {e}") from e
    if not isinstance(published, dict) or not isinstance(published.get("jobs"), list):
        raise BatchError("The job boards have not been read yet, so there is nothing to build from. Run a refresh first.", detail=f"no usable {path}")
    return published


# ------------------------------------------------------------------ ledger
_SENT_CACHE = {}        # batch file path -> (mtime_ns, size, status, [(key, entry), ...])


def _entry(batch_id, job, when):
    return {"batch_id": batch_id, "company": _company_name(job), "title": job.get("title") or "", "url": job.get("url") or "", "first_shipped": when or ""}


def _sent_batches(folder):
    """{batch_id: [(dedupe_key, ledger entry), ...]} for every batch file marked as sent. Raises LedgerError when a file cannot be read:
    then it is not certain what was sent."""
    out = {}
    for p in sorted(folder.glob("BATCH-*.json")) if folder.exists() else []:
        try:
            st = p.stat()
            hit = _SENT_CACHE.get(str(p))
            if not hit or hit[:2] != (st.st_mtime_ns, st.st_size):
                b = schema.read_json(p)
                if not isinstance(b, dict) or not isinstance(b.get("jobs"), list):
                    raise ValueError("not a batch")
                when = b.get("shipped_at") or b.get("created_at") or ""
                rows = [(j["dedupe_key"], _entry(b.get("batch_id") or p.stem, j, when)) for j in b["jobs"] if isinstance(j, dict) and j.get("dedupe_key")]
                hit = (st.st_mtime_ns, st.st_size, b.get("status"), rows)
                _SENT_CACHE[str(p)] = hit
        except (ValueError, OSError) as e:
            raise LedgerError("One saved batch cannot be read, so it is not certain which openings were already sent. Nothing was built or sent.",
                              detail=f"{p.name}: {type(e).__name__}: {e}") from e
        if hit[2] == "shipped":
            out[p.stem] = hit[3]
    return out


class Ledger:
    """Every opening ever sent: {"openings": {dedupe_key: {"batch_id", "company", "title", "url", "first_shipped"}}}.

    The file is trusted only when it holds every opening of every sent batch file next to it. A corrupt, missing or incomplete
    ledger raises LedgerError (nothing is repaired silently; rebuild_ledger() is the repair)."""

    REPAIR = "repair: python -m mesa.batch rebuild-ledger  (or batch.rebuild_ledger(ctx))"

    def __init__(self, path=None, verify=True):
        self.path = Path(path) if path else schema.DATA / schema.LEDGER_FILE
        self.openings = self._load(verify)

    def _load(self, verify):
        sent = _sent_batches(self.path.parent / schema.BATCH_DIR) if verify else {}
        if not self.path.exists():
            if sent:
                raise LedgerError("The record of what was already sent is missing. Nothing was built or sent. It has to be repaired first.",
                                  detail=f"{self.path.name} is missing but {len(sent)} sent batch file(s) exist ({', '.join(list(sent)[:5])}); {self.REPAIR}")
            return {}
        try:
            data = schema.read_json(self.path)
        except (ValueError, OSError) as e:
            raise LedgerError("The record of what was already sent cannot be read. Nothing was built or sent. It has to be repaired first.",
                              detail=f"{self.path.name}: {type(e).__name__}: {e}; {self.REPAIR}") from e
        openings = data.get("openings") if isinstance(data, dict) else None
        if not isinstance(openings, dict) or not all(isinstance(v, dict) for v in openings.values()):
            raise LedgerError("The record of what was already sent cannot be read. Nothing was built or sent. It has to be repaired first.",
                              detail=f"{self.path.name} has no 'openings' table; {self.REPAIR}")
        missing = {bid: [k for k, _ in rows if k not in openings] for bid, rows in sent.items()}
        missing = {bid: keys for bid, keys in missing.items() if keys}
        if missing:
            n = len({k for keys in missing.values() for k in keys})
            raise LedgerError(f"The record of what was already sent is incomplete: {_plural(n, 'opening')} from batches that were sent {_is(n)} missing "
                              "from it. Nothing was built or sent. It has to be repaired first.",
                              detail=f"{self.path.name} lacks {n} key(s) of sent batch file(s) {', '.join(missing)}; {self.REPAIR}")
        return openings

    def has(self, key):
        return bool(key) and key in self.openings

    def add(self, batch_id, job, save=True, when=None):
        """Record one sent opening. An opening already in the ledger is left untouched (first shipment wins). Returns True when added."""
        key = job.get("dedupe_key")
        if not key:
            raise LedgerError("One opening could not be recorded as sent.", detail=f"job {job.get('id')!r} has no dedupe_key")
        if key in self.openings:
            return False
        self.openings[key] = _entry(batch_id, job, when or schema.now_iso())
        if save:
            self.save()
        return True

    def remove_batch(self, batch_id, save=True):
        """Forget every opening recorded for this batch (used by unship_batch). Returns how many were removed."""
        keys = [k for k, v in self.openings.items() if v.get("batch_id") == batch_id]
        for k in keys:
            del self.openings[k]
        if save and keys:
            self.save()
        return len(keys)

    def save(self):
        schema.write_json(self.path, {"openings": self.openings})


def rebuild_ledger(ctx):
    """Repair: keep every readable entry of ledger.json and add every opening of every sent batch file that is missing from it.
    Returns the number of openings in the ledger afterwards."""
    with _LOCK:
        path = _data(ctx) / schema.LEDGER_FILE
        try:
            openings = dict(Ledger(path, verify=False).openings)
        except LedgerError:
            openings = {}
        sent = _sent_batches(_batch_dir(ctx))
        for bid, rows in sorted(sent.items(), key=lambda kv: (kv[1][0][1]["first_shipped"] if kv[1] else "", kv[0])):
            for key, entry in rows:
                openings.setdefault(key, entry)
        schema.write_json(path, {"openings": openings})
        ctx.log(f"batch: ledger repaired, {len(openings)} openings")
        return len(openings)


# ------------------------------------------------------------------ small helpers
def _company_name(job):
    return ((job.get("company_profile") or {}).get("name") or job.get("company") or "").strip()


def _company_key(job):
    """The normalised company, exactly as Agent A put it in the dedupe key ('company|title')."""
    return job["dedupe_key"].split("|", 1)[0]


def _unknowns(job):
    return sum(1 for c in job.get("checks") or [] if isinstance(c, dict) and c.get("status") == "unknown")


def _posted(job):
    text = job.get("posted_at")
    try:
        return date.fromisoformat(text[:10]) if isinstance(text, str) else None
    except ValueError:
        return None


def _label(rules, board):
    return ((rules.get("boards") or {}).get(board) or {}).get("label") or str(board)


def _priority(rules, board):
    p = ((rules.get("boards") or {}).get(board) or {}).get("priority")
    return p if isinstance(p, (int, float)) else float("inf")


def _top_founders(j):
    return (j.get("founders") or {}).get("status") == "found"


def _founders_mode(rules):
    return ((rules.get("founders") or {}).get("mode") or "tag").lower()


def _rank_key(rules):
    """With founders.mode 'prefer': startups with a founder from a top college first. Then fewer unknown checks, then newer post
    date, then an exact date before a relative one; board priority and id only break ties."""
    prefer = _founders_mode(rules) == "prefer"
    return lambda j: (0 if (not prefer or _top_founders(j)) else 1, _unknowns(j), -_posted(j).toordinal(),
                      0 if j.get("posted_precision") == "exact" else 1, _priority(rules, j["source"]), str(j.get("id")))


def _same_opening_key(rules):
    """Which copy of one opening is preferred: fewer unknown checks, then the board with the lower priority number."""
    return lambda j: (_unknowns(j), _priority(rules, j["source"]), -_posted(j).toordinal(), 0 if j.get("posted_precision") == "exact" else 1, str(j.get("id")))


def _usable_link(url):
    if not isinstance(url, str) or url != url.strip():
        return False
    try:
        parts = urlsplit(url)
        return parts.scheme.lower() in ("http", "https") and bool(parts.hostname)
    except ValueError:
        return False


def _usable_key(key):
    if not isinstance(key, str) or "|" not in key:
        return False
    company, title = key.split("|", 1)
    return bool(company.strip()) and bool(title.strip())


def _why_unusable(job, today):
    """None when a qualified job can go into a batch; otherwise a short reason for the totals."""
    if not _usable_key(job.get("dedupe_key")):
        return "no company and title to recognise the opening by"
    if not job.get("source") or not isinstance(job.get("source"), str):
        return "no job board"
    if not _usable_link(job.get("url")):
        return "no working web link"
    posted = _posted(job)
    if not posted:
        return "no post date"
    if (today - posted).days < 0:
        return "post date in the future"
    return None


# ------------------------------------------------------------------ selection
def _prune(openings, size, company_cap):
    """Drop openings that can never be in the best batch: an opening with the same company on the same boards is outranked by
    `company_cap` others, or by openings of `size` different companies on the same boards. Keeps the order."""
    kept, per_company, companies = [], Counter(), {}
    for copies in openings:
        sig = frozenset(j["source"] for j in copies)
        company = _company_key(copies[0])
        seen = companies.setdefault(sig, set())
        if (company_cap is not None and per_company[(company, sig)] >= company_cap) or len(seen) >= size:
            continue
        per_company[(company, sig)] += 1
        seen.add(company)
        kept.append(copies)
    return kept


def _solve(openings, size, board_cap, company_cap, min_boards, cover=True):
    """Choose at most `size` openings and, for each, the board copy to use.  openings = [[copy, ...], ...] best-ranked first,
    each inner list holding at most one copy per board, preferred copy first.  A cap of None means no cap (diagnosis only).

    In this order: (1) as many rows as the caps allow, (2) with cover=True, as many different boards as possible up to min_boards,
    (3) the best-ranked set: opening k is taken whenever any batch satisfying (1) and (2) with the better choices already made contains it,
    (4) the preferred copy of each opening.  Solved exactly as a minimum-cost flow
        source -> company (cap per company) -> opening (cap 1, reward 2^rank) -> board (cap 1 per copy) -> sink (cap per board)
    with a side path board -> cover -> sink (1 per board, min_boards in all) that carries the reward for board coverage.
    Python integers are exact at any size, so the rank rewards never round.  Returns [(index into openings, copy), ...]."""
    openings = [(i, copies) for i, copies in enumerate(openings)]
    kept = _prune([c for _, c in openings], size, company_cap)
    ids = {id(c) for c in kept}
    openings = [(i, c) for i, c in openings if id(c) in ids]
    n = len(openings)
    if not n or size <= 0:
        return []
    huge = size + n + 1
    board_cap = huge if board_cap is None else board_cap
    company_cap = huge if company_cap is None else company_cap
    unit = 1 << ((size * 64).bit_length() + 1)          # above any sum of copy preferences
    big = (1 << n) * unit                                # above any sum of rank rewards

    to, cap, cost, adj = [], [], [], [[], [], []]        # nodes 0 source, 1 sink, 2 cover
    S, T, COVER = 0, 1, 2

    def node():
        adj.append([])
        return len(adj) - 1

    def edge(u, v, c, w):
        to.append(v); cap.append(c); cost.append(w); adj[u].append(len(to) - 1)
        to.append(u); cap.append(0); cost.append(-w); adj[v].append(len(to) - 1)
        return len(to) - 2

    companies, boards, picks = {}, {}, []
    for rank, (_, copies) in enumerate(openings):
        ck = _company_key(copies[0])
        if ck not in companies:
            companies[ck] = node()
            edge(S, companies[ck], company_cap, 0)
        o = node()
        taken = edge(companies[ck], o, 1, -(1 << (n - 1 - rank)) * unit)
        via = []
        for k, job in enumerate(copies):
            b = job["source"]
            if b not in boards:
                boards[b] = (node(), node())
                edge(boards[b][0], boards[b][1], board_cap, 0)
                edge(boards[b][1], T, board_cap, 0)
                if cover:
                    edge(boards[b][1], COVER, 1, -big)
            via.append((edge(o, boards[b][0], 1, k), job))
        picks.append((taken, via))
    if cover:
        edge(COVER, T, max(0, min_boards), 0)

    for _ in range(size):                                 # one row per round, each along a cheapest path (successive shortest paths)
        dist, prev, queue, queued = {S: 0}, {}, deque([S]), {S}
        while queue:
            u = queue.popleft()
            queued.discard(u)
            du = dist[u]
            for e in adj[u]:
                if cap[e] > 0:
                    v, d = to[e], du + cost[e]
                    if v not in dist or d < dist[v]:
                        dist[v], prev[v] = d, e
                        if v not in queued:
                            queued.add(v)
                            queue.append(v)
        if T not in dist:
            break
        v = T
        while v != S:
            e = prev[v]
            cap[e] -= 1
            cap[e ^ 1] += 1
            v = to[e ^ 1]

    chosen = []
    for (index, _), (taken, via) in zip(openings, picks):
        if cap[taken] == 0:
            chosen.append((index, next(job for e, job in via if cap[e] == 0)))
    return chosen


def _choose(openings, lim):
    """The batch: [(index, copy)]. Board coverage steers the choice only when min_boards can actually be reached."""
    chosen = _solve(openings, lim["size"], lim["max_per_board"], lim["max_per_company"], lim["min_boards"], cover=True)
    if len({job["source"] for _, job in chosen}) < lim["min_boards"]:
        chosen = _solve(openings, lim["size"], lim["max_per_board"], lim["max_per_company"], lim["min_boards"], cover=False)
    return chosen


def _candidates(jobs, ledger, ctx, dead_ids=(), removed_keys=()):
    """-> (openings, totals, per_board).  openings = one list of copies per opening (dedupe_key), best-ranked opening first;
    inside an opening at most one copy per board, preferred copy first."""
    rules = ctx.rules
    max_days = (rules.get("post_age") or {}).get("max_days")
    totals = {"qualified": 0, "already_shipped": 0, "unusable": 0, "future_dated": 0, "too_old": 0, "removed": 0, "duplicates_collapsed": 0,
              "available": 0, "dead_links": len(set(dead_ids)), "unusable_reasons": {}}
    per_board, groups, seen_ids = {}, {}, set()
    for j in jobs:
        if not isinstance(j, dict) or j.get("verdict") != "qualified":
            continue
        if j.get("id") is not None:
            if j["id"] in seen_ids:
                continue
            seen_ids.add(j["id"])
        totals["qualified"] += 1
        board = j.get("source") if isinstance(j.get("source"), str) and j.get("source") else "unknown"
        stats = per_board.setdefault(board, Counter())
        stats["qualified"] += 1
        why = _why_unusable(j, ctx.today)
        if why:
            totals["unusable"] += 1
            totals["unusable_reasons"][why] = totals["unusable_reasons"].get(why, 0) + 1
            if "future" in why:
                totals["future_dated"] += 1
            stats["unusable"] += 1
            continue
        key = j["dedupe_key"]
        if ledger.has(key):
            totals["already_shipped"] += 1
            stats["already_shipped"] += 1
            continue
        if key in removed_keys:
            totals["removed"] += 1
            stats["removed"] += 1
            continue
        if max_days is not None and (ctx.today - _posted(j)).days > max_days:
            totals["too_old"] += 1       # qualified when it was read, but past the age limit on the day this batch is built
            stats["too_old"] += 1
            continue
        if j.get("id") in dead_ids:
            stats["dead"] += 1
            continue
        if _founders_mode(rules) == "require" and not _top_founders(j):
            totals["no_top_founders"] = totals.get("no_top_founders", 0) + 1
            stats["no_top_founders"] += 1
            continue
        groups.setdefault(key, []).append(j)
    openings = []
    for copies in groups.values():
        copies.sort(key=_same_opening_key(rules))
        one_per_board, boards = [], set()
        for j in copies:
            if j["source"] not in boards:
                boards.add(j["source"])
                one_per_board.append(j)
        totals["duplicates_collapsed"] += len(copies) - 1
        openings.append(one_per_board)
    rank = _rank_key(rules)
    openings.sort(key=lambda copies: rank(copies[0]))
    totals["available"] = len(openings)
    return openings, totals, per_board


def _limits(rules):
    return {k: rules["batch"][k] for k in ("size", "min_boards", "max_per_board", "max_per_company")}


def _describe(openings, selected, totals, per_board, ctx):
    """Everything the batch says about a selection: board mix, availability, complete, the reason for a shortfall and the per-board report.
    `selected` = the chosen copies (job dicts that are in `openings`)."""
    rules = ctx.rules
    lim = _limits(rules)
    size = lim["size"]
    chosen = {j["dedupe_key"]: j for j in selected}
    mix = Counter(j["source"] for j in selected)
    availability = {b: 0 for b in rules.get("boards") or {}}
    for copies in openings:
        for j in copies:
            availability[j["source"]] = availability.get(j["source"], 0) + 1
    n = len(selected)
    complete = n == size and len(mix) >= lim["min_boards"]
    relaxed = {}
    if n < min(size, len(openings)):        # diagnosis only: what would each limit alone have allowed? (never used as a selection)
        relaxed["board"] = len(_solve(openings, size, None, lim["max_per_company"], lim["min_boards"], cover=False))
        relaxed["company"] = len(_solve(openings, size, lim["max_per_board"], None, lim["min_boards"], cover=False))
    reason = "" if complete else _shortfall(openings, selected, availability, mix, totals, relaxed, lim, rules, ctx)
    report = _board_report(openings, chosen, availability, per_board, mix, lim, ctx)
    reserve = [copies[0] for copies in openings if copies[0]["dedupe_key"] not in chosen]
    return {"mix": dict(mix), "availability": availability, "complete": complete, "reason": reason, "report": report, "reserve": reserve, "limits": lim}


def _plan(jobs, ledger, ctx, dead_ids=(), removed_keys=()):
    openings, totals, per_board = _candidates(jobs, ledger, ctx, dead_ids, removed_keys)
    selected = [job for _, job in _choose(openings, _limits(ctx.rules))]
    out = _describe(openings, selected, totals, per_board, ctx)
    out.update(selected=selected, totals=totals)
    return out


def _asides(totals, rules):
    """Short sentences about openings that were not candidates at all."""
    out = []
    max_days = (rules.get("post_age") or {}).get("max_days")
    if totals.get("already_shipped"):
        k = totals["already_shipped"]
        out.append(f"{_plural(k, 'other')} {'was' if k == 1 else 'were'} already sent in earlier batches.")
    if totals.get("removed"):
        k = totals["removed"]
        out.append(f"{k} {'was' if k == 1 else 'were'} taken out of this batch by hand.")
    if totals.get("dead_links"):
        k = totals["dead_links"]
        out.append(f"{k} {'was' if k == 1 else 'were'} left out because the link no longer opens.")
    if totals.get("too_old"):
        k = totals["too_old"]
        out.append(f"{k} {_is(k)} now older than {max_days} days.")
    if totals.get("future_dated"):
        k = totals["future_dated"]
        out.append(f"{k} {'was' if k == 1 else 'were'} left out because the post date is in the future, which cannot be right.")
    k = totals.get("unusable", 0) - totals.get("future_dated", 0)
    if k > 0:
        out.append(f"{k} could not be used because the link, the post date or the company name is missing.")
    return out


def _shortfall(openings, selected, availability, mix, totals, relaxed, lim, rules, ctx):
    size, q, n = lim["size"], len(openings), len(selected)
    by_count = sorted(((b, c) for b, c in availability.items() if c), key=lambda x: (-x[1], _priority(rules, x[0])))
    listing = ", ".join(f"{_label(rules, b)} {c}" for b, c in by_count)
    full_boards = ", ".join(f"{_label(rules, b)} has {c}" for b, c in by_count if c > mix.get(b, 0) >= lim["max_per_board"])
    asides = _asides(totals, rules)
    if q == 0:
        return " ".join(["No openings are ready to send."] + asides)

    held = min(q, size) - n
    board_alone = relaxed.get("board", n) - n
    company_alone = relaxed.get("company", n) - n
    boards_with_jobs = len(by_count)
    enough_boards = boards_with_jobs >= lim["min_boards"]
    per_board = f"no more than {lim['max_per_board']} may come from one job board"
    per_company = f"no more than {lim['max_per_company']} may come from one company"
    parts = []
    if n == size:
        parts.append(f"{size} openings chosen, but they come from only {_plural(len(mix), 'job board')}. A batch needs at least {lim['min_boards']}.")
    elif q < size and held <= 0:
        parts.append(f"Only {_plural(q, 'opening')} {_is(q)} ready to send; a full batch is {size}.")
    else:
        parts.append(f"{n} of {size} openings chosen; {q} {_is(q)} ready to send.")

    if held > 0 and board_alone >= held and q >= size and enough_boards and len(mix) >= lim["min_boards"]:
        parts.append(f"The only thing in the way of a full batch is the limit per job board: {per_board} ({full_boards}). "
                     f"The limit was kept, so the batch is {size - n} short.")
        return " ".join(parts + asides)

    if not enough_boards:
        if n == size:
            parts.append(f"Only {_plural(boards_with_jobs, 'job board')} had openings ready today ({listing}).")
        else:
            parts.append(f"Only {_plural(boards_with_jobs, 'job board')} had openings ready today ({listing}); a batch needs at least {lim['min_boards']}.")
    elif len(mix) < lim["min_boards"]:
        unused = ", ".join(_label(rules, b) for b, c in by_count if not mix.get(b))
        lead = "" if n == size else f"The chosen openings come from only {_plural(len(mix), 'job board')} and a batch needs at least {lim['min_boards']}. "
        parts.append(f"{lead}The limits per job board and per company do not allow more job boards in one batch"
                     + (f" (not used: {unused})." if unused else "."))
    if held > 0:
        if board_alone > 0:
            parts.append(f"{per_board[0].upper()}{per_board[1:]}, which leaves out {board_alone} ({full_boards}).")
        if company_alone > 0:
            counts = Counter(_company_key(c[0]) for c in openings)
            names = {}
            for c in openings:
                names.setdefault(_company_key(c[0]), _company_name(c[0]) or _company_key(c[0]))
            top = [c for c, k in counts.most_common() if k > lim["max_per_company"]][:4]
            detail = ", ".join(f"{names[c]} has {counts[c]}" for c in top)
            parts.append(f"{per_company[0].upper()}{per_company[1:]}, which leaves out {company_alone}" + (f" ({detail})." if detail else "."))
        if board_alone <= 0 and company_alone <= 0:
            parts.append(f"The limits ({per_board}, {per_company}) together leave out {held}.")
    return " ".join(parts + asides)


_BOARD_STATUS_WORDS = {     # run_health status -> what to tell the officer about a board that gave no openings
    "ok": "No openings from this job board passed the checks today.",
    "needs_login": "No jobs from this job board: it needs you to sign in. See Run health.",
    "blocked": "No jobs from this job board: the site refused to be read today. See Run health.",
    "partial": "No openings from this job board passed the checks; it was only partly read today. See Run health.",
    "skipped": "This job board was not read in the last refresh.",
}


def _board_report(openings, chosen, availability, per_board, mix, lim, ctx):
    """Why each board contributed what it did: one plain sentence per board ("why") plus the raw facts for engineers ("detail")."""
    rules = ctx.rules
    health = {}
    try:
        health = (schema.read_json(_data(ctx) / schema.HEALTH_FILE, {}) or {}).get("boards") or {}
    except (ValueError, OSError, AttributeError):
        pass
    at_company = Counter(_company_key(j) for j in chosen.values())
    full = len(chosen) >= lim["size"]
    left, elsewhere = {}, Counter()
    for copies in openings:
        used = chosen.get(copies[0]["dedupe_key"])
        for j in copies:
            b = j["source"]
            if used is not None:
                if used["source"] != b:
                    elsewhere[b] += 1
                continue
            if at_company[_company_key(j)] >= lim["max_per_company"]:
                why = "company"
            elif all(mix.get(x["source"], 0) >= lim["max_per_board"] for x in copies):
                why = "board"
            else:
                why = "rank" if full else "room"
            left.setdefault(b, Counter())[why] += 1
    max_days = (rules.get("post_age") or {}).get("max_days")
    report = {}
    for board in list(availability) + [b for b in per_board if b not in availability]:
        stats = per_board.get(board, Counter())
        avail, sel = availability.get(board, 0), mix.get(board, 0)
        h = health.get(board) if isinstance(health.get(board), dict) else {}
        status = h.get("status")
        bits = []
        if stats.get("already_shipped"):
            k = stats["already_shipped"]
            bits.append(f"{k} {'was' if k == 1 else 'were'} already sent in earlier batches")
        if stats.get("removed"):
            bits.append(f"{stats['removed']} taken out of this batch by hand")
        if stats.get("too_old"):
            bits.append(f"{stats['too_old']} now older than {max_days} days")
        if stats.get("dead"):
            bits.append(f"{stats['dead']} left out because the link no longer opens")
        if stats.get("unusable"):
            bits.append(f"{stats['unusable']} could not be used (missing link, date or company name, or a date in the future)")
        if not stats.get("qualified"):
            why = _BOARD_STATUS_WORDS.get(status or "ok", "No jobs from this job board: it could not be read today. See Run health.")
        elif not avail:
            why = "No openings from this job board are left to send"
        else:
            why = f"{sel} of {_plural(avail, 'ready opening')} chosen"
            c = left.get(board, Counter())
            if elsewhere[board]:
                bits.insert(0, f"{elsewhere[board]} chosen from another job board where the same opening is posted")
            if c["rank"]:
                bits.insert(0, f"{c['rank']} not chosen: older, or with something we could not confirm")
            if c["room"]:
                bits.insert(0, f"{c['room']} not chosen so that the limits still allow the largest batch")
            if c["company"]:
                bits.insert(0, f"{c['company']} not chosen: no more than {lim['max_per_company']} may come from one company")
            if c["board"]:
                bits.insert(0, f"{c['board']} not chosen: no more than {lim['max_per_board']} may come from one job board")
        if stats.get("qualified"):
            why = why + "".join("; " + b for b in bits) + "."
        report[board] = {"label": _label(rules, board), "qualified": stats.get("qualified", 0), "already_shipped": stats.get("already_shipped", 0),
                         "available": avail, "selected": sel, "why": why,
                         "detail": f"status={status or 'not in run_health'}" + (f"; reason={h.get('reason')}" if h.get("reason") else "")}
    return report


# ------------------------------------------------------------------ link check
def _visible_text(html):
    html = re.sub(r"(?is)<(script|style|noscript|template)\b.*?</\1\s*>", " ", html)
    html = re.sub(r"(?s)<!--.*?-->", " ", html)
    return re.sub(r"\s+", " ", re.sub(r"(?s)<[^>]+>", " ", html)).lower()


def _probe(url, timeout):
    """detail = a plain sentence; the HTTP status is in "status"."""
    if not _usable_link(url):
        return {"ok": False, "status": None, "detail": "There is no web link on this job"}
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "text/html,application/xhtml+xml,*/*;q=0.8", "Accept-Language": "en-IN,en;q=0.9"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            status, final = resp.status, resp.geturl()
            body = resp.read(LINK_MAX_BYTES).decode("utf-8", "ignore")
    except urllib.error.HTTPError as e:
        e.close()
        if e.code in DEAD_STATUSES:
            return {"ok": False, "status": e.code, "detail": "The link no longer opens: the page is gone"}
        return {"ok": None, "status": e.code, "detail": "Could not check the link: the site refused to show the page"}
    except Exception as e:      # timeouts, DNS, refused connections, TLS, malformed answers: none of them prove the job is closed
        timed_out = isinstance(e, (socket.timeout, TimeoutError)) or isinstance(getattr(e, "reason", None), (socket.timeout, TimeoutError)) or "timed out" in str(e).lower()
        if timed_out:
            return {"ok": None, "status": None, "detail": f"Could not check the link: the site gave no answer within {timeout:g} seconds"}
        return {"ok": None, "status": None, "detail": "Could not check the link: the site could not be reached"}
    if status in DEAD_STATUSES:
        return {"ok": False, "status": status, "detail": "The link no longer opens: the page is gone"}
    if not 200 <= status < 300:
        return {"ok": None, "status": status, "detail": "Could not check the link: the site refused to show the page"}
    if final != url and _WALL_URL.search(final) and not _WALL_URL.search(url):
        return {"ok": None, "status": status, "detail": "Could not check the link: the site asked to sign in first"}
    title = re.search(r"(?is)<title[^>]*>(.*?)</title>", body)
    text = _visible_text(body)
    for phrase in CLOSED_PHRASES:
        if phrase in text:
            return {"ok": False, "status": status, "detail": f"The job is closed: the page says '{phrase}'"}
    if title and _WALL_TITLE.search(re.sub(r"\s+", " ", title.group(1))):
        return {"ok": None, "status": status, "detail": "Could not check the link: the site asked to sign in first"}
    return {"ok": True, "status": status, "detail": "The link opens"}


def check_links(jobs, ctx, delay=LINK_DELAY_SECONDS, timeout=LINK_TIMEOUT_SECONDS):
    """One polite GET per link. -> {job id: {"ok": True (works) | False (dead) | None (could not verify), "status": int|None, "detail": str}}.
    Dead = HTTP 404/410 or a page that says the job is closed. 403/429/timeouts/sign-in walls are 'could not verify', never dead.
    Does nothing (returns {}) unless ctx.live."""
    if not getattr(ctx, "live", False):
        ctx.log("batch: link check skipped (offline run)")
        return {}
    sleep = getattr(ctx, "_sleep", time.sleep)
    delay = max(delay, 0.5)             # never more than 2 requests a second
    out, by_url = {}, {}
    for job in jobs:
        url = job.get("url")
        if url not in by_url:
            if by_url:
                sleep(delay)
            by_url[url] = _probe(url, timeout)
        out[job.get("id")] = dict(by_url[url])
    return out


# ------------------------------------------------------------------ build / ship
def _next_id(ctx):
    """BATCH-<day>; when that one is sent BATCH-<day>-2, and so on."""
    base, n = f"BATCH-{ctx.today.isoformat()}", 1
    while True:
        bid = base if n == 1 else f"{base}-{n}"
        path = _batch_dir(ctx) / f"{bid}.json"
        if not path.exists() or _read_batch_file(path).get("status") != "shipped":
            return bid
        n += 1


def _job_list(jobs, ctx):
    """The list of evaluated jobs to build from. None = read data/jobs.json. Never turns an unreadable source into an empty list."""
    if jobs is None:
        jobs = _read_published(ctx)
    if isinstance(jobs, dict):
        if jobs.get("problem"):
            raise BatchError("The list of jobs from the last refresh cannot be read, so nothing was built. Run a refresh, then try again.",
                             detail=str(jobs.get("problem")))
        jobs = jobs.get("jobs")
    if not isinstance(jobs, list):
        raise BatchError("The list of jobs from the last refresh cannot be read, so nothing was built. Run a refresh, then try again.",
                         detail=f"build_batch was given {type(jobs).__name__}, not a list of jobs")
    return jobs


def build_batch(jobs, ctx, batch_id=None, check=False, replace=False, keep_removed=True):
    """Build a draft batch and save it. Never touches the ledger. See docs/notes/D.md for the returned dict.

    jobs: the evaluated jobs (list), the published dict {"jobs": [...]}, or None to read data/jobs.json.
    replace: an existing draft with this id is overwritten only when replace=True; otherwise BatchConflict.
    keep_removed: rows taken out by hand (replace_row) stay out when the same draft is rebuilt."""
    with _LOCK:
        if batch_id is None:
            batch_id = _next_id(ctx)
        path = _batch_dir(ctx) / f"{valid_id(batch_id)}.json"
        old = _read_batch_file(path) if path.exists() else None
        if old and old.get("status") == "shipped":
            raise BatchShipped(f"{_batch_words(batch_id).capitalize()} was already sent and cannot be changed.", detail=f"{batch_id} is shipped; build without batch_id for the next one")
        if old and not replace:
            raise BatchConflict("Today's batch already exists and has not been sent yet. Open it, or rebuild it on purpose.",
                                detail=f"{batch_id} is a draft; pass replace=True (command line: build --replace) to overwrite it")
        jobs = _job_list(jobs, ctx)
        if old and old.get("jobs") and not jobs:
            raise BatchConflict("No jobs were found to build from, so the existing batch was kept as it is. Run a refresh, then try again.",
                                detail=f"empty job list; {batch_id} left untouched")
        ledger = Ledger(_data(ctx) / schema.LEDGER_FILE)
        removed = list(old.get("removed") or []) if (old and keep_removed) else []
        removed_keys = {r.get("dedupe_key") for r in removed}

        live = bool(getattr(ctx, "live", False))
        link = {"requested": bool(check), "ran": False, "reason": "", "checked": 0, "dead": [], "unverified": [], "results": {}}
        if check and not live:
            link["reason"] = "The links were not opened to test them: this was an offline run"
        elif not check:
            link["reason"] = "The links were not opened to test them"
        dead_ids = set()
        while True:
            plan = _plan(jobs, ledger, ctx, dead_ids, removed_keys)
            if not (check and live):
                break
            todo = [j for j in plan["selected"] if j.get("id") not in link["results"]]
            if not todo:
                break
            link["ran"] = True
            results = check_links(todo, ctx)
            link["results"].update(results)
            newly_dead = [j for j in todo if (results.get(j.get("id")) or {}).get("ok") is False]
            for j in newly_dead:
                r = results[j["id"]]
                dead_ids.add(j["id"])
                link["dead"].append({"id": j["id"], "company": _company_name(j), "title": j.get("title"), "url": j.get("url"), "status": r["status"], "detail": r["detail"]})
                ctx.log(f"batch: dropped {j['id']} ({r['detail']})")
            if not newly_dead:
                break
        link["checked"] = len(link["results"])

        from .export import sort_newest_first
        selected = [copy.deepcopy(j) for j in sort_newest_first(plan["selected"])]
        for j in selected:
            r = link["results"].get(j.get("id"))
            if link["ran"] and (r is None or r.get("ok") is None):
                link["unverified"].append(j.get("id"))
                j["notes"] = list(j.get("notes") or [])
                if LINK_NOTE not in j["notes"]:
                    j["notes"].append(LINK_NOTE)
        batch = {
            "batch_id": batch_id, "created_at": schema.now_iso(), "sourcing_day": ctx.today.isoformat(), "status": "draft", "shipped_at": None,
            "size": plan["limits"]["size"], "count": len(selected), "complete": plan["complete"], "shortfall_reason": plan["reason"],
            "boards": plan["mix"], "availability": plan["availability"], "board_report": plan["report"], "limits": plan["limits"],
            "totals": plan["totals"], "jobs": selected, "reserve": [j.get("id") for j in plan["reserve"]], "removed": removed, "link_check": link,
        }
        schema.write_json(path, batch)
        ctx.log(f"batch: {batch_id} draft with {len(selected)} of {batch['size']}" + ("" if batch["complete"] else f" - {batch['shortfall_reason']}"))
        return batch


def _too_old(jobs, ctx):
    max_days = (ctx.rules.get("post_age") or {}).get("max_days")
    if max_days is None:
        return [], max_days
    return [j for j in jobs if _posted(j) and (ctx.today - _posted(j)).days > max_days], max_days


def _same_rows(batch, expected_ids):
    if expected_ids is None:
        return
    if isinstance(expected_ids, (str, bytes)) or sorted(str(i) for i in expected_ids) != sorted(str(j.get("id")) for j in batch["jobs"]):
        raise BatchConflict(CHANGED_MESSAGE, detail=f"{batch.get('batch_id')}: the rows on the page are not the rows in the saved batch")


def _sent_day(batch):
    """The India-time day a batch was marked as sent."""
    if batch.get("shipped_day"):
        return batch["shipped_day"]
    try:
        return (datetime.fromisoformat(batch["shipped_at"]) + timedelta(hours=5, minutes=30)).date().isoformat()
    except (TypeError, ValueError, KeyError):
        return None


def ship_batch(batch_id, ctx, allow_incomplete=False, expected_ids=None):
    """Mark a draft as sent ("shipped") and write its openings to the ledger. Shipping a sent batch again changes nothing.

    expected_ids: the job ids the officer was looking at. When given and different from the saved batch -> BatchConflict.
    Refused (BatchConflict): a draft made on an earlier day; any row now older than rules.post_age.max_days; an opening already sent elsewhere."""
    with _LOCK:
        batch = load_batch(batch_id, ctx)
        _same_rows(batch, expected_ids)
        if batch.get("status") == "shipped":
            return batch
        if not batch["jobs"]:
            raise BatchIncomplete("This batch has no openings, so there is nothing to send.", detail=f"{batch_id} is empty")
        old, max_days = _too_old(batch["jobs"], ctx)
        if batch.get("sourcing_day") != ctx.today.isoformat():
            aged = f" {len(old)} of its {_plural(len(batch['jobs']), 'opening')} {_is(len(old))} now older than {max_days} days." if old else ""
            raise BatchConflict(f"This batch was made on {_day_words(batch.get('sourcing_day'))}, not today, so it cannot be sent as it is.{aged} "
                                "Build today's batch and send that instead.", detail=f"{batch_id}: sourcing_day {batch.get('sourcing_day')} != today {ctx.today.isoformat()}")
        if old:
            raise BatchConflict(f"{len(old)} of the openings in this batch {_is(len(old))} now older than {max_days} days, so it cannot be sent as it is. "
                                "Build the batch again.", detail=f"{batch_id}: over the age limit today: {', '.join(str(j.get('id')) for j in old[:10])}")
        if not batch.get("complete") and not allow_incomplete:
            raise BatchIncomplete(f"This batch is not complete. {batch.get('shortfall_reason') or ''} Send it anyway only if you mean to.".replace("  ", " "),
                                  detail=f"{batch_id}: pass allow_incomplete=True (command line: --allow-incomplete)")
        ledger = Ledger(_data(ctx) / schema.LEDGER_FILE)
        clash = [j for j in batch["jobs"] if ledger.has(j.get("dedupe_key")) and ledger.openings[j["dedupe_key"]].get("batch_id") != batch_id]
        if clash:
            first = clash[0]
            other = ledger.openings[first["dedupe_key"]].get("batch_id")
            raise BatchConflict(f"This batch is out of date: {_plural(len(clash), 'opening')} in it {'was' if len(clash) == 1 else 'were'} already sent in another batch "
                                f"(for example {_company_name(first)}, {first.get('title')}). Build the batch again.",
                                detail=f"{batch_id}: {len(clash)} key(s) already in the ledger, e.g. {first['dedupe_key']} in {other}")
        when = schema.now_iso()
        for job in batch["jobs"]:
            ledger.add(batch_id, job, save=False, when=when)
        ledger.save()                       # ledger first: if we stop here, shipping again finishes the job without duplicates
        batch.update(status="shipped", shipped_at=when, shipped_day=ctx.today.isoformat(), shipped_incomplete=not batch.get("complete"))
        schema.write_json(_batch_dir(ctx) / f"{batch_id}.json", batch)
        ctx.log(f"batch: {batch_id} shipped, {len(batch['jobs'])} openings written to the ledger")
        return batch


def unship_batch(batch_id, ctx):
    """Undo "mark as sent", on the same day only: the batch becomes a draft again and its openings leave the ledger. Returns the batch."""
    with _LOCK:
        batch = load_batch(batch_id, ctx)
        if batch.get("status") != "shipped":
            raise BatchConflict("This batch has not been marked as sent, so there is nothing to undo.", detail=f"{batch_id} is a draft")
        sent_day = _sent_day(batch)
        if sent_day != ctx.today.isoformat():
            raise BatchConflict(f"This batch was sent on {_day_words(sent_day)}. Marking a batch as sent can only be undone on the same day.",
                                detail=f"{batch_id}: shipped day {sent_day} != today {ctx.today.isoformat()}")
        ledger = Ledger(_data(ctx) / schema.LEDGER_FILE)
        removed = ledger.remove_batch(batch_id, save=False)
        ledger.save()                       # ledger first: if we stop here the next ledger check fails loudly and the repair restores "sent"
        batch.update(status="draft", shipped_at=None, shipped_day=None, shipped_incomplete=None, unshipped_at=schema.now_iso())
        schema.write_json(_batch_dir(ctx) / f"{batch_id}.json", batch)
        ctx.log(f"batch: {batch_id} is a draft again, {removed} openings removed from the ledger")
        return batch


def replace_row(batch_id, job_id, ctx, reason="", jobs=None, expected_ids=None):
    """Take one row out of a draft and put the next best eligible opening in its place. The other rows stay exactly as they are.

    The removal is recorded in batch["removed"], so the same opening is not offered again in this batch (also not after a rebuild).
    jobs: evaluated jobs to pick the replacement from; None = read data/jobs.json.  Returns the saved batch; batch["last_change"] says
    what happened in one plain sentence ("added" is None when nothing eligible was left: the batch is then one row shorter)."""
    with _LOCK:
        batch = load_batch(batch_id, ctx)
        if batch.get("status") == "shipped":
            raise BatchShipped(f"{_batch_words(batch_id).capitalize()} was already sent and cannot be changed.", detail=f"{batch_id} is shipped")
        _same_rows(batch, expected_ids)
        if batch.get("sourcing_day") != ctx.today.isoformat():
            raise BatchConflict(f"This batch was made on {_day_words(batch.get('sourcing_day'))}, not today. Build today's batch instead.",
                                detail=f"{batch_id}: sourcing_day {batch.get('sourcing_day')}")
        gone = next((j for j in batch["jobs"] if j.get("id") == job_id), None)
        if gone is None:
            raise BatchConflict("That opening is not in this batch any more. Reload the page.", detail=f"{batch_id} has no row {job_id!r}")
        pool = _job_list(jobs, ctx)
        ledger = Ledger(_data(ctx) / schema.LEDGER_FILE)
        rules, lim = ctx.rules, _limits(ctx.rules)
        reason = re.sub(r"\s+", " ", str(reason or "")).strip()[:300] or "No reason given"
        removed = list(batch.get("removed") or []) + [{"id": gone.get("id"), "dedupe_key": gone.get("dedupe_key"), "company": _company_name(gone),
                                                         "title": gone.get("title") or "", "url": gone.get("url") or "", "reason": reason, "removed_at": schema.now_iso()}]
        removed_keys = {r.get("dedupe_key") for r in removed}
        kept = [j for j in batch["jobs"] if j is not gone]
        kept_ids = {j.get("id") for j in kept}
        dead_ids = {d.get("id") for d in (batch.get("link_check") or {}).get("dead") or []}
        universe = kept + [j for j in pool if isinstance(j, dict) and j.get("id") not in kept_ids]
        openings, totals, per_board = _candidates(universe, ledger, ctx, dead_ids, removed_keys)
        kept_keys = {j["dedupe_key"] for j in kept}
        # the kept rows stay on the board they were shown on, whatever copy is preferred now
        openings = [([k for k in kept if k["dedupe_key"] == c[0]["dedupe_key"]] + [j for j in c if j.get("id") not in kept_ids]) if c[0]["dedupe_key"] in kept_keys else c
                    for c in openings]
        kept = [j for j in kept if any(c[0] is j for c in openings)]         # a kept row that is no longer eligible is reported by ship_batch, not dropped here
        on_board, at_company = Counter(j["source"] for j in kept), Counter(_company_key(j) for j in kept)
        fits = lambda j: on_board[j["source"]] < lim["max_per_board"] and at_company[_company_key(j)] < lim["max_per_company"]
        free = [c for c in openings if c[0]["dedupe_key"] not in kept_keys]
        newcomer = None
        if len(on_board) < lim["min_boards"]:                                # first choice: an opening that brings a job board the batch lacks
            newcomer = next((j for c in free for j in c if not on_board[j["source"]] and fits(j)), None)
        if newcomer is None:
            newcomer = next((j for c in free for j in c if fits(j)), None)
        link = dict(batch.get("link_check") or {})
        selected = list(kept)
        if newcomer is not None:
            new_row = copy.deepcopy(newcomer)
            if link.get("ran"):
                new_row["notes"] = list(new_row.get("notes") or []) + ([] if LINK_NOTE in (new_row.get("notes") or []) else [LINK_NOTE])
                link["unverified"] = list(link.get("unverified") or []) + [new_row.get("id")]
            openings = [[new_row if j is newcomer else j for j in c] for c in openings]
            selected.append(new_row)
        link["unverified"] = [i for i in link.get("unverified") or [] if i != job_id]
        desc = _describe(openings, selected, totals, per_board, ctx)
        from .export import sort_newest_first
        rows = sort_newest_first([j for j in batch["jobs"] if j is not gone and j not in kept] + selected)
        what = f"{_company_name(gone)}, {gone.get('title')}"
        note = (f"Took out {what} and put in {_company_name(newcomer)}, {newcomer.get('title')}." if newcomer is not None
                else f"Took out {what}. No other opening could take its place, so the batch is one row shorter.")
        batch.update(count=len(rows), complete=desc["complete"] and len(rows) == len(selected), shortfall_reason=desc["reason"], boards=dict(Counter(j["source"] for j in rows)),
                     availability=desc["availability"], board_report=desc["report"], limits=desc["limits"], totals=totals, jobs=rows,
                     reserve=[j.get("id") for j in desc["reserve"]], removed=removed, link_check=link, changed_at=schema.now_iso(),
                     last_change={"removed": job_id, "added": newcomer.get("id") if newcomer is not None else None, "note": note})
        schema.write_json(_batch_dir(ctx) / f"{batch_id}.json", batch)
        ctx.log(f"batch: {batch_id} row {job_id} removed ({reason}); replacement: {batch['last_change']['added']}")
        return batch


# ------------------------------------------------------------------ command line
def _print_batch(batch, ctx, out):
    from .export import to_rows
    state = "complete" if batch.get("complete") else "INCOMPLETE"
    out(f"{batch['batch_id']}  {batch.get('status')}  {batch.get('count', len(batch['jobs']))} of {batch.get('size', '?')}  {state}  sourcing day {batch.get('sourcing_day')}")
    if batch.get("shipped_at"):
        out(f"Sent at {batch['shipped_at']}")
    if batch.get("shortfall_reason"):
        out(f"Shortfall: {batch['shortfall_reason']}")
    lc = batch.get("link_check") or {}
    if lc.get("ran"):
        out(f"Links: {lc.get('checked', 0)} checked, {len(lc.get('dead') or [])} dead and replaced, {len(lc.get('unverified') or [])} could not be verified")
    elif lc.get("reason"):
        out(lc["reason"])
    for r in batch.get("removed") or []:
        out(f"Taken out by hand: {r.get('company')}, {r.get('title')} ({r.get('reason')})")
    out("")
    out("Boards:")
    for key, r in (batch.get("board_report") or {}).items():
        out(f"  {r['label']:<22} {r['selected']:>2} chosen   {r['why']}")
    rows = to_rows(batch, ctx.rules, today=ctx.today)
    if len(rows) > 1:
        want = [c for c in ("Posted date", "Company", "Role title", "Location", "CTC", "Source board", "Link") if c in rows[0]]
        idx = [rows[0].index(c) for c in want]
        widths = [min(34, max(len(str(r[i])) for r in rows)) for i in idx[:-1]]
        out("")
        for n, (r, job) in enumerate(zip(rows, [None] + list(batch["jobs"]))):
            cells = [str(r[i])[:w].ljust(w) for i, w in zip(idx, widths)] + [str(r[idx[-1]])]
            out(f"{'#' if n == 0 else n:>2}  " + "  ".join(cells))
    out("")
    out(f"Reserve: {len(batch.get('reserve') or [])} more qualified openings not in this batch")


def main(argv=None):
    from .context import Ctx
    from . import export
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")
        except Exception:
            pass
    p = argparse.ArgumentParser(prog="python -m mesa.batch", description="Build, send, show and export the daily batch.")
    sub = p.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build", help="build today's draft batch from data/jobs.json")
    b.add_argument("--check-links", action="store_true", help="open every link once; dead links are replaced from the reserve")
    b.add_argument("--replace", action="store_true", help="overwrite today's draft if one exists")
    s = sub.add_parser("ship", help="mark a batch as sent and record its openings in the ledger")
    s.add_argument("id")
    s.add_argument("--allow-incomplete", action="store_true")
    sub.add_parser("unship", help="undo 'sent' (same day only)").add_argument("id")
    r = sub.add_parser("replace", help="take one row out of a draft and put the next best opening in")
    r.add_argument("id")
    r.add_argument("job_id")
    r.add_argument("--reason", default="")
    sub.add_parser("show", help="print a batch").add_argument("id")
    sub.add_parser("list", help="list all batches")
    e = sub.add_parser("export", help="write a batch as CSV, TSV or XLSX")
    e.add_argument("id")
    g = e.add_mutually_exclusive_group(required=True)
    g.add_argument("--csv", metavar="PATH")
    g.add_argument("--tsv", metavar="PATH")
    g.add_argument("--xlsx", metavar="PATH")
    sub.add_parser("rebuild-ledger", help="repair: add every opening of every sent batch file to ledger.json")
    a = p.parse_args(argv)
    out = print
    ctx = Ctx(log=lambda m: print(m, file=sys.stderr))
    try:
        if a.cmd == "build":
            published = _read_published(ctx)
            if published.get("today") and published["today"] != ctx.today.isoformat():
                out(f"Note: the jobs were read on {published['today']}; today is {ctx.today.isoformat()}. Ages are counted from today.")
            _print_batch(build_batch(published["jobs"], ctx, check=a.check_links, replace=a.replace), ctx, out)
        elif a.cmd == "ship":
            batch = ship_batch(a.id, ctx, allow_incomplete=a.allow_incomplete)
            out(f"{batch['batch_id']} is marked as sent ({len(batch['jobs'])} openings, at {batch['shipped_at']}).")
        elif a.cmd == "unship":
            batch = unship_batch(a.id, ctx)
            out(f"{batch['batch_id']} is a draft again; its {len(batch['jobs'])} openings can be chosen again.")
        elif a.cmd == "replace":
            batch = replace_row(a.id, a.job_id, ctx, reason=a.reason)
            out(batch["last_change"]["note"])
            out(f"{batch['batch_id']} now has {batch['count']} of {batch['size']}" + ("" if batch["complete"] else f". {batch['shortfall_reason']}"))
        elif a.cmd == "show":
            _print_batch(load_batch(a.id, ctx), ctx, out)
        elif a.cmd == "list":
            batches = list_batches(ctx)
            if not batches:
                out("No batches yet.")
            for x in batches:
                state = "sent" if x.get("status") == "shipped" else ("old draft" if x.get("stale") else "draft")
                out(f"{x['batch_id']:<22} {state:<10} {x.get('count', '?'):>2} of {x.get('size', '?'):<3} "
                    f"{'complete' if x.get('complete') else 'INCOMPLETE: ' + (x.get('shortfall_reason') or '')}")
        elif a.cmd == "export":
            batch = load_batch(a.id, ctx)
            if a.xlsx:
                export.to_xlsx(batch, a.xlsx, ctx.rules, today=ctx.today)
                target = a.xlsx
            else:
                target = a.csv or a.tsv
                text = export.to_csv(batch, ctx.rules, today=ctx.today) if a.csv else export.to_tsv(batch, ctx.rules, today=ctx.today)
                Path(target).parent.mkdir(parents=True, exist_ok=True)
                with open(target, "w", encoding="utf-8", newline="") as f:
                    f.write(text)
            out(f"Wrote {len(batch['jobs'])} rows to {target}")
        elif a.cmd == "rebuild-ledger":
            out(f"The record of sent openings was repaired from the sent batches: {rebuild_ledger(ctx)} openings.")
    except BatchError as err:
        print(f"Error: {err}", file=sys.stderr)
        if err.detail:
            print(f"Detail: {err.detail}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
