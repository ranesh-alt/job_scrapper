"""Tests for mesa/api.py (the dashboard's request handling) and a small smoke test of server.py.

Run:  PYTHONIOENCODING=utf-8 python -m unittest tests.test_api -v

The handlers are called directly, with a temporary MESA_DATA_DIR seeded from tests/fixtures/data (post dates are moved so that the
sample data is always "from today", whatever day the fixtures were generated).  mesa.batch, mesa.export and mesa.pipeline are replaced
by small stubs so these tests do not depend on other agents' modules and never touch the network; RealBatchModules at the bottom runs
the same flows against the real modules when they are present.
"""
import contextlib, importlib, importlib.util, io, json, os, shutil, socket, sys, tempfile, threading, time, types, unittest
from datetime import date, datetime, timedelta, timezone
from http.client import HTTPConnection
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from mesa import api, schema

FIXTURES = ROOT / "tests" / "fixtures" / "data"
LOCAL = {"Host": "localhost:8766"}
SAME = {"Host": "localhost:8766", "Origin": "http://localhost:8766"}
STUBBED = ("mesa.batch", "mesa.export", "mesa.pipeline")
_MISSING = object()
TECHNICAL = ("Traceback", "Error", "Exception", ".json", ".py", "python ", "C:\\", "mesa.", "BATCH-")      # none of these may reach the page


def iso_ago(hours):
    return (datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat(timespec="seconds")


# ---------------------------------------------------------------- stubs
def stub_export():
    m = types.ModuleType("mesa.export")
    cols = schema.load_rules()["output_columns"]

    def to_rows(jobs, rules=None, safe=True):
        day = date.fromisoformat(jobs["sourcing_day"]) if isinstance(jobs, dict) and jobs.get("sourcing_day") else None
        jobs = jobs["jobs"] if isinstance(jobs, dict) else jobs      # a whole batch is accepted too, as in the real module
        guard = lambda v: "'" + v if safe and isinstance(v, str) and v[:1] in "=+-@" and v else v      # spreadsheet formula guard, as in the real module
        age = lambda j: (day - date.fromisoformat(j["posted_at"])).days if day and j.get("posted_at") else j.get("age_days")
        rows = [[j["company"], j["title"], j.get("role"), j.get("level"), ", ".join(j.get("locations") or []), j.get("posted_at"), age(j),
                 (j.get("ctc") or {}).get("display"), (j.get("education") or {}).get("label"), "Not found", "Not found", j["source"], j["url"],
                 "; ".join(j.get("notes") or [])] for j in sorted(jobs, key=lambda j: j.get("posted_at") or "", reverse=True)]
        return [list(cols)] + [[guard(v) for v in r] for r in rows]
    m.to_rows = to_rows
    m.to_csv = lambda jobs: "\ufeff" + "\r\n".join(",".join('"%s"' % str(v).replace('"', '""') for v in r) for r in to_rows(jobs)) + "\r\n"
    m.to_tsv = lambda jobs: "\n".join("\t".join(str(v) for v in r) for r in to_rows(jobs))
    m.to_xlsx = lambda jobs, path: Path(path).write_bytes(b"PK\x03\x04 stub workbook")
    return m


def stub_batch():
    """Same names, arguments and errors as mesa/batch.py (docs/notes/D.md), with the simplest possible behaviour."""
    m = types.ModuleType("mesa.batch")
    folder = lambda ctx: Path(ctx.data) / schema.BATCH_DIR

    class BatchError(Exception): pass
    class BatchNotFound(BatchError, LookupError): pass
    class BatchShipped(BatchError): pass
    class BatchIncomplete(BatchError): pass
    class BatchConflict(BatchError): pass
    class LedgerError(BatchError): pass
    m.BatchError, m.BatchNotFound, m.BatchShipped, m.BatchIncomplete, m.BatchConflict, m.LedgerError = BatchError, BatchNotFound, BatchShipped, BatchIncomplete, BatchConflict, LedgerError
    m.seen, m.kw = [], []

    def save(ctx, b):
        b["count"] = len(b["jobs"])
        schema.write_json(folder(ctx) / f"{b['batch_id']}.json", b)
        return b

    def build_batch(jobs, ctx, batch_id=None, check=False, replace=False):
        m.seen.append(("build", check)); m.kw.append({"replace": replace})
        batch_id = batch_id or f"BATCH-{ctx.today.isoformat()}"
        size = ctx.rules["batch"]["size"]
        qualified = [j for j in jobs if j.get("verdict") == "qualified"]
        picked = qualified[:size]
        boards = {}
        for j in picked:
            boards[j["source"]] = boards.get(j["source"], 0) + 1
        return save(ctx, {"batch_id": batch_id, "created_at": schema.now_iso(), "sourcing_day": ctx.today.isoformat(), "status": "draft", "shipped_at": None,
                          "size": size, "complete": len(picked) == size, "shortfall_reason": "" if len(picked) == size else f"{len(picked)} of 20: not enough qualified jobs",
                          "boards": boards, "jobs": picked, "reserve": [j["id"] for j in qualified[size:]]})

    def load_batch(batch_id, ctx):
        b = schema.read_json(folder(ctx) / f"{batch_id}.json", None)
        if b is None:
            raise BatchNotFound(f"There is no batch called {batch_id}.")
        return b

    def ship_batch(batch_id, ctx, allow_incomplete=False, expected_ids=None):
        m.seen.append(("ship", allow_incomplete)); m.kw.append({"expected_ids": expected_ids})
        b = load_batch(batch_id, ctx)
        if b["status"] == "shipped":
            raise BatchShipped(f"{batch_id} was already shipped.")
        if expected_ids is not None and sorted(expected_ids) != sorted(j["id"] for j in b["jobs"]):
            raise BatchConflict("The batch changed since it was opened.")
        if not b["complete"] and not allow_incomplete:
            raise BatchIncomplete(f"{batch_id} has {len(b['jobs'])} of 20 openings.")
        b.update(status="shipped", shipped_at=schema.now_iso())
        led = schema.read_json(Path(ctx.data) / schema.LEDGER_FILE, None) or {"openings": {}}
        for j in b["jobs"]:
            led["openings"].setdefault(j["dedupe_key"], {"batch_id": batch_id, "first_shipped": b["shipped_at"]})
        schema.write_json(Path(ctx.data) / schema.LEDGER_FILE, led)
        return save(ctx, b)

    def unship_batch(batch_id, ctx):
        m.seen.append(("unship", batch_id))
        b = load_batch(batch_id, ctx)
        led = schema.read_json(Path(ctx.data) / schema.LEDGER_FILE, None) or {"openings": {}}
        led["openings"] = {k: v for k, v in led["openings"].items() if v.get("batch_id") != batch_id}
        schema.write_json(Path(ctx.data) / schema.LEDGER_FILE, led)
        b.update(status="draft", shipped_at=None)
        return save(ctx, b)

    def replace_row(batch_id, job_id, ctx, reason=""):
        m.seen.append(("replace", job_id, reason))
        b = load_batch(batch_id, ctx)
        b["jobs"] = [j for j in b["jobs"] if j["id"] != job_id]
        b["complete"] = False
        return save(ctx, b)

    def rebuild_ledger(ctx):
        m.seen.append(("rebuild_ledger",))
        return 20

    def list_batches(ctx):
        return [schema.read_json(p) for p in sorted(folder(ctx).glob("BATCH-*.json"))] if folder(ctx).exists() else []
    m.build_batch, m.load_batch, m.ship_batch, m.list_batches = build_batch, load_batch, ship_batch, list_batches
    m.unship_batch, m.replace_row, m.rebuild_ledger = unship_batch, replace_row, rebuild_ledger
    return m


def stub_pipeline():
    m = types.ModuleType("mesa.pipeline")
    m.gate, m.entered, m.calls, m.fail = threading.Event(), threading.Event(), [], None

    def run(ctx=None, **kw):
        m.calls.append(ctx)
        ctx.log("Reading job boards ...")
        m.entered.set()
        assert m.gate.wait(10), "test never released the stub pipeline"
        if m.fail:
            raise m.fail
    m.run = run
    return m


class ApiCase(unittest.TestCase):
    seed = True

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="mesa_api_"))
        self.today = schema.today_ist()
        if self.seed:
            for f in FIXTURES.glob("*.json"):
                shutil.copy(f, self.tmp / f.name)
            self.make_fixture_current()
        self._env, self._data = os.environ.get("MESA_DATA_DIR"), schema.DATA
        os.environ["MESA_DATA_DIR"] = str(self.tmp)
        schema.DATA = self.tmp
        os.environ.pop("MESA_DISABLE_REFRESH", None)
        self._mods = {n: sys.modules.get(n, _MISSING) for n in STUBBED}
        self.batch, self.export, self.pipeline = stub_batch(), stub_export(), stub_pipeline()
        sys.modules.update({"mesa.batch": self.batch, "mesa.export": self.export, "mesa.pipeline": self.pipeline})
        api.STATUS.update(running=False, step="", started=None, finished=None, error=None)

    def tearDown(self):
        self.pipeline.gate.set()
        self.wait_idle()
        for n, m in self._mods.items():
            if m is _MISSING:
                sys.modules.pop(n, None)
            else:
                sys.modules[n] = m
        schema.DATA = self._data
        if self._env is None:
            os.environ.pop("MESA_DATA_DIR", None)
        else:
            os.environ["MESA_DATA_DIR"] = self._env
        shutil.rmtree(self.tmp, ignore_errors=True)

    # helpers
    def make_fixture_current(self):
        """Move every post date by the days since the fixtures were generated and stamp the run as just finished."""
        d = schema.read_json(self.tmp / schema.JOBS_FILE)
        shift = self.today - date.fromisoformat(d["today"])
        for j in d["jobs"]:
            if j.get("posted_at"):
                j["posted_at"] = (date.fromisoformat(j["posted_at"]) + shift).isoformat()
        d["today"] = self.today.isoformat()
        schema.write_json(self.tmp / schema.JOBS_FILE, d)
        h = schema.read_json(self.tmp / schema.HEALTH_FILE)
        h.update(started_at=iso_ago(1), finished_at=iso_ago(0.5))
        schema.write_json(self.tmp / schema.HEALTH_FILE, h)

    def edit(self, name, fn):
        d = schema.read_json(self.tmp / name)
        fn(d)
        schema.write_json(self.tmp / name, d)

    def get(self, path, headers=LOCAL):
        return api.handle("GET", path, headers)

    def post(self, path, payload=None, headers=SAME):
        return api.handle("POST", path, headers, b"" if payload is None else json.dumps(payload).encode("utf-8"))

    def jobs(self, verdict=None):
        js = self.get("/api/jobs").json()["jobs"]
        return [j for j in js if verdict is None or j["verdict"] == verdict]

    def missing(self, name):
        sys.modules[name] = None      # makes "import <name>" raise ImportError, exactly like a module that is not there

    def quiet(self):
        return contextlib.redirect_stderr(io.StringIO())      # the server logs failures to its window; keep the test output readable

    def wait_idle(self):
        for _ in range(200):
            if not api.STATUS["running"]:
                return
            time.sleep(0.02)
        self.fail("refresh thread did not finish")

    def assertApiHeaders(self, r):
        self.assertEqual(r.headers.get("Cache-Control"), "no-store")
        self.assertEqual(r.headers.get("X-Content-Type-Options"), "nosniff")

    def assertPlain(self, text, where=""):
        for bad in TECHNICAL:
            self.assertNotIn(bad, text, f"{where}: technical text reached the page")


