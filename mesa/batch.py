"""Daily batch builder, the permanent ledger of shipped openings, and the link check.

    python -m mesa.batch build [--check-links]
    python -m mesa.batch ship <id> [--allow-incomplete]
    python -m mesa.batch show <id>
    python -m mesa.batch list
    python -m mesa.batch export <id> --csv|--tsv|--xlsx <path>
    python -m mesa.batch rebuild-ledger          (recovery only: rewrites ledger.json from the shipped batch files)

A batch is never padded and no limit is ever relaxed: when rules.json > batch cannot be met the batch comes back with
complete=False and a shortfall_reason that names the limit in the way.  All limits are read from ctx.rules.
The only network use in this module is check_links(), and only when ctx.live is true.
"""
import argparse, copy, re, socket, sys, threading, time
import urllib.error, urllib.request
from collections import Counter
from datetime import date
from pathlib import Path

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

_ID = re.compile(r"BATCH-[A-Za-z0-9]+(?:-[A-Za-z0-9]+)*")
_LOCK = threading.RLock()            # the dashboard server may call build / ship from several threads
_INF = float("inf")


class BatchError(Exception):
    """Base class; str(e) is a plain sentence that can be shown to the owner."""

class InvalidBatchId(BatchError, ValueError): pass
class BatchNotFound(BatchError, LookupError): pass
class BatchIncomplete(BatchError): pass
class BatchShipped(BatchError): pass
class BatchConflict(BatchError): pass
class LedgerError(BatchError): pass


# ------------------------------------------------------------------ files
def _data(ctx):
    return Path(getattr(ctx, "data", None) or schema.DATA)


def _batch_dir(ctx):
    return _data(ctx) / schema.BATCH_DIR


def valid_id(batch_id):
    """Returns the id when it is a plain 'BATCH-...' name; raises InvalidBatchId otherwise (no dots, slashes, drive letters)."""
    if not isinstance(batch_id, str) or len(batch_id) > 64 or not _ID.fullmatch(batch_id):
        raise InvalidBatchId(f"Not a valid batch id: {batch_id!r}. Batch ids look like BATCH-2026-12-19 or BATCH-2026-12-19-2.")
    return batch_id


def _read_batch_file(path):
    try:
        b = schema.read_json(path)
    except (ValueError, OSError) as e:
        raise BatchError(f"Batch file {Path(path).name} cannot be read ({e}). Fix or remove it by hand; nothing was changed.") from e
    if not isinstance(b, dict) or not isinstance(b.get("jobs"), list):
        raise BatchError(f"Batch file {Path(path).name} does not look like a batch. Fix or remove it by hand; nothing was changed.")
    return b


def load_batch(batch_id, ctx):
    path = _batch_dir(ctx) / f"{valid_id(batch_id)}.json"
    if not path.exists():
        raise BatchNotFound(f"No batch called {batch_id}.")
    return _read_batch_file(path)


_SUMMARY_SKIP = ("jobs", "reserve", "board_report", "link_check")


def list_batches(ctx):
    """Summaries (everything except the jobs and the long per-board report), newest first."""
    out = []
    folder = _batch_dir(ctx)
    for path in sorted(folder.glob("BATCH-*.json")) if folder.exists() else []:
        if not _ID.fullmatch(path.stem):
            continue
        try:
            b = _read_batch_file(path)
        except BatchError as e:
            ctx.log(f"batch: skipped in the list: {e}")
            continue
        out.append({k: v for k, v in b.items() if k not in _SUMMARY_SKIP})
    out.sort(key=lambda b: (b.get("sourcing_day") or "", b.get("created_at") or "", b.get("batch_id") or ""), reverse=True)
    return out


