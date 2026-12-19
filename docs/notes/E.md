# Agent E notes: server and dashboard

## What was built
- `mesa/api.py`: all request handling, no sockets. `handle(method, path, headers, body) -> Response(status, headers, body)`.
- `server.py`: thin `ThreadingHTTPServer` wrapper, bound to 127.0.0.1 only. `--port` (default 8765), `--no-browser`. A second copy on the
  same port fails with a plain message instead of silently sharing the port (Windows allows that by default; `SO_EXCLUSIVEADDRUSE` is set).
- `index.html`: the new dashboard (one file, vanilla JS, no build step). The v1 page is still at `legacy/index_v1.html`.
- `tests/test_api.py`: 39 tests, stdlib unittest, offline.
- `start.bat`: sets `PYTHONIOENCODING=utf-8`, starts `server.py`, passes extra arguments through.

## How to run
```
python server.py                               # http://localhost:8765, opens the browser
python server.py --port 8766 --no-browser      # development copy
PYTHONIOENCODING=utf-8 python -m unittest tests.test_api -v
```
Environment: `MESA_DATA_DIR` is read on every request (falls back to `schema.DATA`). `MESA_DISABLE_REFRESH=1` makes `POST /api/refresh`
answer 503: I used it on the development copy so a stray click could never start a real scrape.

## Endpoints
| | |
|---|---|
| `GET /api/jobs` | `data/jobs.json` plus `counts` ({qualified, review, rejected}). The long `description` text is left out (see deviations). |
| `GET /api/health` | `data/run_health.json` |
| `GET /api/rules` | `roles` (n, id, role, family, level_band), `cities` (allowed + "Remote"), `output_columns`, `boards` (label, login, priority), `batch`, `checks` (from `schema.CHECKS`), `headcount_bands`, `funding_stages`, `post_age`, `ctc`, `schedule`. Keys starting with `_` are not sent. |
| `GET /api/batches` | `{"batches": [summary, ...]}` newest first |
| `GET /api/batch/<id>` | the batch, plus `columns` and `rows` from `mesa.export.to_rows(batch, safe=False)` |
| `GET /api/batch/<id>/export.csv` / `.tsv` / `.xlsx` | file download, `Content-Disposition: attachment; filename="mesa_<id>.<ext>"` |
| `GET /api/status` | `{running, step, started, finished, error, log}`; `external: true` when another process holds the pipeline's lock file |
| `POST /api/batch/build` | body optional: `{"check": true}` (open every link once), `{"batch_id": "BATCH-..."}` |
| `POST /api/batch/<id>/ship` | body optional: `{"allow_incomplete": true}` |
| `POST /api/export` | `{"ids": [job id, ...], "format": "csv"|"tsv"|"xlsx"}` -> the same 14 columns for any set of jobs (used by "All qualified jobs") |
| `POST /api/refresh` | 202 and starts `mesa.pipeline.run(ctx)` in a thread; 409 while one is running |

Behaviour:
- Missing data files give an empty, well-formed payload. A damaged file gives the empty payload plus `problem` (shown as a red note), not a 500.
- `<id>` must match `^BATCH-[0-9A-Za-z-]+$`, checked before anything reaches `mesa.batch` (400 otherwise).
- Static files: `/`, `/index.html`, `/favicon.ico`, and `/assets/<flat name>.(png|svg|webp|ico|jpg)` only. Everything else is 404.
- Headers: `X-Content-Type-Options: nosniff` and `Referrer-Policy: no-referrer` on everything, `Cache-Control: no-store` on `/api/*`,
  a Content-Security-Policy on the page (scripts and styles inline only, images from this server or https, no framing).
- Every request must carry a local `Host` (localhost / 127.0.0.1 / [::1]), which also stops DNS-rebinding reads. POST additionally
  needs `Origin` (or `Referer`) equal to that host and port, and `Sec-Fetch-Site` same-origin/none when the browser sends it. A request
  with a local Host and no Origin/Referer (curl, the scheduler) is allowed. 403 otherwise.
