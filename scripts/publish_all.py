#!/usr/bin/env python3
"""Publish in order: GitHub, PyPI, npm, then the MCP Registry.

The operator logs in to the registry before running this. This command does
not log in. It waits when a registry is slow. A second run is success when
the version is already published. It stops at the first real failure.
Output never includes a token.

Tests set GS_GITHUB_CMD, GS_PYPI_CMD, GS_NPM_CMD, and GS_REGISTRY_CMD to
local programs. Unset, the commands are git push, the release upload, npm
publish, and mcp-publisher publish.
"""
from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from registry_publish import SERVER_VERSION

NPM = ROOT.parent / "grounded-screen-npm"
WAIT_S = 360

ALREADY = (
    "already published",
    "already exists",
    "version already",
    "duplicate version",
    "identical",
    "you cannot publish over the previously published versions",
    "file already exists",
    "everything up-to-date",
)
PENDING = (
    "no matching distribution",
    "e404",
    "404 not found",
    "not in this registry",
    "pending",
)


def _secrets() -> list[str]:
    found: list[str] = []

    def add(value: str) -> None:
        token = value.strip()
        if len(token) >= 8 and token not in found:
            found.append(token)

    def from_file(path: Path, marker: str) -> None:
        if not path.is_file():
            return
        for line in path.read_text(errors="replace").splitlines():
            if marker not in line.lower() or "=" not in line:
                continue
            add(line.split("=", 1)[1])

    from_file(Path.home() / ".pypirc", "password")
    from_file(Path.home() / ".npmrc", "_authtoken")
    key_file = Path.home() / ".config" / "json-endpoint-client-mainnet" / "client.key"
    if key_file.is_file():
        add(key_file.read_text(errors="replace"))
    for name, value in os.environ.items():
        upper = name.upper()
        if any(part in upper for part in ("TOKEN", "SECRET", "PASSWORD", "PASSWD")) or upper.endswith("_KEY"):
            add(value)
    return found


SECRETS = _secrets()
TOKEN_RE = re.compile(
    r"(npm_[A-Za-z0-9]{8,}|pypi-[A-Za-z0-9_\-]{8,}|ghp_[A-Za-z0-9]{8,}|github_pat_[A-Za-z0-9_]{8,}|"
    r"sk-[A-Za-z0-9_\-]{8,}|glpat-[A-Za-z0-9_\-]{8,}|xox[baprs]-[A-Za-z0-9-]{8,}|AKIA[0-9A-Z]{16}|"
    r"0x[0-9a-fA-F]{40,})"
)


def show(text: str) -> None:
    for line in (text or "").splitlines():
        red = line
        for secret in SECRETS:
            red = red.replace(secret, "<redacted>")
        red = TOKEN_RE.sub("<redacted>", red)
        if "_authToken" in red or "password=" in red.lower():
            print("<redacted>")
            continue
        print(red)


def stop(step: str) -> None:
    print("STOPPED", step)
    raise SystemExit(1)


def version_of(path: Path, kind: str) -> str:
    text = path.read_text(encoding="utf-8")
    if kind == "toml":
        match = re.search(r'^version = "(\d+\.\d+\.\d+)"$', text, re.M)
    else:
        match = re.search(r'"version": "(\d+\.\d+\.\d+)"', text)
    if match is None:
        stop("version")
    return match.group(1)


def versions() -> tuple[str, str]:
    py = version_of(ROOT / "pyproject.toml", "toml")
    npm = version_of(NPM / "package.json", "json")
    try:
        document = json.loads((ROOT / "server.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        stop("version")
    pins = {}
    for package in document.get("packages") or []:
        if isinstance(package, dict):
            pins[package.get("registryType")] = package.get("version")
    # The registry entry has its own version. The package pins must match the
    # package files. Those versions do not have to be equal.
    if pins.get("pypi") != py or pins.get("npm") != npm:
        stop("version")
    if document.get("version") != SERVER_VERSION:
        stop("version")
    return py, npm


def command(env_name: str, default: list[str]) -> list[str]:
    raw = os.environ.get(env_name, "").strip()
    if not raw:
        return default
    parts = shlex.split(raw)
    if not parts:
        stop(env_name)
    return parts


def wait_s() -> float:
    raw = os.environ.get("GS_WAIT_S", "").strip()
    if not raw:
        return float(WAIT_S)
    return float(raw)


def wait_sleep() -> float:
    raw = os.environ.get("GS_WAIT_SLEEP", "").strip()
    if not raw:
        return 15.0
    return float(raw)


def already(text: str) -> bool:
    lowered = text.lower()
    return any(item in lowered for item in ALREADY) or "409" in text


def pending(text: str) -> bool:
    lowered = text.lower()
    return any(item in lowered for item in PENDING)


def run_step(step: str, cmd: list[str], cwd: Path) -> None:
    deadline = time.monotonic() + wait_s()
    while True:
        try:
            proc = subprocess.run(
                cmd,
                cwd=cwd,
                text=True,
                capture_output=True,
                timeout=600,
                stdin=subprocess.DEVNULL,
            )
        except subprocess.TimeoutExpired as exc:
            show(exc.stdout or "")
            show(exc.stderr or "")
            stop(step)
        show(proc.stdout)
        show(proc.stderr)
        blob = (proc.stdout or "") + "\n" + (proc.stderr or "")
        if proc.returncode == 0 or already(blob):
            print("ok", step)
            return
        if pending(blob) and time.monotonic() < deadline:
            print("waiting", step)
            time.sleep(wait_sleep())
            continue
        stop(step)


def pypi_command() -> tuple[list[str], Path]:
    override = os.environ.get("GS_PYPI_CMD", "").strip()
    if override:
        return shlex.split(override), ROOT
    py = "python3.12" if Path("/usr/bin/python3.12").is_file() else sys.executable
    version = version_of(ROOT / "pyproject.toml", "toml")
    build = subprocess.run(
        [py, "-m", "build", "--outdir", str(ROOT / "dist")],
        cwd=ROOT,
        text=True,
        capture_output=True,
        timeout=180,
    )
    show(build.stdout)
    show(build.stderr)
    if build.returncode != 0:
        stop("pypi")
    wheel = ROOT / "dist" / f"grounded_screen-{version}-py3-none-any.whl"
    sdist = ROOT / "dist" / f"grounded_screen-{version}.tar.gz"
    if not wheel.is_file() or not sdist.is_file():
        stop("pypi")
    return [py, str(ROOT / "scripts" / "release.py"), "publish", str(wheel), str(sdist)], ROOT


def main() -> int:
    py_version, npm_version = versions()
    print("order github pypi npm registry")
    print("versions", py_version, npm_version)
    run_step("github", command("GS_GITHUB_CMD", ["git", "push", "origin", "HEAD:main"]), ROOT)
    pypi, pypi_cwd = pypi_command()
    run_step("pypi", pypi, pypi_cwd)
    if not (NPM / "package.json").is_file():
        stop("npm")
    run_step("npm", command("GS_NPM_CMD", ["npm", "publish", "--ignore-scripts"]), NPM)
    publisher = os.environ.get("MCP_PUBLISHER") or os.environ.get("MCP_PUBLISHER_BIN") or "mcp-publisher"
    run_step(
        "registry",
        command("GS_REGISTRY_CMD", [publisher, "publish", "--skip-existing", str(ROOT / "server.json")]),
        ROOT,
    )
    print("PUBLISHED", py_version, npm_version)
    return 0


if __name__ == "__main__":
    sys.exit(main())