# ------------------------------------------------------------------ ledger
class Ledger:
    """Every opening ever shipped: {"openings": {dedupe_key: {"batch_id", "company", "title", "url", "first_shipped"}}}.

    A corrupt ledger always raises LedgerError.  A missing ledger is an empty one only while no shipped batch exists next to it;
    otherwise it raises too, because starting empty would let already-shipped openings be shipped again."""

    def __init__(self, path=None):
        self.path = Path(path) if path else schema.DATA / schema.LEDGER_FILE
        self.openings = self._load()

    def _shipped_batches(self):
        folder = self.path.parent / schema.BATCH_DIR
        found = []
        for p in sorted(folder.glob("BATCH-*.json")) if folder.exists() else []:
            try:
                if (schema.read_json(p) or {}).get("status") == "shipped":
                    found.append(p.stem)
            except (ValueError, OSError, AttributeError):
                found.append(p.stem)            # unreadable: assume the worst
        return found

    def _load(self):
        if not self.path.exists():
            shipped = self._shipped_batches()
            if shipped:
                raise LedgerError(f"{self.path.name} is missing but {len(shipped)} shipped batch(es) exist ({', '.join(shipped[:5])}). "
                                  "Restore it from a backup or run: python -m mesa.batch rebuild-ledger")
            return {}
        try:
            data = schema.read_json(self.path)
        except (ValueError, OSError) as e:
            raise LedgerError(f"{self.path.name} cannot be read ({e}). Restore it from a backup or run: python -m mesa.batch rebuild-ledger") from e
        openings = data.get("openings") if isinstance(data, dict) else None
        if not isinstance(openings, dict) or not all(isinstance(v, dict) for v in openings.values()):
            raise LedgerError(f"{self.path.name} does not look like a ledger (no 'openings' table). "
                              "Restore it from a backup or run: python -m mesa.batch rebuild-ledger")
        return openings

    def has(self, key):
        return bool(key) and key in self.openings

    def add(self, batch_id, job, save=True, when=None):
        """Record one shipped opening. An opening already in the ledger is left untouched (first shipment wins). Returns True when added."""
        key = job.get("dedupe_key")
        if not key:
            raise LedgerError(f"Job {job.get('id')!r} has no dedupe_key and cannot be recorded in the ledger.")
        if key in self.openings:
            return False
        self.openings[key] = {"batch_id": batch_id, "company": _company_name(job), "title": job.get("title") or "",
                              "url": job.get("url") or "", "first_shipped": when or schema.now_iso()}
        if save:
            self.save()
        return True

    def save(self):
        schema.write_json(self.path, {"openings": self.openings})


def rebuild_ledger(ctx):
    """Recovery: rewrite ledger.json from the shipped batch files (oldest first). Returns the number of openings."""
    with _LOCK:
        path = _data(ctx) / schema.LEDGER_FILE
        openings = {}
        folder = _batch_dir(ctx)
        batches = [_read_batch_file(p) for p in sorted(folder.glob("BATCH-*.json"))] if folder.exists() else []
        for b in sorted((b for b in batches if b.get("status") == "shipped"), key=lambda b: b.get("shipped_at") or ""):
            for job in b["jobs"]:
                key = job.get("dedupe_key")
                if key and key not in openings:
                    openings[key] = {"batch_id": b["batch_id"], "company": _company_name(job), "title": job.get("title") or "",
                                     "url": job.get("url") or "", "first_shipped": b.get("shipped_at") or b.get("created_at") or ""}
        schema.write_json(path, {"openings": openings})
        return len(openings)


# ------------------------------------------------------------------ small helpers
def _company_name(job):
    return ((job.get("company_profile") or {}).get("name") or job.get("company") or "").strip()


def _company_key(job):
    """The normalised company, exactly as Agent A put it in the dedupe key ('company|title')."""
    return job["dedupe_key"].split("|", 1)[0]


def _unknowns(job):
    return sum(1 for c in job.get("checks") or [] if c.get("status") == "unknown")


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
    return p if isinstance(p, (int, float)) else _INF


def _plural(n, word, many=None):
    return f"{n} {word if n == 1 else (many or word + 's')}"


def _rank_key(rules):
    """Fewer unknown checks first, then newer post date, then an exact date before a relative one; board priority and id only break ties."""
    return lambda j: (_unknowns(j), -_posted(j).toordinal(), 0 if j.get("posted_precision") == "exact" else 1, _priority(rules, j["source"]), str(j.get("id")))


