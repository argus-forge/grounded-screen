#!/usr/bin/env python3
"""Publish server.json for 0.3.10, then print one line.

--check reads the public indexes and the registry entry. It prints would
push, already done, or would stop, and the description, site, and key from
the public entry. It does not log in. A publish counts only when the public
registry shows version 0.3.10 with the same canonical sha256 and the same
three fields. Command text is ignored. Logout always runs after login. A
missing record is the start of a publish. A different record stops the command.
"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCHEMA_ID = "https://static.modelcontextprotocol.io/schemas/2025-12-11/server.schema.json"
SERVER_VERSION = "0.3.10"
PY_PIN = "0.3.9"
NPM_PIN = "0.1.8"
ENTRY_URL = (
    "https://registry.modelcontextprotocol.io/v0.1/servers/"
    "io.github.argus-forge%2Fgrounded-screen/versions/" + SERVER_VERSION
)
LIVE_URL = (
    "https://registry.modelcontextprotocol.io/v0.1/servers/"
    "io.github.argus-forge%2Fgrounded-screen/versions/0.3.9"
)
PYPI_URL = "https://pypi.org/pypi/grounded-screen/" + PY_PIN + "/json"
NPM_URL = "https://registry.npmjs.org/grounded-screen/" + NPM_PIN
APPROVED = ROOT / "scripts" / "registry_approved.json"
PIN_VERSION = "1.8.68"
USER_AGENT = "grounded-screen-registry/1"
TOKEN_NAMES = (
    "GITHUB_TOKEN",
    "GH_TOKEN",
    "MCP_GITHUB_TOKEN",
    "NPM_TOKEN",
    "NODE_AUTH_TOKEN",
    "MCP_PRIVATE_KEY",
)
CANON_KEYS = (
    "name",
    "title",
    "description",
    "version",
    "websiteUrl",
    "repository",
    "remotes",
    "packages",
)


class RegistryFail(Exception):
    pass


def strip_tokens() -> None:
    for name in TOKEN_NAMES:
        os.environ.pop(name, None)


def fetch(url: str, *, payload: dict | None = None, headers: dict | None = None, timeout: int = 30):
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    req_headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
    if payload is not None:
        req_headers["Content-Type"] = "application/json"
    if headers:
        req_headers.update(headers)
    method = "POST" if payload is not None else "GET"
    request = urllib.request.Request(url, data=data, headers=req_headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status, response.headers, response.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.headers, exc.read()


def load_server() -> dict:
    path = Path(os.environ.get("REGISTRY_SERVER") or (ROOT / "server.json"))
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        raise RegistryFail("schema does not match") from None
    if not isinstance(document, dict):
        raise RegistryFail("schema does not match")
    return document


def approved_values() -> dict:
    try:
        document = json.loads(APPROVED.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        raise RegistryFail("approved file") from None
    if not isinstance(document, dict) or not isinstance(document.get("key"), dict):
        raise RegistryFail("approved file")
    return document


def key_items(document: dict) -> list[tuple[str, dict]]:
    found = []
    for package in document.get("packages") or []:
        if not isinstance(package, dict):
            continue
        kind = str(package.get("registryType") or "")
        for item in package.get("environmentVariables") or []:
            if isinstance(item, dict) and item.get("name") == "GROUNDED_SCREEN_KEY":
                found.append((kind, item))
    return found


def required_flag(item: dict) -> bool:
    value = item.get("isRequired")
    if value is None:
        return False
    return bool(value)


def fields_match(document: dict, approved: dict) -> bool:
    key = approved["key"]
    if document.get("description") != approved.get("description"):
        return False
    if document.get("websiteUrl") != approved.get("websiteUrl"):
        return False
    rows = key_items(document)
    if len(rows) != 2:
        return False
    for _kind, item in rows:
        if required_flag(item) != bool(key.get("isRequired")):
            return False
        if item.get("description") != key.get("description"):
            return False
    return True


def show_entry(prefix: str, server: dict) -> None:
    print(prefix, "description", server.get("description"))
    print(prefix, "websiteUrl", server.get("websiteUrl"))
    rows = key_items(server)
    if not rows:
        print(prefix, "key", "missing")
        return
    for kind, item in rows:
        flag = "true" if required_flag(item) else "false"
        print(prefix, kind, "key", "isRequired", flag)
        print(prefix, kind, "key", "description", item.get("description"))


def guard(document: dict) -> None:
    approved = approved_values()
    key = approved["key"]
    if document.get("description") != approved.get("description"):
        raise RegistryFail("description differs")
    if document.get("websiteUrl") != approved.get("websiteUrl"):
        raise RegistryFail("website differs")
    rows = key_items(document)
    if len(rows) != 2:
        raise RegistryFail("wallet key is required")
    for _kind, item in rows:
        if required_flag(item) is True or item.get("isRequired") is True:
            raise RegistryFail("wallet key is required")
        if item.get("description") != key.get("description"):
            raise RegistryFail("key description differs")
        if required_flag(item) != bool(key.get("isRequired")):
            raise RegistryFail("wallet key is required")
    pins = {}
    for package in document.get("packages") or []:
        if not isinstance(package, dict):
            raise RegistryFail("server.json version is not " + SERVER_VERSION)
        pins[package.get("registryType")] = package.get("version")
    if document.get("version") != SERVER_VERSION or pins.get("pypi") != PY_PIN or pins.get("npm") != NPM_PIN:
        raise RegistryFail("server.json version is not " + SERVER_VERSION)


def canonical_hash(document: dict) -> str:
    body = json.loads(json.dumps({key: document.get(key) for key in CANON_KEYS}))
    for package in body.get("packages") or []:
        if not isinstance(package, dict):
            continue
        cleaned = []
        for item in package.get("environmentVariables") or []:
            if not isinstance(item, dict):
                cleaned.append(item)
                continue
            row = dict(item)
            if row.get("isRequired") is False:
                row.pop("isRequired", None)
            if row.get("isSecret") is False:
                row.pop("isSecret", None)
            cleaned.append(row)
        package["environmentVariables"] = cleaned
    raw = json.dumps(body, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def file_hash() -> str:
    path = Path(os.environ.get("REGISTRY_SERVER") or (ROOT / "server.json"))
    return hashlib.sha256(path.read_bytes()).hexdigest()


def check_schema(document: dict) -> None:
    if document.get("$schema") != SCHEMA_ID:
        raise RegistryFail("schema does not match")
    try:
        from jsonschema import Draft7Validator
    except ImportError:
        raise RegistryFail("schema does not match") from None
    url = os.environ.get("REGISTRY_SCHEMA_URL") or SCHEMA_ID
    try:
        status, _headers, raw = fetch(url)
        schema = json.loads(raw.decode("utf-8"))
    except (urllib.error.URLError, json.JSONDecodeError, UnicodeError):
        raise RegistryFail("schema does not match") from None
    if status != 200 or not isinstance(schema, dict):
        raise RegistryFail("schema does not match")
    try:
        errors = list(Draft7Validator(schema).iter_errors(document))
    except Exception:
        raise RegistryFail("schema does not match") from None
    if errors:
        raise RegistryFail("schema does not match")


def read_body(url: str) -> tuple[str, dict]:
    try:
        status, _headers, raw = fetch(url)
    except urllib.error.URLError:
        return "error", {}
    if status == 404:
        return "absent", {}
    if status != 200:
        return "error", {}
    try:
        body = json.loads(raw.decode("utf-8"))
    except (UnicodeError, json.JSONDecodeError):
        return "error", {}
    if not isinstance(body, dict):
        return "error", {}
    return "ok", body


def pypi_index() -> str:
    kind, body = read_body(os.environ.get("REGISTRY_PYPI_URL") or PYPI_URL)
    if kind != "ok":
        return kind
    info = body.get("info") if isinstance(body.get("info"), dict) else {}
    if info.get("version") != PY_PIN:
        return "stop"
    urls = body.get("urls")
    if not urls:
        return "match"
    found = {}
    for item in urls:
        if isinstance(item, dict):
            found[item.get("filename")] = (item.get("digests") or {}).get("sha256")
    from publish_order import PINS

    wheel_name, wheel_sha = PINS["wheel"]
    sdist_name, sdist_sha = PINS["sdist"]
    if wheel_name not in found and sdist_name not in found:
        return "absent"
    if found.get(wheel_name) == wheel_sha and found.get(sdist_name) == sdist_sha:
        return "match"
    return "stop"


def npm_index() -> str:
    kind, body = read_body(os.environ.get("REGISTRY_NPM_URL") or NPM_URL)
    if kind != "ok":
        return kind
    if body.get("version") != NPM_PIN:
        return "stop"
    return "match"


def entry_index(document: dict) -> str:
    kind, body = read_body(os.environ.get("REGISTRY_ENTRY_URL") or ENTRY_URL)
    if kind != "ok":
        return kind
    server = body.get("server") if isinstance(body.get("server"), dict) else body
    if not isinstance(server, dict) or server.get("version") != SERVER_VERSION:
        return "stop"
    if canonical_hash(server) != canonical_hash(document):
        return "stop"
    return "match"


def check_word(state: str) -> str:
    if state == "match":
        return "already done"
    if state == "absent":
        return "would push"
    if state == "stop":
        return "would stop"
    return ""


def check_pypi() -> None:
    state = pypi_index()
    if state == "match":
        return
    if state == "absent":
        raise RegistryFail("pypi absent")
    if state == "stop":
        raise RegistryFail("pypi hash")
    raise RegistryFail("pypi is not live")


def check_npm() -> None:
    state = npm_index()
    if state == "match":
        return
    if state == "absent":
        raise RegistryFail("npm absent")
    if state == "stop":
        raise RegistryFail("npm hash")
    raise RegistryFail("npm is not live")


def parse_message(raw: bytes):
    text = raw.decode("utf-8", "replace").strip()
    if not text:
        return None
    if text.startswith("data:") or "\ndata:" in text:
        parsed = None
        for line in text.splitlines():
            if line.startswith("data:"):
                parsed = json.loads(line[5:].strip())
        return parsed
    return json.loads(text)


def check_mcp(document: dict) -> None:
    remote = ""
    for item in document.get("remotes") or []:
        if isinstance(item, dict) and item.get("type") == "streamable-http" and item.get("url"):
            remote = str(item["url"])
            break
    url = os.environ.get("REGISTRY_MCP_URL") or remote
    if not url:
        raise RegistryFail("mcp tools missing")
    init = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {
            "protocolVersion": "2025-03-26",
            "capabilities": {},
            "clientInfo": {"name": "grounded-screen-registry", "version": "1"},
        },
    }
    try:
        status, headers, _raw = fetch(url, payload=init)
    except urllib.error.URLError:
        raise RegistryFail("mcp tools missing") from None
    if status != 200:
        raise RegistryFail("mcp tools missing")
    session = headers.get("mcp-session-id")
    extra = {"Mcp-Session-Id": session} if session else None
    note = {"jsonrpc": "2.0", "method": "notifications/initialized"}
    listed = {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}
    try:
        fetch(url, payload=note, headers=extra)
        status, _headers, raw = fetch(url, payload=listed, headers=extra)
    except urllib.error.URLError:
        raise RegistryFail("mcp tools missing") from None
    if status != 200:
        raise RegistryFail("mcp tools missing")
    try:
        body = parse_message(raw)
    except json.JSONDecodeError:
        raise RegistryFail("mcp tools missing") from None
    result = body.get("result") if isinstance(body, dict) else None
    names = []
    for tool in (result or {}).get("tools") or []:
        if isinstance(tool, dict) and tool.get("name"):
            names.append(tool["name"])
    for need in ("extract_preview", "screen_preview"):
        if need not in names:
            raise RegistryFail("mcp tools missing")


def publisher_bin() -> str:
    binary = os.environ.get("MCP_PUBLISHER") or os.environ.get("MCP_PUBLISHER_BIN") or ""
    if not binary:
        raise RegistryFail("publisher missing")
    return binary


def run_publisher(args: list[str]) -> int:
    try:
        proc = subprocess.run(
            [publisher_bin(), *args],
            text=True,
            capture_output=True,
            timeout=180,
            stdin=subprocess.DEVNULL,
        )
    except (OSError, subprocess.TimeoutExpired):
        return 1
    return proc.returncode


def readback(document: dict) -> None:
    url = os.environ.get("REGISTRY_ENTRY_URL") or ENTRY_URL
    tries = int(os.environ.get("REGISTRY_READ_TRIES", "6"))
    wait = float(os.environ.get("REGISTRY_READ_WAIT", "2"))
    expect = canonical_hash(document)
    for attempt in range(tries):
        try:
            status, _headers, raw = fetch(url)
        except urllib.error.URLError:
            status, raw = 0, b""
        if status == 200:
            try:
                payload = json.loads(raw.decode("utf-8"))
            except json.JSONDecodeError:
                raise RegistryFail("readback mismatch") from None
            server = payload.get("server") if isinstance(payload, dict) and isinstance(payload.get("server"), dict) else payload
            if not isinstance(server, dict):
                raise RegistryFail("readback mismatch")
            show_entry("registry", server)
            if server.get("version") != SERVER_VERSION or not fields_match(server, approved_values()):
                raise RegistryFail("readback differs")
            if canonical_hash(server) != expect:
                raise RegistryFail("readback mismatch")
            return
        if status not in (0, 404):
            raise RegistryFail("readback mismatch")
        if attempt + 1 < tries:
            time.sleep(wait)
    raise RegistryFail("readback mismatch")


def publish_flow() -> None:
    document = load_server()
    guard(document)
    check_schema(document)
    check_pypi()
    check_npm()
    check_mcp(document)
    state = entry_index(document)
    if state == "match":
        print("registry already done")
        return
    if state == "stop":
        raise RegistryFail("registry stop")
    if state != "absent":
        raise RegistryFail("registry read")
    code = run_publisher(["publish", "--skip-existing", str(Path(os.environ.get("REGISTRY_SERVER") or (ROOT / "server.json")))])
    try:
        readback(document)
    except RegistryFail:
        if code != 0:
            raise RegistryFail("publish rejected")
        raise


def logout() -> bool:
    try:
        code = run_publisher(["logout"])
    except RegistryFail:
        return False
    return code == 0


def check_main() -> int:
    document = load_server()
    guard(document)
    print("option --check")
    print("version", SERVER_VERSION)
    print("pypi", PY_PIN)
    print("npm", NPM_PIN)
    live_url = os.environ.get("REGISTRY_LIVE_URL") or LIVE_URL
    live_kind, live_body = read_body(live_url)
    failed_live = True
    if live_kind == "ok":
        nested = live_body.get("server") if isinstance(live_body.get("server"), dict) else None
        live_server = nested if nested is not None else live_body
        if isinstance(live_server, dict) and live_server.get("description"):
            show_entry("public", live_server)
            failed_live = False
    if failed_live:
        print("FAILED", "public", "read")
    print("server.json", "sha256", file_hash())
    print("publisher", "pin", PIN_VERSION)
    print("login", "github")
    print("publish", "server.json")
    print("logout")
    print("changes", "none")
    failed = False
    for name, state in (
        ("pypi", pypi_index()),
        ("npm", npm_index()),
        ("registry", entry_index(document)),
    ):
        word = check_word(state)
        if not word:
            print("FAILED", name, "read")
            failed = True
            continue
        print(name, word)
        if word == "would stop":
            failed = True
    return 1 if failed or failed_live else 0


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if args == ["--check"]:
        try:
            return check_main()
        except RegistryFail as exc:
            sys.stdout.write("FAILED " + str(exc) + "\n")
            return 1
    strip_tokens()
    reason = None
    try:
        publish_flow()
    except RegistryFail as exc:
        reason = str(exc)
    except Exception:
        reason = "publish rejected"
    if reason is None and not logout():
        reason = "logout failed"
    elif reason is not None:
        logout()
    line = "REGISTRY LIVE" if reason is None else "FAILED " + reason
    sys.stdout.write(line + "\n")
    sys.stdout.flush()
    return 0 if reason is None else 1


if __name__ == "__main__":
    raise SystemExit(main())