# ---------------------------------------------------------------- GET shapes
class GetEndpoints(ApiCase):
    def test_jobs(self):
        r = self.get("/api/jobs")
        self.assertEqual(r.status, 200); self.assertApiHeaders(r)
        self.assertTrue(r.headers["Content-Type"].startswith("application/json"))
        d = r.json()
        self.assertEqual(len(d["jobs"]), 93)
        self.assertEqual({k: d["counts"][k] for k in ("qualified", "review", "rejected")}, {"qualified": 46, "review": 7, "rejected": 40})
        self.assertEqual((d["counts"]["over_age"], d["counts"]["sent"], d["counts"]["usable"]), (0, 0, 46))
        self.assertIs(d["fixture"], True)
        self.assertTrue(d["generated_at"]); self.assertTrue(d["today"])
        self.assertEqual((d["server_today"], d["max_age_days"], d["decisions"]), (self.today.isoformat(), 7, {}))
        j = d["jobs"][0]
        for k in ("id", "title", "company", "url", "role", "level", "locations", "work_mode", "posted_at", "age_days", "ctc", "education", "company_profile", "checks", "verdict", "notes", "source", "over_age"):
            self.assertIn(k, j)
        self.assertEqual([c["id"] for c in j["checks"]], schema.CHECK_IDS)
        self.assertNotIn("description", j, "the long description text is not sent to the page")

    def test_jobs_query_string_is_ignored(self):
        self.assertEqual(len(self.get("/api/jobs?x=1").json()["jobs"]), 93)

    def test_health(self):
        r = self.get("/api/health")
        self.assertEqual(r.status, 200); self.assertApiHeaders(r)
        d = r.json()
        self.assertEqual(set(d["boards"]), set(schema.load_rules()["boards"]))
        self.assertEqual(len(d["boards"]), len(schema.load_rules()["boards"]))
        for b in d["boards"].values():
            self.assertIn(b["status"], ("ok", "partial", "blocked", "needs_login", "error"))
            self.assertLessEqual({"searches", "pages", "cards", "logged_in"}, set(b["stats"]))
        f = d["funnel"]
        self.assertEqual((f["qualified"], f["review"], f["rejected"]), (46, 7, 40))
        self.assertEqual(sum(f["rejected_by_check"].values()), 40)
        self.assertTrue(d["finished_at"]); self.assertEqual(d["errors"], [])
        self.assertEqual((d["stale"], d["unfinished"]), (False, False))

    def test_rules(self):
        r = self.get("/api/rules")
        self.assertEqual(r.status, 200); self.assertApiHeaders(r)
        d, rules = r.json(), schema.load_rules()
        self.assertEqual(len(d["roles"]), 10)
        self.assertEqual([x["n"] for x in d["roles"]], list(range(1, 11)))
        for x in d["roles"]:
            self.assertTrue(x["id"] and x["role"] and x["family"])
        names = [x["role"] for x in d["roles"]]
        self.assertIn("Founder's Office", names); self.assertIn("Chief of Staff", names)
        self.assertEqual(d["cities"], ["Bengaluru", "Mumbai", "Delhi NCR", "Hyderabad", "Pune", "Chennai", "Remote"])
        self.assertIn("Chennai", d["cities"]); self.assertNotIn("Kolkata", d["cities"])
        self.assertEqual(d["output_columns"], rules["output_columns"]); self.assertEqual(len(d["output_columns"]), 14)
        self.assertEqual(set(d["boards"]), set(rules["boards"]))
        self.assertEqual(d["boards"]["ycombinator"]["label"], "Y Combinator")
        self.assertEqual((d["batch"]["size"], d["batch"]["min_boards"]), (rules["batch"]["size"], rules["batch"]["min_boards"]))
        self.assertEqual([c["id"] for c in d["checks"]], schema.CHECK_IDS, "the eight checks, in schema.CHECKS order")
        self.assertFalse(any(k.startswith("_") for k in d["batch"]), "notes meant for developers are not sent to the page")

    def test_check_labels_are_in_staff_words(self):
        checks = self.get("/api/rules").json()["checks"]
        text = " ".join(c["label"] + " " + c["short"] for c in checks)
        for word in ("JD", "keyword", "exclude", "cap"):
            self.assertNotIn(word, text)
        self.assertIn("job description", text)
        self.assertIn("7 days", text); self.assertIn("20 LPA", text); self.assertIn("1,000", text)      # numbers come from rules.json

    def test_status(self):
        r = self.get("/api/status")
        self.assertEqual(r.status, 200); self.assertApiHeaders(r)
        d = r.json()
        self.assertLessEqual({"running", "step", "started", "finished", "error"}, set(d))
        self.assertIs(d["running"], False)

    def test_batches_and_batch(self):
        self.assertEqual(self.get("/api/batches").json()["batches"], [])
        built = self.post("/api/batch/build")
        self.assertEqual(built.status, 200, built.body)
        bid = built.json()["batch_id"]
        r = self.get("/api/batches")
        self.assertEqual(r.status, 200); self.assertApiHeaders(r)
        self.assertEqual(r.json()["server_today"], self.today.isoformat())
        (s,) = r.json()["batches"]
        self.assertEqual((s["batch_id"], s["status"], s["count"]), (bid, "draft", 20))
        self.assertNotIn("jobs", s, "the list is a summary")
        r = self.get(f"/api/batch/{bid}")
        self.assertEqual(r.status, 200); self.assertApiHeaders(r)
        b = r.json()
        for k in ("batch_id", "created_at", "status", "complete", "shortfall_reason", "boards", "jobs", "is_today", "can", "unconfirmed", "row_meta"):
            self.assertIn(k, b)
        self.assertEqual(len(b["jobs"]), 20)
        self.assertEqual(b["columns"], schema.load_rules()["output_columns"])
        self.assertEqual(len(b["rows"]), 20)
        self.assertTrue(all(len(row) == 14 for row in b["rows"]))
        self.assertIs(b["is_today"], True)

    def test_index_and_assets(self):
        r = self.get("/")
        self.assertEqual(r.status, 200)
        self.assertTrue(r.headers["Content-Type"].startswith("text/html"))
        self.assertEqual(r.headers.get("X-Content-Type-Options"), "nosniff")
        self.assertIn("Content-Security-Policy", r.headers)
        self.assertEqual(self.get("/index.html").body, r.body)
        for name in ("mesa-logo.png", "mesa-favicon.png"):
            a = self.get(f"/assets/{name}")
            self.assertEqual((a.status, a.headers["Content-Type"]), (200, "image/png"))
            self.assertEqual(a.headers.get("X-Content-Type-Options"), "nosniff")
            self.assertEqual(a.body, (ROOT / "assets" / name).read_bytes())

    def test_page_text_has_no_builders_words(self):
        """Plain-language review: the page itself must not carry a command, a data file name or the old 'shipped' wording."""
        page = (ROOT / "index.html").read_text(encoding="utf-8")
        for bad in ("python -m", "mesa.login", "Command Prompt", "ledger.json", "jobs.json", "rebuild-ledger", "innerHTML", "Shipped", "shipped\"", "Mark as shipped", " JD "):
            self.assertNotIn(bad, page, bad)
        self.assertIn("Ask the administrator to sign this board in", page)
        self.assertIn("Mark as sent", page)

    def test_unknown_paths_and_methods(self):
        for p in ("/api/nope", "/api", "/api/jobs/extra", "/nothing"):
            self.assertEqual(self.get(p).status, 404, p)
        r = api.handle("PUT", "/api/jobs", LOCAL)
        self.assertEqual(r.status, 405); self.assertIn("error", r.json())
        self.assertEqual(self.post("/api/jobs").status, 404)
        self.assertApiHeaders(self.get("/api/nope"))


# ---------------------------------------------------------------- first run
class FirstRun(ApiCase):
    seed = False

    def test_empty_payloads_not_errors(self):
        r = self.get("/api/jobs")
        self.assertEqual(r.status, 200)
        d = r.json()
        self.assertEqual((d["jobs"], d["generated_at"]), ([], None))
        self.assertEqual({k: d["counts"][k] for k in ("qualified", "review", "rejected")}, {"qualified": 0, "review": 0, "rejected": 0})
        self.assertNotIn("fixture", d); self.assertNotIn("problem", d)
        r = self.get("/api/health")
        self.assertEqual(r.status, 200)
        h = r.json()
        self.assertEqual({k: h[k] for k in ("started_at", "finished_at", "boards", "funnel", "errors")}, {"started_at": None, "finished_at": None, "boards": {}, "funnel": {}, "errors": []})
        self.assertEqual((h["stale"], h["unfinished"], h["hours_since_finish"]), (False, False, None))
        self.assertEqual(self.get("/api/batches").json()["batches"], [])
        self.assertEqual(self.get("/api/rules").status, 200)
        self.assertEqual(self.get("/api/status").status, 200)
        self.assertEqual(self.get("/").status, 200)

    def test_build_on_first_run_gives_an_honest_shortfall(self):
        r = self.post("/api/batch/build")
        self.assertEqual(r.status, 200)
        b = r.json()
        self.assertEqual(b["jobs"], []); self.assertIs(b["complete"], False); self.assertTrue(b["shortfall_reason"])
        self.assertFalse(b["can"]["ship"], "an empty batch offers nothing to send")
        r = self.post(f"/api/batch/{b['batch_id']}/ship")
        self.assertEqual(r.status, 409, "an incomplete batch is not sent unless the user says so"); self.assertIn("0 of 20", r.json()["error"])
        self.assertEqual(r.json()["code"], "incomplete"); self.assertPlain(r.json()["error"])
        self.assertEqual(self.post(f"/api/batch/{b['batch_id']}/ship", {"allow_incomplete": True}).json()["status"], "shipped")
        self.assertEqual(self.batch.seen, [("build", False), ("ship", False), ("ship", True)])

    def test_damaged_file_is_reported_not_a_500(self):
        (self.tmp / schema.JOBS_FILE).write_text("{ not json", encoding="utf-8")
        (self.tmp / schema.HEALTH_FILE).write_text("[1, 2]", encoding="utf-8")
        with self.quiet():
            r = self.get("/api/jobs")
        self.assertEqual(r.status, 200)
        self.assertEqual(r.json()["jobs"], []); self.assertIn("could not be read", r.json()["problem"])
        self.assertPlain(r.json()["problem"], "jobs problem")
        r = self.get("/api/health")
        self.assertEqual(r.status, 200); self.assertEqual(r.json()["boards"], {})

    def test_build_is_refused_when_the_jobs_file_is_damaged(self):
        """R3 B6: Build must say the real cause and must not overwrite today's draft with an empty one."""
        (self.tmp / schema.JOBS_FILE).write_text("{broken", encoding="utf-8")
        with self.quiet():
            r = self.post("/api/batch/build")
        self.assertEqual((r.status, r.json()["code"]), (409, "jobs_unreadable"))
        self.assertIn("damaged", r.json()["error"]); self.assertPlain(r.json()["error"])
        self.assertEqual(self.batch.seen, []); self.assertFalse((self.tmp / schema.BATCH_DIR).exists())