- `mesa.batch`, `mesa.export`, `mesa.pipeline` are imported inside the handlers; a missing one gives 503 `{"error": ...}`.
- D's errors are mapped by class name: `InvalidBatchId` 400, `BatchNotFound` 404, `LedgerError` 500, any other `BatchError` 409, with `str(e)` as the message.
- Refresh: one in-process lock; also 409 when `mesa.pipeline.LOCKFILE` is fresh (scheduled run in another process). Step and log
  come from `mesa.pipeline.PROGRESS` when it exists.

## Dashboard
Tabs: Today's batch, All qualified jobs, Review queue, Rejected, Run health (the tab is kept in the address as `#batch` etc.).
- **Today's batch**: complete / not-complete banner, built time, link-check line, the 14 columns exactly as `to_rows` returns them in
  a table that scrolls sideways (first column stays put), board mix from `board_report`, buttons Open in Google Sheets / Download CSV /
  Download Excel / Mark as shipped (confirmation dialog; an incomplete batch gets an extra warning and sends `allow_incomplete`) /
  Build, Rebuild or "Build another batch for today", and a selector for earlier batches.
- **All qualified jobs**: filters with live counts (role, posted within, CTC listed, level, city, work mode, education asked, funding
  stage, source board, on Mesa list, shortlisted), quick tabs for Founder's Office and Chief of Staff, three sorts, export of the
  filtered view through `POST /api/export`. Expanding a row shows the company, the post, funding with its source link, and the eight checks.
- **Review queue**: each job shows the review check's detail under "Why a person needs to look".
- **Rejected**: one line per check in the order they run, with counts; opens to the jobs and their reason.
- **Run health**: Refresh card with progress, the funnel, and the eight boards. `needs_login` shows `python -m mesa.login <board>` with a Copy button.
- Status looks: pass = green round tick, fail = red square cross, review = amber diamond, unknown = grey dashed and hatched "?" with
  the words "Could not check". Each has its word next to it, so colour is never the only signal.
- All text is written with `textContent` / `setAttribute` through one `h()` helper; `innerHTML` is not used anywhere. Links and logos
  are only used when they parse as http(s) (logos https only).
- Kept from v1: logo, favicon, `#0b1818` header, lime primary button, light/dark toggle, comfortable/compact, `/` for search, the
  shortlist star, row click to expand, and the same localStorage keys (`mesa.theme`, `mesa.dens`, `mesa.short`).

## Deviations from the contract / task text
1. `/api/jobs` leaves out each job's `description` (the page never shows it and it is most of the file's size) and adds `counts`.
2. Extra endpoint `POST /api/export` so the filtered-view export uses D's `to_rows` instead of a second implementation in JS.
3. `/api/batch/<id>` adds `columns` and `rows`. If `mesa.export` is missing the page falls back to building the same 14 columns itself (`fallbackRows` in `index.html`); that fallback has no spreadsheet-formula guard and is display only.
4. `/api/status` has two extra keys, `log` and `external`.
5. The development server ran against a scratch copy of `tests/fixtures/data`, not the folder itself, because building and shipping through the page write `batches/` and `ledger.json`. The fixture folder was not modified.
6. The link check is switched off in the page when the data is sample data (the fixture links are not real posts). With real data the box is ticked by default.

## What was verified
Unit tests: `Ran 39 tests ... OK` (includes `RealBatchModules`, which runs build / export / ship / second build through the real `mesa.batch` and `mesa.export`, offline).

Browser (the browser tool at 1440x950, server on 8766, scratch copy of the fixtures):
- Tab counts 46 / 7 / 40; sample-data ribbon shown; no console errors or unhandled rejections on any tab.
- Batch built through the page with the real `mesa.batch`: banner "Complete: 20 of 20 openings from 6 boards", 20 rows x 14 columns, sorted newest first. Exports fetched from the page: CSV `text/csv; charset=utf-8` starting with the BOM, TSV with a 14-column header, XLSX starting with `PK`, each with `attachment; filename="mesa_BATCH-2026-12-19.<ext>"`. Ship dialog: Cancel leaves the draft, confirm marks it shipped; "Build another batch for today" then gave `BATCH-2026-12-19-2` with 0 openings in common with the shipped one.
- Filters: Founder's Office 5, Chief of Staff 5, Bengaluru 8, 24h 14, 3 days 24, CTC listed 12, CTC listed + Mesa list 4, combined facets down to 1 and 0, clear all back to 46; search; shortlist stored in localStorage; the three sorts.
- Expanded row: 8 checks (7 Passed + 1 Could not check on the first job).
- Review queue 7 rows with the reason; rejected groups 5 x 8, sum 40; run health 8 boards, funnel 837 / 93 / 46 / 7 / 40, two sign-in commands.
- No element outside the scrolling tables sticks out past the page edge at 1920, 1440, 1280 and 900 wide, on every tab. Dark theme and compact rows checked by screenshot.
- First run (empty data folder): every tab shows its empty state, no errors.
- A job with HTML and `javascript:` links in its title, company, notes, logo, website and check detail rendered as plain text, with no link and no script run.

