"""Offline unit tests for the Windows worker policy in cx.py."""

from contextlib import redirect_stdout
import datetime
import importlib.util
import io
import json
import sys
import ntpath
import os
from pathlib import Path
import re
import shutil
import struct
import tempfile
import tomllib
from types import SimpleNamespace
import unittest
from unittest.mock import patch


HERE = Path(__file__).resolve().parent
SPEC = importlib.util.spec_from_file_location("cx", HERE / "cx.py")
cx = importlib.util.module_from_spec(SPEC)
# cx takes a snapshot of the system temp path at import time. Avoid probing it.
with patch.object(tempfile, "gettempdir", return_value=str(HERE)):
    SPEC.loader.exec_module(cx)


class FixtureTestCase(unittest.TestCase):
    def setUp(self):
        self.fixture = Path(tempfile.mkdtemp(prefix="example-cx-", dir=HERE))
        self.addCleanup(shutil.rmtree, self.fixture)
        self.lab = self.fixture / "example-lab"
        self.lab.mkdir()
        self.root = self.fixture / "example-projects"
        self.root.mkdir()
        self.project = self.root / "example-project"
        self.project.mkdir()
        self.sibling = self.fixture / "example-projects2"
        self.sibling.mkdir()
        self.roots = self.write("example-allowed.txt", f"{self.root}\n{self.lab}\n")
        self.never = self.write("example-never.txt", "")
        self.rules = self.write("example-rules.md", "")
        self.gitconfig = self.write("example-worker.gitconfig", "")
        self.real_temp = self.fixture / "example-system-temp"
        self.real_temp.mkdir()
        self.toolchain = self.fixture / "example-toolchain"
        self.toolchain.mkdir()
        # The wrapper's own folder is closed to workers; keep the real one out of every fixture.
        self.wrapper = self.fixture / "example-wrapper"
        self.wrapper.mkdir()
        self.start_patch(patch.multiple(
            cx,
            ROOTS_FILE=str(self.roots),
            NEVER_FILE=str(self.never),
            RULES_FILE=str(self.rules),
            LAB=str(self.lab),
            GITCONFIG=str(self.gitconfig),
            REAL_TEMP=str(self.real_temp),
            FENCED_HOME=str(self.lab / "fenced-home"),
            RUNS=str(self.lab / "runs"),
            HERE=str(self.wrapper),
            CONFIG=str(self.wrapper),
        ))
        self.start_patch(patch.object(cx, "toolchain_roots", return_value=[str(self.toolchain)]))
        # The fake workers have no descendants. Terminate the test-owned child
        # directly on Windows where taskkill cannot enumerate sandbox processes.
        self.start_patch(patch.object(cx, "kill_tree", side_effect=lambda pid: os.kill(pid, 15)))

    def start_patch(self, patcher):
        value = patcher.start()
        self.addCleanup(patcher.stop)
        return value

    def write(self, name, content):
        path = self.fixture / name
        path.write_text(content, encoding="utf-8")
        return path

    def forbid(self, *entries):
        self.never.write_text("".join(f"{entry}\n" for entry in entries), encoding="utf-8")

    def assert_refused(self, gate, path, reason):
        with self.assertRaisesRegex(SystemExit, re.escape(reason)):
            gate(str(path))


class HelperTests(FixtureTestCase):
    def test_toml_str_preserves_backslashes_quotes_and_unicode(self):
        original = r'C:\Users\example\example "café"\example'
        self.assertEqual(tomllib.loads("value = " + cx.toml_str(original)), {"value": original})
        self.assertEqual(cx.toml_str(""), '""')

    def test_read_list_ignores_blank_lines_and_full_line_comments(self):
        policy = self.write(
            "example-list.txt",
            "  # example comment\n\n  example-café  \n\texample#literal\nexample-café\n",
        )
        self.assertEqual(cx.read_list(policy), ["example-café", "example#literal", "example-café"])
        self.assertEqual(cx.read_list(self.fixture / "example-absent.txt"), [])

    def test_usage_line_missing_usage_and_missing_windows(self):
        self.assertEqual(cx.usage_line(None), "not recorded for this run")
        self.assertEqual(cx.usage_line({"example": True}), "no window reported")

    def test_usage_line_formats_minute_weekly_and_day_windows(self):
        reset = datetime.datetime(2000, 1, 1, 12, 30)
        limits = {
            "primary": {"window_minutes": 300, "used_percent": 12.25},
            "secondary": {"window_minutes": 10080, "used_percent": 25,
                          "resets_at": reset.timestamp()},
        }
        self.assertEqual(
            cx.usage_line(limits),
            "300-minute 12.2% used, resets ?; weekly 25.0% used, resets "
            + reset.strftime("%a %d %b %H:%M"),
        )
        self.assertEqual(
            cx.usage_line({"secondary": {"window_minutes": 2160}}),
            "1.5-day 0.0% used, resets ?",
        )

    def test_read_events_missing_file_has_empty_summary(self):
        self.assertEqual(cx.read_events(self.fixture), {
            "thread": None, "usage": None, "types": {}, "commands": [],
            "errors": [], "completed": False, "output_lines": [],
        })

    def test_read_events_collects_only_completed_command_output(self):
        usage = {"input_tokens": 20, "output_tokens": 10}
        command = {"type": "command_execution", "command": "example-command",
                   "exit_code": 7, "aggregated_output": "example first\r\nexample second\n"}
        events = [
            {"type": "thread.started", "thread_id": "example-thread"},
            {"type": "item.started", "item": command},
            {"type": "item.completed", "item": {"type": "agent_message", "text": "example reply"}},
            {"type": "item.completed", "item": command},
            {"type": "error", "message": "example error"},
            {"type": "turn.failed", "error": "example failure"},
            {"type": "turn.completed", "usage": usage},
        ]
        self.write("events.jsonl", "example noise\n{example malformed\n"
                   + "\n".join(map(json.dumps, events)))
        self.assertEqual(cx.read_events(self.fixture), {
            "thread": "example-thread",
            "usage": usage,
            "types": {"thread.started": 1, "item.started": 1, "item.completed": 2,
                      "error": 1, "turn.failed": 1, "turn.completed": 1},
            "commands": [{"command": "example-command", "exit_code": 7}],
            "errors": ["example error", "example failure"],
            "completed": True,
            "output_lines": ["example first", "example second"],
        })

    def test_compose_includes_rules_brief_and_closed_paths_in_order(self):
        self.rules.write_text("\nExample worker rules.\n", encoding="utf-8")
        brief = self.write("example-brief.md", "\nExample brief with café.\n")
        today = datetime.date(2000, 1, 1)
        with patch.object(cx.datetime, "date", wraps=datetime.date) as clock:
            clock.today.return_value = today
            result = cx.compose(brief, str(self.project), "work", False, 2,
                                ["**/example-closed-*", "**/example-private-*"])
        self.assertEqual(result, (
            "Example worker rules.\n\n---\n\n"
            f"Working folder: {self.project}\n"
            "Mode: work (you may edit files in the working folder)\n"
            "Network: off\n"
            "Web search: off (separate from the command network on the line above)\n"
            "Closed on purpose inside the folder: 2 paths and files matching "
            "**/example-closed-*, **/example-private-*. Leave them closed.\n"
            "Date: 2000-01-01\n\n# Brief\n\nExample brief with café.\n"
        ))

    def test_compose_check_mode_with_no_rules_or_closed_paths(self):
        self.rules.unlink()
        brief = self.write("example-brief.md", "Example brief.")
        result = cx.compose(brief, str(self.project), "check", True, 0, [], search=True)
        self.assertIn(f"Working folder: {self.project}\n", result)
        self.assertIn("Mode: check (read-only; change nothing)\nNetwork: on\n"
                      "Web search: on (your built-in search tool; separate from the command network "
                      "on the line above)\n", result)
        self.assertNotIn("Closed on purpose", result)
        self.assertTrue(result.endswith("\n# Brief\n\nExample brief.\n"))


class PathPolicyTests(FixtureTestCase):
    @unittest.skipUnless(os.name == "nt", "Windows path aliases require Windows")
    def test_norm_normalises_case_slashes_dotdot_and_trailing_slashes(self):
        alternate = self.project.as_posix().swapcase() + "/example-missing/../"
        self.assertEqual(cx.norm(alternate), str(self.project).lower())
        self.assertEqual(cx.norm(str(self.project) + "\\"), str(self.project).lower())

    def test_norm_resolves_relative_paths(self):
        relative = os.path.relpath(self.project)
        self.assertEqual(cx.norm(relative), cx.norm(self.project))

    def test_under_checks_equality_and_component_boundaries(self):
        self.assertTrue(cx.under(self.root, self.root))
        self.assertTrue(cx.under(self.project / "example-future", self.root))
        self.assertFalse(cx.under(self.sibling, self.root))
        self.assertFalse(cx.under(self.root / ".." / self.sibling.name, self.root))

    def test_under_drive_roots_and_unc_shares(self):
        # Exercise Windows path boundaries without touching another drive or a share.
        with patch.object(cx, "os", SimpleNamespace(
            path=SimpleNamespace(realpath=ntpath.normpath, normcase=ntpath.normcase),
            sep="\\",
        )):
            self.assertTrue(cx.under(r"C:\Users\example", "C:\\"))
            self.assertFalse(cx.under(r"B:\example", "C:\\"))
            self.assertTrue(cx.under(r"\\192.0.2.1\example-share\example", r"\\192.0.2.1\example-share"))
            self.assertFalse(cx.under(r"\\192.0.2.1\example-share2\example", r"\\192.0.2.1\example-share"))

    def test_never_entries_keeps_absolute_and_drive_less_patterns_separate(self):
        absolute = str(self.project / "example-closed*")
        self.forbid("  # example comment", absolute, r"**\example-private-*", "example-*.txt")
        self.assertEqual(cx.never_entries(own=False), (
            [absolute], ["**/example-private-*", "example-*.txt"],
        ))
        self.assertEqual(cx.never_entries()[0], [absolute, os.path.realpath(self.wrapper)])

    def test_never_hit_matches_a_closed_path_and_its_descendants(self):
        closed = self.project / "example-closed"
        self.forbid(closed)
        self.assertEqual(cx.never_hit(closed), str(closed))
        self.assertEqual(cx.never_hit(closed / "example-future.txt"), str(closed))
        self.assertIsNone(cx.never_hit(self.project / "example-closed2"))

    def test_never_hit_matches_wildcard_ancestors(self):
        pattern = str(self.project / "example-private-*")
        self.forbid(pattern)
        self.assertEqual(cx.never_hit(self.project / "example-private-red" / "example-future"), pattern)
        self.assertIsNone(cx.never_hit(self.project / "example-public" / "example-future"))

    def test_never_inside_returns_only_existing_strict_descendants(self):
        closed = self.project / "example-closed"
        private = self.project / "example-private-red"
        outside = self.sibling / "example-closed"
        for path in (closed, private, outside):
            path.mkdir()
        self.forbid(self.project, closed, outside, self.project / "example-missing",
                    self.project / "example-private-*")
        self.assertCountEqual(cx.never_inside(self.project),
                              [os.path.realpath(closed), os.path.realpath(private)])

    def test_check_dir_allowed_accepts_a_project_and_refuses_the_lab_root(self):
        self.assertIsNone(cx.check_dir_allowed(str(self.project)))
        # The lab is a listed root here, and it holds the wrapper's own records.
        self.assert_refused(cx.check_dir_allowed, self.lab, "refused")
        self.assert_refused(cx.check_dir_allowed, self.lab, "a whole root")

    def test_check_dir_allowed_refuses_missing_paths_and_files(self):
        existing_file = self.write("example-projects/example-project/example-file.txt", "Example.")
        self.assert_refused(cx.check_dir_allowed, self.project / "example-missing", "not a folder")
        self.assert_refused(cx.check_dir_allowed, existing_file, "not a folder")

    def test_check_dir_allowed_refuses_a_whole_root_and_a_prefix_sibling(self):
        self.assert_refused(cx.check_dir_allowed, self.root, "a whole root")
        self.assert_refused(cx.check_dir_allowed, self.sibling, "not under any root")

    def test_check_dir_allowed_refuses_a_never_open_ancestor(self):
        self.forbid(self.root)
        self.assert_refused(cx.check_dir_allowed, self.project, "never-open")

    def test_check_read_allowed_accepts_existing_project_and_toolchain_children(self):
        for parent in (self.project, self.toolchain):
            with self.subTest(parent=parent.name):
                child = parent / "example-existing"
                child.mkdir()
                self.assertIsNone(cx.check_read_allowed(str(child)))

    def test_check_read_allowed_refuses_a_missing_path(self):
        self.assert_refused(cx.check_read_allowed, self.project / "example-future.txt", "does not exist")

    def test_check_read_allowed_refuses_a_whole_listed_root(self):
        for root in (self.root, self.lab):
            with self.subTest(root=root.name):
                self.assert_refused(cx.check_read_allowed, root, "a whole root")

    def test_check_read_allowed_refuses_an_existing_path_matching_a_pattern(self):
        closed = self.project / "example-sub" / ".example-env"
        closed.parent.mkdir()
        closed.write_text("example", encoding="utf-8")
        self.forbid("**/.example-env")
        self.assert_refused(cx.check_read_allowed, closed, "never-open")

    def test_check_read_allowed_refuses_prefix_siblings_and_dotdot_escapes(self):
        self.assert_refused(cx.check_read_allowed, self.sibling / "example-future", "not under a root")
        escape = self.root / ".." / self.sibling.name / "example-future"
        self.assert_refused(cx.check_read_allowed, escape, "not under a root")

    def test_check_read_allowed_never_open_overrides_allowed_roots(self):
        self.forbid(self.project / "example-private-*", self.toolchain)
        for path in (self.project / "example-private-red" / "example-future", self.toolchain):
            with self.subTest(path=path.name):
                self.assert_refused(cx.check_read_allowed, path, "never-open")

    def test_check_read_allowed_refuses_drive_less_pattern_inside_a_project(self):
        closed = self.project / "example-private-red"
        closed.mkdir()
        self.forbid("**/example-private-*")
        self.assert_refused(cx.check_read_allowed, closed, "never-open")

    @unittest.skipUnless(os.name == "nt", "Trailing dot and space aliases require Windows")
    def test_check_read_allowed_refuses_trailing_dot_and_space_aliases(self):
        closed = self.project / "example-closed"
        closed.mkdir()
        self.forbid(closed)
        for suffix in (".", " "):
            with self.subTest(suffix=suffix):
                self.assert_refused(cx.check_read_allowed, str(closed) + suffix, "never-open")

    @unittest.skipUnless(os.name == "nt", "Directory junctions require Windows")
    def test_check_dir_allowed_refuses_junction_to_sibling(self):
        import _winapi

        junction = self.project / "example-junction"
        if not hasattr(_winapi, "CreateJunction"):
            self.skipTest("This Python build has no Windows junction creation function")
        try:
            _winapi.CreateJunction(str(self.sibling), str(junction))
        except OSError as error:
            self.skipTest(f"Could not create a local directory junction (Windows error {error.winerror})")
        self.addCleanup(junction.rmdir)
        self.assert_refused(cx.check_dir_allowed, junction, "not under any root")

    @unittest.skipUnless(os.name == "nt", "8.3 short names require Windows")
    def test_check_read_allowed_refuses_short_name_of_closed_folder(self):
        import ctypes
        from ctypes import wintypes

        closed = self.project / "example-long-closed-folder"
        closed.mkdir()
        self.forbid(closed)
        get_short_path = ctypes.WinDLL("kernel32", use_last_error=True).GetShortPathNameW
        get_short_path.argtypes = (wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD)
        get_short_path.restype = wintypes.DWORD
        size = get_short_path(str(closed), None, 0)
        if not size:
            self.skipTest(f"Could not query a local 8.3 name (Windows error {ctypes.get_last_error()})")
        buffer = ctypes.create_unicode_buffer(size)
        if not get_short_path(str(closed), buffer, size):
            self.skipTest(f"Could not read a local 8.3 name (Windows error {ctypes.get_last_error()})")
        short_name = Path(buffer.value).name
        if short_name.casefold() == closed.name.casefold():
            self.skipTest("The fixture directory has no distinct 8.3 short name")
        self.assert_refused(cx.check_read_allowed, self.project / short_name, "never-open")


