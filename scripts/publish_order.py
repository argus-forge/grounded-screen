#!/usr/bin/env python3
"""Publish grounded-screen in a fixed order.

The hosted /mcp must list screen_preview and extract_preview. Then this
publishes npm, checks a clean install, publishes PyPI, and checks a clean
install. It stops at the first failure. Output never includes a token.
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
import tempfile
import textwrap
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
NPM = ROOT.parent / "grounded-screen-npm"
LIVE = "https://extract.sentinelintel.org/mcp"
NEED = ("extract_preview", "screen_preview")
LIVE_VENV = Path("/tmp/gs-publish-live-venv")
BUILD_VENV = Path("/tmp/gs-publish-build-venv")
WAIT_S = 360

LISTER = textwrap.dedent(
    """\
    import asyncio
    import os

    from mcp import Client
    from mcp.client.stdio import StdioServerParameters

    async def main():
        mode = os.environ["GS_MODE"]
        if mode == "live":
            target = os.environ["GS_URL"]
        else:
            extra = {}
            raw = os.environ.get("GS_EXTRA", "")
            for line in raw.splitlines():
                if line.startswith("GROUNDED_SCREEN_MCP_URL="):
                    extra["GROUNDED_SCREEN_MCP_URL"] = line.split("=", 1)[1]
            args = [item for item in os.environ.get("GS_ARGS", "").split("\\0") if item]
            target = StdioServerParameters(
                command=os.environ["GS_CMD"],
                args=args,
                env=extra or None,
            )
        async with Client(target) as client:
            listed = await client.list_tools()
        names = sorted(tool.name for tool in listed.tools)
        print("TOOLS " + " ".join(names))

    asyncio.run(main())
    """
)


def _python() -> str:
    return "python3.12" if Path("/usr/bin/python3.12").is_file() else sys.executable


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
    for line in text.splitlines():
        red = line
        for secret in SECRETS:
            red = red.replace(secret, "<redacted>")
        red = TOKEN_RE.sub("<redacted>", red)
        if "_authToken" in red or "password=" in red.lower():
            print("<redacted>")
            continue
        print(red)


def run(cmd: list[str], *, cwd: Path | None = None, env: dict | None = None, timeout: int = 300) -> int:
    try:
        proc = subprocess.run(cmd, cwd=cwd, env=env, text=True, capture_output=True, timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        show(exc.stdout or "")
        show(exc.stderr or "")
        print("STOPPED timeout")
        raise SystemExit(1) from None
    show(proc.stdout)
    show(proc.stderr)
    return proc.returncode


def stop(step: str) -> None:
    print("STOPPED", step)
    raise SystemExit(1)


def clean_env() -> dict[str, str]:
    keep = ("PATH", "HOME", "LANG", "LC_ALL", "USER", "LOGNAME", "TERM", "TMPDIR")
    env = {key: os.environ[key] for key in keep if key in os.environ}
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    return env


def refuse_live_venv(path: Path) -> None:
    live = Path.home() / ".config" / "json-endpoint" / "venv"
    try:
        same = path.resolve() == live.resolve()
    except OSError:
        same = False
    if same:
        stop("venv")


def ensure_venv(path: Path, packages: list[str]) -> Path:
    refuse_live_venv(path)
    py = path / "bin" / "python"
    if not py.is_file():
        if run([_python(), "-m", "venv", str(path)]) != 0:
            stop("venv")
    if packages and run([str(path / "bin" / "pip"), "install", "--disable-pip-version-check", "--no-input", *packages]) != 0:
        stop("venv")
    return py


def tool_names(py: Path, mode: str, *, url: str = "", command: str = "", args: list[str] | None = None) -> list[str]:
    env = clean_env()
    env["GS_MODE"] = mode
    if url:
        env["GS_URL"] = url
    if command:
        env["GS_CMD"] = command
        env["GS_ARGS"] = "\0".join(args or [])
    try:
        proc = subprocess.run(
            [str(py), "-c", LISTER],
            text=True,
            capture_output=True,
            timeout=90,
            env=env,
        )
    except subprocess.TimeoutExpired:
        stop("list")
    show(proc.stdout)
    show(proc.stderr)
    if proc.returncode != 0:
        stop("list")
    names: list[str] = []
    for line in proc.stdout.splitlines():
        if line.startswith("TOOLS "):
            names = line.split()[1:]
    if not names:
        stop("list")
    return names


def require_tools(names: list[str], step: str) -> None:
    missing = [name for name in NEED if name not in names]
    if missing:
        print("STOPPED", step, "missing", " ".join(missing))
        raise SystemExit(1)


def pending(text: str) -> bool:
    lowered = text.lower()
    return (
        "no matching distribution" in lowered
        or "e404" in lowered
        or "404 not found" in lowered
        or "not in this registry" in lowered
    )


def run_retry(cmd: list[str], *, cwd: Path | None, step: str) -> None:
    deadline = time.monotonic() + WAIT_S
    while True:
        try:
            proc = subprocess.run(cmd, cwd=cwd, text=True, capture_output=True, timeout=300)
        except subprocess.TimeoutExpired:
            stop(step)
        show(proc.stdout)
        show(proc.stderr)
        if proc.returncode == 0:
            return
        blob = (proc.stdout or "") + (proc.stderr or "")
        if not pending(blob) or time.monotonic() >= deadline:
            stop(step)
        print("waiting", step)
        time.sleep(15)


def version_of(path: Path, kind: str) -> str:
    text = path.read_text(encoding="utf-8")
    if kind == "toml":
        match = re.search(r'^version = "(\d+\.\d+\.\d+)"$', text, re.M)
    else:
        match = re.search(r'"version": "(\d+\.\d+\.\d+)"', text)
    if match is None:
        stop("version")
    return match.group(1)


def live_check() -> None:
    py = ensure_venv(LIVE_VENV, ["mcp>=2.3,<3"])
    require_tools(tool_names(py, "live", url=LIVE), "live")


def npm_publish(version: str) -> None:
    if not (NPM / "package.json").is_file():
        stop("npm tree")
    if run(["npm", "publish", "--ignore-scripts"], cwd=NPM, timeout=180) != 0:
        stop("npm publish")
    print("npm published", version)


def npm_check(version: str) -> None:
    dest = Path(tempfile.mkdtemp(prefix="gs-npm-pub-"))
    if run(["npm", "init", "-y"], cwd=dest, timeout=60) != 0:
        stop("npm init")
    run_retry(
        ["npm", "install", f"grounded-screen@{version}", "--ignore-scripts", "--no-fund", "--no-audit"],
        cwd=dest,
        step="npm registry",
    )
    cli = dest / "node_modules" / "grounded-screen" / "src" / "cli.js"
    if not cli.is_file():
        stop("npm install")
    py = ensure_venv(LIVE_VENV, [])
    require_tools(tool_names(py, "stdio", command="node", args=[str(cli)]), "npm check")
    print("npm check ok", version)


def build_distributions(version: str) -> tuple[Path, Path]:
    py = ensure_venv(BUILD_VENV, ["build"])
    if run([str(py), "-m", "build", "--outdir", str(ROOT / "dist")], cwd=ROOT, timeout=180) != 0:
        stop("build")
    wheel = ROOT / "dist" / f"grounded_screen-{version}-py3-none-any.whl"
    sdist = ROOT / "dist" / f"grounded_screen-{version}.tar.gz"
    if not wheel.is_file() or not sdist.is_file():
        stop("build")
    return wheel, sdist


def pypi_publish(wheel: Path, sdist: Path) -> None:
    if run([_python(), str(ROOT / "scripts" / "release.py"), "publish", str(wheel), str(sdist)], cwd=ROOT, timeout=600) != 0:
        stop("pypi publish")


def pypi_check(version: str) -> None:
    dest = Path(tempfile.mkdtemp(prefix="gs-py-pub-"))
    venv = dest / "venv"
    if run([_python(), "-m", "venv", str(venv)]) != 0:
        stop("pypi venv")
    run_retry(
        [
            str(venv / "bin" / "pip"),
            "install",
            "--disable-pip-version-check",
            "--no-input",
            "--no-cache-dir",
            f"grounded-screen[mcp]=={version}",
        ],
        cwd=dest,
        step="pypi registry",
    )
    server = venv / "bin" / "grounded-screen-mcp"
    if not server.is_file():
        stop("pypi install")
    require_tools(
        tool_names(venv / "bin" / "python", "stdio", command=str(server)),
        "pypi check",
    )
    print("pypi check ok", version)


def main() -> int:
    py_version = version_of(ROOT / "pyproject.toml", "toml")
    npm_version = version_of(NPM / "package.json", "json")
    print("order live npm pypi")
    print("versions", py_version, npm_version)
    live_check()
    print("live lists both preview tools")
    npm_publish(npm_version)
    npm_check(npm_version)
    wheel, sdist = build_distributions(py_version)
    pypi_publish(wheel, sdist)
    pypi_check(py_version)
    print("PUBLISHED", py_version, npm_version)
    return 0


if __name__ == "__main__":
    sys.exit(main())
