import hashlib
import http.client
import io
import importlib.util
import json
import os
import runpy
import shutil
import statistics
import tempfile
import threading
import time
import unittest
from contextlib import ExitStack, contextmanager
from http.cookies import SimpleCookie
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("dashboard", ROOT / "server.py")
app = importlib.util.module_from_spec(spec)
spec.loader.exec_module(app)
FIXTURES = ROOT / "fixtures" / "lab"


def digests(folder=FIXTURES):
    return {p.relative_to(folder): hashlib.sha256(p.read_bytes()).digest()
            for p in folder.rglob("*") if p.is_file()}


def setUpModule():
    before = digests()

    def verify():
        if before != digests():
            raise AssertionError("Fixture files changed during the test suite.")

    unittest.addModuleCleanup(verify)


@contextmanager
def copy_lab():
    with tempfile.TemporaryDirectory(dir=ROOT) as directory:
        yield shutil.copytree(FIXTURES, Path(directory) / "lab")


@contextmanager
def serve(lab):
    with app.Dashboard(lab, 0) as server:
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": .05})
        thread.start()
        try:
            yield server
        finally:
            server.shutdown()
            thread.join()


def fetch(server, path):
    connection = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=6)
    try:
        connection.request("GET", path, headers={"Cookie": f"dashboard={server.session}"})
        response = connection.getresponse()
        return response.status, response.getheader("Content-Type"), response.read()
    finally:
        connection.close()


def find(rows, tag):
    return next(r for r in rows if r["tag"] == tag)