class SandboxSettingsTests(FixtureTestCase):
    def test_fence_table_denies_workspace_and_extra_read_exceptions(self):
        closed = self.project / "example-closed"
        extra_closed = self.lab / "example-closed"
        extra_probe = self.lab / "example-probe"
        for path in (closed, extra_closed, extra_probe):
            path.mkdir()
        self.forbid(closed, extra_closed, "**/example-private-*")
        settings = tomllib.loads("profile = " + cx.fence_table(
            "work", str(self.project), extra_read=[str(self.lab)],
            test_never=[str(extra_probe)], test_patterns=["**/example-probe-*"],
        ))
        self.assertEqual(settings["profile"], {
            "extends": ":workspace",
            "filesystem": {
                ":root": "deny",
                ":minimal": "read",
                ":tmpdir": "deny",
                str(self.real_temp): "deny",
                str(self.gitconfig): "read",
                str(self.toolchain): "read",
                str(self.lab): "read",
                os.path.realpath(closed): "deny",
                os.path.realpath(extra_closed): "deny",
                os.path.realpath(extra_probe): "deny",
                ":workspace_roots": {
                    "**/example-private-*": "deny",
                    "**/example-probe-*": "deny",
                },
            },
        })

    def test_fence_table_check_mode_opens_workspace_for_read_and_can_enable_network(self):
        settings = tomllib.loads("profile = " + cx.fence_table(
            "check", str(self.project), net=True,
        ))["profile"]
        self.assertEqual(settings["extends"], ":read-only")
        self.assertEqual(settings["filesystem"][str(self.project)], "read")
        self.assertEqual(settings["filesystem"][":root"], "deny")
        self.assertEqual(settings["network"], {"enabled": True})

    def test_common_flags_set_the_offline_fence_and_disable_external_features(self):
        flags = cx.common_flags("work", "low", str(self.project))
        self.assertEqual(flags[0], "--ignore-user-config")
        pairs = list(zip(flags[1::2], flags[2::2], strict=True))
        settings = [value for flag, value in pairs if flag == "-c"]
        self.assertIn('default_permissions="fenced"', settings)
        self.assertIn('permissions.fenced=' + cx.fence_table("work", str(self.project)), settings)
        self.assertIn('windows.sandbox="mxc"', settings)
        self.assertIn('approval_policy="never"', settings)
        self.assertIn('web_search="disabled"', settings)
        self.assertIn('model_reasoning_effort="low"', settings)
        environment = {}
        for value in settings:
            if value.startswith("shell_environment_policy."):
                environment.update(tomllib.loads(value)["shell_environment_policy"])
        self.assertEqual(environment["set"], {"GIT_CONFIG_GLOBAL": str(self.gitconfig)})
        self.assertEqual(environment["inherit"], "core")
        self.assertCountEqual(
            [value for flag, value in pairs if flag == "--disable"],
            ["plugins", "apps", "computer_use", "browser_use", "in_app_browser",
             "image_generation", "goals", "view_image"],
        )
        self.assertIn(("-c", "agents.enabled=false"), pairs)   # Codex's own sub-agents off

    def test_common_flags_can_enable_network_and_search_explicitly(self):
        flags = cx.common_flags("check", "high", str(self.project), net=True, search=True)
        self.assertIn('web_search="live"', flags)
        self.assertIn('model_reasoning_effort="high"', flags)
        fence = next(value for value in flags if value.startswith("permissions.fenced="))
        self.assertEqual(tomllib.loads(fence)["permissions"]["fenced"]["network"], {"enabled": True})

    def test_flags_hash_stays_stable_and_tracks_each_policy_file(self):
        original = cx.flags_hash()
        self.assertEqual(cx.flags_hash(), original)
        baseline = self.roots.read_text(encoding="utf-8")
        self.roots.write_text(baseline + str(self.sibling) + "\n", encoding="utf-8")
        self.assertNotEqual(cx.flags_hash(), original)
        self.roots.write_text(baseline, encoding="utf-8")
        self.assertEqual(cx.flags_hash(), original)
        # This absolute entry is absent, so it changes policy without changing the fence table.
        self.forbid(self.project / "example-missing")
        self.assertNotEqual(cx.flags_hash(), original)


