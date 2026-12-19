"""Tests for mesa/api.py (the dashboard's request handling) and a small smoke test of server.py.

Run:  PYTHONIOENCODING=utf-8 python -m unittest tests.test_api -v

The handlers are called directly, with a temporary MESA_DATA_DIR seeded from tests/fixtures/data.  mesa.batch, mesa.export and
mesa.pipeline are replaced by small stubs so these tests do not depend on other agents' modules and never touch the network;
RealBatchModules at the bottom runs the same flow against the real modules when they are present.
"""
import contextlib, importlib, importlib.util, io, json, os, shutil, sys, tempfile, threading, time, types, unittest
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


# ---------------------------------------------------------------- stubs
def stub_export():
    m = types.ModuleType("mesa.export")
    cols = schema.load_rules()["output_columns"]

    def to_rows(jobs, rules=None, safe=True):
        jobs = jobs["jobs"] if isinstance(jobs, dict) else jobs      # a whole batch is accepted too, as in the real module
        guard = lambda v: "'" + v if safe and isinstance(v, str) and v[:1] in "=+-@" and v else v      # spreadsheet formula guard, as in the real module
        rows = [[j["company"], j["title"], j.get("role"), j.get("level"), ", ".join(j.get("locations") or []), j.get("posted_at"), j.get("age_days"),
                 (j.get("ctc") or {}).get("display"), (j.get("education") or {}).get("label"), "Not found", "Not found", j["source"], j["url"],
                 "; ".join(j.get("notes") or [])] for j in sorted(jobs, key=lambda j: j.get("posted_at") or "", reverse=True)]
        return [list(cols)] + [[guard(v) for v in r] for r in rows]
    m.to_rows = to_rows
    m.to_csv = lambda jobs: "\ufeff" + "\r\n".join(",".join('"%s"' % str(v).replace('"', '""') for v in r) for r in to_rows(jobs)) + "\r\n"
    m.to_tsv = lambda jobs: "\n".join("\t".join(str(v) for v in r) for r in to_rows(jobs))
    m.to_xlsx = lambda jobs, path: Path(path).write_bytes(b"PK\x03\x04 stub workbook")
    return m


def stub_batch():
    m = types.ModuleType("mesa.batch")
    folder = lambda ctx: Path(ctx.data) / schema.BATCH_DIR

    class BatchError(Exception): pass
    class BatchNotFound(BatchError, LookupError): pass
    class BatchShipped(BatchError): pass
    class BatchIncomplete(BatchError): pass
    class LedgerError(BatchError): pass
    m.BatchError, m.BatchNotFound, m.BatchShipped, m.BatchIncomplete, m.LedgerError = BatchError, BatchNotFound, BatchShipped, BatchIncomplete, LedgerError
    m.seen = []

    def build_batch(jobs, ctx, batch_id=None, check=False):
        m.seen.append(("build", check))
        batch_id = batch_id or f"BATCH-{ctx.today.isoformat()}"
        picked = [j for j in jobs if j.get("verdict") == "qualified"][:ctx.rules["batch"]["size"]]
        boards = {}
        for j in picked:
            boards[j["source"]] = boards.get(j["source"], 0) + 1
        b = {"batch_id": batch_id, "created_at": schema.now_iso(), "status": "draft", "complete": len(picked) == ctx.rules["batch"]["size"],
             "shortfall_reason": "" if len(picked) == ctx.rules["batch"]["size"] else f"{len(picked)} of 20: not enough qualified jobs", "boards": boards, "jobs": picked}
        schema.write_json(folder(ctx) / f"{batch_id}.json", b)
        return b

    def load_batch(batch_id, ctx):
        b = schema.read_json(folder(ctx) / f"{batch_id}.json", None)
        if b is None:
            raise BatchNotFound(f"There is no batch called {batch_id}.")
        return b

    def ship_batch(batch_id, ctx, allow_incomplete=False):
        m.seen.append(("ship", allow_incomplete))
        b = load_batch(batch_id, ctx)
        if b["status"] == "shipped":
            raise BatchShipped(f"{batch_id} was already shipped.")
        if not b["complete"] and not allow_incomplete:
            raise BatchIncomplete(f"{batch_id} has {len(b['jobs'])} of 20 openings.")
        b["status"] = "shipped"
        schema.write_json(folder(ctx) / f"{batch_id}.json", b)
        return b

    def list_batches(ctx):
        return [schema.read_json(p) for p in sorted(folder(ctx).glob("BATCH-*.json"))] if folder(ctx).exists() else []
    m.build_batch, m.load_batch, m.ship_batch, m.list_batches = build_batch, load_batch, ship_batch, list_batches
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
        if self.seed:
            for f in FIXTURES.glob("*.json"):
                shutil.copy(f, self.tmp / f.name)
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
    def get(self, path, headers=LOCAL):
        return api.handle("GET", path, headers)

    def post(self, path, payload=None, headers=SAME):
        return api.handle("POST", path, headers, b"" if payload is None else json.dumps(payload).encode("utf-8"))

    def missing(self, name):
        sys.modules[name] = None      # makes "import <name>" raise ImportError, exactly like a module that is not there

    def wait_idle(self):
        for _ in range(200):
            if not api.STATUS["running"]:
                return
            time.sleep(0.02)
        self.fail("refresh thread did not finish")

    def assertApiHeaders(self, r):
        self.assertEqual(r.headers.get("Cache-Control"), "no-store")
        self.assertEqual(r.headers.get("X-Content-Type-Options"), "nosniff")


