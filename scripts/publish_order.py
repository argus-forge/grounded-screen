#!/usr/bin/env python3
"""Publish the tested GitHub commit, the PyPI files, and the npm tarball.

--check reads the public GitHub refs, the PyPI files, and the npm tarball.
It prints would push, already done, or would stop. It does not push,
upload, or pack. A step is already done only when the public record shows
that exact version and the same hash. Text from a command is never acceptance.

PyPI and npm files are the paths given on the command line. This does not
build them again. The registry login is the other command: that token lasts
five minutes, and the waits here are ten.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shlex
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TAG = "v0.3.9"
PY_VERSION = "0.3.9"
NPM_VERSION = "0.1.8"
WAIT_S = 600
NPM_WAIT_S = 900
NEED = (
    "0c157fe69d525d2df6dfce7d144e38dd5fd67545",
    "12ac5796ee1a9eccd9b8a7d95e6c4c561aefecff",
)
PINS = {
    "wheel": (
        "grounded_screen-0.3.9-py3-none-any.whl",
        "6cff632befe084490520dfd0eabc65ef1e6fda48a2419efa7886cb994767e10c",
    ),
    "sdist": (
        "grounded_screen-0.3.9.tar.gz",
        "303cb13bd056e4b729b0518b6f356b50a9a71279c1efbb6d52d8ef101a04b34b",
    ),
    "npm": (
        "grounded-screen-0.1.8.tgz",
        "10ffde7192425e443d0b3d5e9d00090cbec738599f1781c261a955a33954f2bf",
    ),
}
MAIN_REF = "refs/heads/main"
TAG_REF = "refs/tags/" + TAG
USER_AGENT = "grounded-screen-publish/1"


def fail(reason: str) -> None:
    print("FAILED", reason)
    raise SystemExit(1)


def wait_limit(step: str = "") -> float:
    raw = os.environ.get("GS_WAIT_S", "")
    if raw:
        return float(raw)
    if step == "npm":
        return float(NPM_WAIT_S)
    return float(WAIT_S)


def wait_gap() -> float:
    raw = os.environ.get("GS_WAIT_SLEEP", "")
    if raw:
        return float(raw)
    return 15.0


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def pin_for(kind: str) -> tuple[str, str]:
    name, digest = PINS[kind]
    override = os.environ.get("GS_" + kind.upper() + "_SHA256", "")
    if override:
        digest = override
    return name, digest


def git_text(args: list[str]) -> str:
    proc = subprocess.run(["git", *args], cwd=ROOT, text=True, capture_output=True)
    if proc.returncode != 0:
        fail("git")
    return proc.stdout


def require_ancestors() -> None:
    for sha in NEED:
        proc = subprocess.run(
            ["git", "merge-base", "--is-ancestor", sha, "HEAD"],
            cwd=ROOT,
        )
        if proc.returncode != 0:
            fail("commit " + sha)


def load_files(wheel: Path, sdist: Path, npm: Path) -> list[tuple[str, Path, str]]:
    loaded = []
    for kind, path in (("wheel", wheel), ("sdist", sdist), ("npm", npm)):
        name, digest = pin_for(kind)
        if path.name != name:
            fail(kind + " name")
        if not path.is_file():
            fail(kind + " missing")
        got = sha256_file(path)
        if got != digest:
            fail(kind + " hash")
        loaded.append((kind, path, got))
    return loaded


def print_plan(files: list[tuple[str, Path, str]]) -> str:
    sha = git_text(["rev-parse", "HEAD"]).strip()
    subject = git_text(["log", "-1", "--format=%s"]).strip()
    names = [line for line in git_text(["diff", "--name-only", "origin/main...HEAD"]).splitlines() if line]
    require_ancestors()
    print("commit", sha)
    print("subject", subject)
    print("not-on-main", len(names))
    for item in NEED:
        print("contains", item)
    print("tag", TAG)
    print("push", sha + ":" + MAIN_REF)
    print("push", sha + ":" + TAG_REF)
    for kind, path, digest in files:
        print(kind, path.name, "sha256", digest)
    return sha


def run_show(argv: list[str]) -> tuple[int, str]:
    try:
        proc = subprocess.run(
            argv,
            cwd=ROOT,
            text=True,
            capture_output=True,
            timeout=180,
        )
    except (OSError, subprocess.TimeoutExpired):
        return 1, ""
    text = (proc.stdout or "") + (proc.stderr or "")
    for line in text.splitlines():
        print(line)
    return proc.returncode, text


def command(name: str, argv: list[str], extra: list[str] | None = None) -> list[str]:
    raw = os.environ.get(name, "")
    if not raw:
        return argv
    return shlex.split(raw) + (extra or [])


def github_refs() -> tuple[str, dict[str, str]]:
    argv = command("GS_GITHUB_READ", ["git", "ls-remote", "origin", MAIN_REF, TAG_REF])
    code, text = run_show(argv)
    if code != 0:
        return "error", {}
    if text.strip() == "absent":
        return "ok", {}
    found = {}
    for line in text.splitlines():
        parts = line.split()
        if len(parts) >= 2:
            found[parts[1]] = parts[0]
    return "ok", found


def push_github(sha: str, missing: list[str]) -> int:
    refspecs = [sha + ":" + ref for ref in missing]
    argv = command("GS_GITHUB_PUSH", ["git", "push", "origin", *refspecs], refspecs)
    for arg in argv:
        if arg in ("--force", "--force-with-lease", "-f") or arg.startswith("+"):
            fail("github force")
    code, _text = run_show(argv)
    return code


def is_ancestor(older: str, newer: str) -> bool:
    proc = subprocess.run(
        ["git", "merge-base", "--is-ancestor", older, newer],
        cwd=ROOT,
        text=True,
        capture_output=True,
    )
    return proc.returncode == 0


def ref_choice(found: str | None, sha: str, built_on: bool) -> str:
    if found is None:
        return "push"
    if found == sha:
        return "done"
    if built_on and is_ancestor(found, sha):
        return "push"
    return "stop"


def github_plan(sha: str) -> tuple[str, dict[str, str]]:
    status, found = github_refs()
    if status != "ok":
        return "error", {}
    choices = {
        MAIN_REF: ref_choice(found.get(MAIN_REF), sha, True),
        TAG_REF: ref_choice(found.get(TAG_REF), sha, False),
    }
    if any(choice == "stop" for choice in choices.values()):
        return "stop", choices
    if all(choice == "done" for choice in choices.values()):
        return "done", choices
    return "push", choices


def github_view(sha: str) -> str:
    status, _choices = github_plan(sha)
    if status == "done":
        return "match"
    if status == "stop":
        return "stop"
    if status == "error":
        return "error"
    return "absent"


def wait_until(read, step: str, uploaded: bool) -> None:
    deadline = time.monotonic() + wait_limit(step)
    while True:
        state = read()
        if state == "match":
            print(step, "live")
            return
        if state == "stop":
            fail(step + " stop")
        if state == "mismatch":
            fail(step + " hash")
        if state == "error":
            fail(step + " read")
        if not uploaded:
            fail(step + " upload")
        if time.monotonic() >= deadline:
            fail(step + " waited")
        print("waiting", step)
        time.sleep(wait_gap())


def ensure_github(sha: str) -> None:
    status, choices = github_plan(sha)
    if status == "error":
        fail("github read")
    if status == "stop":
        print("github would stop")
        fail("github stop")
    if status == "done":
        print("github already done")
        return
    missing = [ref for ref in (MAIN_REF, TAG_REF) if choices.get(ref) == "push"]
    code = push_github(sha, missing)
    if code != 0 and github_view(sha) != "match":
        fail("github push")
    wait_until(lambda: github_view(sha), "github", True)


def public_word(state: str) -> str:
    if state in ("done", "match"):
        return "already done"
    if state in ("push", "absent"):
        return "would push"
    if state in ("stop", "mismatch"):
        return "would stop"
    return ""


def report_checks(sha: str, digests: dict[str, str]) -> int:
    print("option --check")
    states = (
        ("github", github_plan(sha)[0]),
        ("pypi", pypi_view(digests["wheel"], digests["sdist"])),
        ("npm", npm_view(digests["npm"])),
    )
    failed = False
    for name, state in states:
        word = public_word(state)
        if not word:
            print("FAILED", name, "read")
            failed = True
            continue
        print(name, word)
        if word == "would stop":
            failed = True
    print("changes none")
    return 1 if failed else 0


def fetch_json(url: str) -> tuple[int, dict]:
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            status, raw = response.status, response.read()
    except urllib.error.HTTPError as exc:
        return exc.code, {}
    except urllib.error.URLError:
        return 0, {}
    try:
        body = json.loads(raw.decode("utf-8"))
    except (UnicodeError, json.JSONDecodeError):
        return status, {}
    return status, body if isinstance(body, dict) else {}


def npm_tarball_url() -> str:
    return "https://registry.npmjs.org/grounded-screen/-/grounded-screen-" + NPM_VERSION + ".tgz"


def sha256_url(url: str) -> str:
    state, digest = file_sha256(url)
    if state != "file":
        raise OSError(state)
    return digest


def file_sha256(url: str) -> tuple[str, str]:
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    digest = hashlib.sha256()
    try:
        with urllib.request.urlopen(request, timeout=120) as response:
            while True:
                chunk = response.read(1024 * 1024)
                if not chunk:
                    break
                digest.update(chunk)
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return "absent", ""
        return "error", ""
    except (urllib.error.URLError, OSError):
        return "error", ""
    return "file", digest.hexdigest()


def pypi_view(wheel_sha: str, sdist_sha: str) -> str:
    override = os.environ.get("GS_PYPI_READ", "")
    if override:
        code, text = run_show(command("GS_PYPI_READ", []))
        if code != 0:
            return "error"
        if text.strip() == "absent":
            return "absent"
        found = {}
        for line in text.splitlines():
            parts = line.split()
            if len(parts) == 2:
                found[parts[0]] = parts[1]
        if found.get("wheel") == wheel_sha and found.get("sdist") == sdist_sha:
            return "match"
        if not found:
            return "absent"
        return "mismatch"
    status, body = fetch_json("https://pypi.org/pypi/grounded-screen/" + PY_VERSION + "/json")
    if status == 404:
        return "absent"
    if status != 200:
        return "error"
    found = {}
    for item in body.get("urls") or []:
        if not isinstance(item, dict):
            continue
        found[item.get("filename")] = (item.get("digests") or {}).get("sha256")
    wheel_name, _wheel = PINS["wheel"]
    sdist_name, _sdist = PINS["sdist"]
    if wheel_name not in found and sdist_name not in found:
        return "absent"
    if found.get(wheel_name) == wheel_sha and found.get(sdist_name) == sdist_sha:
        return "match"
    return "mismatch"


def npm_view(npm_sha: str) -> str:
    override = os.environ.get("GS_NPM_READ", "")
    if override:
        code, text = run_show(command("GS_NPM_READ", []))
        if code != 0:
            return "error"
        if text.strip() == "absent":
            return "absent"
        parts = text.split()
        if len(parts) == 2 and parts[0] == "tarball" and parts[1] == npm_sha:
            return "match"
        if text.strip() == "":
            return "absent"
        return "mismatch"
    status, body = fetch_json("https://registry.npmjs.org/grounded-screen/" + NPM_VERSION)
    tarball = ""
    if status == 200:
        dist = body.get("dist") if isinstance(body.get("dist"), dict) else {}
        tarball = str(dist.get("tarball") or "")
    if not tarball:
        tarball = npm_tarball_url()
    state, got = file_sha256(tarball)
    if state == "absent":
        return "absent"
    if state != "file":
        return "absent"
    if got == npm_sha:
        return "match"
    return "mismatch"


def upload_pypi(wheel: Path, sdist: Path) -> int:
    override = os.environ.get("GS_PYPI_UPLOAD", "")
    if override:
        code, _text = run_show(command("GS_PYPI_UPLOAD", [], [str(wheel), str(sdist)]))
        return code
    twine = Path.home() / ".venvs" / "gs-twine" / "bin" / "twine"
    if not twine.is_file():
        return 1
    code, _text = run_show([str(twine), "upload", "--non-interactive", str(wheel), str(sdist)])
    return code


def upload_npm(npm: Path) -> int:
    override = os.environ.get("GS_NPM_PUBLISH", "")
    if override:
        code, _text = run_show(command("GS_NPM_PUBLISH", [], [str(npm)]))
        return code
    code, _text = run_show(["npm", "publish", str(npm), "--ignore-scripts"])
    return code


def ensure_uploaded(step: str, upload, view) -> None:
    state = view()
    if state == "match":
        print(step, "already")
        return
    if state == "mismatch":
        fail(step + " hash")
    if state != "absent":
        fail(step + " read")
    code = upload()
    wait_until(view, step, code == 0)


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Publish the tested grounded-screen files.")
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--wheel", required=True)
    parser.add_argument("--sdist", required=True)
    parser.add_argument("--npm", required=True)
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(sys.argv[1:] if argv is None else argv)
    files = load_files(Path(args.wheel), Path(args.sdist), Path(args.npm))
    sha = print_plan(files)
    digests = {kind: digest for kind, _path, digest in files}
    if args.check:
        return report_checks(sha, digests)
    by_kind = {kind: path for kind, path, _digest in files}
    ensure_github(sha)
    ensure_uploaded(
        "pypi",
        lambda: upload_pypi(by_kind["wheel"], by_kind["sdist"]),
        lambda: pypi_view(digests["wheel"], digests["sdist"]),
    )
    ensure_uploaded(
        "npm",
        lambda: upload_npm(by_kind["npm"]),
        lambda: npm_view(digests["npm"]),
    )
    print("PACKAGES LIVE")
    return 0


if __name__ == "__main__":
    sys.exit(main())