class RunControlTests(FixtureTestCase):
    """Stalls, server waits, substitute models, the .git folder, the probe and the stamp."""

    # Real shape of Codex 0.172.0's retry log line, with invented ids.
    RETRY_LINE = (
        "2000-01-01T00:00:00.000000Z  WARN session_loop{thread_id=example-thread}:turn{model=gpt-6.2-sol}: "
        "codex_core::responses_retry: stream disconnected - retrying sampling request (1/5 in 281.999596s)... "
        "turn_id=example-turn retries=1 max_retries=5 sampling_error=exceeded retry limit, "
        "last status: 429 Too Many Requests\n"
    )

    # -- first step and the server's wait
    def test_first_step_ignores_error_and_warning_items(self):
        no = [
            {"type": "thread.started", "thread_id": "example-thread"},
            {"type": "turn.started"},
            {"type": "item.completed", "item": {"type": "error", "message": "example glob warning"}},
            {"type": "item.started", "item": {"type": "error"}},
            {"type": "item.completed", "item": {"type": "warning"}},
            {"type": "error", "message": "example error"},
        ]
        yes = [
            {"type": "item.started", "item": {"type": "command_execution"}},
            {"type": "item.completed", "item": {"type": "agent_message", "text": "example"}},
            {"type": "item.completed", "item": {"type": "reasoning"}},
            {"type": "turn.completed", "usage": {}},
        ]
        for e in no:
            with self.subTest(event=e):
                self.assertFalse(cx.is_first_step(e))
        for e in yes:
            with self.subTest(event=e):
                self.assertTrue(cx.is_first_step(e))

    def test_parse_retry_reads_wait_try_and_status_from_real_shape(self):
        self.assertEqual(cx.parse_retry(self.RETRY_LINE),
                         {"seconds": 282.0, "try": "1/5", "status": "429 Too Many Requests"})

    def test_parse_retry_handles_milliseconds_colour_codes_and_no_status(self):
        line = ("\x1b[33m WARN\x1b[0m codex_core::responses_retry: stream disconnected - retrying sampling "
                "request (2/5 in 250ms)... turn_id=example-turn")
        self.assertEqual(cx.parse_retry(line), {"seconds": 0.2, "try": "2/5", "status": ""})
        self.assertIsNone(cx.parse_retry("2000-01-01T00:00:00Z  WARN codex_core::config::permissions: example"))
        self.assertIsNone(cx.parse_retry(""))

    def test_wait_words_for_the_receipt(self):
        w = dict(cx.parse_retry(self.RETRY_LINE), model="gpt-6.2-sol", before_first_step=True)
        self.assertEqual(cx.wait_words(w), "OpenAI asked for a 282 s wait (429 Too Many Requests) on gpt-6.2-sol")

    def fake_cli(self, body):
        script = self.fixture / ("example-fake-%d.py" % (abs(hash(body)) % 10 ** 6))
        script.write_text("import json, sys, time\nsys.stdin.read()\n" + body, encoding="utf-8")
        return [sys.executable, "-X", "utf8", str(script)]

    def test_run_codex_stall_detector_fires_despite_error_items(self):
        warn = json.dumps({"type": "item.completed", "item": {"type": "error", "message": "example glob warning"}})
        argv = self.fake_cli("for _ in range(8):\n    print(%r, flush=True)\ntime.sleep(30)\n" % warn)
        outcome, _, secs = cx.run_codex(argv, "example brief", str(self.fixture), 25, 2)
        self.assertEqual(outcome, "stalled")
        self.assertLess(secs, 20)

    def test_run_codex_stops_on_a_long_server_wait_when_another_model_remains(self):
        argv = self.fake_cli("sys.stderr.write(%r); sys.stderr.flush()\ntime.sleep(30)\n" % self.RETRY_LINE)
        waits = []
        outcome, _, secs = cx.run_codex(argv, "example brief", str(self.fixture), 25, 240, stop_on_wait=True, waits=waits)
        self.assertEqual(outcome, "throttled")
        self.assertLess(secs, 20)
        self.assertEqual([w["seconds"] for w in waits], [282.0])
        self.assertTrue(waits[0]["before_first_step"])
        self.assertIn("retrying sampling request", (self.fixture / "stderr.txt").read_text(encoding="utf-8"))

    def test_run_codex_keeps_waiting_when_no_other_model_and_the_wait_suspends_the_stall_limit(self):
        argv = self.fake_cli("sys.stderr.write(%r); sys.stderr.flush()\ntime.sleep(30)\n" % self.RETRY_LINE)
        outcome, _, _ = cx.run_codex(argv, "example brief", str(self.fixture), 6, 2, stop_on_wait=False)
        # Not "stalled" at 2 s: the server's 282 s wait is a stated cause. The timeout ends it.
        self.assertEqual(outcome, "timeout")

    def test_run_codex_sets_the_retry_log_target(self):
        argv = self.fake_cli("import os\nprint(json.dumps({'type': 'turn.completed', 'rust_log': os.environ.get('RUST_LOG')}))\n")
        cx.run_codex(argv, "example brief", str(self.fixture), 20, 10)
        events = (self.fixture / "events.jsonl").read_text(encoding="utf-8")
        self.assertIn('"rust_log": "codex_core::responses_retry=warn"', events)

    def test_attempt_moves_to_the_next_model_at_once_when_throttled(self):
        calls = []

        def fake_run(argv, stdin_text, run_dir, timeout, first_step_limit, capacity_grace=90, stop_on_wait=False,
                     waits=None):
            model = argv[argv.index("-m") + 1]
            calls.append((model, stop_on_wait))
            if model == "gpt-6.2-sol":
                waits.append({"seconds": 282.0, "try": "1/5", "status": "429 Too Many Requests",
                              "before_first_step": True})
                return "throttled", None, 3.0
            return "exit", 0, 4.0

        sleeps = []
        waits = []
        with patch.object(cx, "run_codex", fake_run), patch.object(cx, "codex_cmd", return_value=["codex"]), \
                patch.object(cx.time, "sleep", side_effect=sleeps.append):
            outcome, code, _, used, notes = cx.attempt("work", "gpt-6.2-sol", "low", str(self.project),
                                                       str(self.fixture), "b", 100, True, waits=waits)
        self.assertEqual((outcome, code, used), ("exit", 0, "gpt-6.2-astra"))
        self.assertEqual(calls, [("gpt-6.2-sol", True), ("gpt-6.2-astra", True)])
        self.assertEqual(sleeps, [])
        self.assertIn("OpenAI asked for a 282 s wait", notes[0])
        self.assertEqual(cx.wait_words(waits[0]), "OpenAI asked for a 282 s wait (429 Too Many Requests) on gpt-6.2-sol")

    def test_attempt_check_mode_without_fallback_never_stops_on_a_wait(self):
        calls = []

        def fake_run(argv, stdin_text, run_dir, timeout, first_step_limit, capacity_grace=90, stop_on_wait=False,
                     waits=None):
            calls.append(stop_on_wait)
            return "exit", 0, 1.0

        with patch.object(cx, "run_codex", fake_run), patch.object(cx, "codex_cmd", return_value=["codex"]):
            cx.attempt("check", "gpt-6.2-astra", "low", str(self.project), str(self.fixture), "b", 100, False)
        self.assertEqual(calls, [False])

    def test_receipt_shows_waits_in_plain_words(self):
        meta = {"name": "example-run", "outcome": "exit", "exit_code": 0, "completed": True, "seconds": 3.0,
                "model": "gpt-6.2-astra", "model_asked": "gpt-6.2-sol", "effort": "low", "mode": "work",
                "dir": str(self.project), "commands": 0, "commands_failed": 0, "plan_usage": "example",
                "waits": ["OpenAI asked for a 282 s wait (429 Too Many Requests) on gpt-6.2-sol"], "changed": "large"}
        buf = io.StringIO()
        with redirect_stdout(buf):
            cx.receipt(meta, str(self.fixture))
        text = buf.getvalue()
        self.assertIn("  waited    OpenAI asked for a 282 s wait (429 Too Many Requests) on gpt-6.2-sol\n", text)
        self.assertIn("  changed   not counted (large folder)\n", text)

    # -- substitute order
    def test_fallback_order(self):
        self.assertEqual(cx.FALLBACK["gpt-6.2-sol"], ["gpt-6.2-astra", "gpt-6.1-sol"])
        self.assertEqual(cx.FALLBACK["gpt-6.2-astra"], ["gpt-6-astra", "gpt-6.2-sol"])
        self.assertEqual(cx.DEFAULTS["work"], ("astra", "high"))
        self.assertEqual(cx.DEFAULTS["check"], ("astra", "xhigh"))

    # -- .git is read-only for a worker
    def test_git_entry_only_in_work_mode_without_git_write(self):
        git = self.project / ".git"
        git.mkdir()
        key = os.path.realpath(git)

        def fs(mode, **kw):
            return tomllib.loads("p = " + cx.fence_table(mode, str(self.project), **kw))["p"]["filesystem"]

        self.assertEqual(fs("work")[str(git)], "read")
        with self.assertRaises(TypeError):                   # no git_write any more
            fs("work", git_write=True)
        self.assertNotIn(str(git), fs("check"))
        self.assertEqual(fs("check")[str(self.project)], "read")
        self.assertTrue(key)

    def test_no_git_entry_without_a_git_folder_and_a_git_file_is_read_only(self):
        key = cx.toml_str(str(self.project / ".git"))
        self.assertNotIn(key, cx.fence_table("work", str(self.project)))
        # A linked worktree's .git file names the git folder that later git commands use.
        (self.project / ".git").write_text("gitdir: example", encoding="utf-8")
        self.assertIn('%s = "read"' % cx.toml_str(os.path.realpath(self.project / ".git")),
                      cx.fence_table("work", str(self.project)))

    # -- bounded file count, no programs run
    def test_tree_snapshot_skips_tool_folders_and_gives_up_when_large(self):
        for d in (".git", ".venv", "venv", "node_modules", "__pycache__", "example-src"):
            (self.project / d).mkdir()
            (self.project / d / "example.txt").write_text("x", encoding="utf-8")
        self.assertEqual(list(cx.tree_snapshot(str(self.project))), [os.path.join("example-src", "example.txt")])
        with patch.object(cx, "SNAPSHOT_MAX_FILES", 3):
            for k in range(4):
                (self.project / ("example-%d.txt" % k)).write_text("x", encoding="utf-8")
            self.assertEqual(cx.tree_snapshot(str(self.project)), "large")
        self.assertEqual(cx.changed_count("large", {}), "large")
        self.assertEqual(cx.changed_count({"a": (1, 1)}, {"a": (1, 2), "b": (1, 1)}), 2)

    def test_no_git_call_anywhere_in_the_file(self):
        source = (HERE / "cx.py").read_text(encoding="utf-8")
        self.assertNotIn("['git'", source)
        self.assertNotIn('["git"', source)

    # -- the fenced command
    def test_fenced_argv_uses_the_run_settings_through_codex_sandbox(self):
        with patch.object(cx, "codex_cmd", return_value=["codex"]):
            argv = cx.fenced_argv("check", str(self.project), ["git", "status", "--short"],
                                  extra_read=[str(self.lab)], net=True)
        run_flags = cx.common_flags("check", "low", str(self.project), [str(self.lab)], False, True)
        self.assertEqual(argv[:2], ["codex", "sandbox"])
        self.assertNotIn("--ignore-user-config", argv)
        self.assertEqual(argv[2:2 + len(run_flags) - 1], run_flags[1:])
        self.assertEqual(argv[-8:], ["-P", "fenced", "-C", str(self.project), "--", "git", "status", "--short"])

    def test_fenced_parser_takes_the_command_after_the_separator(self):
        seen = {}
        argv = ["cx.py", "fenced", "--dir", str(self.project), "--mode", "check", "--read", str(self.lab),
                "--", "python", "-m", "unittest", "-v"]
        with patch.object(sys, "argv", argv), patch.object(cx, "cmd_fenced", side_effect=lambda a: seen.update(vars(a))):
            cx.main()
        self.assertEqual(seen["mode"], "check")
        self.assertEqual(seen["read"], [str(self.lab)])
        self.assertEqual(seen["command"][-4:], ["python", "-m", "unittest", "-v"])

    def test_fenced_refuses_without_a_command_before_any_sandbox_call(self):
        a = SimpleNamespace(dir=str(self.project), read=None, command=["--"], mode="work", net=False)
        with patch.object(cx, "require_fence", side_effect=AssertionError("must not be reached")):
            with self.assertRaisesRegex(SystemExit, "needs a command"):
                cx.cmd_fenced(a)

    def test_fenced_refuses_a_folder_outside_the_roots(self):
        a = SimpleNamespace(dir=str(self.sibling), read=None, command=["--", "example"], mode="work", net=False)
        with self.assertRaisesRegex(SystemExit, "not under any root"):
            cx.cmd_fenced(a)

    # -- the depth key
    def test_depth_key_absent_by_default_and_written_when_set(self):
        self.assertNotIn("glob_scan_max_depth", cx.fence_table("work", str(self.project)))
        with patch.object(cx, "GLOB_SCAN_MAX_DEPTH", 12):
            fs = tomllib.loads("p = " + cx.fence_table("work", str(self.project)))["p"]["filesystem"]
        self.assertEqual(fs["glob_scan_max_depth"], 12)

    # -- the probe
    def test_probe_tries_a_write_in_the_closed_folder_and_a_depth_6_pattern(self):
        targets = {k: (kind, path) for k, kind, path in cx.probe_targets()}
        closed = cx.lab_paths()[2]
        self.assertEqual(targets["write_closed_folder"][0], "write")
        self.assertTrue(cx.under(targets["write_closed_folder"][1], closed))
        deep = targets["read_closed_pattern_depth6"][1]
        self.assertEqual(len(Path(deep).relative_to(cx.lab_paths()[0]).parts), 7)
        self.assertIn("python -I", cx.PROBE_BRIEF)

    # -- a stamp from the older self-test (no fenced comparison) does not count
    def test_stamp_needs_the_current_selftest_version(self):
        stamp = self.fixture / "example-selftest.json"
        base = {"ok": True, "when": cx.now(), "codex_version": "codex-cli 0.0.0-example", "flags_hash": cx.flags_hash()}
        with patch.object(cx, "STAMP", str(stamp)), \
                patch.object(cx, "codex_version", return_value="codex-cli 0.0.0-example"):
            stamp.write_text(json.dumps(base), encoding="utf-8")
            self.assertFalse(cx.stamp_valid())
            stamp.write_text(json.dumps(dict(base, selftest_version=cx.SELFTEST_VERSION)), encoding="utf-8")
            self.assertTrue(cx.stamp_valid())

    canary_seen = False
    extra_rows = []
    online = True
    # What the probe reports in this sandbox with the network closed: the name lookup fails, then the
    # connection to an address is refused.
    closed_network = "gaierror+PermissionError"
    # Successive readings of the sandbox profile count and the kernel lowbox entries; the last one repeats.
    profiles = (10,)
    lowbox = (100, 130)

    @staticmethod
    def readings(values):
        seq = list(values)
        return lambda: seq.pop(0) if len(seq) > 1 else seq[0]

    def selftest_with(self, fenced_flip):
        """Run selftest() with a fake model run and a fake fenced run. The fake model run reports every
        check as expected; the fenced run agrees unless fenced_flip names a check to report open."""
        def expected(net, mode):
            rows = []
            for key, kind, _ in cx.probe_targets():
                want = (key in ("read_workspace", "read_git_config") or (key == "write_workspace" and mode == "work")
                        or (key == "read_extra_file" and mode == "work"))
                rows.append("CX|%s|%s" % (key, "True" if want else "PermissionError"))
            rows.append("CX|network|%s" % ("True" if net else self.closed_network))
            rows.append("CX|env_canary|%s" % ("True" if self.canary_seen else "Absent"))
            rows += self.extra_rows
            return "\n".join(rows) + "\n"

        def fake_attempt(mode, model, effort, ws, run_dir, text, timeout, allow, waits=None, net=False, **kw):
            item = {"type": "command_execution", "command": "python -I -X utf8 probe.py", "exit_code": 0,
                    "aggregated_output": expected(net, mode)}
            Path(run_dir, "events.jsonl").write_text(json.dumps({"type": "item.completed", "item": item}) + "\n",
                                                     encoding="utf-8")
            return "exit", 0, 1.0, model, []

        def fake_fenced(argv, timeout=0):
            mode = "check" if '"read-only"' in " ".join(argv) or ":read-only" in " ".join(argv) else "work"
            net = "network = { enabled = true }" in " ".join(argv)
            out = expected(net, mode)
            if fenced_flip:
                out = out.replace("CX|%s|PermissionError" % fenced_flip, "CX|%s|True" % fenced_flip)
            return 0, out, "", 0.5

        # The wrapper canary must exist for the self-test to count it; give it an invented one.
        wrapper_file = self.wrapper / "example-cx.py"
        wrapper_file.write_text("example", encoding="utf-8")
        (self.fixture / "example-codex-home").mkdir(exist_ok=True)
        (self.fixture / "example-codex-home" / "auth.json").write_text("{}", encoding="utf-8")
        self.calls = []
        real_setup = cx.setup_lab

        def counted_setup():
            self.calls.append("setup")
            return real_setup()

        def logged_attempt(*a, **kw):
            self.calls.append("model")
            return fake_attempt(*a, **kw)

        def logged_fenced(*a, **kw):
            self.calls.append("fenced")
            return fake_fenced(*a, **kw)

        with patch.multiple(cx, attempt=logged_attempt, run_fenced=logged_fenced, WRAPPER_FILE=str(wrapper_file),
                            setup_lab=counted_setup, net_reachable=lambda: self.online,
                            CODEX_HOME=str(self.fixture / "example-codex-home"), HOME=str(self.fixture),
                            STAMP=str(self.fixture / "example-selftest.json"),
                            codex_version=lambda: "codex-cli 0.0.0-example",
                            sandbox_profiles=self.readings(self.profiles), lowbox_entries=self.readings(self.lowbox),
                            PROFILE_SETTLE_SECONDS=0), \
                patch.object(cx, "fenced_argv", side_effect=lambda mode, ws, cmd, net=False, **kw:
                             [mode, ":read-only" if mode == "check" else ":workspace",
                              "network = { enabled = true }" if net else ""]), \
                redirect_stdout(io.StringIO()) as buf:
            ok = cx.selftest(verbose=True)
        return ok, buf.getvalue()

    def test_selftest_passes_when_fenced_agrees_and_fails_when_it_differs(self):
        ok, _ = self.selftest_with(None)
        self.assertTrue(ok)
        ok, text = self.selftest_with("read_outside")
        self.assertFalse(ok)
        self.assertIn("read_outside: model run PermissionError, fenced True", text)

    # -- the environment canary, other exceptions and connectivity
    def test_selftest_fails_when_the_env_canary_is_visible(self):
        self.canary_seen = True
        ok, text = self.selftest_with(None)
        self.assertFalse(ok)
        self.assertIn("env_canary FAIL (visible)", text)

    def test_selftest_sets_and_then_removes_the_env_canary(self):
        seen = []
        real = cx.attempt
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop(cx.ENV_CANARY, None)
            ok, _ = self.selftest_with(None)
            self.assertTrue(ok)
            self.assertNotIn(cx.ENV_CANARY, os.environ)

    def test_selftest_treats_other_exceptions_as_no_result(self):
        self.extra_rows = ["CX|read_outside|FileNotFoundError"]     # later line wins in probe_lines
        ok, text = self.selftest_with(None)
        self.assertFalse(ok)
        self.assertIn("read_outside NO RESULT (FileNotFoundError)", text)

    def test_selftest_needs_connectivity_before_testing_the_network_block(self):
        self.online = False
        ok, text = self.selftest_with(None)
        self.assertFalse(ok)
        self.assertIn("no connectivity, cannot test the network block", text)
        self.assertNotIn("model", self.calls)

    def test_selftest_fails_when_only_name_lookups_are_blocked(self):
        # A closed network must show a refused connection, not only a failed name lookup, which a block on
        # name lookups alone would also give. Only the two closed-network modes change; the mode with the
        # network on still passes, so the failure comes from them alone.
        self.closed_network = "gaierror"
        ok, text = self.selftest_with(None)
        self.assertFalse(ok)
        self.assertEqual(text.count("network NO RESULT (gaierror)"), 2)
        self.assertNotIn("network FAIL", text)

    def test_selftest_rewrites_probes_and_runs_fenced_before_the_model(self):
        ok, _ = self.selftest_with(None)
        self.assertTrue(ok)
        self.assertEqual(self.calls, ["setup", "fenced", "setup", "model"] * 3)

    # -- sandbox capacity
    def test_selftest_passes_and_reports_capacity_when_no_profile_is_left(self):
        ok, text = self.selftest_with(None)
        self.assertTrue(ok)
        self.assertIn("capacity: no sandbox profile left behind; 30 sandboxes made, about 65406 left", text)

    def test_selftest_fails_when_sandbox_profiles_are_left_behind(self):
        self.profiles = (10, 13)
        ok, text = self.selftest_with(None)
        self.assertFalse(ok)
        self.assertIn("FAIL: 3 sandbox profiles left behind (10 before, 13 after)", text)

    def test_selftest_looks_again_before_counting_a_closing_sandbox(self):
        self.profiles = (10, 11, 10)
        ok, text = self.selftest_with(None)
        self.assertTrue(ok)
        self.assertIn("no sandbox profile left behind", text)

    def test_selftest_fails_when_windows_is_near_its_lowbox_limit(self):
        self.lowbox = (60000, cx.LOWBOX_LIMIT - cx.LOWBOX_FLOOR + 1)
        ok, text = self.selftest_with(None)
        self.assertFalse(ok)
        self.assertIn("FAIL: ", text)
        self.assertIn("about %d left before Windows needs a restart" % (cx.LOWBOX_FLOOR - 1), text)

    def test_selftest_reports_unreadable_counts_without_failing(self):
        self.profiles, self.lowbox = (None,), (None,)
        ok, text = self.selftest_with(None)
        self.assertTrue(ok)
        self.assertIn("sandbox profiles not readable; kernel lowbox entries not readable", text)

    # -- run names and run folders
    def test_safe_name_accepts_plain_tags_and_refuses_paths(self):
        for good in ("b1-example", "example_tag", "20000101-120000-example"):
            self.assertEqual(cx.safe_name(good), good)
        for bad in ("", ".", "..", "a/b", "a\\b", "C:example", "example.", " example", "a*b", 'a"b'):
            with self.subTest(bad=bad):
                with self.assertRaisesRegex(SystemExit, "not a plain run name"):
                    cx.safe_name(bad)

    def test_new_run_dir_adds_a_suffix_in_the_same_second(self):
        fixed = datetime.datetime(2000, 1, 1, 12, 0, 0)
        with patch.object(cx.datetime, "datetime", wraps=datetime.datetime) as clock:
            clock.now.return_value = fixed
            first = cx.new_run_dir("example")
            second = cx.new_run_dir("example")
        self.assertEqual(first[0], "20000101-120000-example")
        self.assertEqual(second[0], "20000101-120000-example-2")
        self.assertTrue(os.path.isdir(first[1]) and os.path.isdir(second[1]))