# ---------------------------------------------------------------- GET shapes
class GetEndpoints(ApiCase):
    def test_jobs(self):
        r = self.get("/api/jobs")
        self.assertEqual(r.status, 200); self.assertApiHeaders(r)
        self.assertTrue(r.headers["Content-Type"].startswith("application/json"))
        d = r.json()
        self.assertEqual(len(d["jobs"]), 93)
        self.assertEqual(d["counts"], {"qualified": 46, "review": 7, "rejected": 40})
        self.assertIs(d["fixture"], True)
        self.assertTrue(d["generated_at"]); self.assertTrue(d["today"])
        j = d["jobs"][0]
        for k in ("id", "title", "company", "url", "role", "level", "locations", "work_mode", "posted_at", "age_days", "ctc", "education", "company_profile", "checks", "verdict", "notes", "source"):
            self.assertIn(k, j)
        self.assertEqual([c["id"] for c in j["checks"]], schema.CHECK_IDS)
        self.assertNotIn("description", j, "the raw JD is not sent to the page")

    def test_jobs_query_string_is_ignored(self):
        self.assertEqual(len(self.get("/api/jobs?x=1").json()["jobs"]), 93)

    def test_health(self):
        r = self.get("/api/health")
        self.assertEqual(r.status, 200); self.assertApiHeaders(r)
        d = r.json()
        self.assertEqual(set(d["boards"]), set(schema.load_rules()["boards"]))
        self.assertEqual(len(d["boards"]), 8)
        for b in d["boards"].values():
            self.assertIn(b["status"], ("ok", "partial", "blocked", "needs_login", "error"))
            self.assertLessEqual({"searches", "pages", "cards", "logged_in"}, set(b["stats"]))
        f = d["funnel"]
        self.assertEqual((f["qualified"], f["review"], f["rejected"]), (46, 7, 40))
        self.assertEqual(sum(f["rejected_by_check"].values()), 40)
        self.assertTrue(d["finished_at"]); self.assertEqual(d["errors"], [])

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
        self.assertEqual(d["cities"], ["Bengaluru", "Mumbai", "Delhi NCR", "Hyderabad", "Pune", "Remote"])
        self.assertNotIn("Chennai", d["cities"])
        self.assertEqual(d["output_columns"], rules["output_columns"]); self.assertEqual(len(d["output_columns"]), 14)
        self.assertEqual(set(d["boards"]), set(rules["boards"]))
        self.assertEqual(d["boards"]["ycombinator"]["label"], "Y Combinator")
        self.assertEqual((d["batch"]["size"], d["batch"]["min_boards"]), (rules["batch"]["size"], rules["batch"]["min_boards"]))
        self.assertEqual(d["checks"], [{"id": c, "label": label} for c, label in schema.CHECKS]); self.assertEqual(len(d["checks"]), 8)
        self.assertFalse(any(k.startswith("_") for k in d["batch"]), "notes meant for developers are not sent to the page")

    def test_status(self):
        r = self.get("/api/status")
        self.assertEqual(r.status, 200); self.assertApiHeaders(r)
        d = r.json()
        self.assertLessEqual({"running", "step", "started", "finished", "error"}, set(d))
        self.assertIs(d["running"], False)

    def test_batches_and_batch(self):
        self.assertEqual(self.get("/api/batches").json(), {"batches": []})
        built = self.post("/api/batch/build")
        self.assertEqual(built.status, 200, built.body)
        bid = built.json()["batch_id"]
        r = self.get("/api/batches")
        self.assertEqual(r.status, 200); self.assertApiHeaders(r)
        (s,) = r.json()["batches"]
        self.assertEqual((s["batch_id"], s["status"], s["count"]), (bid, "draft", 20))
        self.assertNotIn("jobs", s, "the list is a summary")
        r = self.get(f"/api/batch/{bid}")
        self.assertEqual(r.status, 200); self.assertApiHeaders(r)
        b = r.json()
        for k in ("batch_id", "created_at", "status", "complete", "shortfall_reason", "boards", "jobs"):
            self.assertIn(k, b)
        self.assertEqual(len(b["jobs"]), 20)
        self.assertEqual(b["columns"], schema.load_rules()["output_columns"])
        self.assertEqual(len(b["rows"]), 20)
        self.assertTrue(all(len(row) == 14 for row in b["rows"]))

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
        self.assertEqual(d["counts"], {"qualified": 0, "review": 0, "rejected": 0})
        self.assertNotIn("fixture", d)
        r = self.get("/api/health")
        self.assertEqual(r.status, 200)
        self.assertEqual(r.json(), {"started_at": None, "finished_at": None, "boards": {}, "funnel": {}, "errors": []})
        self.assertEqual(self.get("/api/batches").json(), {"batches": []})
        self.assertEqual(self.get("/api/rules").status, 200)
        self.assertEqual(self.get("/api/status").status, 200)
        self.assertEqual(self.get("/").status, 200)

    def test_build_on_first_run_gives_an_honest_shortfall(self):
        r = self.post("/api/batch/build")
        self.assertEqual(r.status, 200)
        b = r.json()
        self.assertEqual(b["jobs"], []); self.assertIs(b["complete"], False); self.assertTrue(b["shortfall_reason"])
        r = self.post(f"/api/batch/{b['batch_id']}/ship")
        self.assertEqual(r.status, 409, "an incomplete batch is not shipped unless the user says so"); self.assertIn("0 of 20", r.json()["error"])
        self.assertEqual(self.post(f"/api/batch/{b['batch_id']}/ship", {"allow_incomplete": True}).json()["status"], "shipped")
        self.assertEqual(self.batch.seen, [("build", False), ("ship", False), ("ship", True)])

    def test_damaged_file_is_reported_not_a_500(self):
        (self.tmp / schema.JOBS_FILE).write_text("{ not json", encoding="utf-8")
        (self.tmp / schema.HEALTH_FILE).write_text("[1, 2]", encoding="utf-8")
        r = self.get("/api/jobs")
        self.assertEqual(r.status, 200)
        self.assertEqual(r.json()["jobs"], []); self.assertIn("could not be read", r.json()["problem"])
        r = self.get("/api/health")
        self.assertEqual(r.status, 200); self.assertEqual(r.json()["boards"], {})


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
            r = self.post(f"/api/batch/{bad}/ship")
            self.assertIn(r.status, (400, 404), bad)
        self.assertEqual(self.get("/api/batch/..%2F..%2Fledger").status, 400)
        self.assertEqual(self.get("/api/batch/nope").status, 400)

    def test_bad_ids_never_reach_the_batch_module(self):
        seen = []
        self.batch.load_batch = lambda batch_id, ctx: seen.append(batch_id)
        self.batch.ship_batch = lambda batch_id, ctx: seen.append(batch_id)
        for bad in self.BAD_IDS:
            self.get(f"/api/batch/{bad}"); self.get(f"/api/batch/{bad}/export.xlsx"); self.post(f"/api/batch/{bad}/ship")
        self.assertEqual(seen, [])

    def test_unknown_but_valid_batch_is_404(self):
        for p in ("/api/batch/BATCH-1999-01-01", "/api/batch/BATCH-1999-01-01/export.csv"):
            r = self.get(p)
            self.assertEqual(r.status, 404); self.assertIn("error", r.json()); self.assertApiHeaders(r)
        self.assertEqual(self.post("/api/batch/BATCH-1999-01-01/ship").status, 404)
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