def _same_opening_key(rules):
    """Which copy of one opening to keep: fewer unknown checks, then the board with the lower priority number."""
    return lambda j: (_unknowns(j), _priority(rules, j["source"]), -_posted(j).toordinal(), 0 if j.get("posted_precision") == "exact" else 1, str(j.get("id")))


# ------------------------------------------------------------------ selection
def _max_count(jobs, board_room, company_room, need):
    """How many of `jobs` fit at most, given the room left per board and per company (stops counting at `need`).
    Jobs are unit edges board -> company; this is a small max-flow, so the answer does not depend on the order jobs are tried in."""
    if need <= 0 or not jobs:
        return 0
    cap = {}
    def edge(u, v, c):
        cap.setdefault(u, {})[v] = cap.get(u, {}).get(v, 0) + c
        cap.setdefault(v, {}).setdefault(u, 0)
    for (b, c), n in Counter((j["source"], _company_key(j)) for j in jobs).items():
        edge(("b", b), ("c", c), n)
    for node in [n for n in cap if n[0] == "b"]:
        edge("S", node, board_room(node[1]))
    for node in [n for n in cap if n[0] == "c"]:
        edge(node, "T", company_room(node[1]))
    flow = 0
    while flow < need:
        prev, stack = {"S": None}, ["S"]
        while stack and "T" not in prev:
            u = stack.pop()
            for v, c in cap.get(u, {}).items():
                if c > 0 and v not in prev:
                    prev[v] = u
                    stack.append(v)
        if "T" not in prev:
            break
        v = "T"
        while prev[v] is not None:
            u = prev[v]
            cap[u][v] -= 1
            cap[v][u] += 1
            v = u
        flow += 1
    return flow


def _select(ranked, size, board_cap, company_cap, min_boards):
    """Pick up to `size` jobs from `ranked` (best first) without ever exceeding a cap (None = no cap, used only for diagnosis).
    1. the best job of each board, until min_boards boards are in;  2. then best-ranked first, skipping a job only when a cap forbids it
    or when taking it would make the final batch smaller than the limits allow."""
    board_cap = _INF if board_cap is None else board_cap
    company_cap = _INF if company_cap is None else company_cap
    chosen, on_board, at_company = [], Counter(), Counter()
    fits = lambda j: on_board[j["source"]] < board_cap and at_company[_company_key(j)] < company_cap
    board_room = lambda b: max(0, board_cap - on_board[b])
    company_room = lambda c: max(0, company_cap - at_company[c])

    def take(j, sign=1):
        on_board[j["source"]] += sign
        at_company[_company_key(j)] += sign
        chosen.append(j) if sign > 0 else chosen.pop()

    target = min(size, _max_count(ranked, board_room, company_room, size))     # the largest batch the limits allow
    taken = set()

    def try_take(j, later):
        """Take j unless that would make the largest possible batch smaller."""
        take(j)
        if len(chosen) + _max_count(later(), board_room, company_room, target - len(chosen)) < target:
            take(j, -1)
            return
        taken.add(id(j))

    for j in ranked:                                    # 1. one job from each board until min_boards boards are in
        if len(chosen) >= min(min_boards, target):
            break
        if not on_board[j["source"]] and fits(j):
            try_take(j, lambda: [x for x in ranked if id(x) not in taken and x is not j])
    rest = [j for j in ranked if id(j) not in taken]
    for i, j in enumerate(rest):                        # 2. best-ranked first
        if len(chosen) >= target:
            break
        if fits(j):
            try_take(j, lambda: rest[i + 1:])
    return chosen