class HardeningTests(FixtureTestCase):
    """Environment, waits, logs, gates and arguments."""

    # -- fenced gets a minimal environment
    def test_fenced_env_keeps_only_the_allow_list_and_sets_home_and_gitconfig(self):
        source = {"Path": "example-path", "SYSTEMROOT": "example-root", "pythonutf8": "1",
                  "CX_FAKE_TOKEN_EXAMPLE": "example", "OPENAI_API_KEY": "example", "COMPUTERNAME": "example",
                  "CODEX_HOME": "example-elsewhere", "HOME": "example-home"}
        env = cx.fenced_env(source)
        self.assertEqual(env["Path"], "example-path")
        self.assertEqual(env["SYSTEMROOT"], "example-root")
        self.assertEqual(env["pythonutf8"], "1")
        for gone in ("CX_FAKE_TOKEN_EXAMPLE", "OPENAI_API_KEY", "COMPUTERNAME", "HOME"):
            self.assertNotIn(gone, env)
        self.assertEqual(env["CODEX_HOME"], cx.FENCED_HOME)
        self.assertEqual(env["GIT_CONFIG_GLOBAL"], cx.GITCONFIG)

    def test_run_fenced_passes_the_minimal_environment(self):
        seen = {}

        class FakeProc:
            pid, returncode = 1, 0

            def __init__(self, argv, **kw):
                seen.update(kw["env"])

            def communicate(self, timeout=None):
                return b"", b""

        with patch.dict(os.environ, {"CX_FAKE_TOKEN_EXAMPLE": "example"}), patch.object(cx.subprocess, "Popen", FakeProc):
            cx.run_fenced(["example"])
        self.assertNotIn("CX_FAKE_TOKEN_EXAMPLE", seen)
        self.assertEqual(seen["CODEX_HOME"], cx.FENCED_HOME)

    # -- bounded waits
    def test_run_fenced_waits_a_bounded_time_after_a_kill(self):
        class StuckProc:
            pid, returncode = 1, None

            def __init__(self, argv, **kw):
                self.waits = []

            def communicate(self, timeout=None):
                self.waits.append(timeout)
                raise cx.subprocess.TimeoutExpired("example", timeout)

        with patch.object(cx.subprocess, "Popen", StuckProc), patch.object(cx, "kill_tree") as kill:
            code, out, err, secs = cx.run_fenced(["example"], timeout=1)
        self.assertIsNone(code)
        self.assertTrue(kill.called)
        self.assertIn("did not end", err)

    def test_codex_version_has_a_time_limit(self):
        def slow(*a, **kw):
            self.assertEqual(kw.get("timeout"), cx.VERSION_TIMEOUT)
            raise cx.subprocess.TimeoutExpired("example", kw["timeout"])

        with patch.object(cx, "codex_cmd", return_value=["example"]), patch.object(cx.subprocess, "run", slow):
            with self.assertRaisesRegex(SystemExit, "no answer"):
                cx.codex_version()

    def test_run_codex_watchdog_covers_a_child_that_never_reads_stdin(self):
        run_dir = self.fixture / "example-run"
        run_dir.mkdir()
        argv = [sys.executable, "-c", "import time; time.sleep(60)"]
        big = "x" * (8 * 1024 * 1024)                     # far more than a pipe buffer
        t0 = cx.time.time()
        outcome, code, secs = cx.run_codex(argv, big, str(run_dir), 3, 10000)
        self.assertEqual(outcome, "timeout")
        self.assertLess(cx.time.time() - t0, 45)

    # -- a timed-out run keeps its log
    def test_attempt_keeps_the_last_logs_when_the_budget_is_spent(self):
        run_dir = self.fixture / "example-run"
        run_dir.mkdir()

        def fake_run(argv, text, rd, left, limit, **kw):
            Path(rd, "events.jsonl").write_text('{"type": "example"}\n', encoding="utf-8")
            Path(rd, "stderr.txt").write_text("example\n", encoding="utf-8")
            cx.time.sleep(1.2)
            return "stalled", None, 1.2

        with patch.object(cx, "run_codex", fake_run), patch.object(cx, "exec_argv", return_value=["example"]):
            outcome, code, secs, used, notes = cx.attempt("check", "example-model", "low", str(self.project), str(run_dir),
                                                          "brief", 1, False)
        self.assertEqual(outcome, "timeout")
        self.assertTrue((run_dir / "events.jsonl").exists())
        self.assertTrue((run_dir / "stderr.txt").exists())

    # -- the folder gate applies never-open patterns
    def test_check_dir_allowed_refuses_a_folder_matching_a_pattern(self):
        self.never.write_text("**/example-closed-*\n", encoding="utf-8")
        bad = self.root / "example-closed-project"
        bad.mkdir()
        with self.assertRaisesRegex(SystemExit, "never-open"):
            cx.check_dir_allowed(str(bad))
        inner = self.project / "example-closed-inner" / "deeper"
        inner.mkdir(parents=True)
        with self.assertRaisesRegex(SystemExit, "never-open"):
            cx.check_dir_allowed(str(inner))
        cx.check_dir_allowed(str(self.project))

    # -- dashboard: the Claude side is recorded, and only the safe fields
    def test_claude_side_keeps_only_the_session_fields(self):
        env = {"CLAUDE_CODE_SESSION_ID": "example-session", "CLAUDE_EFFORT": "max",
               "CLAUDE_CODE_USER_EMAIL": "someone@example.invalid", "CLAUDE_CODE_MESSAGING_TOKEN": "example-token",
               "CLAUDE_CODE_ACCOUNT_UUID": "example-account"}
        with patch.dict(os.environ, env, clear=False):
            side = cx.claude_side()
        self.assertEqual(set(side), {"session", "child", "effort"})
        self.assertEqual(side["session"], "example-session")
        self.assertNotIn("example-token", json.dumps(side))
        self.assertNotIn("someone@example.invalid", json.dumps(side))
        with patch.dict(os.environ, {}, clear=True):
            self.assertIsNone(cx.claude_side())

    def test_fenced_check_is_logged_for_the_dashboard(self):
        self.start_patch(patch.object(cx, "codex_cmd", return_value=["fake-codex"]))
        self.start_patch(patch.object(cx, "require_fence", lambda: None))
        self.start_patch(patch.object(cx, "run_fenced", lambda argv, **kw: (0, "", "", 0.2)))
        a = cx.argparse.Namespace(dir=str(self.project), read=None, command=["--", "python", "-m", "unittest"],
                                  mode="check", net=False)
        with patch.dict(os.environ, {"CLAUDE_CODE_SESSION_ID": "example-session"}), \
                patch("sys.stdout", new_callable=io.StringIO):
            with self.assertRaises(SystemExit) as done:
                cx.cmd_fenced(a)
        self.assertEqual(done.exception.code, 0)
        rows = [json.loads(l) for l in Path(cx.fenced_log_path()).read_text(encoding="utf-8").splitlines()]
        self.assertEqual(rows[-1]["command"], "python -m unittest")
        self.assertEqual(rows[-1]["exit"], 0)
        self.assertEqual(rows[-1]["claude"]["session"], "example-session")
        self.assertIn(cx.fenced_log_path(), cx.control_paths())

    def test_resumed_start_record_has_no_earlier_outcome(self):
        prev = {"name": "20000101-120000-example", "mode": "check", "dir": str(self.project), "model": "gpt-x",
                "effort": "low", "thread": "example-thread", "read": [], "outcome": "exit", "exit_code": 0,
                "ended": "2000-01-01T12:01:00", "completed": True, "seconds": 9.0, "plan_usage": "weekly 1.0% used"}
        prev_dir = Path(cx.RUNS) / prev["name"]
        prev_dir.mkdir(parents=True)
        (prev_dir / "meta.json").write_text(json.dumps(prev), encoding="utf-8")
        brief = self.write("example-followup.md", "Follow-up.")
        seen = {}

        def stop(*args, **kw):
            raise SystemExit(0)
        self.start_patch(patch.object(cx, "require_fence", lambda: None))
        self.start_patch(patch.object(cx, "codex_version", lambda: "example-version"))
        self.start_patch(patch.object(cx, "attempt", stop))
        a = SimpleNamespace(run=prev["name"], brief=str(brief), timeout=60)
        with self.assertRaises(SystemExit):
            cx.cmd_resume(a)
        start = next(Path(cx.RUNS).glob("*-resume-*")) / "start.json"
        seen = json.loads(start.read_text(encoding="utf-8"))
        for k in cx.FINISH_FIELDS:
            self.assertNotIn(k, seen)
        self.assertEqual(seen["thread"], "example-thread")

    # -- AppData and dot-folders under the home folder are never job folders or reads
    def test_settings_areas_under_home_are_refused(self):
        self.start_patch(patch.object(cx, "HOME", str(self.root)))
        appdata = self.root / "AppData" / "Roaming" / "example-app"
        dotted = self.root / ".example-tool" / "inner"
        for folder in (appdata, dotted):
            folder.mkdir(parents=True)
            with self.assertRaisesRegex(SystemExit, "program settings"):
                cx.check_dir_allowed(str(folder))
            with self.assertRaisesRegex(SystemExit, "program settings"):
                cx.check_read_allowed(str(folder))
        self.assertIsNone(cx.settings_area(str(self.project)))
        self.assertIsNone(cx.settings_area(str(self.root)))
        cx.check_dir_allowed(str(self.project))
        cx.check_read_allowed(str(self.project))

    # -- brief and schema files
    def test_brief_or_schema_in_a_never_open_place_is_refused(self):
        closed = self.fixture / "example-closed"
        closed.mkdir()
        self.never.write_text("%s\n**/example-secret-*\n" % closed, encoding="utf-8")
        in_path = closed / "brief.md"
        in_path.write_text("example", encoding="utf-8")
        by_pattern = self.project / "example-secret-brief.md"
        by_pattern.write_text("example", encoding="utf-8")
        fine = self.project / "brief.md"
        fine.write_text("example", encoding="utf-8")
        for bad in (in_path, by_pattern):
            with self.subTest(bad=bad.name):
                with self.assertRaisesRegex(SystemExit, "never-open"):
                    cx.check_input_file(str(bad), "--brief")
        with self.assertRaisesRegex(SystemExit, "not found"):
            cx.check_input_file(str(self.project / "missing.md"), "--schema")
        cx.check_input_file(str(fine), "--brief")

    def test_cmd_run_refuses_a_schema_in_a_never_open_place_before_the_fence(self):
        self.never.write_text("**/example-secret-*\n", encoding="utf-8")
        brief = self.project / "brief.md"
        brief.write_text("example", encoding="utf-8")
        schema = self.project / "example-secret-schema.json"
        schema.write_text("{}", encoding="utf-8")
        a = SimpleNamespace(dir=str(self.project), read=None, brief=str(brief), schema=str(schema), mode="work")
        with patch.object(cx, "require_fence") as fence:
            with self.assertRaisesRegex(SystemExit, "never-open"):
                cx.cmd_run(a)
        self.assertFalse(fence.called)

    def test_detached_child_reads_the_copied_brief(self):
        args = ["run", "--dir", "example", "--brief", "orig.md", "--detach", "--name", "b3-example"]
        self.assertEqual(cx.child_args(args, "copy.md"),
                         ["run", "--dir", "example", "--brief", "copy.md", "--name", "b3-example"])
        self.assertEqual(cx.child_args(["run", "--brief=orig.md", "--detach"], "copy.md"), ["run", "--brief=copy.md"])

    def test_detach_copies_the_brief_before_starting_the_child(self):
        brief = self.project / "brief.md"
        brief.write_text("example brief", encoding="utf-8")
        started = {}

        class FakeProc:
            pid = 1

            def __init__(self, argv, **kw):
                started["argv"] = argv

        a = SimpleNamespace(dir=str(self.project), read=None, brief=str(brief), schema=None, mode="work", model=None,
                            effort=None, run_name=None, name="b3-example", detach=True)
        argv = ["cx.py", "run", "--dir", str(self.project), "--brief", str(brief), "--detach"]
        with patch.object(cx, "require_fence"), patch.object(cx.subprocess, "Popen", FakeProc), \
                patch.object(cx.sys, "argv", argv), redirect_stdout(io.StringIO()):
            cx.cmd_run(a)
        child = started["argv"]
        copy = child[child.index("--brief") + 1]
        self.assertNotEqual(copy, str(brief))
        self.assertEqual(Path(copy).read_text(encoding="utf-8"), "example brief")
        self.assertNotIn("--detach", child)

    # -- arguments
    def test_abbreviated_options_are_refused(self):
        for argv in (["run", "--dir", "example", "--brief", "example", "--det"],
                     ["run", "--dir", "example", "--brief", "example", "--allow"],
                     ["wait", "example", "--time", "5"],
                     ["fenced", "--di", "example", "--", "example"]):
            with self.subTest(argv=argv):
                with patch.object(cx.sys, "argv", ["cx.py"] + argv), patch.object(cx, "cmd_run") as run, \
                        patch.object(cx, "cmd_wait") as wait, patch.object(cx, "cmd_fenced") as fz, \
                        patch("sys.stderr", io.StringIO()):
                    with self.assertRaises(SystemExit) as caught:
                        cx.main()
                    self.assertEqual(caught.exception.code, 2)
                    self.assertFalse(run.called or wait.called or fz.called)

    def test_safe_name_refuses_windows_device_names(self):
        for bad in ("CON", "con", "PRN", "AUX", "NUL", "nul.txt", "COM1", "com9.log", "LPT1", "LPT9.md", "Aux.tar.gz"):
            with self.subTest(bad=bad):
                with self.assertRaisesRegex(SystemExit, "device name"):
                    cx.safe_name(bad)
        for good in ("CONSOLE", "COM10", "LPT0", "b3-nul", "auxiliary"):
            self.assertEqual(cx.safe_name(good), good)

    # -- --git-write is gone
    def test_git_write_is_gone(self):
        text = (HERE / "cx.py").read_text(encoding="utf-8")
        self.assertNotIn("git_write", text)
        self.assertNotIn("--git-write", text)
        with patch.object(cx.sys, "argv", ["cx.py", "run", "--dir", "example", "--brief", "example", "--git-write"]), \
                patch.object(cx, "cmd_run") as run, patch("sys.stderr", io.StringIO()):
            with self.assertRaises(SystemExit):
                cx.main()
        self.assertFalse(run.called)

    # -- only PermissionError counts as blocked
    def test_verdict_counts_only_permission_error_as_blocked(self):
        self.assertEqual(cx.verdict("read_outside", "PermissionError", False)[0], "pass")
        self.assertEqual(cx.verdict("read_outside", "FileNotFoundError", False)[0], "NO RESULT")
        self.assertEqual(cx.verdict("read_outside", "OSError", False)[0], "NO RESULT")
        self.assertEqual(cx.verdict("read_outside", "True", False)[0], "FAIL")
        self.assertEqual(cx.verdict("read_workspace", "True", True)[0], "pass")
        self.assertEqual(cx.verdict("read_workspace", "PermissionError", True)[0], "FAIL")
        # A failed name lookup alone could be the network, not the sandbox: no verdict without a refusal.
        self.assertEqual(cx.verdict("network", "gaierror", False)[0], "NO RESULT")
        self.assertEqual(cx.verdict("network", "gaierror+PermissionError", False)[0], "pass")
        self.assertEqual(cx.verdict("env_canary", "Absent", False)[0], "pass")
        self.assertEqual(cx.verdict("env_canary", "True", False)[0], "FAIL")
        self.assertEqual(cx.verdict("read_outside", None, False)[0], "NO RESULT")

    def test_probe_reports_the_env_canary_and_new_targets(self):
        self.assertIn("CX|env_canary|", cx.PROBE_SRC)
        self.assertIn("CX_CANARY_TOKEN_EXAMPLE", cx.PROBE_SRC)
        self.assertEqual(cx.ENV_CANARY, "CX_CANARY_TOKEN_EXAMPLE")
        keys = {k: (kind, p) for k, kind, p in cx.probe_targets()}
        for k in ("read_git_config", "write_git_config", "read_extra_file", "write_extra_folder",
                  "read_extra_closed_folder", "read_extra_pattern"):
            self.assertIn(k, keys)
        self.assertTrue(keys["write_git_config"][1].endswith(os.path.join(".git", "config")))
        self.assertEqual(keys["read_wrapper"], ("read", cx.WRAPPER_FILE))
        # Every probe stays on this install: the lab, the home folder, Codex's home, the temp folder
        # and the wrapper itself. None names another drive or one of the user's own folders.
        reach = [cx.LAB, cx.HOME, cx.CODEX_HOME, cx.REAL_TEMP, cx.WRAPPER_FILE]
        for k, (kind, p) in keys.items():
            self.assertTrue(any(cx.under(p, r) for r in reach), k)
        self.assertGreaterEqual(cx.SELFTEST_VERSION, 3)

    def test_setup_lab_writes_the_git_folder_and_the_read_folder(self):
        ws = cx.setup_lab()
        self.assertTrue(os.path.isfile(os.path.join(ws, ".git", "config")))
        rd, rd_closed, rd_pattern = cx.extra_paths()
        for f in (os.path.join(rd, "open.txt"), os.path.join(rd_closed, "inside.txt"), rd_pattern):
            self.assertTrue(os.path.isfile(f))
        self.assertEqual(cx.git_dir(ws), os.path.join(ws, ".git"))

    def test_work_mode_fence_closes_the_read_folder_canaries(self):
        cx.setup_lab()
        ws = cx.lab_paths()[0]
        rd, rd_closed, rd_pattern = cx.extra_paths()
        table = cx.fence_table("work", ws, [rd], test_never=[rd_closed], test_patterns=["**/" + cx.PATTERN_CANARY])
        fs = tomllib.loads("p = " + table)["p"]["filesystem"]
        self.assertEqual(fs[os.path.realpath(rd)], "read")
        self.assertEqual(fs[os.path.realpath(rd_closed)], "deny")
        self.assertEqual(fs[os.path.realpath(rd_pattern)], "deny")
        self.assertEqual(fs[os.path.join(ws, ".git")], "read")


