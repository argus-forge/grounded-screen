"""The wallet key stays optional while the free preview tools exist."""
from __future__ import annotations

import json
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SKIP = {"tests", ".git", "build", "dist", "__pycache__", ".pytest_cache", "run"}
KEY = "GROUNDED_SCREEN_KEY"


def preview_tools_exist() -> bool:
    text = (ROOT / "src" / "grounded_screen" / "mcp_server.py").read_text(encoding="utf-8")
    return "def screen_preview" in text and "def extract_preview" in text


def required_key_hits(node, found: list[str], where: str) -> None:
    if isinstance(node, dict):
        if node.get("name") == KEY and node.get("isRequired") is True:
            found.append(where)
        for value in node.values():
            required_key_hits(value, found, where)
    elif isinstance(node, list):
        for value in node:
            required_key_hits(value, found, where)


def public_json_files():
    for path in ROOT.rglob("*"):
        if not path.is_file() or path.suffix not in {".json", ".yaml", ".yml"}:
            continue
        parts = set(path.relative_to(ROOT).parts)
        if parts & SKIP or any(part.endswith(".egg-info") for part in path.parts):
            continue
        yield path


class PreviewKeyTest(unittest.TestCase):
    def test_key_is_optional_while_preview_tools_exist(self):
        self.assertTrue(preview_tools_exist())
        found = []
        for path in public_json_files():
            text = path.read_text(encoding="utf-8")
            if KEY not in text:
                continue
            if path.suffix == ".json":
                required_key_hits(json.loads(text), found, str(path.relative_to(ROOT)))
            else:
                self.assertNotIn("isRequired: true", text)
                self.assertNotIn("isRequired: True", text)
        self.assertEqual(found, [])

    def test_scanner_catches_a_required_key(self):
        sample = {
            "environmentVariables": [
                {"name": KEY, "isRequired": True, "isSecret": True},
            ]
        }
        found = []
        required_key_hits(sample, found, "sample")
        self.assertEqual(found, ["sample"])


if __name__ == "__main__":
    unittest.main()
