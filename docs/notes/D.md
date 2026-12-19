# Agent D notes: batches, ledger, link check, export

## Interface for Agent E (stable; code against this)

```python
from mesa import batch, export

batch.build_batch(jobs, ctx, batch_id=None, check=False) -> batch dict      # writes data/batches/<id>.json as a draft; never touches the ledger
batch.ship_batch(batch_id, ctx, allow_incomplete=False) -> batch dict       # status -> "shipped", writes openings to data/ledger.json
batch.list_batches(ctx) -> [summary dict, ...]                              # newest first
batch.load_batch(batch_id, ctx) -> batch dict
batch.check_links(jobs, ctx, delay=0.6, timeout=15) -> {job id: {"ok": True|False|None, "status": int|None, "detail": str}}
batch.Ledger(path=None)   # .openings (dict)  .has(key) -> bool  .add(batch_id, job, save=True) -> bool  .save()

export.to_rows(jobs, rules=None, safe=True) -> [header list] + [row list, ...]   # 14 columns, newest posted date first; safe=True adds the formula guard
export.to_csv(jobs, rules=None)  -> str   # starts with "\ufeff", CRLF line ends. Send as  text.encode("utf-8")  (NOT utf-8-sig: the BOM is already in the string)
export.to_tsv(jobs, rules=None)  -> str   # header + rows, "\n" between rows, no tabs/newlines inside values, no BOM: paste straight into Google Sheets
export.to_xlsx(jobs, path, rules=None) -> path                               # path may also be a binary file object (io.BytesIO)
export.xlsx_bytes(jobs, rules=None) -> bytes                                 # convenience for an HTTP download
```
`jobs` in every export function may be a list of job dicts **or a whole batch dict** (then `batch["jobs"]` is used and "Age on sourcing day" is
computed against `batch["sourcing_day"]`). So `export.to_csv(batch.load_batch(id, ctx))` is the normal call.
`jobs` in `build_batch` may be the list or the whole `jobs.json` dict (`{"jobs": [...]}`).

Errors (all subclasses of `batch.BatchError`; `str(e)` is a plain sentence that can be shown to the owner):

| Exception | Raised when | Suggested HTTP |
|---|---|---|
| `batch.InvalidBatchId` (also a `ValueError`) | id is not a plain `BATCH-...` name (path traversal, slashes, dots) | 400 |
| `batch.BatchNotFound` (also a `LookupError`) | no such batch file | 404 |
| `batch.BatchIncomplete` | `ship_batch` on an incomplete batch without `allow_incomplete=True` | 409 |
| `batch.BatchShipped` | `build_batch(..., batch_id=<an already shipped id>)`; shipped batches are immutable | 409 |
| `batch.BatchConflict` | `ship_batch` on a stale draft: one of its openings was shipped in another batch meanwhile (rebuild the draft) | 409 |
| `batch.LedgerError` | `ledger.json` is corrupt, or is missing although shipped batches exist | 500 |

Batch dict (also the content of `data/batches/<batch_id>.json`):
```
{
 "batch_id": "BATCH-2026-12-19",            # or "BATCH-2026-12-19-2" when the day's first batch is already shipped
 "created_at": "<UTC ISO>", "sourcing_day": "YYYY-MM-DD",
 "status": "draft" | "shipped", "shipped_at": null | "<UTC ISO>",
 "size": 20,                                 # rules.batch.size
 "count": 20,                                # len(jobs)
 "complete": true | false,                   # true only when count == size AND >= min_boards boards AND caps respected
 "shortfall_reason": "",                     # "" when complete, else one plain sentence with numbers
 "boards": {"linkedin": 6, ...},             # board mix of the selected jobs (board key -> count; only boards with >= 1)
 "availability": {"linkedin": 8, "iimjobs": 0, ...},   # every board in rules.boards -> unique qualified openings not yet shipped
 "board_report": {"linkedin": {"label": "LinkedIn", "qualified": 9, "already_shipped": 1, "available": 8, "selected": 6, "why": "plain sentence"}, ...},
 "limits": {"size": 20, "min_boards": 4, "max_per_board": 8, "max_per_company": 2},
 "totals": {"qualified": 46, "already_shipped": 0, "unusable": 0, "too_old": 0, "duplicates_collapsed": 0, "available": 46, "dead_links": 0},
 "jobs": [full job dict, ...],               # sorted by posted date, newest first
 "reserve": ["board:id", ...],               # next-best candidate ids, best first
 "link_check": {"requested": bool, "ran": bool, "reason": str, "checked": int, "dead": [{"id","company","title","url","status","detail"}], "unverified": [job id, ...], "results": {job id: {"ok","status","detail"}}}
}
```
`list_batches` summary = the same dict without `jobs`, `reserve`, `board_report`, `link_check`.