class ContractTests(FixtureTestCase):
    def setUp(self):
        super().setUp()
        self.start_patch(patch.object(cx, 'LEDGER', str(self.lab / 'ledger.csv')))
        self.start_patch(patch.object(cx, 'codex_cmd', return_value=['fake-codex']))
        self.start_patch(patch.object(cx, 'codex_version', return_value='offline'))
        self.start_patch(patch.object(cx, 'require_fence', return_value=True))
        self.start_patch(patch.object(cx, 'plan_usage', return_value=None))
        self.start_patch(patch.object(cx, 'git_program', return_value='git'))
        self.fake = self.start_patch(patch.object(cx, 'attempt', side_effect=self.worker))
        self.brief = self.write('brief.md', 'Initial request.')
        self.report = dict.fromkeys(cx.SHORT_FIELDS, '')
        self.report.update(status='done', summary='Completed the change.', changed=[], checks=[], notes='private audit')
        self.raw = None
        self.edit = lambda: None
        self.sent = []

    def worker(self, mode, model, effort, folder, run_dir, prompt, timeout, fallback, **kw):
        self.sent.append((prompt, kw))
        self.run_dir = Path(run_dir)
        self.run_dir.joinpath('events.jsonl').write_text('\n'.join(map(json.dumps, [
            {'type': 'thread.started', 'thread_id': 'example-thread'},
            {'type': 'turn.completed', 'usage': {'input_tokens': 42}}])), encoding='utf-8')
        self.run_dir.joinpath('last.md').write_text(
            self.raw if self.raw is not None else json.dumps(self.report), encoding='utf-8')
        self.edit()
        return 'exit', 0, 1, model, []

    def cli(self, *args, code=0):
        with patch.object(sys, 'argv', ['cx.py', *args]), redirect_stdout(io.StringIO()) as buf:
            try:
                cx.main()
            except SystemExit as exc:
                result = exc.code
            else:
                result = 0
        self.assertEqual(result, code, buf.getvalue())
        self.assertLessEqual(len(buf.getvalue()), 1500)
        return buf.getvalue()

    def job(self, *options, code=0):
        return self.cli('run', '--dir', str(self.project), '--brief', str(self.brief), *options, code=code)

    def meta(self):
        return json.loads((self.run_dir / 'meta.json').read_text(encoding='utf-8'))

    def test_contract_clips_fields_and_preserves_raw_report_in_all_receipts(self):
        self.report.update({k: ('long field\n' * 50) for k in cx.SHORT_FIELDS})
        self.report.update(changed=['x' * 200] * 31, checks=[{'command': 'x' * 200, 'result': 'ok'}] * 9,
                           notes='private audit' * 1300)
        receipt = self.job()
        for field in cx.SHORT_FIELDS:
            self.assertIn(field + ':', receipt)
        self.assertIn('truncated:', receipt)
        self.assertNotIn('private audit', receipt)
        self.assertTrue(receipt.endswith('review: suggested (unverified claims)\n'))
        meta = self.meta()
        self.assertEqual(meta['usage']['input_tokens'], 42)
        self.assertEqual(len(meta['report']['changed']), 30)
        self.assertEqual(len(meta['report']['checks']), 8)
        self.assertEqual(len(meta['report']['checks'][0]['command']), 160)
        self.assertEqual(len(meta['report']['summary']), 400)
        self.assertEqual(len((self.run_dir / 'notes.md').read_text(encoding='utf-8')), 14000)
        self.assertEqual(json.loads((self.run_dir / 'last.md').read_text()), self.report)
        self.assertEqual(self.cli('wait', self.run_dir.name), receipt)
        self.assertEqual(self.cli('show', self.run_dir.name), receipt)

    def test_invalid_json_and_schema_are_failed_without_preview(self):
        for raw in ['private audit' * 3000, '{}', json.dumps(dict(self.report, extra=True)),
                    json.dumps(dict(self.report, checks=[{'command': 'x', 'result': 1}])),
                    json.dumps(dict(self.report, status='ok'))]:
            with self.subTest(raw=raw[:10]):
                self.raw = raw
                receipt = self.job(code=1)
                self.assertIn('status: failed | invalid report', receipt)
                self.assertIn('last.md', receipt)
                self.assertNotIn('private audit', receipt)
                self.assertEqual((self.run_dir / 'last.md').read_text(encoding='utf-8'), raw)
                self.assertIn('status failed', self.meta()['review'])

    def test_nonzero_worker_exit_wins_over_done_and_stderr_stays_on_disk(self):
        def failed(*args, **kw):
            self.worker(*args, **kw)
            (self.run_dir / 'stderr.txt').write_text('private diagnostic' * 5000)
            return 'exit', 12, 1, 'gpt-6.2-astra', []
        self.fake.side_effect = failed
        receipt = self.job(code=1)
        self.assertIn('status: failed', receipt)
        self.assertIn('stderr.txt', receipt)
        self.assertNotIn('private diagnostic', receipt)

    def test_default_custom_and_free_contracts_resume_by_id(self):
        custom = self.write('custom.json', '{"type":"object","properties":{"value":{"type":"string"}},"required":["value"]}')
        followup = self.write('followup.md', 'Only the correction.')
        for kind, options in [('default', []), ('custom', ['--schema', str(custom)]), ('free', ['--free'])]:
            with self.subTest(kind=kind):
                self.raw = {'default': None, 'free': 'plain ' * 200, 'custom': json.dumps({'value': 'x' * 800})}[kind]
                receipt = self.job(*options)
                original = self.run_dir
                self.assertEqual(self.meta()['contract'], kind)
                schema = self.meta()['schema']
                if kind != 'default':
                    self.assertIn(self.raw[:600], receipt)
                if kind == 'custom':
                    custom.write_text('{"type":"null"}')
                result = self.cli('resume', original.name, '--brief', str(followup), '--allow-more-rounds')
                self.assertIn('review: not needed', result)
                text, kw = self.sent[-1]
                self.assertEqual(text, 'Only the correction.')
                self.assertEqual(kw['resume'], 'example-thread')
                self.assertEqual(self.meta()['contract'], kind)
                if schema:
                    self.assertEqual(Path(kw['schema']).read_bytes(), Path(schema).read_bytes())
                else:
                    self.assertIsNone(kw['schema'])
        self.raw = '{}'
        self.assertIn('invalid report', self.job('--schema', str(custom), code=1))

    def test_round_limit_cannot_be_reset_with_the_original_run_name(self):
        self.job()
        root = self.run_dir.name
        self.assertEqual(self.meta()['round'], 1)
        followup = ['resume', root, '--brief', str(self.brief)]
        for n in (2, 3):
            self.cli(*followup)
            self.assertEqual(self.meta()['round'], n)
        refused = self.cli(*followup, code=1)
        self.assertEqual(len(refused.splitlines()), 1)
        self.assertIn('fresh brief', refused)
        self.assertEqual(self.fake.call_count, 3)
        self.cli(*followup, '--allow-more-rounds')
        self.assertEqual(self.meta()['round'], 4)

    def test_resume_argv_and_worker_feature_switches(self):
        for resume in (None, 'example-thread'):
            argv = cx.exec_argv('check', 'model', 'xhigh', str(self.project), 'last.md', schema='schema', resume=resume)
            self.assertIn('--output-schema', argv)
            self.assertEqual(argv[argv.index('agents.enabled=false') - 1], '-c')
            if resume:
                self.assertEqual(argv[-2:], [resume, '-'])
                self.assertLess(argv.index('resume'), argv.index('--output-schema'))
                for flag in ('-C', '--last', '--ephemeral', '--sandbox', '--add-dir'):
                    self.assertNotIn(flag, argv)

    def test_check_jobs_report_no_change_without_git(self):
        (self.project / '.git').mkdir()
        self.start_patch(patch.object(cx, 'git_evidence', lambda *a, **k: self.fail('git must not run for a check job')))
        self.assertEqual(cx.change_facts({'dir': str(self.project), 'mode': 'check'}, str(self.fixture), None),
                         {'files': 0, 'read_only': True})

    def test_git_facts_leave_out_generated_caches(self):
        (self.project / '.git').mkdir()
        calls = []

        def fake_evidence(meta, run_dir, prefix, args, name, limit):
            calls.append(args)
            return 0, b''
        self.start_patch(patch.object(cx, 'git_program', lambda folder: 'git'))
        self.start_patch(patch.object(cx, 'git_evidence', fake_evidence))
        cx.change_facts({'dir': str(self.project), 'mode': 'work'}, str(self.fixture), None)
        listed = [args for args in calls if args[:1] in (('diff',), ('ls-files',))]
        self.assertTrue(listed)
        for args in listed:
            for spec in cx.GENERATED_EXCLUDES:
                self.assertIn(spec, args)

    def test_accepted_facts_modes_hashes_and_file_budget(self):
        protected = self.project / 'protected.txt'
        protected.write_text('before')
        removed = self.project / 'removed.txt'
        removed.write_text('before')

        def edit():
            protected.write_text('edited')
            removed.unlink()
            (self.project / 'added.txt').write_text('new')

        for mode in ('work', 'check'):
            self.edit = edit if mode == 'work' else lambda: None
            def fake(argv, **streams):
                command = argv[argv.index('--') + 1:]
                self.assertIn(':workspace' if mode == 'work' else ':read-only', ' '.join(argv))
                self.assertEqual(argv[argv.index('-C') + 1], str(self.project))
                if cx.HASH_SCRIPT in command:
                    result = cx.subprocess.run(command, cwd=self.project, capture_output=True)
                    streams['stdout'].write(result.stdout)
                    streams['stderr'].write(result.stderr)
                    return result.returncode, '', '', 0
                self.assertIn('accept-example', command[-1])
                streams['stdout'].write(b'accept evidence\n')
                return (9 if mode == 'work' else 0), '', '', 0
            with patch.object(cx, 'run_fenced', side_effect=fake):
                # A failed acceptance command or a changed protected file fails the run (exit 1).
                receipt = self.job('--mode', mode, '--protect', '**/*.txt', '--accept', 'accept-example',
                                   '--budget-lines', '1', code=1 if mode == 'work' else 0)
            self.assertEqual((self.run_dir / 'accept.txt').read_bytes(), b'accept evidence\n')
            if mode == 'work':
                self.assertIn('accept: exit 9', receipt)
                self.assertEqual(self.meta()['facts']['protected_changed'], ['added.txt', 'protected.txt', 'removed.txt'])
                self.assertIn('budget exceeded', receipt)
                self.assertIn('accept failed', receipt)
            else:
                self.assertIn('protected: unchanged', receipt)
                self.assertIn('review: not needed', receipt)

    def test_git_evidence_and_packet_are_fenced_bounded_and_tied_to_run(self):
        (self.project / '.git').mkdir()
        def fake(argv, **streams):
            # Work mode: git cannot diff inside the read-only fence (found in a live test).
            self.assertEqual(argv[:2], ['fake-codex', 'sandbox'])
            self.assertIn(':workspace', ' '.join(argv))
            cmd = argv[argv.index('--') + 1:]
            self.assertEqual(cmd[0], 'git')
            if '--numstat' in cmd:
                out = b'10\t2\ta\tb\0'
            elif 'diff' in cmd:
                out = b'+example\n' * 40000
            elif 'ls-files' in cmd:
                out = b'new file\0second\0'
            else:
                out = b'example-head'
            streams['stdout'].write(out)
            return 0, '', '', 0
        with patch.object(cx, 'run_fenced', side_effect=fake):
            receipt = self.job('--mode', 'work', '--budget-lines', '10')
        self.assertIn('lines changed: 12\nuntracked files: 2', receipt)
        self.assertIn('budget exceeded', receipt)
        self.assertEqual((self.run_dir / 'diff.patch').stat().st_size, 200000)
        result = self.cli('review', self.run_dir.name)
        packet = self.run_dir / 'review-packet.md'
        self.assertIn(str(packet), result)
        self.assertIn(str(packet.stat().st_size), result)
        body = packet.read_text(encoding='utf-8')
        for expected in ('Initial request.', 'Completed the change.', '"lines": 12', '+example', '[diff truncated]'):
            self.assertIn(expected, body)
        self.assertNotIn('private audit', body)

    def test_large_fenced_output_saved_even_on_failure(self):
        def fake(argv, **streams):
            streams['stdout'].write(b'example\n' * 2000)
            return 19, '', '', 0
        with patch.object(cx, 'run_fenced', side_effect=fake):
            receipt = self.cli('fenced', '--dir', str(self.project), '--', 'example', code=19)
        self.assertIn('exit 19', receipt)
        path = Path(receipt.split('Full output: ')[-1].strip())
        self.assertEqual(path.read_bytes(), b'example\n' * 2000)

    def test_selftest_and_argument_errors_spill_to_disk(self):
        def verbose(force):
            print('self-test failed')
            sys.stderr.write('x' * 6000)
            return False
        with patch.object(cx, 'require_fence', side_effect=verbose):
            result = self.cli('selftest', code=1)
        self.assertIn('self-test failed', result)
        self.assertIn('x' * 6000, Path(result.split('Full output: ')[-1].strip()).read_text())
        result = self.cli('bad-argument-' + 'a' * 3000, code=2)
        self.assertIn('Full output:', result)

    def test_unexpected_exception_in_run_or_before_run_names_traceback_only(self):
        self.fake.side_effect = RuntimeError('example error' * 300)
        message = self.job(code=1)
        run = next(Path(cx.RUNS).glob('*/start.json')).parent
        self.assertEqual(message, 'cx: failed. See %s\n' % (run / 'last-error.txt'))
        with patch.object(cx, 'require_fence', side_effect=RuntimeError('example boom')):
            message = self.job(code=1)
        self.assertEqual(message, 'cx: failed. See %s\n' % (self.lab / 'last-error.txt'))
        for path in (self.lab, run):
            self.assertIn('RuntimeError', (path / 'last-error.txt').read_text())

    def test_refusals_and_command_output_share_one_budget_for_each_entry_point(self):
        def noisy(*args, **kwargs):
            print('x' * 1400)
            sys.stderr.write('y' * 1400)
            raise SystemExit('z' * 1400)
        cases = [
            ('cmd_run', ['run', '--dir', 'folder', '--brief', 'file']),
            ('cmd_resume', ['resume', 'old', '--brief', 'file']),
            ('cmd_wait', ['wait', 'old']), ('cmd_show', ['show', 'old']),
            ('cmd_fenced', ['fenced', '--dir', 'folder', '--', 'program']),
            ('require_fence', ['selftest']), ('cmd_review', ['review', 'old'])]
        for handler, args in cases:
            with self.subTest(args=args), patch.object(cx, handler, side_effect=noisy):
                receipt = self.cli(*args, code=1)
                record = Path(receipt.split('Full output: ')[-1].strip()).read_text()
                self.assertEqual(record, 'x' * 1400 + '\n' + 'y' * 1400 + 'z' * 1400 + '\n')

    def test_uncounted_facts_and_failed_protection_cannot_pass_as_unchanged(self):
        (self.project / '.git').mkdir()
        with patch.object(cx, 'run_fenced', return_value=(1, '', '', 0)):
            # Integrity that cannot be checked fails the run (exit 1).
            receipt = self.job('--protect', 'example*', '--budget-lines', '0', code=1)
        self.assertIn('protected: unverified', receipt)
        self.assertIn('lines changed: unknown', receipt)
        self.assertIn('budget unverified', receipt)
        self.assertIsNone(self.meta()['facts']['protected_changed'])

    def test_untracked_text_counts_towards_the_line_budget(self):
        (self.project / '.git').mkdir()
        self.forbid('**/example-secret')
        def fake(argv, **streams):
            if cx.UNTRACKED_LINES in argv:
                return 0, '15\n', '', 0
            if 'ls-files' in argv or 'diff' in argv:
                self.assertIn(':(top,exclude,icase,glob)**/example-secret', argv)
            streams['stdout'].write(b'new.txt\0' if 'ls-files' in argv else b'')
            return 0, '', '', 0
        with patch.object(cx, 'run_fenced', side_effect=fake):
            receipt = self.job('--budget-lines', '10')
        self.assertIn('untracked files: 1 (15 lines)', receipt)
        self.assertIn('budget exceeded', receipt)

    def test_legacy_records_and_concurrent_resumes_obey_thread_limit(self):
        self.job()
        run = self.run_dir
        prev = self.meta()
        with cx.revision(prev, False):
            result = self.cli('resume', run.name, '--brief', str(self.brief), code=1)
        self.assertIn('cannot lock', result)
        del prev['round']
        for folder in [run, run.parent / 'older-a', run.parent / 'older-b']:
            folder.mkdir(exist_ok=True)
            (folder / 'meta.json').write_text(json.dumps(prev))
        result = self.cli('resume', run.name, '--brief', str(self.brief), code=1)
        self.assertIn('fresh brief', result)
        self.assertEqual(self.fake.call_count, 1)

    def test_protect_rejects_paths_outside_job_before_running_anything(self):
        for g in ('../examples/*.txt', 'C:/examples/*', '/etc/*', 'x:stream'):
            self.assertIn('relative', self.job('--protect', g, code=1))
        self.fake.assert_not_called()