class Fixtures(unittest.TestCase):
    def test_generator_reproduces_bundled_lab(self):
        make = runpy.run_path(str(ROOT / "tools" / "make_fixtures.py"))["make"]
        with tempfile.TemporaryDirectory(dir=ROOT) as temp:
            first, second = Path(temp) / "first", Path(temp) / "second"
            make(first)
            make(second)
            self.assertEqual(digests(first), digests(second))
            self.assertEqual(digests(first), digests())

    def test_default_lab(self):
        with patch.dict(os.environ):
            os.environ.pop("CX_LAB", None)
            self.assertEqual(app.parse_args([]).lab, Path.home() / "codex-lab")
            os.environ["CX_LAB"] = str(ROOT / "example-lab")
            self.assertEqual(app.parse_args([]).lab, ROOT / "example-lab")

    def test_allowance_reset_uses_year_of_nearby_reading(self):
        fields = dict(ended="2026-12-31T12:00:00", plan_usage="weekly 10% used, resets Fri 01 Jan 11:00")
        self.assertTrue(app.allowance(fields)["reset_at"].startswith("2027-01-01T11:00:00"))
        fields["ended"] = "2027-01-01T11:02:00"
        self.assertTrue(app.allowance(fields)["reset_at"].startswith("2027-01-01T11:00:00"))

    def test_hour_boundary_and_side_recency(self):
        now = 9000
        def run(start, issued, usage_at, tokens, step, resume=None):
            return dict(started=app.iso(start), has_brief=issued, resumed_from=resume,
                        usage_at=usage_at, last_step_at=step,
                        tokens=dict(input_tokens=tokens, cached_input_tokens=tokens, output_tokens=2))
        rows = [run(100, True, now-3600, 1000, 300),
                run(400, True, now-3599, 50, 800),
                run(900, False, now, 10, None, "parent"),
                run(now, False, now+1, 1000, None)]
        activity = app.channel_activity(rows, [], now)
        self.assertEqual(activity["tokens_last_hour"], 64)
        self.assertEqual(activity["last_brief_at"], 900)
        self.assertEqual(activity["last_claude_at"], 900)
        self.assertEqual(activity["last_codex_at"], 800)
        checks = [dict(when=app.iso(1000)), dict(when=app.iso(now+1))]
        self.assertEqual(app.channel_activity(rows, checks, now)["last_claude_at"], 1000)
        self.assertIsNone(app.channel_activity([], [], now)["last_codex_at"])

    def test_log_growth_uses_elapsed_time_and_settles_on_quiet_scan(self):
        position = [10.]
        with tempfile.TemporaryDirectory(dir=ROOT) as directory:
            folder = Path(directory) / "runs" / "handoff"
            folder.mkdir(parents=True)
            events = folder / "events.jsonl"
            line = b'{"type":"item.started","item":{"id":"c","type":"command_execution","command":"work"}}\n'
            events.write_bytes(line)
            lab = app.Lab(directory, clock=lambda: position[0])
            def row():
                return lab.snapshot("handoff")
            self.assertEqual(row()["event_bytes_per_second"], 0)
            initial_step = row()["last_step_at"]
            with events.open("ab") as stream:
                stream.write(b'{"type":"turn.started"}\n')
            position[0] += 2
            lab.refresh()
            self.assertEqual(row()["event_bytes_per_second"], len(b'{"type":"turn.started"}\n')/2)
            self.assertEqual(row()["last_step_at"], initial_step)
            generation = lab.generation
            position[0] += 1
            lab.refresh()
            self.assertEqual(row()["event_bytes_per_second"], 0)
            self.assertGreater(lab.generation, generation)
            events.write_bytes(b"")
            position[0] += 1
            lab.refresh()
            self.assertEqual(row()["event_bytes_per_second"], 0)

    def test_demo_motion_and_routes(self):
        position = [0.]
        lab = app.Lab(FIXTURES, True, clock=lambda: position[0])
        # Exercise the HTTP request handler without opening a listening socket.
        for path in ("/", "/api/state"):
            sock = Mock()
            sock.makefile.return_value = io.BytesIO(
                f"GET {path} HTTP/1.1\r\nHost: localhost:5191\r\nCookie: dashboard=test\r\n\r\n".encode())
            app.Handler(sock, ("127.0.0.1", 1), SimpleNamespace(
                lab=lab, server_port=5191, session="test", browser_host="test.localhost"))
            output = b"".join(call.args[0] for call in sock.sendall.call_args_list)
            head, body = output.split(b"\r\n\r\n", 1)
            self.assertIn(b"200 OK", head)
            if path == "/":
                self.assertIn(b'id="motion"', body)
            else:
                self.assertEqual(json.loads(body)["mode"], "demo")
        position[0] = 3.2
        busy = lab.snapshot(initial=True)
        self.assertGreater(busy["initial_detail"]["event_bytes_per_second"], 0)
        self.assertEqual(busy["activity"]["last_codex_at"], lab.replay.anchor+3)
        position[0] = 62
        quiet = lab.snapshot(initial=True)
        self.assertEqual(quiet["initial_detail"]["status"], "running")
        self.assertEqual(quiet["initial_detail"]["event_bytes_per_second"], 0)
        self.assertIsNone(quiet["active_wait"])
        self.assertEqual(quiet["activity"]["last_claude_at"], lab.replay.anchor+61)
        self.assertGreater(quiet["activity"]["tokens_last_hour"], 0)

    def test_empty_undated_folder_starts_and_gains_a_brief(self):
        self.assertEqual(app.timestamp(app.iso(0)), 0)
        with tempfile.TemporaryDirectory(dir=ROOT) as directory:
            folder = Path(directory)
            runs = folder / "runs"
            runs.mkdir()
            lab = app.Lab(folder)
            with serve(lab) as server:
                with lab.condition:
                    generation = lab.generation
                    run = runs / "new-handoff"
                    run.mkdir()
                    self.assertTrue(lab.condition.wait_for(lambda: lab.generation > generation, timeout=5))
                status, _, payload = fetch(server, "/api/state")
                self.assertEqual(status, 200)
                state = json.loads(payload)
                self.assertEqual(state["live"], [run.name])
                first = state["initial_detail"]
                self.assertEqual(first["status"], "starting")
                self.assertAlmostEqual(app.timestamp(first["started"]), run.stat().st_mtime, delta=.01)
                self.assertFalse(first["has_brief"])
                self.assertEqual(first["buds"], [])
                with lab.condition:
                    generation = lab.generation
                    (run / "brief.md").write_text("Begin the handoff.", encoding="utf-8")
                    self.assertTrue(lab.condition.wait_for(lambda: lab.generation > generation, timeout=5))
                detail = lab.snapshot(run.name)
                self.assertEqual(detail["started"], first["started"])
                self.assertEqual(detail["status"], "running")
                self.assertTrue(detail["has_brief"] and server.watcher.is_alive())

    def test_growth_buds_match_steps(self):
        lab = app.Lab(FIXTURES)
        for row in lab.snapshot()["runs"]:
            steps = lab.snapshot(row["name"])["steps"]
            self.assertEqual(len(row["buds"]), len(steps))
            for (kind, weight, exit_code), step in zip(row["buds"], steps):
                self.assertEqual(kind, step["type"])
                self.assertEqual(exit_code, step.get("exit_code"))
                if kind == "command_execution":
                    self.assertEqual(weight, len(step.get("aggregated_output") or ""))
                elif kind == "file_change":
                    self.assertEqual(weight, len(step["changes"]))

    def test_replayed_resume_grows_from_recorded_parent(self):
        seconds = [0.]
        lab = app.Lab(FIXTURES, True, clock=lambda: seconds[0])
        source = lab.replay.resume
        name = source.folder.name
        self.assertNotIn(name, [r["name"] for r in lab.snapshot()["runs"]])
        seconds[0] = 61
        state = lab.snapshot(initial=True)
        first = state["initial_detail"]
        self.assertEqual(first["name"], name)
        self.assertEqual(first["status"], "running")
        self.assertEqual(first["buds"], [])
        self.assertEqual(first["resumed_from"], source.fields["resumed_from"])
        self.assertIn(first["resumed_from"], [r["name"] for r in first["related"]])
        seconds[0] = 66
        middle = lab.snapshot(name)
        self.assertGreater(len(middle["buds"]), 0)
        self.assertEqual(middle["steps"], source.detail()["steps"][:len(middle["buds"])])
        self.assertFalse(middle["has_report"])
        seconds[0] = 71
        end = lab.snapshot(name)
        self.assertEqual(end["report"], source.detail()["report"])
        self.assertEqual(end["buds"], source.buds)
        self.assertEqual(lab.snapshot()["live"], [])

    def test_model_usage_and_sessions(self):
        state = app.Lab(FIXTURES).snapshot()
        sources = {}
        for folder in (FIXTURES / "runs").iterdir():
            meta = folder / "meta.json"
            source = meta if meta.exists() else folder / "start.json"
            fields = json.loads(source.read_text(encoding="utf-8-sig"))
            if fields["started"].startswith(state["day"]):
                sources[folder.name] = fields
        for model, metrics in state["totals"]["by_model"].items():
            rows = [r for r in sources.values() if r["model"] == model]
            finished = [r for r in rows if r.get("ended")]
            tokens = [r.get("usage", {}) for r in rows]
            sums = {k:sum(t.get(k, 0) for t in tokens) for k in
                    ("input_tokens", "cached_input_tokens", "output_tokens", "reasoning_output_tokens")}
            self.assertEqual(metrics["runs"], len(rows))
            self.assertEqual(metrics["success_rate"], sum(r["completed"] and r["exit_code"] == 0
                                                         for r in finished) / len(finished))
            self.assertEqual(metrics["median_seconds"], statistics.median(r["seconds"] for r in finished))
            self.assertEqual(metrics["cache_hit_rate"], sums["cached_input_tokens"] / sums["input_tokens"])
            self.assertEqual(metrics["reasoning_share"], sums["reasoning_output_tokens"] / sums["output_tokens"])
            self.assertEqual(metrics["effort"], {e:sum(r["effort"] == e for r in rows) for e in {r["effort"] for r in rows}})
            self.assertEqual(metrics["waits"], sum(len(r.get("waits", [])) for r in rows))
        sessions = state["usage"]["sessions"]
        self.assertEqual(sum(s["briefs"] for s in sessions), len(sources))
        self.assertEqual(sum(s["followups"] for s in sessions), sum(bool(r.get("resumed_from")) for r in sources.values()))
        self.assertEqual(sum(s["checks"] for s in sessions), sum(c["when"].startswith(state["day"]) for c in state["checks"]))
        sample = find(state["runs"], "retry-window")
        self.assertEqual(next(s for s in sessions if s["session"] == sample["claude_session"])["briefs"], 1)

    def test_token_series_and_allowance_history(self):
        state = app.Lab(FIXTURES).snapshot()
        usage = state["usage"]
        self.assertEqual([p["name"] for p in usage["token_series"]],
                         [r["name"] for r in reversed(state["runs"]) if r["started"].startswith(state["day"])])
        expected = []
        for point in usage["token_series"]:
            folder = FIXTURES / "runs" / point["name"]
            meta = folder / "meta.json"
            fields = json.loads((meta if meta.exists() else folder / "start.json").read_text(encoding="utf-8-sig"))
            tokens = fields.get("usage", {})
            self.assertEqual(point["model"], fields["model"])
            self.assertEqual(point["cached"], tokens.get("cached_input_tokens", 0))
            self.assertEqual(point["reasoning"], tokens.get("reasoning_output_tokens", 0))
            self.assertEqual(point["fresh"] + point["cached"], tokens.get("input_tokens", 0))
            self.assertEqual(point["output"] + point["reasoning"], tokens.get("output_tokens", 0))
            plan = fields.get("plan_usage", "")
            if "% used, resets " in plan:
                window, value = plan.split(" ", 1)
                figure, resets = value.split("% used, resets ")
                expected.append((point["name"],window,float(figure),resets))
        history = usage["allowance_history"]
        self.assertEqual([p["when"] for p in history], sorted(p["when"] for p in history))
        self.assertCountEqual(expected, [(p["name"],p["window"],p["percent"],p["resets"]) for p in history])

    def test_handback_words_and_threads(self):
        lab = app.Lab(FIXTURES)
        state = lab.snapshot()
        replies = []
        for row in state["usage"]["handbacks"]:
            folder = FIXTURES / "runs" / row["name"]
            self.assertEqual(row["brief"], len((folder / "brief.md").read_text(encoding="utf-8-sig").split()))
            report = folder / "last.md"
            words = len(report.read_text(encoding="utf-8-sig").split()) if report.exists() else None
            self.assertEqual(row["report"], words)
            if words is not None:
                replies.append(words)
        self.assertEqual(state["usage"]["median_report_words"], statistics.median(replies))
        resume = next(r for r in state["runs"] if r["resumed_from"])
        self.assertIn(resume["resumed_from"], [r["name"] for r in lab.snapshot(resume["name"])["related"]])
        self.assertIn(resume["name"], [r["name"] for r in lab.snapshot(resume["thread_root"])["related"]])

    def test_observed_activity_window(self):
        with copy_lab() as folder:
            clock = [3000.]
            lab = app.Lab(folder, clock=lambda:clock[0])
            self.assertFalse(any(lab.snapshot()["activity"]["bins"]))
            events = next((folder / "runs").glob("*-live-handoff/events.jsonl"))
            with events.open("a", encoding="utf-8") as stream:
                stream.write('{"type":"turn.started"}\n{"type":"turn.')
            lab.refresh()
            self.assertEqual(lab.snapshot()["activity"]["per_minute"], 1)
            clock[0] += 10
            with events.open("a", encoding="utf-8") as stream:
                stream.write('started"}\n{}\n')
            lab.refresh()
            activity = lab.snapshot()["activity"]
            self.assertEqual(activity["bins"][-2:], [1,1])
            self.assertEqual(activity["hero_per_minute"], 2)
            clock[0] += 61
            self.assertEqual(lab.snapshot()["activity"]["per_minute"], 0)
            clock[0] += 1800
            lab.refresh()
            self.assertEqual(sum(lab.snapshot()["activity"]["bins"]), 0)

    def test_status_steps_and_totals(self):
        with copy_lab() as folder:
            running = next((folder / "runs").glob("*-live-handoff"))
            (running / "events.jsonl").touch()
            lab = app.Lab(folder)
            state = lab.snapshot()
            rows = state["runs"]
            self.assertEqual(len(rows), 8)
            self.assertEqual(state["live"], [running.name])
            self.assertEqual([r["started"] for r in rows], sorted((r["started"] for r in rows), reverse=True))
            for row in rows:
                expected = {"timeout-check": "failed", "live-handoff": "running"}.get(row["tag"], "ok")
                self.assertEqual(row["status"], expected)
                # Derive a separate inventory of logical items from the raw stream.
                events = (folder / "runs" / row["name"] / "events.jsonl").read_text(encoding="utf-8-sig")
                items = [json.loads(line).get("item", {}) for line in events.splitlines()]
                ids = list(dict.fromkeys(i["id"] for i in items if i and
                                         "deny-read glob" not in i.get("message", "").lower()))
                detail = lab.snapshot(row["name"])
                self.assertTrue(ids)
                self.assertEqual([s["id"] for s in detail["steps"]], ids)
                self.assertTrue(detail["brief"])
                self.assertFalse(any(detail["truncated"].values()))
            retry = find(rows, "retry-window")
            self.assertEqual([w["seconds"] for w in lab.snapshot(retry["name"])["wait_events"]], [282, 96])
            self.assertTrue(all(w["status"] == "429 Too Many Requests" for w in retry["wait_marks"]))
            self.assertEqual(lab.snapshot(find(rows, "timeout-check")["name"])["report"], "")
            self.assertEqual(state["allowance"]["percent"], 18.5)
            today = [r for r in rows if r["started"].startswith(state["day"])]
            totals = state["totals"]
            self.assertEqual(totals["runs"], len(today))
            self.assertEqual(totals["tokens_in"], sum(r["tokens"].get("input_tokens", 0) for r in today))
            self.assertEqual(totals["runs"], sum(m["runs"] for m in totals["by_model"].values()))
            self.assertEqual(totals["longest_wait"], 282)
            self.assertEqual(totals["failures"], 1)
            self.assertIn("codex_version", state["selftest"])

    def test_stopped_then_resumed_activity(self):
        with copy_lab() as folder:
            run = next((folder / "runs").glob("*-live-handoff"))
            stale = time.time() - 1201
            for file in run.iterdir():
                os.utime(file, (stale, stale))
            lab = app.Lab(folder)
            self.assertEqual(lab.snapshot(run.name)["status"], "stopped")
            (run / "events.jsonl").touch()
            lab.refresh()
            self.assertEqual(lab.snapshot(run.name)["status"], "running")

    def test_check_attribution(self):
        with copy_lab() as folder:
            rows = sorted((r for r in app.Lab(folder).snapshot()["runs"] if r["ended"]), key=lambda r: r["ended"])
            for r in rows:
                p = folder / "runs" / r["name"] / "meta.json"
                meta = json.loads(p.read_text(encoding="utf-8-sig"))
                meta["dir"] = r"C:\Example\Shared"
                p.write_text(json.dumps(meta), encoding="utf-8")
            checks = [dict(dir="c:/example/shared", when=r["ended"], command="verify", exit=0) for r in rows]
            (folder / "fenced.jsonl").write_text("\n".join(map(json.dumps, checks)), encoding="utf-8")
            lab = app.Lab(folder)
            for r in rows:
                self.assertEqual(lab.snapshot(r["name"])["checks"], 1)
            self.assertEqual(lab.snapshot()["checks"][0]["run"], rows[-1]["name"])

    def test_wait_units_and_partial_events(self):
        log = "\x1b[33mretrying sampling request (1/5 in 125ms)\x1b[0m... last status: 429 Too Many Requests"
        waits = app.parse_waits(log + "\n" + log.replace("125ms", "500µs"), {}, 0)
        self.assertEqual([w["seconds"] for w in waits], [.125, .0005])
        item = dict(type="command_execution", id="a", command="check")
        text = json.dumps(dict(type="item.started", item=item)) + '\n{"item":'
        steps, _, malformed = app.parse_steps(text)
        self.assertEqual(malformed, 1)
        self.assertEqual(steps, [dict(item, phase="started")])

    def test_caps_and_missing_fields(self):
        with tempfile.TemporaryDirectory(dir=ROOT) as directory:
            folder = Path(directory)
            run = folder / "runs" / "minimal"
            run.mkdir(parents=True)
            for file, cap in (("brief.md", app.TEXT_CAP), ("last.md", app.TEXT_CAP),
                              ("events.jsonl", app.EVENT_CAP), ("stderr.txt", app.LOG_CAP)):
                (run / file).write_bytes(b"x" * (cap + 1))
            lab = app.Lab(folder)
            detail = lab.snapshot(run.name)
            self.assertTrue(all(detail["truncated"][key] for key in ("brief", "report", "events", "stderr")))
            self.assertEqual(len(detail["brief"]), app.TEXT_CAP)
            self.assertEqual(len(detail["report"]), app.TEXT_CAP)
            self.assertIsNone(lab.snapshot()["allowance"])

    def test_metadata_skip_and_recovery(self):
        with tempfile.TemporaryDirectory(dir=ROOT) as directory:
            folder = Path(directory)
            run = folder / "runs" / "sample"
            run.mkdir(parents=True)
            data = b'{"ok":true,"model":"example","outcome":"exit"}'.ljust(app.METADATA_CAP)
            files = (run / "start.json", run / "meta.json", folder / "selftest.json")
            for path in files:
                path.write_bytes(data + b" ")
            lab = app.Lab(folder)
            detail = lab.snapshot(run.name)
            self.assertEqual(detail["fields"], {})
            self.assertTrue(detail["truncated"]["meta"] and detail["truncated"]["start"])
            state = lab.snapshot()
            self.assertIsNone(state["selftest"]["ok"])
            for path in files:
                self.assertTrue(any(path.name in note for note in state["notices"]))
                path.write_bytes(data)
            lab.refresh()
            self.assertTrue(lab.snapshot()["selftest"]["ok"])
            self.assertEqual(lab.snapshot(run.name)["model"], "example")
            self.assertEqual(lab.snapshot()["notices"], [])

    def test_check_history_byte_and_record_limits(self):
        with tempfile.TemporaryDirectory(dir=ROOT) as directory:
            folder = Path(directory)
            path = folder / "fenced.jsonl"
            rows = [json.dumps(dict(seq=i, when="2026-11-25T12:00:00")) for i in range(5001)]
            # A future date outside the byte window must never enter the result.
            prefix = '{"when":"2099-01-01","seq":-1}\n' + '{"padding":"' + 'x'*app.CHECK_CAP + '"}\n'
            path.write_text(prefix + rows[-1], encoding="utf-8")
            lab = app.Lab(folder)
            self.assertEqual([c["seq"] for c in lab.snapshot()["checks"]], [5000])
            self.assertTrue(lab.snapshot()["notices"])
            path.write_text("\n".join(rows), encoding="utf-8")
            lab.refresh()
            state = lab.snapshot()
            self.assertTrue(state["notices"])
            self.assertEqual([c["seq"] for c in state["checks"]], list(range(5000, 0, -1)))

    def test_watcher_counts_bad_lines_and_continues(self):
        def event(item):
            return {"type": "item.completed", "item": item}

        bad = [[], {}, dict(type="thread.started", thread_id=[]), event("bad"),
               event(dict(type="agent_message", text="bad", id=[])),
               event(dict(type="agent_message", text="bad", extra=float("nan"))),
               event(dict(type="file_change", changes=[1])), event(dict(type="error", message={})),
               event(dict(type="command_execution", command="check", aggregated_output=7)),
               dict(type="turn.completed", usage=["bad"]),
               dict(type="turn.completed", usage={"input_tokens": "bad"})]
        good = event(dict(type="agent_message", text="ok"))
        with tempfile.TemporaryDirectory(dir=ROOT) as directory:
            folder = Path(directory)
            run = folder / "runs" / "sample"
            run.mkdir(parents=True)
            lab = app.Lab(folder)
            with serve(lab) as server:
                with lab.condition:
                    generation = lab.generation
                    (run / "events.jsonl").write_text("\n".join(map(json.dumps, [good, *bad])) + "\n{",
                                                      encoding="utf-8")
                    self.assertTrue(lab.condition.wait_for(lambda: lab.generation > generation, timeout=5))
                detail = json.loads(fetch(server, "/api/run/sample")[2])
                self.assertEqual(detail["malformed_events"], len(bad) + 1)
                self.assertEqual([step["text"] for step in detail["steps"]], ["ok"])
                with lab.condition:
                    generation = lab.generation
                    (folder / "runs" / "next").mkdir()
                    (folder / "runs" / "next" / "brief.md").write_text("Next check.", encoding="utf-8")
                    self.assertTrue(lab.condition.wait_for(lambda: lab.generation > generation, timeout=5))
                self.assertTrue(server.watcher.is_alive())
                self.assertIn("next", [r["name"] for r in lab.snapshot()["runs"]])


