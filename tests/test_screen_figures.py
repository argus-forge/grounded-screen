"""Published /screen accuracy figures must be the current list.

Speed lines, span lines, prices and /extract lines are not accuracy figures.
Changelog history is not scanned.
"""
from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# The only /screen accuracy figures the public copy may state.
CURRENT = (
    "167 of 225",
    "60 of 64",
    "394 of 591",
    "92 of 114",
    "112 of 150",
    "19 of 534",
    "0 of 99",
    "8 of 150",
    "2 of 108",
    "94 of 150",
    "13 of 50",
)

_COUNT = re.compile(r"\d+\s+of\s+(?:the\s+)?\d+")
_RATIO = re.compile(r"\d+/\d+")
_RATE = re.compile(r"\b0\.\d{3,}\b")
_SKIP = re.compile(
    r"USDC|\$|p95|p50|response time|span|offset|fields|MASSIVE|VRDU|percent",
    re.IGNORECASE,
)
_SKIP_PARTS = {
    "CHANGELOG.md",
    "tests",
    ".git",
    "build",
    "dist",
    "__pycache__",
    ".pytest_cache",
    "package-lock.json",
}


def _public_files():
    for path in ROOT.rglob("*"):
        if not path.is_file():
            continue
        if path.suffix not in {".md", ".html", ".json", ".py", ".toml", ".yaml", ".yml"}:
            continue
        parts = set(path.relative_to(ROOT).parts)
        if parts & _SKIP_PARTS or any(part.endswith(".egg-info") for part in path.parts):
            continue
        yield path


def screen_accuracy_figures(text: str) -> list[str]:
    found = []
    for line in text.splitlines():
        if _SKIP.search(line):
            continue
        for match in _COUNT.finditer(line):
            figure = re.sub(r"\s+", " ", match.group(0)).replace(" of the ", " of ")
            found.append(figure)
        found.extend(_RATIO.findall(line))
        found.extend(_RATE.findall(line))
    return found


def test_published_screen_figures_are_current():
    allowed = set(CURRENT)
    extras = []
    for path in _public_files():
        for figure in screen_accuracy_figures(path.read_text(encoding="utf-8")):
            if figure not in allowed:
                extras.append(f"{path.relative_to(ROOT)}: {figure}")
    assert extras == [], "\n".join(extras)


def test_an_old_screen_figure_is_not_current():
    sample = (
        "recall was 0.9961 (1266/1271) and the false positive rate 0.0080 (10/1251). "
        "it caught 98 of 105 (0.933) and 174 of 200 (0.870), and flagged 4 of 200 (0.020)."
    )
    found = set(screen_accuracy_figures(sample))
    assert found - set(CURRENT)