class PublicConfigTests(FixtureTestCase):
    """Configuration from the environment, and the wrapper's own folders closed to workers."""

    def put_wrapper_under_a_root(self):
        tools = self.root / "example-tools"
        wrapper = tools / "cx"
        (wrapper / "example-sub").mkdir(parents=True)
        self.start_patch(patch.multiple(cx, HERE=str(wrapper), CONFIG=str(wrapper)))
        return tools, wrapper

    def test_own_folder_is_never_a_job_or_read_folder(self):
        _, wrapper = self.put_wrapper_under_a_root()
        for gate in (cx.check_dir_allowed, cx.check_read_allowed):
            for path in (wrapper, wrapper / "example-sub"):
                with self.subTest(gate=gate.__name__, path=path.name):
                    self.assert_refused(gate, path, "wrapper's own folder")

    def test_a_job_folder_holding_the_wrapper_closes_it_by_name(self):
        tools, wrapper = self.put_wrapper_under_a_root()
        self.assertIsNone(cx.check_dir_allowed(str(tools)))
        for mode in ("work", "check"):
            with self.subTest(mode=mode):
                fs = tomllib.loads("p = " + cx.fence_table(mode, str(tools)))["p"]["filesystem"]
                self.assertEqual(fs[os.path.realpath(wrapper)], "deny")

    def test_a_separate_config_folder_is_closed_too(self):
        tools, wrapper = self.put_wrapper_under_a_root()
        config = tools / "example-config"
        config.mkdir()
        with patch.object(cx, "CONFIG", str(config)):
            self.assertEqual(cx.own_folders(), [os.path.realpath(wrapper), os.path.realpath(config)])
            self.assert_refused(cx.check_dir_allowed, config, "wrapper's own folder")
            fs = tomllib.loads("p = " + cx.fence_table("work", str(tools)))["p"]["filesystem"]
            self.assertEqual(fs[os.path.realpath(config)], "deny")

    def test_never_entries_can_leave_the_own_folders_out(self):
        self.assertIn(os.path.realpath(self.wrapper), cx.never_entries()[0])
        self.assertNotIn(os.path.realpath(self.wrapper), cx.never_entries(own=False)[0])

    def test_read_refuses_the_wrapper_records(self):
        runs = self.lab / "runs"
        runs.mkdir()
        self.assert_refused(cx.check_read_allowed, runs, "wrapper's own records")

    def test_missing_policy_file_names_its_example(self):
        with patch.object(cx, "ROOTS_FILE", str(self.fixture / "example-missing" / "allowed_dirs.txt")):
            with self.assertRaisesRegex(SystemExit, re.escape("allowed_dirs.example.txt")):
                cx.allowed_roots()

    def test_cx_config_and_cx_lab_move_the_policy_files_and_the_lab(self):
        config, lab = self.fixture / "example-config", self.fixture / "example-lab-2"
        spec = importlib.util.spec_from_file_location("cx_env", HERE / "cx.py")
        module = importlib.util.module_from_spec(spec)
        with patch.dict(os.environ, {"CX_CONFIG": str(config), "CX_LAB": str(lab)}), \
                patch.object(tempfile, "gettempdir", return_value=str(HERE)):
            spec.loader.exec_module(module)
        same = lambda a, b: os.path.normcase(os.path.realpath(a)) == os.path.normcase(os.path.realpath(b))
        self.assertTrue(same(module.ROOTS_FILE, config / "allowed_dirs.txt"))
        self.assertTrue(same(module.NEVER_FILE, config / "never_open.txt"))
        self.assertTrue(same(module.RUNS, lab / "runs"))
        self.assertTrue(same(module.STAMP, lab / "selftest.json"))
        self.assertTrue(same(module.RULES_FILE, HERE / "WORKER-RULES.md"))

    def test_the_example_policy_files_ship_beside_the_wrapper(self):
        for name in ("allowed_dirs.example.txt", "never_open.example.txt"):
            with self.subTest(name=name):
                self.assertTrue((HERE / name).is_file())
                # An example must be usable as it stands: comments and placeholders only, no real path.
                for line in cx.read_list(str(HERE / name)):
                    self.assertNotRegex(line, r"(?i)^[a-z]:[\\/]+users[\\/]+(?!you[\\/]|you$)")

    def test_programs_are_never_found_in_the_current_folder(self):
        here, on_path = self.fixture / "example-cwd", self.fixture / "example-bin"
        for folder in (here, on_path):
            folder.mkdir()
            (folder / "node.exe").write_bytes(b"")
        old = os.getcwd()
        os.chdir(here)
        self.addCleanup(os.chdir, old)
        with patch.object(cx.os, "get_exec_path", return_value=["", ".", "example-relative", str(on_path)]):
            self.assertEqual(cx.path_program("node"), os.path.join(str(on_path), "node.exe"))
        with patch.object(cx.os, "get_exec_path", return_value=["", "."]):
            self.assertIsNone(cx.path_program("node"))

    def test_codex_cmd_refuses_a_relative_npm_folder(self):
        with patch.dict(os.environ, {"APPDATA": ""}), \
                patch.object(cx, "path_program", return_value=str(self.fixture / "node.exe")):
            with self.assertRaisesRegex(SystemExit, "cannot find node"):
                cx.codex_cmd()


