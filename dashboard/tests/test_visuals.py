import shutil
import subprocess
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


@unittest.skipUnless(shutil.which("node"), "JavaScript checks require Node.js")
class BrowserScripts(unittest.TestCase):
    def test_renderers_and_interactions(self):
        for script in sorted((ROOT / "tests").glob("test_*.cjs")):
            with self.subTest(script=script.name), script.open("rb") as source:
                result = subprocess.run(["node", "-"], cwd=ROOT, stdin=source, capture_output=True)
                self.assertEqual(result.returncode, 0, result.stderr.decode(errors="replace"))