# ---------------------------------------------------------------- ids and traversal
class Validation(ApiCase):
    BAD_IDS = ["../../ledger", "..%2F..%2Fledger", "BATCH-1/../../ledger", "batch-2026-12-19", "BATCH-", "BATCH-2026.12.19", "BATCH-1%00", "BATCH-1 ",
               "ledger.json", "BATCH-..", "BATCH-1\\..\\x", "BATCH-1/export.csv/x", "C:", ""]

    def test_bad_batch_ids_are_refused(self):
        self.post("/api/batch/build")
        for bad in self.BAD_IDS:
            for path in (f"/api/batch/{bad}", f"/api/batch/{bad}/export.csv"):
                r = self.get(path)
                self.assertIn(r.status, (400, 404), path); self.assertIn("error", r.json(), path)
                self.assertNotIn("openings", r.body.decode(), path)
            for action in ("ship", "unship", "replace"):
                self.assertIn(self.post(f"/api/batch/{bad}/{action}", {"job_id": "x"}).status, (400, 404), (bad, action))
        self.assertEqual(self.get("/api/batch/..%2F..%2Fledger").status, 400)
        self.assertEqual(self.get("/api/batch/nope").status, 400)

    def test_bad_ids_never_reach_the_batch_module(self):
        seen = []
        for name in ("load_batch", "ship_batch", "unship_batch", "replace_row"):
            setattr(self.batch, name, lambda batch_id, *a, **k: seen.append(batch_id))
        for bad in self.BAD_IDS:
            self.get(f"/api/batch/{bad}"); self.get(f"/api/batch/{bad}/export.xlsx")
            for action in ("ship", "unship", "replace"):
                self.post(f"/api/batch/{bad}/{action}", {"job_id": "x"})
        self.assertEqual(seen, [])

    def test_unknown_but_valid_batch_is_404(self):
        for p in ("/api/batch/BATCH-1999-01-01", "/api/batch/BATCH-1999-01-01/export.csv"):
            r = self.get(p)
            self.assertEqual(r.status, 404); self.assertIn("error", r.json()); self.assertApiHeaders(r)
        for action in ("ship", "unship", "replace"):
            self.assertEqual(self.post(f"/api/batch/BATCH-1999-01-01/{action}", {"job_id": "x"}).status, 404, action)
        self.assertEqual(self.get("/api/batch/BATCH-1999-01-01/export.pdf").status, 404)

    def test_build_rejects_a_bad_batch_id_in_the_body(self):
        for bad in ("../x", "BATCH-../x", 7, ["BATCH-1"]):
            self.assertEqual(self.post("/api/batch/build", {"batch_id": bad}).status, 400, bad)
        self.assertEqual(self.post("/api/batch/build", {"batch_id": "BATCH-2026-12-19-2"}).json()["batch_id"], "BATCH-2026-12-19-2")
        self.assertEqual(api.handle("POST", "/api/batch/build", SAME, b"{oops").status, 400)
        self.assertEqual(api.handle("POST", "/api/batch/build", SAME, b"[1]").status, 400)

    def test_assets_cannot_escape_the_folder(self):
        for p in ("/assets/../server.py", "/assets/..%2Fserver.py", "/assets/%2e%2e/rules.json", "/assets/..\\server.py", "/assets/sub/mesa-logo.png",
                  "/assets//mesa-logo.png", "/assets/C:/mesa-logo.png", "/assets/.png", "/assets/", "/assets", "/assets/mesa-logo.png/", "/assets/mesa-logo.png%00.html",
                  "/assets/../rules.json", "/../rules.json", "/rules.json", "/server.py", "/mesa/api.py", "/data/jobs.json", "/tests/fixtures/data/jobs.json",
                  "/assets/....//rules.json", "/assets/mesa-logo.PNG.exe"):
            r = self.get(p)
            self.assertEqual(r.status, 404, p)
            self.assertNotIn(b"output_columns", r.body, p)
        self.assertEqual(self.get("/assets/mesa-logo.png?v=2").status, 200)


# ---------------------------------------------------------------- cross-origin, Host
class CrossOrigin(ApiCase):
    POSTS = ("/api/batch/build", "/api/refresh", "/api/batch/BATCH-2026-12-19/ship", "/api/batch/BATCH-2026-12-19/unship", "/api/batch/BATCH-2026-12-19/replace",
             "/api/export", "/api/decision", "/api/ledger/repair")

    def refused(self, headers):
        review = schema.read_json(self.tmp / schema.JOBS_FILE)["jobs"][46]["id"]
        for p in self.POSTS:
            r = self.post(p, {"ids": [], "job_id": review, "decision": "keep"}, headers)
            self.assertEqual(r.status, 403, (p, headers)); self.assertIn("error", r.json()); self.assertApiHeaders(r)
        self.assertEqual(self.pipeline.calls, []); self.assertEqual(self.batch.seen, [])
        self.assertFalse((self.tmp / schema.BATCH_DIR).exists(), "a refused request must not build anything")
        self.assertFalse((self.tmp / api.DECISIONS_FILE).exists(), "a refused request must not record a decision")

    def test_other_website_is_refused(self):
        self.refused({"Host": "localhost:8766", "Origin": "https://evil.example"})
        self.refused({"Host": "localhost:8766", "Origin": "null"})
        self.refused({"Host": "localhost:8766", "Referer": "https://evil.example/page"})
        self.refused({"Host": "localhost:8766", "Origin": "http://localhost.evil.example:8766"})
        self.refused({"Host": "localhost:8766", "Referer": "http://evil.example/http://localhost:8766/"})

    def test_other_local_port_is_refused(self):
        self.refused({"Host": "localhost:8766", "Origin": "http://localhost:3000"})
        self.refused({"Host": "localhost:8766", "Origin": "http://127.0.0.1:8766"})

    def test_other_scheme_is_refused(self):
        """R3 S3: the server speaks http only, so an https origin is not the dashboard."""
        self.refused({"Host": "localhost:8766", "Origin": "https://localhost:8766"})
        self.refused({"Host": "localhost:8766", "Referer": "https://localhost:8766/"})
        self.refused({"Host": "localhost:8766", "Origin": "http://localhost:8766/extra"})

    def test_made_up_host_name_is_refused(self):
        self.refused({"Host": "evil.example:8766", "Origin": "http://evil.example:8766"})
        self.refused({"Origin": "http://localhost:8766"})
        self.refused({})
        self.assertEqual(self.get("/api/jobs", {"Host": "evil.example"}).status, 403)
        self.assertEqual(self.get("/", {"Host": "evil.example:8766"}).status, 403)

    def test_host_header_is_matched_whole_and_required(self):
        """R3 S2: 'localhost:8767@evil.example' and a missing Host were accepted."""
        for host in ("localhost:8767@evil.example", "localhost:8767.evil.example", "localhost.evil.example", "127.0.0.1.nip.io", "evil.example@localhost:8767",
                     "localhost:", "localhost:99999999", "localhost:80:80", "0.0.0.0:8767", "[::1]evil", " ", "", "localhost evil.example", "user@localhost"):
            for p in ("/api/jobs", "/", "/assets/mesa-logo.png", "/api/status"):
                self.assertEqual(self.get(p, {"Host": host}).status, 403, (host, p))
            self.refused({"Host": host, "Origin": f"http://{host}"})
        for p in ("/api/jobs", "/", "/api/health"):
            self.assertEqual(self.get(p, {}).status, 403, "a request with no Host header is refused")
            self.assertEqual(api.handle("HEAD", p, None).status, 403)
        for host in ("localhost", "localhost:8765", "LOCALHOST:8767", "127.0.0.1:8767", "[::1]:8767", " localhost:8767 "):
            self.assertEqual(self.get("/api/status", {"Host": host}).status, 200, host)

    def test_browser_cross_site_marker_is_refused(self):
        self.refused({"Host": "localhost:8766", "Origin": "http://localhost:8766", "Sec-Fetch-Site": "cross-site"})
        self.refused({"Host": "localhost:8766", "Sec-Fetch-Site": "same-site"})

    def test_the_dashboard_itself_is_allowed(self):
        for h in (SAME, {"Host": "127.0.0.1:8765", "Origin": "http://127.0.0.1:8765", "Sec-Fetch-Site": "same-origin"},
                  {"host": "LOCALHOST:8765", "origin": "http://localhost:8765"}, {"Host": "localhost:8765", "Referer": "http://localhost:8765/"},
                  {"Host": "localhost:8765"}):      # the last one: command line or scheduler, no browser involved
            self.assertEqual(self.post("/api/batch/build", None, h).status, 200, h)

    def test_oversized_body_is_refused(self):
        r = api.handle("POST", "/api/export", SAME, b"x" * (api.MAX_BODY + 1))
        self.assertEqual(r.status, 413)