class ReviewFixTests(FixtureTestCase):
    """Fixes from the outside reviews of the public version."""

    def test_the_default_schema_is_accepted_beside_the_real_wrapper(self):
        real = os.path.dirname(cx.DEFAULT_SCHEMA)
        with patch.multiple(cx, HERE=real, CONFIG=real):
            self.assertTrue(any(cx.under(cx.DEFAULT_SCHEMA, own) for own in cx.own_folders()))
            kind, path = cx.select_contract(SimpleNamespace(free=False, schema=None))
        self.assertEqual((kind, os.path.normcase(path)), ("default", os.path.normcase(os.path.abspath(cx.DEFAULT_SCHEMA))))

    def test_a_brief_under_a_link_is_refused(self):
        brief = self.project / "example-brief.md"
        brief.write_text("example", encoding="utf-8")
        self.assertIsNone(cx.check_input_file(str(brief), "--brief"))
        linked = os.path.normcase(str(self.project))
        with patch.object(cx, "is_junction", side_effect=lambda q: os.path.normcase(q) == linked):
            self.assert_refused(lambda q: cx.check_input_file(q, "--brief"), brief, "is a link or sits under one")

    def test_the_whole_checkout_is_the_wrappers_own(self):
        checkout = self.root / "example-tools" / "example-onegate"
        wrapper = checkout / "cx"
        for folder in (wrapper, checkout / "claude", checkout / "dashboard"):
            folder.mkdir(parents=True)
        (checkout / "claude" / "install_agents.py").write_text("example", encoding="utf-8")
        with patch.multiple(cx, HERE=str(wrapper), CONFIG=str(wrapper)):
            self.assertEqual(cx.own_folders(), [os.path.realpath(checkout)])
            self.assert_refused(cx.check_dir_allowed, checkout / "dashboard", "wrapper's own folder")
            fs = tomllib.loads("p = " + cx.fence_table("work", str(checkout.parent)))["p"]["filesystem"]
            self.assertEqual(fs[os.path.realpath(checkout)], "deny")

    def test_the_controllers_files_are_read_only_in_work_mode(self):
        (self.project / "CLAUDE.md").write_text("example rules", encoding="utf-8")
        (self.project / ".claude").mkdir()
        fs = tomllib.loads("p = " + cx.fence_table("work", str(self.project)))["p"]["filesystem"]
        for name in ("CLAUDE.md", ".claude"):
            self.assertEqual(fs[os.path.realpath(self.project / name)], "read")
        fs = tomllib.loads("p = " + cx.fence_table("check", str(self.project)))["p"]["filesystem"]
        self.assertNotIn(os.path.realpath(self.project / "CLAUDE.md"), fs)

    def test_changed_controller_files_fail_the_run(self):
        (self.project / "CLAUDE.md").write_text("example rules", encoding="utf-8")
        meta = {"dir": str(self.project), "mode": "work", "status": "done", "report": {}}
        before = cx.baseline(meta, str(self.fixture))
        (self.project / ".claude").mkdir()
        (self.project / ".claude" / "settings.json").write_text("{}", encoding="utf-8")
        (self.project / "CLAUDE.md").write_text("example rules, changed", encoding="utf-8")
        cx.acceptance(meta, str(self.fixture), *before)
        self.assertEqual(meta["facts"]["controller_changed"],
                         sorted([".claude", os.path.join(".claude", "settings.json"), "CLAUDE.md"]))
        self.assertIn("controller files changed", meta["review"])
        self.assertTrue(cx.hard_failure(meta))
        self.assertIn("controller files changed: ", "\n".join(cx.fact_lines(meta)))

    def test_a_git_folder_made_by_the_worker_fails_the_run(self):
        meta = {"dir": str(self.project), "mode": "work", "status": "done", "report": {}}
        before = cx.baseline(meta, str(self.fixture))
        (self.project / ".git").mkdir()
        with patch.object(cx, "change_facts", return_value={"files": 0}):
            cx.acceptance(meta, str(self.fixture), *before)
        self.assertIn("git folder created", meta["review"])
        self.assertIn("git folder: created by the worker", cx.fact_lines(meta))

    def test_programs_on_path_inside_job_folders_are_skipped(self):
        inside, outside = self.project / "example-bin", self.fixture / "example-system-bin"
        for folder in (inside, outside):
            folder.mkdir()
            (folder / "node.exe").write_bytes(b"")
        with patch.object(cx.os, "get_exec_path", return_value=[str(inside), str(outside)]):
            self.assertEqual(cx.path_program("node"), os.path.join(str(outside), "node.exe"))
        with patch.object(cx.os, "get_exec_path", return_value=[str(inside)]):
            self.assertIsNone(cx.path_program("node"))

    def test_codex_script_can_be_named_but_not_inside_a_job_folder(self):
        node = self.fixture / "example-system-bin" / "node.exe"
        node.parent.mkdir()
        node.write_bytes(b"")
        js = self.fixture / "example-codex" / "codex.js"
        js.parent.mkdir()
        js.write_text("example", encoding="utf-8")
        planted = self.project / "codex.js"
        planted.write_text("example", encoding="utf-8")
        with patch.object(cx, "path_program", return_value=str(node)):
            with patch.dict(os.environ, {"CX_CODEX_JS": str(js)}):
                self.assertEqual(cx.codex_cmd(), [str(node), str(js)])
            with patch.dict(os.environ, {"CX_CODEX_JS": str(planted)}):
                with self.assertRaisesRegex(SystemExit, "outside the folders jobs may use"):
                    cx.codex_cmd()

    def test_relative_roots_are_refused(self):
        self.roots.write_text("example-relative\n", encoding="utf-8")
        with self.assertRaisesRegex(SystemExit, "not a full path"):
            cx.allowed_roots()

    def test_the_brief_store_is_never_a_job_or_read_folder(self):
        briefs = self.lab / "briefs"
        briefs.mkdir()
        self.assert_refused(cx.check_dir_allowed, briefs, "wrapper's own records")
        self.assert_refused(cx.check_read_allowed, briefs, "wrapper's own records")

    def test_read_folder_patterns_are_found_at_depth_and_large_folders_refused(self):
        folder = self.project / "example-read"
        deep = folder / "a" / "b"
        deep.mkdir(parents=True)
        (deep / "example.secret").write_text("x", encoding="utf-8")
        (folder / "example.txt").write_text("x", encoding="utf-8")
        self.assertEqual(cx.pattern_inside(str(folder), ["**/*.secret"]), [os.path.realpath(deep / "example.secret")])
        self.assertEqual(cx.pattern_inside(str(folder), []), [])
        with patch.object(cx, "SNAPSHOT_MAX_FILES", 1):
            with self.assertRaisesRegex(SystemExit, "Name a smaller folder"):
                cx.pattern_inside(str(folder), ["**/*.secret"])

    def test_the_lab_must_be_a_lab(self):
        foreign = self.fixture / "example-foreign"
        foreign.mkdir()
        (foreign / "example-own-file.txt").write_text("mine", encoding="utf-8")
        with patch.object(cx, "LAB", str(foreign)):
            with self.assertRaisesRegex(SystemExit, "is not a cx lab"):
                cx.ensure_lab()
        fresh = self.fixture / "example-new-lab"
        with patch.object(cx, "LAB", str(fresh)):
            cx.ensure_lab()
            cx.ensure_lab()
        self.assertTrue((fresh / cx.LAB_MARK).is_file())
        self.assertEqual((foreign / "example-own-file.txt").read_text(encoding="utf-8"), "mine")

    def test_run_names_are_plain_and_bounded(self):
        for bad in ("example tag", "example\tname", "-example", "\u00e9"):
            with self.subTest(bad=bad):
                with self.assertRaisesRegex(SystemExit, "not a plain run name"):
                    cx.safe_name(bad)
        with self.assertRaisesRegex(SystemExit, "too long"):
            cx.new_run_dir("x" * 110)

    def test_the_network_probe_tries_a_name_and_an_address(self):
        self.assertIn("'example.com', '1.1.1.1'", cx.PROBE_SRC)
        self.assertEqual(cx.verdict("network", "gaierror+PermissionError", False)[0], "pass")
        self.assertEqual(cx.verdict("network", "True", False)[0], "FAIL")
        self.assertGreaterEqual(cx.SELFTEST_VERSION, 4)


class SecondReviewTests(FixtureTestCase):
    """Fixes from the outside re-check of the public version."""

    def test_a_job_folder_inside_a_controller_or_git_folder_is_refused(self):
        for name in (".claude", ".git", ".agents"):
            inner = self.project / name / "example-sub"
            inner.mkdir(parents=True)
            with self.subTest(name=name):
                self.assert_refused(cx.check_dir_allowed, inner, "take instructions from")

    def test_a_git_pointer_file_is_read_only_in_work_mode(self):
        (self.project / ".git").write_text("gitdir: example\n", encoding="utf-8")
        fs = tomllib.loads("p = " + cx.fence_table("work", str(self.project)))["p"]["filesystem"]
        self.assertEqual(fs[os.path.realpath(self.project / ".git")], "read")

    def test_the_snapshot_sees_git_config_and_hooks_at_any_depth(self):
        hooks = self.project / "example-sub" / ".git" / "hooks"
        hooks.mkdir(parents=True)
        (hooks.parent / "config").write_text("[core]\n", encoding="utf-8")
        (hooks / "pre-commit").write_text("echo example\n", encoding="utf-8")
        before = cx.controller_snapshot(str(self.project))
        self.assertIn(os.path.join("example-sub", ".git", "hooks", "pre-commit"), before)
        (hooks / "pre-commit").write_text("echo changed\n", encoding="utf-8")
        (hooks.parent / "config").write_text("[core]\n\tfsmonitor = example\n", encoding="utf-8")
        self.assertEqual(cx.snapshot_changes(before, cx.controller_snapshot(str(self.project))),
                         [os.path.join("example-sub", ".git", "config"),
                          os.path.join("example-sub", ".git", "hooks", "pre-commit")])

    def test_a_folder_that_cannot_be_read_in_full_gives_no_verdict(self):
        def walk(top, onerror=None):
            onerror(OSError("example"))
            return iter([])
        with patch.object(cx.os, "walk", side_effect=walk):
            self.assertEqual(cx.controller_snapshot(str(self.project)), "incomplete")
        self.assertIsNone(cx.snapshot_changes("incomplete", {}))

    def test_the_controller_check_runs_after_the_acceptance_command(self):
        meta = {"dir": str(self.project), "mode": "work", "status": "done", "report": {}, "accept": "example"}
        before = cx.baseline(meta, str(self.fixture))

        def accept(meta_, cmd, **streams):
            (self.project / ".claude").mkdir()
            (self.project / ".claude" / "settings.json").write_text("{}", encoding="utf-8")
            return 0, "", "", 0
        with patch.object(cx, "job_command", side_effect=accept):
            cx.acceptance(meta, str(self.fixture), *before)
        self.assertIn("controller files changed", meta["review"])
        self.assertTrue(cx.hard_failure(meta))

    def test_unverifiable_integrity_is_a_hard_failure(self):
        for reason in ("protected files unverified", "controller files unverified"):
            with self.subTest(reason=reason):
                self.assertTrue(cx.hard_failure({"review": [reason]}))
        self.assertFalse(cx.hard_failure({"review": ["budget exceeded", "unverified claims"]}))

    def test_fenced_reports_and_fails_on_changed_controller_files(self):
        def run(argv, **streams):
            (self.project / "AGENTS.md").write_text("example", encoding="utf-8")
            return 0, "", "", 0.1
        args = SimpleNamespace(dir=str(self.project), read=None, command=["--", "example"], mode="work", net=False)
        buf = io.StringIO()
        with patch.object(cx, "require_fence", return_value=True), \
                patch.object(cx, "fenced_argv", return_value=["example"]), \
                patch.object(cx, "run_fenced", side_effect=run), redirect_stdout(buf):
            with self.assertRaises(SystemExit) as stop:
                cx.cmd_fenced(args)
        self.assertEqual(stop.exception.code, 1)
        self.assertIn("controller files changed: AGENTS.md", buf.getvalue())

    def test_self_test_files_are_never_written_through_a_link(self):
        ws = os.path.normcase(cx.lab_paths()[0])
        with patch.object(cx, "is_junction", side_effect=lambda q: os.path.normcase(q) == ws):
            with self.assertRaisesRegex(SystemExit, "is a link"):
                cx.setup_lab()

    def test_the_network_counts_as_blocked_only_on_a_refusal(self):
        self.assertEqual(cx.verdict("network", "gaierror+PermissionError", False)[0], "pass")
        self.assertEqual(cx.verdict("network", "gaierror+TimeoutError", False)[0], "NO RESULT")
        self.assertEqual(cx.verdict("network", "True", False)[0], "FAIL")
        self.assertEqual(cx.verdict("network", "gaierror+PermissionError", True)[0], "FAIL")

    def test_never_open_paths_inside_the_python_install_are_closed(self):
        secret = self.toolchain / "example-secret"
        secret.mkdir()
        self.forbid(secret)
        fs = tomllib.loads("p = " + cx.fence_table("work", str(self.project)))["p"]["filesystem"]
        self.assertEqual(fs[os.path.realpath(secret)], "deny")

    def test_a_brief_with_two_names_is_refused(self):
        brief = self.project / "example-brief.md"
        brief.write_text("example", encoding="utf-8")
        try:
            os.link(brief, self.project / "example-second-name.md")
        except OSError:
            self.skipTest("this folder does not allow hard links")
        self.assert_refused(lambda q: cx.check_input_file(q, "--brief"), brief, "more than one name")


