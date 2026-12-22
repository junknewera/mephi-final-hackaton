import unittest
from pathlib import Path

from auditor.web import DEMO_IDS, DEMO_NAMES, EXAMPLE_NAMES

ROOT = Path(__file__).resolve().parents[1]


class DockerAllowlistTests(unittest.TestCase):
    def test_only_runtime_files_are_included(self):
        ignore = ROOT / ".dockerignore"
        if not ignore.exists() and not (ROOT / "Dockerfile").exists():
            self.skipTest("Для проверки контекста сборки подключите .dockerignore.")

        files = {
            f"auditor/{path.name}"
            for path in (ROOT / "auditor").glob("[a-z_]*.py")
            if not path.name.startswith("test_")
        }
        files.update(("Dockerfile", "requirements.txt"))
        for asset in ("index.html", "app.js", "results.js", "style.css", "results.css"):
            files.add(f"auditor/static/{asset}")
        for pack in ("sample", "corrected"):
            files.update(f"examples/{pack}/{name}" for name in EXAMPLE_NAMES.values())
        for pack in DEMO_IDS:
            root = f"examples/benchmark/demo/{pack}"
            files.update(f"{root}/{name}" for name in DEMO_NAMES.values())

        patterns = [
            line
            for line in ignore.read_text(encoding="utf-8").splitlines()
            if line and not line.startswith("#")
        ]
        self.assertEqual(patterns[0], "**")
        self.assertCountEqual(patterns[1:], [f"!{name}" for name in files])