# ---------------------------------------------------------------- no technical text reaches the page (R3 S1 and the plain-language table)
class PlainReplies(ApiCase):
    def test_rewrites(self):
        for before, after in (
                ("Education not checked (JD not readable)", "Education not checked (job description not readable)"),
                ("JD could not be read in full", "job description could not be read in full"),
                ("Posted 11 days ago (cap is 7)", "Posted 11 days ago (limit is 7 days)"),
                ("4,200 employees (cap is 1,000)", "4,200 employees (limit is 1,000)"),
                ("1 agency signal: name contains 'Consulting'; website could not be checked", "Might be a recruiting agency: name contains 'Consulting'; website could not be checked"),
                ("Title 'Technical Program Manager' hits exclude keyword 'Technical'", "Title 'Technical Program Manager' contains a word Mesa leaves out: 'Technical'"),
                ("Already shipped in BATCH-2026-12-18", "Already sent in the 18 Dec batch"),
                ("BATCH-2026-12-19-2 has already been shipped", "the 19 Dec batch (number 2) has already been sent"),
                ("3 ranked below the cut (older, or with unverified checks)", "3 not chosen: older, or with something we could not confirm"),
                ("No qualified jobs from this board in this run (board status: needs_login: Sign-in needed: run  python -m mesa.login iimjobs)", "No qualified jobs from this board in this run"),
                ("Sign-in needed: run  python -m mesa.login iimjobs", "Sign-in needed"),
                ("ADJD Corp", "ADJD Corp")):
            self.assertEqual(api.plain(before), after)
        self.assertIsNone(api.plain(None)); self.assertEqual(api.plain(""), "")

    def test_job_text_is_rewritten_for_the_page_only(self):
        def tweak(d):
            d["jobs"][0]["notes"] = ["Education not checked (JD not readable)"]
            d["jobs"][0]["checks"][4]["detail"] = "JD could not be read in full"
            d["jobs"][-1]["reject_reason"] = "Already shipped in BATCH-2026-12-18"
        self.edit(schema.JOBS_FILE, tweak)
        js = self.jobs()
        self.assertEqual(js[0]["notes"], ["Education not checked (job description not readable)"])
        self.assertEqual(js[0]["checks"][4]["detail"], "job description could not be read in full")
        self.assertEqual(js[-1]["reject_reason"], "Already sent in the 18 Dec batch")
        self.assertEqual(schema.read_json(self.tmp / schema.JOBS_FILE)["jobs"][0]["notes"], ["Education not checked (JD not readable)"], "the stored file is not touched")
        b = self.post("/api/batch/build").json()
        self.assertEqual(b["jobs"][0]["notes"], ["Education not checked (JD not readable)"], "the batch keeps the stored text")
        self.assertIn("Education not checked (job description not readable)", [r[13] for r in b["rows"]], "the Notes column on screen is in staff words")

    def test_unexpected_failure_is_a_plain_500(self):
        def boom(ctx):
            raise OSError(r"disk unplugged at C:\Users\Admin\secret\ledger.json")
        self.batch.list_batches = boom
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            r = self.get("/api/batches")
        self.assertEqual(r.status, 500); self.assertApiHeaders(r)
        self.assertPlain(r.json()["error"]); self.assertNotIn("disk unplugged", r.body.decode())
        self.assertIn("disk unplugged", err.getvalue(), "the detail is logged in the server window")
        self.assertIn("Traceback", err.getvalue())

    def test_bad_input_is_400_not_500(self):
        """R3 S1: a dict as the format and a very deep JSON body gave 500 with the exception text."""
        r = self.post("/api/export", {"ids": [], "format": {"a": 1}})
        self.assertEqual(r.status, 400); self.assertPlain(r.json()["error"])
        self.assertEqual(self.post("/api/export", {"ids": [], "format": ["csv"]}).status, 400)
        r = api.handle("POST", "/api/export", SAME, b"[" * 100_000)
        self.assertEqual(r.status, 400); self.assertPlain(r.json()["error"])
        self.assertEqual(api.handle("POST", "/api/decision", SAME, b'{"a":' * 50_000).status, 400)

    def test_excel_failure_has_a_plain_message(self):
        """R3 X1 as seen from the page: one bad character must not put exception text on screen."""
        bid = self.post("/api/batch/build").json()["batch_id"]

        def bad(jobs, path):
            raise ValueError("IllegalCharacterError: Growth\x0bManager cannot be used in worksheets.")
        self.export.to_xlsx = bad
        with self.quiet():
            r = self.get(f"/api/batch/{bid}/export.xlsx")
        self.assertEqual((r.status, r.json()["error"]), (500, "The Excel file could not be made. Try Download CSV instead."))
        self.assertTrue(r.headers["Content-Type"].startswith("application/json"))
        self.assertNotIn("Content-Disposition", r.headers, "an error is never offered as a file")
        self.assertEqual(self.get(f"/api/batch/{bid}/export.csv").status, 200)

    def test_batch_module_errors_become_plain_messages(self):
        def raiser(exc):
            def f(*a, **k):
                raise exc
            return f
        b = self.batch
        self.batch.build_batch = raiser(b.BatchShipped("BATCH-2026-12-19 has already been shipped and cannot be changed. Build without an id to start the next batch."))
        r = self.post("/api/batch/build")
        self.assertEqual((r.status, r.json()["code"], r.json()["error"]), (409, "sent", "That batch was already sent and cannot be changed."))
        self.batch.build_batch = raiser(b.BatchShipped("BATCH-2026-12-19 was already shipped."))
        self.assertEqual(self.post("/api/batch/build").json()["error"], "The 19 Dec batch was already sent.", "a sentence that reads plainly is passed on, in staff words")
        self.batch.build_batch = raiser(b.BatchConflict("One opening was sent in another batch meanwhile. Build the batch again."))
        r = self.post("/api/batch/build")
        self.assertEqual((r.status, r.json()["code"], r.json()["error"]), (409, "conflict", "One opening was sent in another batch meanwhile. Build the batch again."))
        self.batch.list_batches = raiser(b.LedgerError("ledger.json is missing but 1 shipped batch(es) exist (BATCH-2026-12-19). Restore it from a backup or run: python -m mesa.batch rebuild-ledger"))
        with self.quiet():
            r = self.get("/api/batches")
        self.assertEqual((r.status, r.json()["code"]), (500, "ledger"))
        self.assertIn("record of what was already sent", r.json()["error"]); self.assertPlain(r.json()["error"])
        InvalidBatchId = type("InvalidBatchId", (b.BatchError, ValueError), {})
        self.batch.load_batch = raiser(InvalidBatchId("bad"))
        self.assertEqual(self.get("/api/batch/BATCH-1").status, 400)
        self.batch.load_batch = raiser(ValueError("KeyError: 'dedupe_key' in batch.py line 318"))
        with self.quiet():
            r = self.get("/api/batch/BATCH-1")
        self.assertEqual(r.status, 409); self.assertPlain(r.json()["error"])

    def test_ledger_can_be_repaired_from_the_page(self):
        r = self.post("/api/ledger/repair")
        self.assertEqual((r.status, r.json()), (200, {"repaired": True, "openings": 20}))
        self.assertEqual(self.batch.seen, [("rebuild_ledger",)])
        del self.batch.rebuild_ledger
        self.assertEqual(self.post("/api/ledger/repair").status, 501)

    def test_shortfall_reason_drops_the_repeated_count(self):
        """R3 F7: 'Not complete: 11 of 20 openings. 11 of 20: only 11 ...' said the count twice."""
        self.edit(schema.JOBS_FILE, lambda d: d.update(jobs=d["jobs"][:11]))
        b = self.post("/api/batch/build").json()
        self.assertEqual(b["shortfall_reason"], "Not enough qualified jobs")
        self.assertEqual(self.get("/api/batches").json()["batches"][0]["shortfall_reason"], "Not enough qualified jobs")
        self.assertEqual(schema.read_json(self.tmp / schema.BATCH_DIR / f"{b['batch_id']}.json")["shortfall_reason"], "11 of 20: not enough qualified jobs")


# ---------------------------------------------------------------- refresh
class Refresh(ApiCase):
    def test_second_refresh_is_409_while_one_runs(self):
        r = self.post("/api/refresh")
        self.assertEqual(r.status, 202); self.assertApiHeaders(r); self.assertIs(r.json()["accepted"], True)
        self.assertTrue(self.pipeline.entered.wait(5))
        s = self.get("/api/status").json()
        self.assertIs(s["running"], True); self.assertTrue(s["started"]); self.assertIsNone(s["finished"]); self.assertIsNone(s["error"])
        self.assertEqual(s["step"], "Reading job boards ...")
        again = self.post("/api/refresh")
        self.assertEqual(again.status, 409); self.assertIn("already running", again.json()["error"])
        self.assertEqual(self.post("/api/refresh").status, 409)
        self.assertEqual(len(self.pipeline.calls), 1, "the pipeline must not be started twice")
        self.pipeline.gate.set(); self.wait_idle()
        s = self.get("/api/status").json()
        self.assertIs(s["running"], False); self.assertTrue(s["finished"]); self.assertIsNone(s["error"])
        self.assertEqual(self.post("/api/refresh").status, 202, "a new refresh may start once the first has finished")
        self.wait_idle()
        self.assertEqual(len(self.pipeline.calls), 2)

    def test_pipeline_gets_a_context_on_the_data_folder(self):
        self.pipeline.gate.set()
        self.post("/api/refresh"); self.wait_idle()
        (ctx,) = self.pipeline.calls
        self.assertEqual(Path(ctx.data), self.tmp)
        self.assertTrue(ctx.rules["roles"])

    def test_failed_run_reports_a_plain_error_and_releases_the_guard(self):
        self.pipeline.fail = RuntimeError("Run not published: 2 qualified jobs break an invariant, e.g. linkedin:123: KeyError('age_days')")
        self.pipeline.gate.set()
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.assertEqual(self.post("/api/refresh").status, 202); self.wait_idle()
        s = self.get("/api/status").json()
        self.assertIs(s["running"], False)
        self.assertEqual(s["error"], "The refresh stopped before it finished. The results from the run before were kept.")
        self.assertIn("break an invariant", err.getvalue(), "the cause is logged in the server window")
        self.pipeline.fail = None
        self.assertEqual(self.post("/api/refresh").status, 202); self.wait_idle()
        self.assertIsNone(self.get("/api/status").json()["error"])

    def test_progress_text_is_in_staff_words(self):
        self.pipeline.PROGRESS = {"step": "Draft batch BATCH-2026-12-19: 20 of 20", "log": ["12:00:01 JD re-check", "12:00:02 Draft batch BATCH-2026-12-19: 20 of 20"]}
        self.assertEqual(self.post("/api/refresh").status, 202)
        self.assertTrue(self.pipeline.entered.wait(5))
        s = self.get("/api/status").json()
        self.assertEqual(s["step"], "Draft batch the 19 Dec batch: 20 of 20")
        self.assertEqual(s["log"][0], "12:00:01 job description re-check")

    def test_run_started_elsewhere_blocks_refresh(self):
        lock = self.tmp / "run.lock"
        lock.write_text("123", encoding="utf-8")
        self.pipeline.LOCKFILE = lock
        r = self.post("/api/refresh")
        self.assertEqual(r.status, 409); self.assertIn("scheduled", r.json()["error"])
        s = self.get("/api/status").json()
        self.assertIs(s["running"], True); self.assertIs(s["external"], True)
        lock.unlink()
        self.assertIs(self.get("/api/status").json()["running"], False)
        self.pipeline.gate.set()
        self.assertEqual(self.post("/api/refresh").status, 202)

    def test_503_when_the_pipeline_is_not_there(self):
        self.missing("mesa.pipeline")
        with self.quiet():
            r = self.post("/api/refresh")
        self.assertEqual(r.status, 503); self.assertPlain(r.json()["error"]); self.assertApiHeaders(r)
        self.assertIs(self.get("/api/status").json()["running"], False)

    def test_refresh_can_be_switched_off(self):
        os.environ["MESA_DISABLE_REFRESH"] = "1"
        try:
            r = self.post("/api/refresh")
            self.assertEqual((r.status, r.json()["code"]), (503, "refresh_off"))
        finally:
            del os.environ["MESA_DISABLE_REFRESH"]
        self.assertEqual(self.pipeline.calls, [])