def _candidates(jobs, ledger, ctx, dead_ids):
    """-> (groups, totals, per_board). groups = one list per opening (dedupe_key), best copy first, dead links removed."""
    rules = ctx.rules
    max_days = (rules.get("post_age") or {}).get("max_days")
    totals = {"qualified": 0, "already_shipped": 0, "unusable": 0, "too_old": 0, "duplicates_collapsed": 0, "available": 0, "dead_links": len(dead_ids)}
    per_board = {}       # board -> {"qualified", "already_shipped"}
    groups = {}
    for j in jobs:
        if not isinstance(j, dict) or j.get("verdict") != "qualified":
            continue
        totals["qualified"] += 1
        board = j.get("source") or "unknown"
        stats = per_board.setdefault(board, {"qualified": 0, "already_shipped": 0, "dead": 0, "too_old": 0})
        stats["qualified"] += 1
        key = j.get("dedupe_key")
        usable = isinstance(key, str) and key and j.get("source") and _posted(j) and re.match(r"https?://", str(j.get("url") or ""), re.I)
        if not usable:
            totals["unusable"] += 1      # the spec wants a link and a post date on every row; without a dedupe key uniqueness cannot be promised
            continue
        if ledger.has(key):
            totals["already_shipped"] += 1
            stats["already_shipped"] += 1
            continue
        if max_days is not None and (ctx.today - _posted(j)).days > max_days:
            totals["too_old"] += 1       # qualified when it was scraped, but past the age cap on the day this batch is built
            stats["too_old"] += 1
            continue
        if j.get("id") in dead_ids:
            stats["dead"] += 1
            continue
        groups.setdefault(key, []).append(j)
    for key in groups:
        groups[key].sort(key=_same_opening_key(rules))
        totals["duplicates_collapsed"] += len(groups[key]) - 1
    totals["available"] = len(groups)
    return groups, totals, per_board


def _plan(jobs, ledger, ctx, dead_ids):
    rules = ctx.rules
    lim = {k: rules["batch"][k] for k in ("size", "min_boards", "max_per_board", "max_per_company")}
    groups, totals, per_board = _candidates(jobs, ledger, ctx, dead_ids)
    ranked = sorted((g[0] for g in groups.values()), key=_rank_key(rules))
    selected = _select(ranked, lim["size"], lim["max_per_board"], lim["max_per_company"], lim["min_boards"])
    picked = {id(j) for j in selected}
    reserve = [j for j in ranked if id(j) not in picked]

    availability = {b: 0 for b in rules.get("boards") or {}}
    for j in ranked:
        availability[j["source"]] = availability.get(j["source"], 0) + 1
    mix = Counter(j["source"] for j in selected)
    n, size = len(selected), lim["size"]
    boards_in = len(mix)
    complete = n == size and boards_in >= lim["min_boards"]

    # ---- diagnosis only: what would each limit alone have allowed? (these selections are never used)
    relaxed = {}
    if n < min(size, len(ranked)):
        relaxed["board"] = len(_select(ranked, size, None, lim["max_per_company"], lim["min_boards"]))
        relaxed["company"] = len(_select(ranked, size, lim["max_per_board"], None, lim["min_boards"]))
    reason = "" if complete else _shortfall(n, lim, ranked, selected, availability, mix, totals, relaxed, rules)
    report = _board_report(ranked, selected, groups, availability, per_board, lim, ctx)
    return {"selected": selected, "reserve": reserve, "availability": availability, "mix": dict(mix), "complete": complete,
            "reason": reason, "report": report, "totals": totals, "limits": lim}