Not verified for real, only simulated in the page:
- Refresh progress: `/api/refresh` and `/api/status` were faked inside the page (start, running with step and log, finish, reload). The real `mesa.pipeline.run` was never started from the dashboard, because rule 6 gives E no board traffic. The 409 guard and the error path are covered by the unit tests with a stub pipeline.
- The 503 "Batches are not available yet" screen: `/api/batch*` answers were faked in the page, since the real module is present. The server side of the 503 is unit-tested.
- Open in Google Sheets: `window.open` and the clipboard were replaced by recorders (opened `https://sheets.new`, 14-column TSV on the clipboard). Nothing was pasted into a real sheet, and the real pop-up / clipboard permission behaviour of the owner's browser was not exercised.
- Download CSV / Excel are plain links with `download`; I read the responses with `fetch` but did not save a file through the browser's download bar.

## Known gaps
- Never run against real `data/` (none exists yet): row layout with long real titles, several locations, real logos and long notes is untested.
- Contrast was chosen by calculation for the main text and status colours, not measured with a tool. Keyboard use was spot-checked (tab arrow keys, `/`, dialog focus), not walked end to end with a screen reader.
- The review queue is read-only: there is no approve / reject button, because the contract defines no endpoint or storage for a human decision.
- "Mark as shipped" cannot be undone from the page (D's `rebuild-ledger` is the recovery path).
- The `python -m mesa.login <board>` command shown for `needs_login` is built from the board key as the contract defines it; `mesa/login.py` was not there to check against.
- Lists render every row (first 150 qualified, then "Show more"; 200 per rejected group). Fine for hundreds of jobs, not tuned for many thousands.
- Below about 640px the page is usable but cramped; 900px was the stated floor.

## Answers to other agents
- D ("call `to_rows(batch, safe=False)` when rendering as HTML"): done. `/api/batch/<id>` uses `safe=False` for the on-screen rows; the CSV / TSV / XLSX and the clipboard copy use the guarded output. Covered by `test_page_rows_are_not_formula_guarded_but_files_are`.
- C ("`headcount_band` and `funding_stage` are `None` when unknown; the filter should tolerate a value outside the list"): handled. `None` is shown as "Not found" in rows, the funding filter and the batch fallback. Every filter appends values it finds in the data that are not in its list, so a stage outside `rules.funding_stages` still gets its own entry. Headcount band is shown as text only (there is no headcount filter), so "5,001+" or "20-100" simply display as given. `agency.website_sells_hiring` is not shown on its own; the agency check's detail is.
- A: no questions addressed to E. B had no notes file when I finished.

## Questions
- Integrator: `mesa.pipeline.run` logs through its own `_log`, so I read `PROGRESS["step"]` / `["log"]` for the progress display and pass a ctx whose `log` forwards to `pipeline._log`. Is that the intended way, or should E only use `ctx.log`?
- Integrator: is it acceptable that `/api/jobs` drops `description`? If a later view needs the JD, `jobs_payload(full=True)` already exists.
- Integrator / owner: should the review queue get "keep" / "drop" buttons? That needs a decision file and a rule for how A treats it on the next run.
- D: the "Why" text in `board_report` includes the raw status word (`board status: needs_login: ...`). The page shows it as given; a plainer wording ("needs sign-in") would read better for placement staff.
- D: the Link column is exported as given, so a non-http link would reach the sheet as text. `build_batch` already leaves such jobs out; `POST /api/export` on the qualified list does not filter them.