# ---------------------------------------------------------------- missing modules
class MissingModules(ApiCase):
    def test_503_when_the_batch_module_is_not_there(self):
        self.missing("mesa.batch")
        with self.quiet():
            replies = (self.get("/api/batches"), self.get("/api/batch/BATCH-2026-12-19"), self.get("/api/batch/BATCH-2026-12-19/export.csv"),
                       self.post("/api/batch/build"), self.post("/api/batch/BATCH-2026-12-19/ship"), self.post("/api/batch/BATCH-2026-12-19/unship"),
                       self.post("/api/batch/BATCH-2026-12-19/replace", {"job_id": "x"}), self.post("/api/ledger/repair"))
        for r in replies:
            self.assertEqual(r.status, 503); self.assertApiHeaders(r)
            self.assertTrue(r.headers["Content-Type"].startswith("application/json"))
            self.assertIn("not available yet", r.json()["error"]); self.assertPlain(r.json()["error"])
        for p in ("/api/jobs", "/api/health", "/api/rules", "/api/status", "/"):
            self.assertEqual(self.get(p).status, 200, p)

    def test_503_for_exports_when_the_export_module_is_not_there(self):
        bid = self.post("/api/batch/build").json()["batch_id"]
        self.missing("mesa.export")
        with self.quiet():
            for fmt in ("csv", "tsv", "xlsx"):
                r = self.get(f"/api/batch/{bid}/export.{fmt}")
                self.assertEqual(r.status, 503); self.assertIn("error", r.json())
            self.assertEqual(self.post("/api/export", {"ids": [], "format": "csv"}).status, 503)
            r = self.get(f"/api/batch/{bid}")
        self.assertEqual(r.status, 200, "the batch itself still loads")
        self.assertNotIn("rows", r.json()); self.assertEqual(len(r.json()["row_meta_by_id"]), 20)

    def test_older_batch_module_without_the_new_actions(self):
        """An older copy of the batch module has no replace_row / unship_batch and takes no extra arguments: say so plainly, never crash."""
        old = self.batch
        new = types.ModuleType("mesa.batch")
        new.build_batch = lambda jobs, ctx, batch_id=None, check=False: old.build_batch(jobs, ctx, batch_id, check)
        new.ship_batch = lambda batch_id, ctx, allow_incomplete=False: old.ship_batch(batch_id, ctx, allow_incomplete)
        new.load_batch, new.list_batches = old.load_batch, old.list_batches
        sys.modules["mesa.batch"] = new
        b = self.post("/api/batch/build", {"replace": True}).json()
        self.assertEqual(b["can"], {"replace": False, "unship": False, "ship": True})
        ids = [j["id"] for j in b["jobs"]]
        r = self.post(f"/api/batch/{b['batch_id']}/replace", {"job_id": ids[0]})
        self.assertEqual((r.status, r.json()["code"]), (501, "unavailable")); self.assertIn("not available yet", r.json()["error"])
        self.assertEqual(self.post(f"/api/batch/{b['batch_id']}/ship", {"expected_ids": ids}).json()["status"], "shipped")
        r = self.post(f"/api/batch/{b['batch_id']}/unship")
        self.assertEqual((r.status, r.json()["code"]), (501, "unavailable"))


# ---------------------------------------------------------------- build, ship, export
class BatchFlow(ApiCase):
    def test_build_then_ship(self):
        r = self.post("/api/batch/build")
        self.assertEqual(r.status, 200); self.assertApiHeaders(r)
        b = r.json()
        self.assertEqual((b["status"], b["complete"], len(b["jobs"]), len(b["rows"])), ("draft", True, 20, 20))
        self.assertTrue(all(j["verdict"] == "qualified" for j in b["jobs"]))
        self.assertIn("description", b["jobs"][0], "the builder is given the full jobs")
        self.assertNotIn("over_age", b["jobs"][0], "the builder is given the stored jobs, without the page's extra marks")
        self.assertEqual(b["can"], {"replace": True, "unship": False, "ship": True})
        r = self.post(f"/api/batch/{b['batch_id']}/ship")
        self.assertEqual(r.status, 200); self.assertEqual(r.json()["status"], "shipped")
        self.assertEqual(r.json()["can"], {"replace": False, "unship": True, "ship": False})
        again = self.post(f"/api/batch/{b['batch_id']}/ship")
        self.assertEqual((again.status, again.json()["code"]), (409, "sent")); self.assertIn("already sent", again.json()["error"])
        self.assertEqual(self.get("/api/batches").json()["batches"][0]["status"], "shipped")

    def test_page_rows_are_not_formula_guarded_but_files_are(self):
        self.edit(schema.JOBS_FILE, lambda d: d["jobs"][0].update(title="- Growth Manager"))
        b = self.post("/api/batch/build").json()
        self.assertIn("- Growth Manager", [r[1] for r in b["rows"]], "on screen the title is shown exactly as posted")
        tsv = self.get(f"/api/batch/{b['batch_id']}/export.tsv").body.decode("utf-8")
        self.assertIn("\t'- Growth Manager\t", tsv, "in the file a leading ' stops a spreadsheet reading it as a formula")

    def test_link_check_and_replace_only_when_asked(self):
        self.post("/api/batch/build"); self.post("/api/batch/build", {"check": True}); self.post("/api/batch/build", {"check": "yes", "replace": "yes"})
        self.post("/api/batch/build", {"replace": True})
        self.assertEqual(self.batch.seen, [("build", False), ("build", True), ("build", False), ("build", False)])
        self.assertEqual(self.batch.kw, [{"replace": False}, {"replace": False}, {"replace": False}, {"replace": True}])

    def test_batch_export_types_and_filenames(self):
        bid = self.post("/api/batch/build").json()["batch_id"]
        want = {"csv": "text/csv; charset=utf-8", "tsv": "text/tab-separated-values; charset=utf-8",
                "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"}
        for fmt, ctype in want.items():
            r = self.get(f"/api/batch/{bid}/export.{fmt}")
            self.assertEqual(r.status, 200, fmt)
            self.assertEqual(r.headers["Content-Type"], ctype)
            self.assertEqual(r.headers["Content-Disposition"], f'attachment; filename="mesa_{bid}.{fmt}"')
            self.assertEqual(r.headers["Cache-Control"], "no-store"); self.assertEqual(r.headers["X-Content-Type-Options"], "nosniff")
        csv_body = self.get(f"/api/batch/{bid}/export.csv").body
        self.assertTrue(csv_body.startswith(b"\xef\xbb\xbf"), "CSV keeps its byte-order mark so Excel shows the rupee sign")
        tsv = self.get(f"/api/batch/{bid}/export.tsv").body.decode("utf-8").split("\n")
        self.assertEqual(tsv[0].split("\t"), schema.load_rules()["output_columns"]); self.assertEqual(len(tsv), 21)
        self.assertTrue(self.get(f"/api/batch/{bid}/export.xlsx").body.startswith(b"PK"))
        self.assertEqual([p for p in Path(tempfile.gettempdir()).glob("*.xlsx") if time.time() - p.stat().st_mtime < 5 and p.read_bytes().endswith(b"stub workbook")], [],
                         "the temporary workbook is removed")

    def test_export_of_a_chosen_set_of_jobs(self):
        ids = [j["id"] for j in self.jobs("qualified")][:5]
        r = self.post("/api/export", {"ids": ids + ["nope:1"], "format": "tsv"})
        self.assertEqual(r.status, 200)
        self.assertEqual(r.headers["Content-Type"], "text/tab-separated-values; charset=utf-8")
        self.assertRegex(r.headers["Content-Disposition"], r'^attachment; filename="mesa_jobs_\d{4}-\d\d-\d\d\.tsv"$')
        self.assertEqual(r.headers["X-Mesa-Exported"], "5")
        lines = r.body.decode("utf-8").split("\n")
        self.assertEqual(len(lines), 6); self.assertEqual(len(lines[0].split("\t")), 14)
        self.assertEqual(self.post("/api/export", {"ids": ids}).headers["Content-Type"], "text/csv; charset=utf-8")
        self.assertTrue(self.post("/api/export", {"ids": ids, "format": "xlsx"}).body.startswith(b"PK"))
        for bad in ({"ids": "all"}, {"ids": [1, 2]}, {"ids": ids, "format": "pdf"}, {}):
            self.assertEqual(self.post("/api/export", bad).status, 400, bad)