# ---------------------------------------------------------------- cross-origin
class CrossOrigin(ApiCase):
    POSTS = ("/api/batch/build", "/api/refresh", "/api/batch/BATCH-2026-12-19/ship", "/api/export")

    def refused(self, headers):
        for p in self.POSTS:
            r = self.post(p, {"ids": []}, headers)
            self.assertEqual(r.status, 403, (p, headers)); self.assertIn("error", r.json()); self.assertApiHeaders(r)
        self.assertEqual(self.pipeline.calls, [])
        self.assertFalse((self.tmp / schema.BATCH_DIR).exists(), "a refused request must not build anything")

    def test_other_website_is_refused(self):
        self.refused({"Host": "localhost:8766", "Origin": "https://evil.example"})
        self.refused({"Host": "localhost:8766", "Origin": "null"})
        self.refused({"Host": "localhost:8766", "Referer": "https://evil.example/page"})
        self.refused({"Host": "localhost:8766", "Origin": "http://localhost.evil.example:8766"})

    def test_other_local_port_is_refused(self):
        self.refused({"Host": "localhost:8766", "Origin": "http://localhost:3000"})
        self.refused({"Host": "localhost:8766", "Origin": "http://127.0.0.1:8766"})

    def test_made_up_host_name_is_refused(self):
        self.refused({"Host": "evil.example:8766", "Origin": "http://evil.example:8766"})
        self.refused({"Origin": "http://localhost:8766"})
        self.refused({})
        self.assertEqual(self.get("/api/jobs", {"Host": "evil.example"}).status, 403)
        self.assertEqual(self.get("/", {"Host": "evil.example:8766"}).status, 403)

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

    def test_failed_run_reports_the_error_and_releases_the_guard(self):
        self.pipeline.fail = RuntimeError("Run not published: 2 qualified jobs break an invariant.")
        self.pipeline.gate.set()
        with contextlib.redirect_stderr(io.StringIO()):      # the server prints the traceback; keep the test output readable
            self.assertEqual(self.post("/api/refresh").status, 202); self.wait_idle()
        s = self.get("/api/status").json()
        self.assertIs(s["running"], False); self.assertEqual(s["error"], "Run not published: 2 qualified jobs break an invariant.")
        self.pipeline.fail = None
        self.assertEqual(self.post("/api/refresh").status, 202); self.wait_idle()
        self.assertIsNone(self.get("/api/status").json()["error"])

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
        r = self.post("/api/refresh")
        self.assertEqual(r.status, 503); self.assertIn("error", r.json()); self.assertApiHeaders(r)
        self.assertIs(self.get("/api/status").json()["running"], False)

    def test_refresh_can_be_switched_off(self):
        os.environ["MESA_DISABLE_REFRESH"] = "1"
        try:
            self.assertEqual(self.post("/api/refresh").status, 503)
        finally:
            del os.environ["MESA_DISABLE_REFRESH"]
        self.assertEqual(self.pipeline.calls, [])


