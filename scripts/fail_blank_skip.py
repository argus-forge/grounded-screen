"""Pytest plugin: a skip with no stated reason fails the run."""
from __future__ import annotations

_blank: list[str] = []


def _stated(report) -> str:
    longrepr = report.longrepr
    if isinstance(longrepr, tuple) and len(longrepr) >= 3:
        text = str(longrepr[2])
    else:
        text = "" if longrepr is None else str(longrepr)
    marker = "Skipped:"
    if marker in text:
        return text.split(marker, 1)[1].strip()
    return text.strip()


def pytest_runtest_logreport(report):
    if report.when not in ("setup", "call") or not report.skipped:
        return
    if _stated(report) == "" and report.nodeid not in _blank:
        _blank.append(report.nodeid)


def pytest_sessionfinish(session, exitstatus):
    del exitstatus
    if _blank:
        session.exitstatus = 1


def pytest_terminal_summary(terminalreporter):
    skipped = len(terminalreporter.stats.get("skipped", []))
    failed = len(terminalreporter.stats.get("failed", []))
    terminalreporter.write_line(
        "skip_check failed=%d skipped=%d blank=%d" % (failed, skipped, len(_blank))
    )
    for nodeid in _blank:
        terminalreporter.write_line("BLANK SKIP %s" % nodeid)