def _shortfall(n, lim, ranked, selected, availability, mix, totals, relaxed, rules):
    size, q = lim["size"], len(ranked)
    by_count = sorted(((b, c) for b, c in availability.items() if c), key=lambda x: (-x[1], _priority(rules, x[0])))
    boards_with_jobs = len(by_count)
    listing = ", ".join(f"{_label(rules, b)} {c}" for b, c in by_count)
    used_b = lambda: "; ".join(f"{_label(rules, b)} {c} available, {mix.get(b, 0)} used" for b, c in by_count if c > mix.get(b, 0) >= lim["max_per_board"])
    asides = []
    if totals["already_shipped"]:
        asides.append(f"{totals['already_shipped']} more already shipped in earlier batches")
    if totals["dead_links"]:
        asides.append(f"{_plural(totals['dead_links'], 'job')} dropped because the link is dead")
    if totals["too_old"]:
        asides.append(f"{_plural(totals['too_old'], 'job')} now older than the post-age limit")
    if totals["unusable"]:
        asides.append(f"{_plural(totals['unusable'], 'qualified job')} left out for a missing link, post date or duplicate key")
    aside = f" ({'; '.join(asides)})" if asides else ""
    head = f"{n} of {size}: "
    if q == 0:
        return head + "no qualified openings are available" + aside
    supply = (f"only {_plural(q, 'qualified opening')} available" if q < size else f"{q} qualified openings available") + aside

    clauses = []
    held = min(q, size) - n
    board_alone = relaxed.get("board", n) - n
    company_alone = relaxed.get("company", n) - n
    enough_boards = boards_with_jobs >= lim["min_boards"]
    if held > 0 and board_alone >= held and q >= size and enough_boards and len(mix) >= lim["min_boards"]:
        return (head + supply + f", and the only thing preventing a full batch is the limit of {lim['max_per_board']} per board ({used_b()}). "
                f"The limit was kept, not broken, so the batch is {size - n} short")
    if not enough_boards:
        clauses.append(f"only {_plural(boards_with_jobs, 'board')} returned qualified jobs ({listing}) and a batch needs at least {lim['min_boards']}")
    elif len(mix) < lim["min_boards"]:
        clauses.append(f"the selection covers only {_plural(len(mix), 'board')} and a batch needs at least {lim['min_boards']}")
    if held > 0:
        if board_alone > 0:
            clauses.append(f"the limit of {lim['max_per_board']} per board holds back {board_alone} ({used_b()})")
        if company_alone > 0:
            counts = Counter(_company_key(j) for j in ranked)
            used = Counter(_company_key(j) for j in selected)
            names = {}
            for j in ranked:
                names.setdefault(_company_key(j), _company_name(j) or _company_key(j))
            top = [c for c, k in counts.most_common() if k > lim["max_per_company"]][:4]
            detail = "; ".join(f"{names[c]} {_plural(counts[c], 'opening')}, {used[c]} used" for c in top)
            clauses.append(f"the limit of {lim['max_per_company']} per company holds back {company_alone} ({detail})")
        if board_alone <= 0 and company_alone <= 0:
            clauses.append(f"the limits of {lim['max_per_board']} per board and {lim['max_per_company']} per company together hold back {held}")
    return head + supply + (", but " + "; and ".join(clauses) if clauses else "")


def _board_report(ranked, selected, groups, availability, per_board, lim, ctx):
    """Why each board contributed what it did, one plain sentence per board."""
    rules = ctx.rules
    health = {}
    try:
        health = (schema.read_json(_data(ctx) / schema.HEALTH_FILE, {}) or {}).get("boards") or {}
    except (ValueError, OSError, AttributeError):
        pass
    picked = {id(j) for j in selected}
    on_board = Counter(j["source"] for j in selected)
    at_company = Counter(_company_key(j) for j in selected)
    lost_duplicate = Counter(j["source"] for g in groups.values() for j in g[1:])
    left = {}
    for j in ranked:
        if id(j) in picked:
            continue
        if on_board[j["source"]] >= lim["max_per_board"]:
            why = "board"
        elif at_company[_company_key(j)] >= lim["max_per_company"]:
            why = "company"
        elif len(selected) >= lim["size"]:
            why = "rank"
        else:
            why = "room"
        left.setdefault(j["source"], Counter())[why] += 1
    report = {}
    for board in list(availability) + [b for b in per_board if b not in availability]:
        stats = per_board.get(board, {})
        avail, sel = availability.get(board, 0), on_board.get(board, 0)
        if not stats.get("qualified"):
            why = "No qualified jobs from this board in this run"
            h = health.get(board) if isinstance(health.get(board), dict) else None
            if h and h.get("status") and h.get("status") != "ok":
                why += f" (board status: {h['status']}" + (f": {h['reason']}" if h.get("reason") else "") + ")"
        else:
            why = f"{sel} of {_plural(avail, 'available opening')} used"
            bits = []
            c = left.get(board, Counter())
            if c["board"]:
                bits.append(f"{c['board']} held back by the limit of {lim['max_per_board']} per board")
            if c["company"]:
                bits.append(f"{c['company']} held back by the limit of {lim['max_per_company']} per company")
            if c["rank"]:
                bits.append(f"{c['rank']} ranked below the cut (older, or with unverified checks)")
            if c["room"]:
                bits.append(f"{c['room']} kept back so the limits still allow the largest batch")
            if stats.get("already_shipped"):
                bits.append(f"{stats['already_shipped']} already shipped in earlier batches")
            if lost_duplicate[board]:
                bits.append(f"{lost_duplicate[board]} also found on another board and counted there")
            if stats.get("too_old"):
                bits.append(f"{stats['too_old']} now older than the post-age limit")
            if stats.get("dead"):
                bits.append(f"{stats['dead']} dropped for a dead link")
            why += "".join("; " + b for b in bits)
        report[board] = {"label": _label(rules, board), "qualified": stats.get("qualified", 0), "already_shipped": stats.get("already_shipped", 0),
                         "available": avail, "selected": sel, "why": why}
    return report