# ---------------------------------------------------------------- R3 F1: what is marked as sent is what was on screen
class ShipWhatIsOnScreen(ApiCase):
    def setUp(self):
        super().setUp()
        self.first = self.post("/api/batch/build").json()
        self.bid, self.seen_ids = self.first["batch_id"], [j["id"] for j in self.first["jobs"]]

    def rebuild_behind_the_page(self):
        """What a second person or a scheduled run does: the draft is rebuilt from changed data while the first page is still open."""
        gone = set(self.seen_ids[:10])
        self.edit(schema.JOBS_FILE, lambda d: d.update(jobs=[j for j in d["jobs"] if j["id"] not in gone]))
        now = self.post("/api/batch/build", {"replace": True}).json()
        self.assertEqual(len(set(self.seen_ids) - {j["id"] for j in now["jobs"]}), 10)
        return [j["id"] for j in now["jobs"]]

    def test_ship_is_refused_when_the_rows_changed(self):
        current = self.rebuild_behind_the_page()
        r = self.post(f"/api/batch/{self.bid}/ship", {"expected_ids": self.seen_ids})
        self.assertEqual((r.status, r.json()["code"]), (409, "conflict"))
        self.assertIn("changed since you opened it", r.json()["error"]); self.assertPlain(r.json()["error"])
        self.assertEqual(self.get(f"/api/batch/{self.bid}").json()["status"], "draft", "nothing was marked as sent")
        self.assertEqual(schema.read_json(self.tmp / schema.LEDGER_FILE)["openings"], {})
        self.assertNotIn("ship", [s[0] for s in self.batch.seen], "the batch module was never asked to send")
        r = self.post(f"/api/batch/{self.bid}/ship", {"expected_ids": list(reversed(current))})
        self.assertEqual((r.status, r.json()["status"]), (200, "shipped"), "the order of the ids does not matter, the set does")
        self.assertEqual(sorted(j["id"] for j in r.json()["jobs"]), sorted(current))

    def test_expected_ids_reach_the_batch_module(self):
        self.post(f"/api/batch/{self.bid}/ship", {"expected_ids": self.seen_ids})
        self.assertEqual(self.batch.kw[-1], {"expected_ids": self.seen_ids})

    def test_conflict_found_by_the_batch_module_is_passed_on(self):
        def late(batch_id, ctx, allow_incomplete=False, expected_ids=None):
            raise self.batch.BatchConflict("This batch changed while you were looking at it. Check the rows again.")
        self.batch.ship_batch = late
        r = self.post(f"/api/batch/{self.bid}/ship", {"expected_ids": self.seen_ids})
        self.assertEqual((r.status, r.json()["code"], r.json()["error"]), (409, "conflict", "This batch changed while you were looking at it. Check the rows again."))

    def test_expected_ids_must_be_a_list_of_text(self):
        for bad in ("all", [1, 2], {"a": 1}, [None]):
            self.assertEqual(self.post(f"/api/batch/{self.bid}/ship", {"expected_ids": bad}).status, 400, bad)
        self.assertEqual(self.get(f"/api/batch/{self.bid}").json()["status"], "draft")

    def test_a_draft_from_an_earlier_day_is_not_sent(self):
        """R3 B1 as seen from the page: the 16 Dec draft must not be sent on the 19th."""
        old = (self.today - timedelta(days=3)).isoformat()
        b = schema.read_json(self.tmp / schema.BATCH_DIR / f"{self.bid}.json")
        b.update(batch_id=f"BATCH-{old}", sourcing_day=old)
        schema.write_json(self.tmp / schema.BATCH_DIR / f"BATCH-{old}.json", b)
        shown = self.get(f"/api/batch/BATCH-{old}").json()
        self.assertEqual((shown["is_today"], shown["can"]["ship"]), (False, False))
        r = self.post(f"/api/batch/BATCH-{old}/ship", {"expected_ids": self.seen_ids})
        self.assertEqual((r.status, r.json()["code"]), (409, "stale"))
        self.assertIn("Build today's batch instead", r.json()["error"]); self.assertPlain(r.json()["error"])
        self.assertEqual(self.get(f"/api/batch/BATCH-{old}").json()["status"], "draft")


# ---------------------------------------------------------------- R3 F2: the review queue can be decided
class Decisions(ApiCase):
    def setUp(self):
        super().setUp()
        self.review = [j["id"] for j in self.jobs("review")]
        self.qualified = [j["id"] for j in self.jobs("qualified")]
        self.rejected = [j["id"] for j in self.jobs("rejected")]

    def stored(self):
        return schema.read_json(self.tmp / api.DECISIONS_FILE, {})

    def counts(self):
        c = self.get("/api/jobs").json()["counts"]
        return c["qualified"], c["review"], c["rejected"]

    def test_keep_writes_the_agreed_file_shape(self):
        r = self.post("/api/decision", {"job_id": self.review[0], "decision": "keep", "note": "  Checked their site, a real startup  "})
        self.assertEqual(r.status, 200); self.assertApiHeaders(r)
        d = self.stored()
        self.assertEqual(list(d), [self.review[0]])
        self.assertEqual(set(d[self.review[0]]), {"decision", "by", "at", "note"})
        self.assertEqual((d[self.review[0]]["decision"], d[self.review[0]]["by"], d[self.review[0]]["note"]), ("keep", "dashboard", "Checked their site, a real startup"))
        self.assertLess(abs(api._hours_since(d[self.review[0]]["at"])), 0.1, "'at' is a UTC ISO timestamp of now")
        self.assertEqual(r.json()["decision"], d[self.review[0]])

    def test_kept_job_counts_as_qualified_and_dropped_as_rejected(self):
        self.assertEqual(self.counts(), (46, 7, 40))
        self.post("/api/decision", {"job_id": self.review[0], "decision": "keep"})
        self.post("/api/decision", {"job_id": self.review[1], "decision": "drop", "note": "an agency"})
        self.post("/api/decision", {"job_id": self.qualified[0], "decision": "drop"})
        self.assertEqual(self.counts(), (46, 5, 42))
        by_id = {j["id"]: j for j in self.jobs()}
        kept, dropped, dropped_q = by_id[self.review[0]], by_id[self.review[1]], by_id[self.qualified[0]]
        self.assertEqual((kept["verdict"], kept["decision"]["decision"], kept["decision"]["was"]), ("qualified", "keep", "review"))
        self.assertRegex(kept["notes"][0], r"^Kept by a person on \d{4}-\d\d-\d\d$")
        self.assertEqual((dropped["verdict"], dropped["reject_reason"], dropped["decision"]["was"]), ("rejected", "Dropped by a person: an agency", "review"))
        self.assertEqual((dropped_q["verdict"], dropped_q["reject_reason"]), ("rejected", "Dropped by a person"))
        self.assertEqual(schema.read_json(self.tmp / schema.JOBS_FILE)["jobs"][46]["verdict"], "review", "the published file is left to the next run")
        self.assertEqual(set(self.get("/api/jobs").json()["decisions"]), {self.review[0], self.review[1], self.qualified[0]})

    def test_kept_job_can_go_into_todays_batch_and_dropped_one_cannot(self):
        self.edit(schema.JOBS_FILE, lambda d: d.update(jobs=d["jobs"][:19] + d["jobs"][46:53]))      # 19 qualified + 7 for review
        self.assertEqual(len(self.post("/api/batch/build").json()["jobs"]), 19)
        self.post("/api/decision", {"job_id": self.review[0], "decision": "keep"})
        self.post("/api/decision", {"job_id": self.qualified[0], "decision": "drop"})
        ids = [j["id"] for j in self.post("/api/batch/build", {"replace": True}).json()["jobs"]]
        self.assertIn(self.review[0], ids); self.assertNotIn(self.qualified[0], ids); self.assertEqual(len(ids), 19)

    def test_clear_undoes_a_decision(self):
        self.post("/api/decision", {"job_id": self.review[0], "decision": "drop"})
        self.assertEqual(self.counts(), (46, 6, 41))
        r = self.post("/api/decision", {"job_id": self.review[0], "decision": "clear"})
        self.assertEqual((r.status, r.json()["decision"]), (200, None))
        self.assertEqual(self.stored(), {}); self.assertEqual(self.counts(), (46, 7, 40))
        self.assertEqual(self.post("/api/decision", {"job_id": "nope:1", "decision": "clear"}).status, 200, "clearing what is not there is harmless")

    def test_a_decision_can_be_changed(self):
        self.post("/api/decision", {"job_id": self.review[0], "decision": "keep"})
        self.assertEqual(self.post("/api/decision", {"job_id": self.review[0], "decision": "drop"}).status, 200)
        self.assertEqual(self.stored()[self.review[0]]["decision"], "drop"); self.assertEqual(len(self.stored()), 1)
        self.assertEqual(self.post("/api/decision", {"job_id": self.review[0], "decision": "keep"}).status, 200)

    def test_what_may_be_decided(self):
        self.assertEqual(self.post("/api/decision", {"job_id": self.qualified[0], "decision": "keep"}).status, 409, "only review jobs are kept")
        self.assertEqual(self.post("/api/decision", {"job_id": self.rejected[0], "decision": "keep"}).status, 409, "a job that failed a rule cannot be kept")
        self.assertEqual(self.post("/api/decision", {"job_id": self.rejected[0], "decision": "drop"}).status, 409)
        self.assertEqual(self.post("/api/decision", {"job_id": "nope:1", "decision": "keep"}).status, 404)
        for bad in ({}, {"job_id": self.review[0]}, {"job_id": self.review[0], "decision": "maybe"}, {"job_id": 7, "decision": "keep"}, {"job_id": "", "decision": "keep"},
                    {"job_id": self.review[0], "decision": "keep", "note": ["x"]}, {"job_id": "x" * 301, "decision": "keep"}, {"job_id": ["a"], "decision": "drop"}):
            self.assertEqual(self.post("/api/decision", bad).status, 400, bad)
        self.assertEqual(self.stored(), {})
        long = self.post("/api/decision", {"job_id": self.review[0], "decision": "keep", "note": "n" * 5000})
        self.assertEqual(len(long.json()["decision"]["note"]), 500)

    def test_other_peoples_entries_are_kept_and_a_damaged_file_is_not_overwritten(self):
        schema.write_json(self.tmp / api.DECISIONS_FILE, {"old:1": {"decision": "drop", "by": "dashboard", "at": "2026-12-01T00:00:00+00:00", "note": ""}})
        self.post("/api/decision", {"job_id": self.review[0], "decision": "keep"})
        self.assertEqual(set(self.stored()), {"old:1", self.review[0]})
        (self.tmp / api.DECISIONS_FILE).write_text("{broken", encoding="utf-8")
        with self.quiet():
            r = self.post("/api/decision", {"job_id": self.review[1], "decision": "keep"})
            self.assertEqual((r.status, r.json()["code"]), (500, "decisions")); self.assertPlain(r.json()["error"])
            self.assertEqual(self.get("/api/jobs").status, 200, "the page still loads")
        self.assertEqual((self.tmp / api.DECISIONS_FILE).read_text(encoding="utf-8"), "{broken")

    def test_a_decision_the_pipeline_already_applied_is_still_shown(self):
        self.post("/api/decision", {"job_id": self.review[0], "decision": "keep"})
        self.edit(schema.JOBS_FILE, lambda d: d["jobs"][46].update(verdict="qualified", notes=["Kept by a person on 2026-12-19"]))      # what the next run writes
        j = next(j for j in self.jobs() if j["id"] == self.review[0])
        self.assertEqual((j["verdict"], j["decision"]["decision"], j["notes"]), ("qualified", "keep", ["Kept by a person on 2026-12-19"]), "no second note is added")