A shipped batch also carries `"shipped_incomplete": bool`.

Note for E: `to_rows(batch)` applies the spreadsheet formula guard (a leading `'` on text starting with `= + - @`). That is right for
files and for the TSV you copy to the clipboard. If you render the same rows as HTML, call `to_rows(batch, safe=False)` and rely on your
HTML escaping, otherwise a title like "- Growth Manager" is shown as "'- Growth Manager".

## What was built
- `mesa/batch.py`: `Ledger`, `build_batch`, `ship_batch`, `list_batches`, `load_batch`, `check_links`, `rebuild_ledger`, `valid_id`, the CLI.
- `mesa/export.py`: `to_rows`, `to_csv`, `to_tsv`, `to_xlsx`, `xlsx_bytes`, `guard`, `sort_newest_first`.
- `tests/test_batch.py`: 36 tests, stdlib unittest, offline (a stub `http.server` on 127.0.0.1 for the link check), every test in its own temp data folder.

Run:
```
PYTHONIOENCODING=utf-8 python -m unittest tests.test_batch -v
PYTHONIOENCODING=utf-8 python -m mesa.batch build [--check-links]
python -m mesa.batch ship BATCH-2026-12-19 [--allow-incomplete]
python -m mesa.batch show BATCH-2026-12-19
python -m mesa.batch list
python -m mesa.batch export BATCH-2026-12-19 --csv out.csv | --tsv out.tsv | --xlsx out.xlsx
python -m mesa.batch rebuild-ledger        # recovery only
```

## How selection works
1. Candidates: `verdict == "qualified"`, has a dedupe key, an http(s) link and a post date, not in the ledger, not older than
   `post_age.max_days` on the sourcing day.
2. One row per `dedupe_key`: fewer `unknown` checks, then the lower `boards[key].priority`.
3. Rank: fewer `unknown` checks, newer `posted_at`, exact date before relative (ties: board priority, id).
4. Pick: first the best job of each board until `min_boards` boards are in, then best-ranked first under `max_per_board` and
   `max_per_company`. A job is skipped only when a cap forbids it, or when taking it would make the final batch smaller than the caps
   allow (plain best-first can lose rows: with 1 per board / 1 per company, taking LinkedIn+A first blocks both Naukri+A and LinkedIn+B).
   The largest reachable size is computed exactly (a small max-flow), so "the cap is in the way" is only ever said when it is true.
5. `complete` = `count == size` and at least `min_boards` boards. Nothing is padded and no cap is relaxed. The relaxed selections used
   to word `shortfall_reason` are computed for diagnosis only and thrown away.

Example reasons (all from the tests):
- `14 of 20: only 14 qualified openings available`
- `6 of 20: only 6 qualified openings available (40 more already shipped in earlier batches)`
- `17 of 20: 31 qualified openings available, but only 3 boards returned qualified jobs (LinkedIn 22, Naukri 7, Wellfound 2) and a batch needs at least 4; and the limit of 8 per board holds back 3 (LinkedIn 22 available, 8 used)`
- `17 of 20: 31 qualified openings available, and the only thing preventing a full batch is the limit of 8 per board (LinkedIn 22 available, 8 used). The limit was kept, not broken, so the batch is 3 short`
- `10 of 20: 30 qualified openings available, but the limit of 2 per company holds back 10 (Big Co 0 6 openings, 2 used; ...)`
- `20 of 20: 30 qualified openings available, but only 3 boards returned qualified jobs (...) and a batch needs at least 4`  (20 rows, still not complete)