# ------------------------------------------------------------------ link check
def _visible_text(html):
    html = re.sub(r"(?is)<(script|style|noscript|template)\b.*?</\1\s*>", " ", html)
    html = re.sub(r"(?s)<!--.*?-->", " ", html)
    return re.sub(r"\s+", " ", re.sub(r"(?s)<[^>]+>", " ", html)).lower()


def _probe(url, timeout):
    if not re.match(r"https?://", str(url or ""), re.I):
        return {"ok": False, "status": None, "detail": "No web link on this job"}
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "text/html,application/xhtml+xml,*/*;q=0.8", "Accept-Language": "en-IN,en;q=0.9"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            status, final = resp.status, resp.geturl()
            body = resp.read(LINK_MAX_BYTES).decode("utf-8", "ignore")
    except urllib.error.HTTPError as e:
        e.close()
        if e.code in DEAD_STATUSES:
            return {"ok": False, "status": e.code, "detail": f"Dead link: the page is gone (HTTP {e.code})"}
        return {"ok": None, "status": e.code, "detail": f"Could not verify: the site answered HTTP {e.code}"}
    except Exception as e:      # timeouts, DNS, refused connections, TLS, malformed answers: none of them prove the job is closed
        timed_out = isinstance(e, (socket.timeout, TimeoutError)) or isinstance(getattr(e, "reason", None), (socket.timeout, TimeoutError)) or "timed out" in str(e).lower()
        if timed_out:
            return {"ok": None, "status": None, "detail": f"Could not verify: no answer within {timeout:g} seconds"}
        return {"ok": None, "status": None, "detail": f"Could not verify: {type(e).__name__}: {str(getattr(e, 'reason', e))[:120]}"}
    if status in DEAD_STATUSES:
        return {"ok": False, "status": status, "detail": f"Dead link: the page is gone (HTTP {status})"}
    if not 200 <= status < 300:
        return {"ok": None, "status": status, "detail": f"Could not verify: the site answered HTTP {status}"}
    if final != url and _WALL_URL.search(final) and not _WALL_URL.search(url):
        return {"ok": None, "status": status, "detail": "Could not verify: the site redirected to a sign-in page"}
    title = re.search(r"(?is)<title[^>]*>(.*?)</title>", body)
    text = _visible_text(body)
    for phrase in CLOSED_PHRASES:
        if phrase in text:
            return {"ok": False, "status": status, "detail": f"Dead link: the page says '{phrase}'"}
    if title and _WALL_TITLE.search(re.sub(r"\s+", " ", title.group(1))):
        return {"ok": None, "status": status, "detail": "Could not verify: the site showed a sign-in or security page"}
    return {"ok": True, "status": status, "detail": "Link works"}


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
    """BATCH-<day>; when that one is shipped BATCH-<day>-2, and so on. A draft keeps its id and is replaced."""
    base, n = f"BATCH-{ctx.today.isoformat()}", 1
    while True:
        bid = base if n == 1 else f"{base}-{n}"
        path = _batch_dir(ctx) / f"{bid}.json"
        if not path.exists() or _read_batch_file(path).get("status") != "shipped":
            return bid
        n += 1