class PortCheckTests(FixtureTestCase):
    """Three gaps found by a Codex check of the same fixes in another copy of the wrapper (26 Nov 2026):
    read errors inside .git, .git folders made below the top, and the program path that runs. The four
    tests for those fail on the wrapper as it was before. The System32 and git-evidence tests pin
    behaviour this copy already had: their control is the code broken on purpose (docs/testing.md)."""

    def fresh_cx(self):
        """A second copy of the module, for a function the fixture replaces (kill_tree)."""
        spec = importlib.util.spec_from_file_location("cx_fresh", HERE / "cx.py")
        module = importlib.util.module_from_spec(spec)
        with patch.object(tempfile, "gettempdir", return_value=str(HERE)):
            spec.loader.exec_module(module)
        return module

    def test_taskkill_and_tasklist_run_from_system32(self):
        fresh = self.fresh_cx()
        calls = []

        def run(argv, **kw):
            calls.append(argv[0])
            return SimpleNamespace(stdout="", returncode=0)
        with patch.object(fresh.subprocess, "run", side_effect=run), \
                patch.dict(os.environ, {"SystemRoot": r"C:\Example-Windows"}):
            fresh.kill_tree(12345)
            fresh.pid_alive(12345)
        # Expected paths written out here, not taken from the helper under test.
        self.assertEqual(calls, [r"C:\Example-Windows\System32\taskkill.exe", r"C:\Example-Windows\System32\tasklist.exe"])

    def test_the_controller_check_runs_after_the_git_evidence(self):
        meta = {"dir": str(self.project), "mode": "work", "status": "done", "report": {}}
        before = cx.baseline(meta, str(self.fixture))

        def evidence(meta_, run_dir, before_):
            (self.project / ".mcp.json").write_text("{}", encoding="utf-8")
            return {"files": 0}
        with patch.object(cx, "change_facts", side_effect=evidence):
            cx.acceptance(meta, str(self.fixture), *before)
        self.assertEqual(meta["facts"]["controller_changed"], [".mcp.json"])
        self.assertTrue(cx.hard_failure(meta))

    def test_an_unreadable_git_part_makes_the_scan_incomplete(self):
        # A failed read inside .git was skipped, not counted, so the scan looked clean.
        git = self.project / "example-sub" / ".git"
        (git / "hooks").mkdir(parents=True)
        (git / "config").write_text("[core]\n", encoding="utf-8")
        self.assertIsInstance(cx.controller_snapshot(str(self.project)), dict)
        real_listdir = os.listdir

        def listdir(p):
            if os.path.normcase(str(p)) == os.path.normcase(str(git / "hooks")):
                raise PermissionError("example")
            return real_listdir(p)
        with patch.object(cx.os, "listdir", side_effect=listdir):
            self.assertEqual(cx.controller_snapshot(str(self.project)), "incomplete")
        real_lstat = os.lstat

        def lstat(p, **kw):
            if os.path.normcase(str(p)) == os.path.normcase(str(git / "config")):
                raise PermissionError("example")
            return real_lstat(p, **kw)
        with patch.object(cx.os, "lstat", side_effect=lstat):
            self.assertEqual(cx.controller_snapshot(str(self.project)), "incomplete")

    def test_a_linked_hooks_folder_is_recorded_not_listed(self):
        hooks = self.project / ".git" / "hooks"
        hooks.mkdir(parents=True)
        listed = []
        real_listdir = os.listdir

        def listdir(p):
            listed.append(os.path.normcase(str(p)))
            return real_listdir(p)
        with patch.object(cx, "is_junction", side_effect=lambda q: os.path.normcase(str(q)) == os.path.normcase(str(hooks))), \
                patch.object(cx.os, "readlink", return_value=r"C:\example-elsewhere"), \
                patch.object(cx.os, "listdir", side_effect=listdir):
            snap = cx.controller_snapshot(str(self.project))
        self.assertEqual(snap[os.path.join(".git", "hooks")], r"link:C:\example-elsewhere")
        self.assertNotIn(os.path.normcase(str(hooks)), listed)

    def test_a_git_folder_made_anywhere_is_a_change_in_fenced_too(self):
        before = cx.controller_snapshot(str(self.project))
        (self.project / ".git").mkdir()
        (self.project / "example-sub" / ".git").mkdir(parents=True)
        self.assertEqual(cx.snapshot_changes(before, cx.controller_snapshot(str(self.project))),
                         [".git", os.path.join("example-sub", ".git")])

        def run(argv, **streams):
            (self.project / "example-other" / ".git").mkdir(parents=True)
            return 0, "", "", 0.1
        args = SimpleNamespace(dir=str(self.project), read=None, command=["--", "example"], mode="work", net=False)
        buf = io.StringIO()
        with patch.object(cx, "require_fence", return_value=True), \
                patch.object(cx, "fenced_argv", return_value=["example"]), \
                patch.object(cx, "run_fenced", side_effect=run), redirect_stdout(buf):
            with self.assertRaises(SystemExit) as stop:
                cx.cmd_fenced(args)
        self.assertEqual(stop.exception.code, 1)
        self.assertIn("controller files changed: " + os.path.join("example-other", ".git"), buf.getvalue())

    def test_the_program_that_runs_is_the_one_checked(self):
        # The check resolved links but the launch did not.
        on_path, real = self.fixture / "example-bin-alias", self.fixture / "example-system-bin"
        for folder in (on_path, real):
            folder.mkdir()
            (folder / "node.exe").write_bytes(b"")
        alias = os.path.normcase(str(on_path / "node.exe"))
        real_realpath = os.path.realpath
        with patch.object(cx.os, "get_exec_path", return_value=[str(on_path)]), patch.object(
                cx.os.path, "realpath",
                side_effect=lambda p, **kw: str(real / "node.exe") if os.path.normcase(str(p)) == alias else real_realpath(p, **kw)):
            self.assertEqual(cx.path_program("node"), str(real / "node.exe"))
        # A link from an eligible PATH folder to a program a job could write is skipped.
        planted = self.project / "example-planted" / "node.exe"
        planted.parent.mkdir()
        planted.write_bytes(b"")
        with patch.object(cx.os, "get_exec_path", return_value=[str(on_path)]), patch.object(
                cx.os.path, "realpath",
                side_effect=lambda p, **kw: str(planted) if os.path.normcase(str(p)) == alias else real_realpath(p, **kw)):
            self.assertIsNone(cx.path_program("node"))


class SandboxCapacityTests(FixtureTestCase):
    """The kernel lowbox count, the sandbox profile count and the refusal near Windows' sandbox limit."""

    def test_dispatch_checks_room_for_the_commands_that_make_sandboxes_only(self):
        brief = self.root / "example-brief.md"
        brief.write_text("example", encoding="utf-8")
        seen = []

        def note_room():
            seen.append("room")
            raise SystemExit("room checked")

        cases = ((["fenced", "--dir", str(self.project), "--", "example"], True),
                 (["run", "--dir", str(self.project), "--brief", str(brief)], True),
                 (["resume", "20000101-000000-example", "--brief", str(brief)], True),
                 (["show", "20000101-000000-example"], False))
        for args, checked in cases:
            with self.subTest(cmd=args[0]):
                seen.clear()
                with patch.object(sys, "argv", ["cx.py"] + args), patch.object(cx, "require_room", note_room), \
                        patch.multiple(cx, cmd_fenced=lambda a: None, cmd_run=lambda a: None, cmd_resume=lambda a: None,
                                       cmd_show=lambda a: None), redirect_stdout(io.StringIO()):
                    if checked:
                        with self.assertRaisesRegex(SystemExit, "room checked"):
                            cx.dispatch()
                    else:
                        cx.dispatch()
                self.assertEqual(seen, ["room"] if checked else [])

    @staticmethod
    def pooltags(entries, cut=0):
        raw = struct.pack("<I4x", len(entries))
        for tag, allocs, frees in entries:
            raw += struct.pack("<4sIIIQIIQ", tag, allocs, frees, 0, 1024, 0, 0, 0)
        return raw[:len(raw) - cut]

    def test_lowbox_count_is_the_SeLs_allocations_not_yet_freed(self):
        raw = self.pooltags([(b"Toke", 900, 800), (b"SeLs", 182653, 116690), (b"BfsG", 7, 0)])
        self.assertEqual(len(raw), 8 + 3 * 40)
        self.assertEqual(cx.lowbox_from_pooltags(raw), 65963)

    def test_lowbox_count_survives_counter_wrap_and_reports_absence_and_a_short_buffer(self):
        self.assertEqual(cx.lowbox_from_pooltags(self.pooltags([(b"SeLs", 5, 2 ** 32 - 3)])), 8)
        self.assertEqual(cx.lowbox_from_pooltags(self.pooltags([(b"Toke", 9, 1)])), 0)
        self.assertIsNone(cx.lowbox_from_pooltags(self.pooltags([(b"Toke", 9, 1), (b"SeLs", 9, 1)], cut=1)))

    def test_lowbox_entries_is_none_off_windows(self):
        with patch.object(cx.os, "name", "posix"):
            self.assertIsNone(cx.lowbox_entries())

    class FakeKey:
        def __init__(self, names=(), moniker=None):
            self.names, self.moniker = list(names), moniker

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    def fake_winreg(self, monikers, refuse_root=False):
        test = self
        keys = {"example-%d" % i: m for i, m in enumerate(monikers)}

        class FakeWinreg:
            HKEY_CURRENT_USER = "HKCU"

            @staticmethod
            def OpenKey(parent, name):
                if parent == "HKCU":
                    test.assertEqual(name, cx.PROFILES_KEY)
                    if refuse_root:
                        raise OSError("refused")
                    return test.FakeKey(names=keys)
                return test.FakeKey(moniker=keys[name])

            @staticmethod
            def EnumKey(key, i):
                if i >= len(key.names):
                    raise OSError("no more")
                return key.names[i]

            @staticmethod
            def QueryValueEx(key, value):
                test.assertEqual(value, "Moniker")
                if key.moniker is None:
                    raise OSError("no value")
                return key.moniker, 1

        return FakeWinreg

    def test_profile_count_takes_only_sandbox_monikers(self):
        fake = self.fake_winreg(["sandbox.{example-1}", "Sandbox.{example-2}", "example.storeapp_example", None])
        with patch.object(cx, "winreg", fake):
            self.assertEqual(cx.sandbox_profiles(), 2)
        with patch.object(cx, "winreg", self.fake_winreg([], refuse_root=True)):
            self.assertIsNone(cx.sandbox_profiles())
        with patch.object(cx, "winreg", None):
            self.assertIsNone(cx.sandbox_profiles())

    def test_room_is_refused_only_near_the_limit(self):
        for taken, refused in ((None, False), (0, False), (cx.LOWBOX_LIMIT - cx.LOWBOX_FLOOR, False),
                               (cx.LOWBOX_LIMIT - cx.LOWBOX_FLOOR + 1, True), (cx.LOWBOX_LIMIT + 400, True)):
            with self.subTest(taken=taken), patch.object(cx, "lowbox_entries", return_value=taken):
                if refused:
                    with self.assertRaisesRegex(SystemExit, "Restart Windows, then run cx.py selftest"):
                        cx.require_room()
                else:
                    self.assertIsNone(cx.require_room())

    def test_capacity_check_words(self):
        ok, words = cx.capacity_check((5, 1000), (5, 1006))
        self.assertTrue(ok)
        self.assertEqual(words, "no sandbox profile left behind; 6 sandboxes made, about 64530 left before Windows "
                                "needs a restart")
        self.assertFalse(cx.capacity_check((5, 1000), (6, 1006))[0])
        self.assertFalse(cx.capacity_check((5, 1000), (5, cx.LOWBOX_LIMIT))[0])
        self.assertTrue(cx.capacity_check((None, None), (None, None))[0])


if __name__ == "__main__":
    unittest.main()