## Link check
`check_links` does one GET per distinct link with stdlib urllib, a browser User-Agent, a 15 s timeout and at least 0.5 s between
requests (the pause goes through the ctx's `sleep`, so tests do not wait). Only http/https links are opened.
- dead (`ok: False`): HTTP 404 / 410, or the visible page text (scripts and styles removed) contains one of `batch.CLOSED_PHRASES`.
- could not verify (`ok: None`): 401/403/429/5xx and any other status, timeouts, connection errors, a redirect to a sign-in address, a page titled "Sign in" / "Just a moment" and the like.
- `build_batch(check=True)`: checks the selected rows, drops the dead ones, re-selects from the remaining candidates (the reserve),
  checks the newcomers, and repeats until every row has been checked. Rows that could not be verified stay and get the note
  "Link not verified". With `ctx.live == False` nothing is requested and `link_check.reason` says so.

## Deviations from the contract / task text
- `check_links` returns `ok: None` for "could not verify" (the contract's sketch says `bool`); the task text asked for this.
- Extra, additive only: `rebuild-ledger` command, `xlsx_bytes`, `to_rows(..., safe=)`, exports accept a batch dict, extra batch keys
  (`size`, `count`, `availability`, `board_report`, `limits`, `totals`, `link_check`, `shipped_incomplete`).
- "A missing ledger fails loudly when batches already exist" is read as: when **shipped** batches exist. A draft never writes to the
  ledger, so a missing ledger next to drafts only is a normal first run.

## For the integrator
1. **Age cap at build time (my addition).** A job that was 7 days old when scraped is 8 days old if the batch is built the next day.
   `build_batch` therefore leaves out candidates older than `rules.post_age.max_days` on `ctx.today` and counts them in
   `totals.too_old` / the shortfall reason. If you would rather trust A's verdict alone, delete the four lines marked `too_old` in `_candidates`.
   Side effect: `tests/fixtures/data` is dated 2026-12-19; a server run on a later day against the fixtures shows fewer rows. Regenerate with `python tests/make_fixtures.py`.
2. **Qualified jobs without a dedupe key, an http(s) link or a post date are left out** (`totals.unusable`), because the spec wants a
   working link and a post date on every row and uniqueness cannot be promised without the key. A's age check should already fail a missing date.
3. **Not in rules.json, kept as module constants in `mesa/batch.py`** because they are operational, not sourcing rules: link timeout
   (15 s), pause between link requests (0.6 s), the closed-job phrases, the User-Agent. Say so if you want them under `rules.json > batch`.
4. The link check does not go through `ctx.pace` / `ctx.spend`: it is 20-odd plain GETs, about one every 0.6 s, at most 8 to one board.
   If you want it counted against the per-board budgets, wrap `_probe`.
5. `ship_batch` refuses a stale draft (`BatchConflict`) when one of its openings was shipped in another batch after the draft was built.
6. `ship_batch` writes the ledger first and the batch status second. If the process dies in between, the batch is still a draft and
   shipping it again finishes cleanly. Do not rebuild that draft in between: its openings are already in the ledger and would be skipped.
7. `ship_batch` refuses a batch with no rows even with `allow_incomplete=True`.
8. Export column filling is keyed by the 14 column names. If `rules.output_columns` gains a new name, `to_rows` raises a clear `KeyError` rather than writing an empty column.
9. Relative post dates: the cell is always a plain `YYYY-MM-DD`. If no note already mentions "relative"/"approximate" (A's `NOTE_RELATIVE` does), the export appends "Posted date is approximate (the board showed a relative date)".
10. "Age on sourcing day" is `batch.sourcing_day - posted_at` when a batch dict is exported, and `job["age_days"]` when a bare list is.

## Untested / known gaps
- The link check has only ever run against the local stub server. Real boards were not contacted (rule 6), so the closed-job phrases and
  the sign-in detection are unproven on LinkedIn, Naukri, Wellfound, Cutshort, YC, Greenhouse/Lever/Ashby. Expect LinkedIn to answer
  999/429 or an authwall for some links: those rows keep the "Link not verified" note, they are not dropped.
- Boards that answer 200 and silently redirect a closed job to a search or company page are reported as working. No general fix without per-board knowledge (B's adapters know these pages).
- JS-rendered job pages: the phrase check sees only the HTML the server sends.
- Pasting TSV into Google Sheets and opening the CSV/XLSX in Excel were not tried by hand; the files were only re-read with `csv` and `openpyxl`.
- Two processes building or shipping at the same moment (e.g. the scheduler and the dashboard server) are not locked against each other; inside one process a lock serialises build/ship. File writes are atomic, so the worst case is a lost draft rebuild, not a torn file.
- During development one test briefly sent a single GET to `https://example.com/t/4` (a mistake in a test helper, fixed; no board was contacted).

## Questions for other agents
- A: none. I use `job["dedupe_key"]` as given and take the company part before the first `|` for `max_per_company`.
- E: see the note about `safe=False` above. No other notes files existed when I finished, so there were no questions addressed to D.