class Transport(unittest.TestCase):
    def auth_request(self, path, cookie=None, host="test.localhost:5191"):
        server = SimpleNamespace(server_port=5191, browser_host="test.localhost",
                                 token="startup", session="session", lab=Mock())
        headers = f"Host: {host}\r\n"
        if cookie is not None:
            headers += f"Cookie: {cookie}\r\n"
        sock = Mock()
        sock.makefile.return_value = io.BytesIO(f"GET {path} HTTP/1.1\r\n{headers}\r\n".encode("latin-1"))
        app.Handler(sock, ("127.0.0.1", 1), server)
        reply = Mock()
        reply.makefile.return_value = io.BytesIO(b"".join(call.args[0] for call in sock.sendall.call_args_list))
        response = http.client.HTTPResponse(reply)
        response.begin()
        return response

    def test_every_endpoint_requires_authentication(self):
        for path in (*app.ASSETS, "/api/state", "/api/run/sample", "/api/events", "/unknown"):
            for cookie in (None, "dashboard=wrong", "dashboard=é"):
                with self.subTest(path=path, cookie=cookie), self.auth_request(path, cookie) as response:
                    self.assertEqual((response.status, response.read()), (403, b""))
                    self.assertIsNone(response.getheader("Set-Cookie"))

    def test_start_url_exchanges_token_for_session_cookie(self):
        with self.auth_request("/?token=startup") as response:
            self.assertEqual((response.status, response.read()), (303, b""))
            self.assertEqual(response.getheader("Location"), "/")
            self.assertEqual(response.getheader("Cache-Control"), "no-store")
            self.assertEqual(response.getheader("Referrer-Policy"), "no-referrer")
            cookie = SimpleCookie(response.getheader("Set-Cookie"))["dashboard"]
            self.assertTrue(cookie["httponly"])
            self.assertEqual(cookie["samesite"], "Strict")
            self.assertEqual(cookie["path"], "/")
            self.assertFalse(cookie["domain"])
        with self.auth_request("/", f"dashboard={cookie.value}") as page:
            self.assertEqual(page.status, 200)

    def test_exchange_rejects_invalid_token_or_host(self):
        for query, host in (("wrong", "test.localhost:5191"), ("", "test.localhost:5191"),
                            ("startup", "127.0.0.1:5191"), ("startup", "example.invalid:5191")):
            with self.subTest(host=host, query=query), self.auth_request("/?token=" + query, host=host) as response:
                self.assertEqual((response.status, response.read()), (403, b""))
                self.assertIsNone(response.getheader("Set-Cookie"))

    def test_demo_restart_requires_a_fresh_start_url(self):
        lab = app.Lab(FIXTURES, True)
        with serve(lab) as previous:
            old_url = urlsplit(previous.start_url)
            old_session = previous.session
        with serve(lab) as server:
            url = urlsplit(server.start_url)
            self.assertNotEqual(url.hostname, old_url.hostname)
            self.assertEqual(url.port, server.server_port)
            for path, cookie, status in (("/api/state", None, 403),
                                         (url.path + "?" + old_url.query, None, 403),
                                         ("/api/state", old_session, 403),
                                         (url.path + "?" + url.query, None, 303)):
                conn = http.client.HTTPConnection("127.0.0.1", url.port, timeout=5)
                try:
                    headers = {"Host": url.netloc}
                    if cookie:
                        headers["Cookie"] = f"dashboard={cookie}"
                    conn.request("GET", path, headers=headers)
                    with conn.getresponse() as response:
                        self.assertEqual((response.status, response.read()), (status, b""))
                finally:
                    conn.close()

    def test_host_must_match_bound_port(self):
        with serve(app.Lab(FIXTURES)) as server:
            port = server.server_port
            valid = (f"127.0.0.1:{port}", f"localhost:{port}")
            for hosts in ([valid[0]], [valid[1]], ["example.invalid"], ["localhost:0"],
                          ["127.0.0.1"], [], list(valid)):
                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                try:
                    conn.putrequest("GET", "/api/state", skip_host=True)
                    for host in hosts:
                        conn.putheader("Host", host)
                    conn.putheader("Cookie", f"dashboard={server.session}")
                    conn.endheaders()
                    response = conn.getresponse()
                    if len(hosts) == 1 and hosts[0] in valid:
                        self.assertEqual(response.status, 200)
                        self.assertTrue(json.loads(response.read()))
                    else:
                        self.assertEqual((response.status, response.read()), (403, b""))
                finally:
                    conn.close()

    def test_startup_uses_literal_address(self):
        with patch("socket.getfqdn", side_effect=AssertionError("Unexpected reverse lookup")):
            with serve(app.Lab(FIXTURES)) as server:
                self.assertEqual(server.server_name, "127.0.0.1")
                self.assertEqual(fetch(server, "/")[0], 200)

    def test_stream_limit_idle_expiry_and_slot_reuse(self):
        self.assertEqual(app.STREAM_IDLE_SECONDS, 3600)
        with ExitStack() as stack:
            folder = stack.enter_context(tempfile.TemporaryDirectory(dir=ROOT))
            stack.enter_context(patch.object(app, "STREAM_IDLE_SECONDS", 1))
            stack.enter_context(patch.object(app, "HEARTBEAT_SECONDS", .05))
            server = stack.enter_context(serve(app.Lab(folder)))

            def connect():
                conn = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=5)
                stack.callback(conn.close)
                conn.request("GET", "/api/events", headers={"Cookie": f"dashboard={server.session}"})
                return stack.enter_context(conn.getresponse())

            streams = [connect() for _ in range(8)]
            self.assertTrue(all(s.status == 200 for s in streams))
            excess = connect()
            self.assertEqual((excess.status, excess.read()), (503, b""))
            self.assertIn(b": keep-alive\n\n", streams[0].read())
            self.assertEqual(connect().status, 200)

    def test_page_assets_state_detail_and_paths(self):
        with serve(app.Lab(FIXTURES)) as server:
            code, mime, data = fetch(server, "/api/state")
            self.assertEqual(code, 200)
            self.assertIn("application/json", mime)
            state = json.loads(data)
            self.assertEqual(state["mode"], "live")
            self.assertEqual(state["initial_detail"]["name"], state["hero"])
            name = find(state["runs"], "retry-window")["name"]
            code, mime, data = fetch(server, "/api/run/" + name)
            self.assertEqual(code, 200)
            self.assertEqual(json.loads(data)["name"], name)
            for path, expected in (("/", "text/html"), ("/static/app.js", "text/javascript"),
                                   ("/static/usage.js", "text/javascript"),
                                   ("/static/app.css", "text/css"), ("/static/index.html", "text/html")):
                code, mime, data = fetch(server, path)
                self.assertEqual(code, 200)
                self.assertEqual(mime, expected + "; charset=utf-8")
                self.assertTrue(data)
            for path in ("/api/run/..", "/api/run/%2e%2e%2fselftest.json", "/api/run/..%5cfoo",
                         "/api/run/C%3a", "/api/run/" + "a"*121, "/api/run/missing",
                         "/static/../DATA.md", "/static/%2e%2e%5cserver.py", "/static//server.py",
                         "/static/%2fDATA.md", "/server.py"):
                self.assertEqual(fetch(server, path)[0], 404)

    def test_sse_after_change(self):
        with copy_lab() as folder, serve(app.Lab(folder)) as server:
            conn = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=6)
            try:
                conn.request("GET", "/api/events", headers={"Cookie": f"dashboard={server.session}"})
                stream = conn.getresponse()
                self.assertEqual(stream.getheader("Content-Type"), "text/event-stream")

                def next_state():
                    self.assertEqual(stream.readline(), b"event: state\n")
                    line = stream.readline()
                    self.assertTrue(line.startswith(b"data: "))
                    self.assertEqual(stream.readline(), b"\n")
                    return json.loads(line[6:])

                initial = next_state()
                self.assertIn("brief", initial["initial_detail"])
                self.assertNotIn("new-handoff", initial["live"])
                run = folder / "runs" / "new-handoff"
                run.mkdir()
                (run / "brief.md").write_text("Check this handoff.", encoding="utf-8")
                self.assertIn("new-handoff", next_state()["live"])
            finally:
                conn.close()

    def test_demo_advances_and_loops(self):
        position = [0.]
        lab = app.Lab(FIXTURES, True, clock=lambda: position[0])
        first = lab.snapshot()
        name = first["hero"]
        self.assertEqual(first["mode"], "demo")
        self.assertEqual(lab.snapshot(name)["steps"], [])
        self.assertEqual(lab.snapshot(name)["fields"]["outcome"], None)
        position[0] = 3.1
        self.assertEqual(len(lab.snapshot(name)["steps"]), 2)
        partial = lab.snapshot(name)["tokens"]["input_tokens"]
        self.assertGreater(partial, 0)
        self.assertGreater(lab.snapshot()["activity"]["hero_per_minute"], 0)
        position[0] = 5
        wait = lab.snapshot()["active_wait"]
        self.assertEqual(wait["seconds"], 282)
        position[0] = 12
        self.assertLess(lab.snapshot()["active_wait"]["remaining"], wait["remaining"])
        self.assertFalse(lab.snapshot(name)["report"])
        position[0] = 56
        self.assertEqual(lab.snapshot(name)["status"], "ok")
        self.assertTrue(lab.snapshot(name)["report"])
        self.assertGreater(lab.snapshot(name)["tokens"]["input_tokens"], partial)
        self.assertFalse(lab.snapshot(name)["check_events"])
        position[0] = 59
        self.assertEqual(lab.snapshot(name)["checks"], 1)
        self.assertFalse(lab.snapshot()["live"])
        position[0] = 72.1
        self.assertEqual(lab.snapshot()["live"], [name])
        self.assertFalse(lab.snapshot(name)["report"])


if __name__ == "__main__":
    unittest.main()