def build_batch(jobs, ctx, batch_id=None, check=False):
    """Build (or rebuild) a draft batch and save it. Never touches the ledger. See docs/notes/D.md for the returned dict."""
    if isinstance(jobs, dict):
        jobs = jobs.get("jobs") or []
    with _LOCK:
        if batch_id is None:
            batch_id = _next_id(ctx)
        else:
            path = _batch_dir(ctx) / f"{valid_id(batch_id)}.json"
            if path.exists() and _read_batch_file(path).get("status") == "shipped":
                raise BatchShipped(f"{batch_id} has already been shipped and cannot be changed. Build without an id to start the next batch.")
        ledger = Ledger(_data(ctx) / schema.LEDGER_FILE)

        link = {"requested": bool(check), "ran": False, "reason": "", "checked": 0, "dead": [], "unverified": [], "results": {}}
        if check and not getattr(ctx, "live", False):
            link["reason"] = "Link check skipped: this was an offline run"
        elif not check:
            link["reason"] = "Link check not requested"
        dead_ids = set()
        while True:
            plan = _plan(jobs, ledger, ctx, dead_ids)
            if not (check and getattr(ctx, "live", False)):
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
            "totals": plan["totals"], "jobs": selected, "reserve": [j.get("id") for j in plan["reserve"]], "link_check": link,
        }
        schema.write_json(_batch_dir(ctx) / f"{batch_id}.json", batch)
        ctx.log(f"batch: {batch_id} draft with {len(selected)} of {batch['size']}" + ("" if batch["complete"] else f" - {batch['shortfall_reason']}"))
        return batch


def ship_batch(batch_id, ctx, allow_incomplete=False):
    """Mark a draft as shipped and write its openings to the ledger. Shipping a shipped batch again changes nothing."""
    with _LOCK:
        batch = load_batch(batch_id, ctx)
        if batch.get("status") == "shipped":
            return batch
        if not batch["jobs"]:
            raise BatchIncomplete(f"{batch_id} has no openings, so there is nothing to ship.")
        if not batch.get("complete") and not allow_incomplete:
            raise BatchIncomplete(f"{batch_id} is not complete ({batch.get('shortfall_reason') or 'reason not recorded'}). "
                                  "Ship it anyway only on purpose: allow_incomplete=True  (command line: --allow-incomplete).")
        ledger = Ledger(_data(ctx) / schema.LEDGER_FILE)
        clash = [j for j in batch["jobs"] if ledger.has(j.get("dedupe_key")) and ledger.openings[j["dedupe_key"]].get("batch_id") != batch_id]
        if clash:
            first = clash[0]
            raise BatchConflict(f"{batch_id} is out of date: {_plural(len(clash), 'opening')} in it already shipped in another batch "
                                f"(e.g. {_company_name(first)} - {first.get('title')} in {ledger.openings[first['dedupe_key']].get('batch_id')}). Rebuild the batch first.")
        when = schema.now_iso()
        for job in batch["jobs"]:
            ledger.add(batch_id, job, save=False, when=when)
        ledger.save()                       # ledger first: if we stop here, shipping again finishes the job without duplicates
        batch.update(status="shipped", shipped_at=when, shipped_incomplete=not batch.get("complete"))
        schema.write_json(_batch_dir(ctx) / f"{batch_id}.json", batch)
        ctx.log(f"batch: {batch_id} shipped, {len(batch['jobs'])} openings written to the ledger")
        return batch