# ---------------------------------------------------------------- missing modules
class MissingModules(ApiCase):
    def test_503_when_the_batch_module_is_not_there(self):
        self.missing("mesa.batch")
        for r in (self.get("/api/batches"), self.get("/api/batch/BATCH-2026-12-19"), self.get("/api/batch/BATCH-2026-12-19/export.csv"),
                  self.post("/api/batch/build"), self.post("/api/batch/BATCH-2026-12-19/ship")):
            self.assertEqual(r.status, 503); self.assertApiHeaders(r)
            self.assertTrue(r.headers["Content-Type"].startswith("application/json"))
            self.assertIn("not installed yet", r.json()["error"])
        for p in ("/api/jobs", "/api/health", "/api/rules", "/api/status", "/"):
            self.assertEqual(self.get(p).status, 200, p)

    def test_503_for_exports_when_the_export_module_is_not_there(self):
        bid = self.post("/api/batch/build").json()["batch_id"]
        self.missing("mesa.export")
        for fmt in ("csv", "tsv", "xlsx"):
            r = self.get(f"/api/batch/{bid}/export.{fmt}")
            self.assertEqual(r.status, 503); self.assertIn("error", r.json())
        self.assertEqual(self.post("/api/export", {"ids": [], "format": "csv"}).status, 503)
        r = self.get(f"/api/batch/{bid}")
        self.assertEqual(r.status, 200, "the batch itself still loads")
        self.assertNotIn("rows", r.json())

    def test_unexpected_failure_is_a_json_500(self):
        def boom(ctx):
            raise OSError("disk unplugged")
        self.batch.list_batches = boom
        with contextlib.redirect_stderr(io.StringIO()):
            r = self.get("/api/batches")
        self.assertEqual(r.status, 500); self.assertIn("error", r.json()); self.assertApiHeaders(r)


