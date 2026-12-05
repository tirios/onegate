"""Offline tests for install_agents.py."""

from contextlib import redirect_stderr, redirect_stdout
import importlib.util
import io
import os
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch


HERE = Path(__file__).resolve().parent
SPEC = importlib.util.spec_from_file_location("install_agents", HERE / "install_agents.py")
ia = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(ia)


class InstallTests(unittest.TestCase):
    def setUp(self):
        self.fixture = Path(tempfile.mkdtemp(prefix="example-agents-", dir=HERE))
        self.addCleanup(shutil.rmtree, self.fixture)
        self.project = self.fixture / "example-project"
        self.project.mkdir()
        self.agents = self.project / ".claude" / "agents"
        # An invented wrapper, so the tests never depend on (or read) the real one.
        wrapper = self.fixture / "example-cx" / "cx.py"
        wrapper.parent.mkdir()
        wrapper.write_text("example", encoding="utf-8")
        patcher = patch.object(ia, "CX_PY", wrapper)
        patcher.start()
        self.addCleanup(patcher.stop)

    def run_main(self, *argv):
        with redirect_stdout(io.StringIO()) as out:
            code = ia.main(list(argv))
        return code, out.getvalue()

    def test_fills_every_placeholder_with_this_install(self):
        lab = self.fixture / "example-lab"
        with patch.dict(os.environ, {"CX_LAB": str(lab)}):
            code, _ = self.run_main("--project", str(self.project))
        self.assertEqual(code, 0)
        worker = (self.agents / "codex-worker.md").read_text(encoding="utf-8")
        self.assertNotIn("{{", worker)
        self.assertIn('"%s" run --dir' % ia.CX_PY.as_posix(), worker)
        self.assertIn(lab.resolve().as_posix() + "/briefs/<tag>.md", worker)
        reviewer = (self.agents / "codex-reviewer.md").read_text(encoding="utf-8")
        self.assertEqual(reviewer, (ia.SOURCES / "codex-reviewer.md").read_text(encoding="utf-8"))

    def test_never_replaces_an_existing_agent_without_force(self):
        self.agents.mkdir(parents=True)
        mine = self.agents / "codex-reviewer.md"
        mine.write_text("example own agent", encoding="utf-8")
        with self.assertRaisesRegex(SystemExit, "already exists"):
            self.run_main("--project", str(self.project))
        self.assertEqual(mine.read_text(encoding="utf-8"), "example own agent")
        self.assertFalse((self.agents / "codex-worker.md").exists())
        code, _ = self.run_main("--project", str(self.project), "--force")
        self.assertEqual(code, 0)
        self.assertNotEqual(mine.read_text(encoding="utf-8"), "example own agent")

    def test_refuses_a_missing_project(self):
        with self.assertRaises(SystemExit), redirect_stderr(io.StringIO()):
            self.run_main("--project", str(self.fixture / "example-missing"))
        self.assertFalse((self.fixture / "example-missing").exists())

    def test_the_sources_hold_placeholders_not_paths(self):
        worker = (ia.SOURCES / "codex-worker.md").read_text(encoding="utf-8")
        self.assertIn("{{CX_PY}}", worker)
        self.assertIn("{{CX_LAB}}", worker)
        for name in ia.NAMES:
            with self.subTest(name=name):
                text = (ia.SOURCES / name).read_text(encoding="utf-8")
                self.assertNotRegex(text, r"(?i)\b[a-z]:[\\/]+users[\\/]")


    def test_refuses_a_destination_that_is_a_link(self):
        (self.project / ".claude").mkdir()
        target = os.path.normcase(str(self.project / ".claude"))
        with patch.object(ia, "is_link", side_effect=lambda p: os.path.normcase(str(p)) == target):
            with self.assertRaisesRegex(SystemExit, "is a link"):
                self.run_main("--project", str(self.project))
        self.assertFalse(self.agents.exists())

    def test_refuses_a_path_bash_would_expand(self):
        odd = self.fixture / "example-$HOME" / "cx.py"
        odd.parent.mkdir()
        odd.write_text("example", encoding="utf-8")
        with patch.object(ia, "CX_PY", odd):
            with self.assertRaisesRegex(SystemExit, "Bash would read"):
                self.run_main("--project", str(self.project))


if __name__ == "__main__":
    unittest.main()