# ---------------------------------------------------------------- R3 F3 / X3: sent openings are marked and left out of exports
class SentOpenings(ApiCase):
    def setUp(self):
        super().setUp()
        b = self.post("/api/batch/build").json()
        self.bid, self.sent_ids = b["batch_id"], [j["id"] for j in b["jobs"]]
        self.post(f"/api/batch/{self.bid}/ship", {"expected_ids": self.sent_ids})
        self.all_ids = [j["id"] for j in schema.read_json(self.tmp / schema.JOBS_FILE)["jobs"]]

    def test_sent_openings_are_marked(self):
        d = self.get("/api/jobs").json()
        marked = [j for j in d["jobs"] if j.get("sent")]
        self.assertEqual(sorted(j["id"] for j in marked), sorted(self.sent_ids))
        self.assertEqual(marked[0]["sent"], {"batch_id": self.bid, "day": self.today.isoformat()})
        self.assertEqual((d["counts"]["qualified"], d["counts"]["sent"], d["counts"]["usable"]), (46, 20, 26))

    def test_marks_survive_an_out_of_date_record(self):
        """R3 B2 as seen from the page: with the record emptied, the sent batch file still proves what was sent."""
        schema.write_json(self.tmp / schema.LEDGER_FILE, {"openings": {}})
        self.assertEqual(self.get("/api/jobs").json()["counts"]["sent"], 20)
        (self.tmp / schema.LEDGER_FILE).write_text("{broken", encoding="utf-8")
        with self.quiet():
            self.assertEqual(self.get("/api/jobs").json()["counts"]["sent"], 20)
        (self.tmp / schema.LEDGER_FILE).unlink()
        self.assertEqual(self.get("/api/jobs").json()["counts"]["sent"], 20)

    def test_export_leaves_sent_openings_out_by_default(self):
        ids = [j["id"] for j in self.jobs("qualified")]
        r = self.post("/api/export", {"ids": ids, "format": "tsv"})
        self.assertEqual((r.headers["X-Mesa-Exported"], r.headers["X-Mesa-Skipped-Sent"]), ("26", "20"))
        self.assertEqual(len(r.body.decode("utf-8").split("\n")), 27)
        r = self.post("/api/export", {"ids": ids, "format": "tsv", "include_sent": True})
        self.assertEqual((r.headers["X-Mesa-Exported"], r.headers["X-Mesa-Skipped-Sent"]), ("46", "0"))
        r = self.post("/api/export", {"ids": ids, "format": "tsv", "include_sent": "yes"})
        self.assertEqual(r.headers["X-Mesa-Exported"], "26", "only a real true includes them")

    def test_export_takes_only_qualified_jobs(self):
        r = self.post("/api/export", {"ids": self.all_ids, "format": "tsv", "include_sent": True})
        self.assertEqual((r.headers["X-Mesa-Exported"], r.headers["X-Mesa-Skipped-Other"]), ("46", "47"), "review and rejected jobs are never in the file")

    def test_export_counts_the_age_from_today(self):
        """R3 X3: a job read 5 days ago and carried over said 'age 0' in the export."""
        target = next(i for i in self.all_ids[:46] if i not in self.sent_ids)
        five = (self.today - timedelta(days=5)).isoformat()
        self.edit(schema.JOBS_FILE, lambda d: next(j for j in d["jobs"] if j["id"] == target).update(posted_at=five, age_days=0))
        row = self.post("/api/export", {"ids": [target], "format": "tsv"}).body.decode("utf-8").split("\n")[1].split("\t")
        self.assertEqual((row[5], row[6]), (five, "5"))

    def test_undo_sent_on_the_same_day(self):
        self.assertIs(self.get(f"/api/batch/{self.bid}").json()["can"]["unship"], True)
        r = self.post(f"/api/batch/{self.bid}/unship")
        self.assertEqual((r.status, r.json()["status"]), (200, "draft")); self.assertEqual(len(r.json()["rows"]), 20)
        self.assertEqual(self.get("/api/jobs").json()["counts"]["sent"], 0)
        r = self.post(f"/api/batch/{self.bid}/unship")
        self.assertEqual(r.status, 409, "a draft has nothing to undo"); self.assertPlain(r.json()["error"])

    def test_undo_is_refused_on_a_later_day(self):
        self.edit(f"{schema.BATCH_DIR}/{self.bid}.json", lambda b: b.update(shipped_at=iso_ago(30)))
        self.assertIs(self.get(f"/api/batch/{self.bid}").json()["can"]["unship"], False)
        r = self.post(f"/api/batch/{self.bid}/unship")
        self.assertEqual((r.status, r.json()["code"]), (409, "too_late"))
        self.assertNotIn(("unship", self.bid), self.batch.seen)
        self.assertEqual(self.get(f"/api/batch/{self.bid}").json()["status"], "shipped")


# ---------------------------------------------------------------- R3 F4 / F6: freshness
class Freshness(ApiCase):
    def test_age_is_counted_from_today_and_over_age_jobs_are_flagged(self):
        nine, seven = (self.today - timedelta(days=9)).isoformat(), (self.today - timedelta(days=7)).isoformat()

        def old(d):
            d["jobs"][0].update(posted_at=nine, age_days=6)      # qualified when read 3 days ago; too old today
            d["jobs"][1].update(posted_at=seven, age_days=4)     # exactly at the limit: still fine
            d["jobs"][2].update(posted_at=None, age_days=None)
        self.edit(schema.JOBS_FILE, old)
        d = self.get("/api/jobs").json()
        a, b, c = d["jobs"][:3]
        self.assertEqual((a["age_days"], a["age_days_at_run"], a["over_age"]), (9, 6, True))
        self.assertEqual((b["age_days"], b["over_age"]), (7, False))
        self.assertEqual((c["age_days"], c["over_age"]), (None, False))
        self.assertEqual((d["counts"]["qualified"], d["counts"]["over_age"], d["counts"]["usable"]), (46, 1, 45))
        r = self.post("/api/export", {"ids": [a["id"], b["id"]], "format": "tsv"})
        self.assertEqual((r.headers["X-Mesa-Exported"], r.headers["X-Mesa-Skipped-Old"]), ("1", "1"), "an over-age job is not exported")

    def test_old_run_is_flagged_after_twelve_hours(self):
        for hours, stale in ((1, False), (11.5, False), (12.5, True), (72, True)):
            self.edit(schema.HEALTH_FILE, lambda h: h.update(finished_at=iso_ago(hours)))
            h = self.get("/api/health").json()
            self.assertEqual(h["stale"], stale, hours)
            self.assertAlmostEqual(h["hours_since_finish"], hours, delta=0.2)
        self.assertEqual((h["stale_after_hours"], self.get("/api/rules").json()["stale_after_hours"]), (12, 12))
        self.edit(schema.HEALTH_FILE, lambda h: h.update(finished_at="yesterday-ish"))
        self.assertEqual(self.get("/api/health").json()["stale"], False, "an unreadable time is not guessed at")

    def test_run_that_did_not_finish_is_reported(self):
        """R3 F6: started, boards and counts present, finished_at missing was shown as 'never run'."""
        self.edit(schema.HEALTH_FILE, lambda h: h.update(finished_at=None))
        h = self.get("/api/health").json()
        self.assertEqual((h["unfinished"], h["stale"], h["hours_since_finish"]), (True, False, None))
        self.assertTrue(h["started_at"]); self.assertEqual(len(h["boards"]), len(schema.load_rules()["boards"]))

    def test_run_that_was_not_published_is_reported(self):
        self.assertNotIn("not_published", self.get("/api/health").json())
        schema.write_json(self.tmp / api.REJECTED_RUN_FILE, {"started_at": iso_ago(0.4), "finished_at": iso_ago(0.1)})
        future = time.time() + 5
        os.utime(self.tmp / api.REJECTED_RUN_FILE, (future, future))
        self.assertTrue(self.get("/api/health").json()["not_published"]["finished_at"])
        os.utime(self.tmp / schema.HEALTH_FILE, (future + 5, future + 5))      # a later good run replaces it
        self.assertNotIn("not_published", self.get("/api/health").json())


# ---------------------------------------------------------------- R3 F5: rows with something that could not be confirmed
class UnconfirmedRows(ApiCase):
    def test_row_meta_lines_up_with_the_rows(self):
        b = self.post("/api/batch/build").json()
        by_id = {j["id"]: j for j in b["jobs"]}
        self.assertEqual(len(b["row_meta"]), len(b["rows"]))
        self.assertEqual(sorted(m["id"] for m in b["row_meta"]), sorted(by_id), "every row is matched to one job, each job once")
        n = 0
        for row, m in zip(b["rows"], b["row_meta"]):
            j = by_id[m["id"]]
            self.assertEqual((row[0], row[1], row[12]), (j["company"], j["title"], j["url"]))
            unknown = [c["id"] for c in j["checks"] if c["status"] == "unknown"]
            self.assertEqual(m["unknown"], unknown)
            n += bool(unknown)
        self.assertGreater(n, 0, "the sample data has rows with a check that could not be done")
        self.assertEqual(b["unconfirmed"], n)
        self.assertIn("Education", [label for m in b["row_meta"] for label in m["unknown_labels"]])

    def test_rows_that_look_the_same_each_get_their_own_job(self):
        def twins(d):
            d["jobs"][1].update({k: d["jobs"][0][k] for k in ("company", "title", "role", "level", "locations", "posted_at", "ctc", "education", "source", "url", "notes", "age_days")})
        self.edit(schema.JOBS_FILE, twins)
        b = self.post("/api/batch/build").json()
        self.assertEqual(len({m["id"] for m in b["row_meta"]}), 20)

    def test_take_one_row_out_of_a_draft(self):
        b = self.post("/api/batch/build").json()
        ids = [j["id"] for j in b["jobs"]]
        r = self.post(f"/api/batch/{b['batch_id']}/replace", {"job_id": ids[3], "reason": "  already closed  ", "expected_ids": ids})
        self.assertEqual(r.status, 200); self.assertApiHeaders(r)
        self.assertEqual(self.batch.seen[-1], ("replace", ids[3], "already closed"))
        self.assertNotIn(ids[3], [j["id"] for j in r.json()["jobs"]]); self.assertEqual(len(r.json()["rows"]), 19)
        r = self.post(f"/api/batch/{b['batch_id']}/replace", {"job_id": ids[4], "expected_ids": ids})
        self.assertEqual((r.status, r.json()["code"]), (409, "conflict"), "the page still showed the old rows")
        self.assertEqual(self.post(f"/api/batch/{b['batch_id']}/replace", {"job_id": ids[3]}).json()["code"], "conflict", "that row is no longer in the batch")
        for bad in ({}, {"job_id": 5}, {"job_id": ""}, {"job_id": ids[5], "reason": 7}, {"job_id": ids[5], "expected_ids": "x"}):
            self.assertEqual(self.post(f"/api/batch/{b['batch_id']}/replace", bad).status, 400, bad)
        self.post(f"/api/batch/{b['batch_id']}/ship", {"allow_incomplete": True})
        r = self.post(f"/api/batch/{b['batch_id']}/replace", {"job_id": ids[5]})
        self.assertEqual((r.status, r.json()["code"]), (409, "sent"), "a sent batch is never changed")