# ---------------------------------------------------------------- build, ship, export
class BatchFlow(ApiCase):
    def test_build_then_ship(self):
        r = self.post("/api/batch/build")
        self.assertEqual(r.status, 200); self.assertApiHeaders(r)
        b = r.json()
        self.assertEqual((b["status"], b["complete"], len(b["jobs"]), len(b["rows"])), ("draft", True, 20, 20))
        self.assertTrue(all(j["verdict"] == "qualified" for j in b["jobs"]))
        self.assertIn("description", b["jobs"][0], "the builder is given the full jobs")
        r = self.post(f"/api/batch/{b['batch_id']}/ship")
        self.assertEqual(r.status, 200); self.assertEqual(r.json()["status"], "shipped")
        again = self.post(f"/api/batch/{b['batch_id']}/ship")
        self.assertEqual(again.status, 409); self.assertIn("already shipped", again.json()["error"])
        self.assertEqual(self.get("/api/batches").json()["batches"][0]["status"], "shipped")

    def test_page_rows_are_not_formula_guarded_but_files_are(self):
        d = schema.read_json(self.tmp / schema.JOBS_FILE)
        d["jobs"][0]["title"] = "- Growth Manager"
        schema.write_json(self.tmp / schema.JOBS_FILE, d)
        b = self.post("/api/batch/build").json()
        self.assertIn("- Growth Manager", [r[1] for r in b["rows"]], "on screen the title is shown exactly as posted")
        tsv = self.get(f"/api/batch/{b['batch_id']}/export.tsv").body.decode("utf-8")
        self.assertIn("	'- Growth Manager	", tsv, "in the file a leading ' stops a spreadsheet reading it as a formula")

    def test_link_check_only_when_asked(self):
        self.post("/api/batch/build"); self.post("/api/batch/build", {"check": True}); self.post("/api/batch/build", {"check": "yes"})
        self.assertEqual(self.batch.seen, [("build", False), ("build", True), ("build", False)])

    def test_batch_module_errors_become_plain_messages(self):
        def raiser(exc):
            def f(*a, **k):
                raise exc
            return f
        self.batch.build_batch = raiser(self.batch.BatchShipped("BATCH-1 was already shipped and cannot be rebuilt."))
        r = self.post("/api/batch/build")
        self.assertEqual((r.status, r.json()["error"]), (409, "BATCH-1 was already shipped and cannot be rebuilt."))
        self.batch.list_batches = raiser(self.batch.LedgerError("The ledger file is damaged."))
        r = self.get("/api/batches")
        self.assertEqual((r.status, r.json()["error"]), (500, "The ledger file is damaged."))
        InvalidBatchId = type("InvalidBatchId", (self.batch.BatchError, ValueError), {})
        self.batch.load_batch = raiser(InvalidBatchId("bad"))
        self.assertEqual(self.get("/api/batch/BATCH-1").status, 400)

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
        ids = [j["id"] for j in self.get("/api/jobs").json()["jobs"] if j["verdict"] == "qualified"][:5]
        r = self.post("/api/export", {"ids": ids + ["nope:1"], "format": "tsv"})
        self.assertEqual(r.status, 200)
        self.assertEqual(r.headers["Content-Type"], "text/tab-separated-values; charset=utf-8")
        self.assertRegex(r.headers["Content-Disposition"], r'^attachment; filename="mesa_jobs_\d{4}-\d\d-\d\d\.tsv"$')
        lines = r.body.decode("utf-8").split("\n")
        self.assertEqual(len(lines), 6); self.assertEqual(len(lines[0].split("\t")), 14)
        self.assertEqual(self.post("/api/export", {"ids": ids}).headers["Content-Type"], "text/csv; charset=utf-8")
        self.assertTrue(self.post("/api/export", {"ids": ids, "format": "xlsx"}).body.startswith(b"PK"))
        for bad in ({"ids": "all"}, {"ids": [1, 2]}, {"ids": ids, "format": "pdf"}, {}):
            self.assertEqual(self.post("/api/export", bad).status, 400, bad)