# ------------------------------------------------------------------ command line
def _print_batch(batch, rules, out):
    from .export import to_rows
    state = "complete" if batch.get("complete") else "INCOMPLETE"
    out(f"{batch['batch_id']}  {batch.get('status')}  {batch.get('count', len(batch['jobs']))} of {batch.get('size', '?')}  {state}  sourcing day {batch.get('sourcing_day')}")
    if batch.get("shipped_at"):
        out(f"Shipped at {batch['shipped_at']}")
    if batch.get("shortfall_reason"):
        out(f"Shortfall: {batch['shortfall_reason']}")
    lc = batch.get("link_check") or {}
    if lc.get("ran"):
        out(f"Links: {lc.get('checked', 0)} checked, {len(lc.get('dead') or [])} dead and replaced, {len(lc.get('unverified') or [])} could not be verified")
    elif lc.get("reason"):
        out(lc["reason"])
    out("")
    out("Boards:")
    for key, r in (batch.get("board_report") or {}).items():
        out(f"  {r['label']:<22} {r['selected']:>2} selected   {r['why']}")
    rows = to_rows(batch, rules)
    if len(rows) > 1:
        want = [c for c in ("Posted date", "Company", "Role title", "Location", "CTC", "Source board", "Link") if c in rows[0]]
        idx = [rows[0].index(c) for c in want]
        widths = [min(34, max(len(str(r[i])) for r in rows)) for i in idx[:-1]]
        out("")
        for n, r in enumerate(rows):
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
    p = argparse.ArgumentParser(prog="python -m mesa.batch", description="Build, ship, show and export the daily batch.")
    sub = p.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build", help="build (or rebuild) today's draft batch from data/jobs.json")
    b.add_argument("--check-links", action="store_true", help="open every link once; dead links are replaced from the reserve")
    s = sub.add_parser("ship", help="mark a batch as shipped and record its openings in the ledger")
    s.add_argument("id")
    s.add_argument("--allow-incomplete", action="store_true")
    sub.add_parser("show", help="print a batch").add_argument("id")
    sub.add_parser("list", help="list all batches")
    e = sub.add_parser("export", help="write a batch as CSV, TSV or XLSX")
    e.add_argument("id")
    g = e.add_mutually_exclusive_group(required=True)
    g.add_argument("--csv", metavar="PATH")
    g.add_argument("--tsv", metavar="PATH")
    g.add_argument("--xlsx", metavar="PATH")
    sub.add_parser("rebuild-ledger", help="recovery: rewrite ledger.json from the shipped batch files")
    a = p.parse_args(argv)
    out = print
    ctx = Ctx(log=lambda m: print(m, file=sys.stderr))
    try:
        if a.cmd == "build":
            path = _data(ctx) / schema.JOBS_FILE
            published = schema.read_json(path)
            if not isinstance(published, dict) or not isinstance(published.get("jobs"), list):
                raise BatchError(f"No published jobs at {path}. Run the scrape first.")
            if published.get("today") and published["today"] != ctx.today.isoformat():
                out(f"Note: jobs.json was produced on {published['today']}; today is {ctx.today.isoformat()}. Ages are counted from today.")
            _print_batch(build_batch(published["jobs"], ctx, check=a.check_links), ctx.rules, out)
        elif a.cmd == "ship":
            batch = ship_batch(a.id, ctx, allow_incomplete=a.allow_incomplete)
            out(f"{batch['batch_id']} is shipped ({len(batch['jobs'])} openings, shipped at {batch['shipped_at']}).")
        elif a.cmd == "show":
            _print_batch(load_batch(a.id, ctx), ctx.rules, out)
        elif a.cmd == "list":
            batches = list_batches(ctx)
            if not batches:
                out("No batches yet.")
            for x in batches:
                out(f"{x['batch_id']:<22} {x.get('status', '?'):<8} {x.get('count', '?'):>2} of {x.get('size', '?'):<3} "
                    f"{'complete' if x.get('complete') else 'INCOMPLETE: ' + (x.get('shortfall_reason') or '')}")
        elif a.cmd == "export":
            batch = load_batch(a.id, ctx)
            if a.xlsx:
                export.to_xlsx(batch, a.xlsx, ctx.rules)
                target = a.xlsx
            else:
                target = a.csv or a.tsv
                text = export.to_csv(batch, ctx.rules) if a.csv else export.to_tsv(batch, ctx.rules)
                Path(target).parent.mkdir(parents=True, exist_ok=True)
                with open(target, "w", encoding="utf-8", newline="") as f:
                    f.write(text)
            out(f"Wrote {len(batch['jobs'])} rows to {target}")
        elif a.cmd == "rebuild-ledger":
            out(f"Ledger rewritten from the shipped batches: {rebuild_ledger(ctx)} openings.")
    except BatchError as err:
        print(f"Error: {err}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