# ---------------------------------------------------------------- server.py
class ServerSmoke(ApiCase):
    def serve(self, handler=None):
        import server
        srv = server.Server(("127.0.0.1", 0), handler or server.Handler)      # port 0 = any free port; never 8765
        t = threading.Thread(target=srv.serve_forever, daemon=True); t.start()
        self.addCleanup(lambda: (srv.shutdown(), srv.server_close(), t.join(5)))
        return srv.server_address[1]

    def raw(self, port, data, wait=8):
        with socket.create_connection(("127.0.0.1", port), timeout=wait) as s:
            s.sendall(data)
            t0, got = time.time(), b""
            try:
                while b"\r\n\r\n" not in got:
                    chunk = s.recv(65536)
                    if not chunk:
                        break
                    got += chunk
            except socket.timeout:
                pass
            return got, time.time() - t0

    def test_default_port_and_local_only(self):
        import server
        self.assertEqual(server.DEFAULT_PORT, 8765)
        port = self.serve()
        with self.assertRaises(OSError, msg="a second copy on the same port must fail, not share it"):
            server.Server(("127.0.0.1", port), server.Handler).server_close()
        c = HTTPConnection("127.0.0.1", port, timeout=5)
        c.request("GET", "/api/jobs"); r = c.getresponse(); body = r.read()
        self.assertEqual(r.status, 200); self.assertEqual(len(json.loads(body)["jobs"]), 93)
        self.assertEqual(r.getheader("Cache-Control"), "no-store"); self.assertEqual(r.getheader("X-Content-Type-Options"), "nosniff")
        c.request("POST", "/api/batch/build", headers={"Origin": "https://evil.example"}); r = c.getresponse(); r.read()
        self.assertEqual(r.status, 403)
        c.request("POST", "/api/batch/build", body=b"{}", headers={"Origin": f"http://127.0.0.1:{port}", "Content-Type": "application/json"}); r = c.getresponse()
        self.assertEqual(r.status, 200); self.assertEqual(len(json.loads(r.read())["jobs"]), 20)
        c.request("GET", "/assets/..%2f..%2frules.json"); r = c.getresponse(); r.read()
        self.assertEqual(r.status, 404)
        c.request("DELETE", "/api/jobs"); r = c.getresponse(); r.read()
        self.assertEqual(r.status, 405)
        c.close()

    def test_request_without_a_host_header_is_refused(self):
        port = self.serve()
        got, _ = self.raw(port, b"GET /api/jobs HTTP/1.0\r\n\r\n")
        self.assertTrue(got.startswith(b"HTTP/1.1 403") or got.startswith(b"HTTP/1.0 403"), got[:60])
        got, _ = self.raw(port, f"GET /api/jobs HTTP/1.1\r\nHost: localhost:{port}@evil.example\r\nConnection: close\r\n\r\n".encode())
        self.assertIn(b" 403 ", got.split(b"\r\n")[0])
        got, _ = self.raw(port, f"GET /api/status HTTP/1.1\r\nHost: localhost:{port}\r\nConnection: close\r\n\r\n".encode())
        self.assertIn(b" 200 ", got.split(b"\r\n")[0])

    def test_body_that_never_arrives_does_not_hold_a_thread(self):
        """R3 S3: Content-Length 500 with a 10-byte body got no answer and the thread waited for ever."""
        import server

        class Quick(server.Handler):
            timeout = 1
        self.assertEqual(server.Handler.timeout, 15)
        port = self.serve(Quick)
        req = f"POST /api/export HTTP/1.1\r\nHost: localhost:{port}\r\nOrigin: http://localhost:{port}\r\nContent-Type: application/json\r\nContent-Length: 500\r\n\r\n".encode() + b'{"ids": []'
        got, took = self.raw(port, req)
        self.assertIn(b" 408 ", got.split(b"\r\n")[0], got[:80]); self.assertLess(took, 5)
        got, _ = self.raw(port, f"GET /api/status HTTP/1.1\r\nHost: localhost:{port}\r\nConnection: close\r\n\r\n".encode())
        self.assertIn(b" 200 ", got.split(b"\r\n")[0], "the server still answers")


# ---------------------------------------------------------------- the real modules, when present
def _real(name):
    try:
        return importlib.util.find_spec(name) is not None
    except (ImportError, ValueError):
        return False


@unittest.skipUnless(_real("mesa.batch") and _real("mesa.export"), "mesa.batch / mesa.export are not written yet")
class RealBatchModules(ApiCase):
    """The same flows through Agent D's real modules (offline: the fixture links are never fetched)."""

    def setUp(self):
        super().setUp()
        for n in ("mesa.batch", "mesa.export"):      # put the real modules back in place of the stubs
            sys.modules.pop(n, None)
            if self._mods[n] is not _MISSING:
                sys.modules[n] = self._mods[n]
        self.real = importlib.import_module("mesa.batch")
        self._ctx = api.make_ctx

        def offline_ctx(log=None):
            ctx = self._ctx(log)
            ctx.live = False
            return ctx
        api.make_ctx = offline_ctx

    def tearDown(self):
        api.make_ctx = self._ctx
        super().tearDown()

    def ledger(self):
        return (schema.read_json(self.tmp / schema.LEDGER_FILE, {}) or {}).get("openings", {})

    def test_build_export_ship(self):
        self.assertEqual(self.get("/api/batches").json()["batches"], [])
        r = self.post("/api/batch/build")
        self.assertEqual(r.status, 200, r.body[:300])
        b = r.json()
        self.assertRegex(b["batch_id"], api.BATCH_ID)
        self.assertEqual(b["status"], "draft")
        self.assertEqual(b["columns"], schema.load_rules()["output_columns"])
        self.assertEqual(len(b["rows"]), len(b["jobs"]))
        self.assertTrue(b["jobs"], "the fixtures hold 46 qualified jobs")
        self.assertTrue(all(len(row) == 14 for row in b["rows"]))
        self.assertTrue(b["complete"] or b["shortfall_reason"])
        self.assertEqual(sorted(m["id"] for m in b["row_meta"]), sorted(j["id"] for j in b["jobs"]), "every row is matched to its job")
        for row, m in zip(b["rows"], b["row_meta"]):
            self.assertEqual((row[0], row[1]), (m["company"], m["title"]))
        self.assertPlain(json.dumps(b.get("board_report", {})) + b["shortfall_reason"], "batch text")
        bid, ids = b["batch_id"], [j["id"] for j in b["jobs"]]
        self.assertEqual(self.get("/api/batches").json()["batches"][0]["batch_id"], bid)
        self.assertEqual(len(self.get(f"/api/batch/{bid}").json()["jobs"]), len(b["jobs"]))
        csv_body = self.get(f"/api/batch/{bid}/export.csv").body
        self.assertTrue(csv_body.startswith(b"\xef\xbb\xbf"))
        tsv = self.get(f"/api/batch/{bid}/export.tsv").body.decode("utf-8")
        self.assertEqual(tsv.splitlines()[0].split("\t"), b["columns"])
        self.assertTrue(self.get(f"/api/batch/{bid}/export.xlsx").body.startswith(b"PK"))
        r = self.post(f"/api/batch/{bid}/ship", {"expected_ids": ids[1:]})
        self.assertEqual((r.status, r.json()["code"]), (409, "conflict"), "other rows than the ones on screen are never sent")
        self.assertEqual(self.ledger(), {})
        r = self.post(f"/api/batch/{bid}/ship", {"expected_ids": ids, **({} if b["complete"] else {"allow_incomplete": True})})
        self.assertEqual(r.status, 200, r.body[:300]); self.assertEqual(r.json()["status"], "shipped")
        self.assertEqual(len(self.ledger()), len(b["jobs"]))
        self.assertIn(self.post(f"/api/batch/{bid}/ship").status, (200, 409), "sending twice must not crash")
        self.assertEqual(len(self.ledger()), len(b["jobs"]), "sending twice adds nothing")
        self.assertEqual(self.get("/api/jobs").json()["counts"]["sent"], len(b["jobs"]))
        again = self.post("/api/batch/build").json()
        self.assertNotEqual(again["batch_id"], bid, "a sent batch is never rebuilt; the next one gets a new name")
        self.assertFalse({j["id"] for j in again["jobs"]} & {j["id"] for j in b["jobs"]}, "sent openings do not come back")
        self.assertEqual(schema.read_json(FIXTURES / schema.LEDGER_FILE)["openings"], {}, "the fixture folder itself is never written to")

    def test_kept_review_job_reaches_a_real_batch(self):
        review = [j["id"] for j in self.jobs("review")]
        self.edit(schema.JOBS_FILE, lambda d: d.update(jobs=d["jobs"][:10] + d["jobs"][46:53]))
        self.assertEqual(len(self.post("/api/batch/build").json()["jobs"]), 10)
        self.post("/api/decision", {"job_id": review[0], "decision": "keep"})
        r = self.post("/api/batch/build", {"replace": True})
        self.assertEqual(r.status, 200, r.body[:300])
        self.assertIn(review[0], [j["id"] for j in r.json()["jobs"]])

    def test_take_a_row_out_and_undo_sent(self):
        if not (hasattr(self.real, "replace_row") and hasattr(self.real, "unship_batch")):
            self.skipTest("mesa.batch has no replace_row / unship_batch yet")
        b = self.post("/api/batch/build").json()
        bid, ids = b["batch_id"], [j["id"] for j in b["jobs"]]
        self.assertIs(b["can"]["replace"], True)
        r = self.post(f"/api/batch/{bid}/replace", {"job_id": ids[0], "reason": "already closed", "expected_ids": ids})
        self.assertEqual(r.status, 200, r.body[:300])
        after = [j["id"] for j in r.json()["jobs"]]
        self.assertNotIn(ids[0], after); self.assertEqual(len(r.json()["rows"]), len(after))
        again = [j["id"] for j in self.post("/api/batch/build", {"replace": True}).json()["jobs"]]
        self.assertNotIn(ids[0], again, "a row taken out by a person does not come back on a rebuild")
        r = self.post(f"/api/batch/{bid}/ship", {"expected_ids": again, "allow_incomplete": True})
        self.assertEqual(r.status, 200, r.body[:300]); self.assertIs(r.json()["can"]["unship"], True)
        self.assertEqual(len(self.ledger()), len(again))
        r = self.post(f"/api/batch/{bid}/unship")
        self.assertEqual((r.status, r.json()["status"]), (200, "draft"), r.body[:300])
        self.assertEqual(self.ledger(), {}, "undoing 'sent' frees the openings again")


if __name__ == "__main__":
    unittest.main(verbosity=2)