# ---------------------------------------------------------------- server.py
class ServerSmoke(ApiCase):
    def test_default_port_and_local_only(self):
        import server
        self.assertEqual(server.DEFAULT_PORT, 8765)
        srv = server.Server(("127.0.0.1", 0), server.Handler)      # port 0 = any free port; never 8765
        t = threading.Thread(target=srv.serve_forever, daemon=True); t.start()
        try:
            host, port = srv.server_address
            self.assertEqual(host, "127.0.0.1")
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
        finally:
            srv.shutdown(); srv.server_close(); t.join(5)


# ---------------------------------------------------------------- the real modules, when present
def _real(name):
    try:
        return importlib.util.find_spec(name) is not None
    except (ImportError, ValueError):
        return False


@unittest.skipUnless(_real("mesa.batch") and _real("mesa.export"), "mesa.batch / mesa.export are not written yet")
class RealBatchModules(ApiCase):
    """The same flow through Agent D's real modules (offline: the fixture links are never fetched)."""

    def setUp(self):
        super().setUp()
        for n in ("mesa.batch", "mesa.export"):      # put the real modules back in place of the stubs
            sys.modules.pop(n, None)
            if self._mods[n] is not _MISSING:
                sys.modules[n] = self._mods[n]
        self._ctx = api.make_ctx

        def offline_ctx(log=None):
            ctx = self._ctx(log)
            ctx.live = False
            return ctx
        api.make_ctx = offline_ctx

    def tearDown(self):
        api.make_ctx = self._ctx
        super().tearDown()

    def test_build_export_ship(self):
        self.assertEqual(self.get("/api/batches").json(), {"batches": []})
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
        bid = b["batch_id"]
        self.assertEqual(self.get("/api/batches").json()["batches"][0]["batch_id"], bid)
        self.assertEqual(len(self.get(f"/api/batch/{bid}").json()["jobs"]), len(b["jobs"]))
        csv_body = self.get(f"/api/batch/{bid}/export.csv").body
        self.assertTrue(csv_body.startswith(b"\xef\xbb\xbf"))
        tsv = self.get(f"/api/batch/{bid}/export.tsv").body.decode("utf-8")
        self.assertEqual(tsv.splitlines()[0].split("\t"), b["columns"])
        self.assertTrue(self.get(f"/api/batch/{bid}/export.xlsx").body.startswith(b"PK"))
        r = self.post(f"/api/batch/{bid}/ship", None if b["complete"] else {"allow_incomplete": True})
        self.assertEqual(r.status, 200, r.body[:300]); self.assertEqual(r.json()["status"], "shipped")
        ledger = schema.read_json(self.tmp / schema.LEDGER_FILE, {})
        self.assertEqual(len(ledger.get("openings", {})), len(b["jobs"]))
        self.assertIn(self.post(f"/api/batch/{bid}/ship").status, (200, 409), "shipping twice must not crash")
        self.assertEqual(len(schema.read_json(self.tmp / schema.LEDGER_FILE)["openings"]), len(b["jobs"]), "shipping twice adds nothing")
        again = self.post("/api/batch/build").json()
        self.assertNotEqual(again["batch_id"], bid, "a shipped batch is never rebuilt; the next one gets a new name")
        self.assertFalse({j["id"] for j in again["jobs"]} & {j["id"] for j in b["jobs"]}, "shipped openings do not come back")
        self.assertEqual(schema.read_json(FIXTURES / schema.LEDGER_FILE)["openings"], {}, "the fixture folder itself is never written to")


if __name__ == "__main__":
    unittest.main(verbosity=2)
