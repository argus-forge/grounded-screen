#!/usr/bin/env python3
"""Release gate for grounded-screen.

publish runs the plain-install check first. A failed check does not upload.
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
import tarfile
import tempfile
import zipfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
def _compiled(name: str, *parts: str, flags: int = 0):
    return (name, re.compile("".join(parts), flags))


RULES = (
    _compiled("home", "/", "home", "/"),
    _compiled("users", "/", "Users", "/"),
    _compiled("person", "toa", "sty", flags=re.IGNORECASE),
    _compiled("pem", "-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----"),
    _compiled("ghp", "gh", "p_"),
    _compiled("github_pat", "github", "_pat_"),
    _compiled("npm_token", "npm", "_[A-Za-z0-9]{20,}"),
    _compiled("pypi_token", "py", "pi-"),
    _compiled("sk_ant", "sk-", "ant-"),
    _compiled("sk_proj", "sk-", "proj-"),
    _compiled("xox", "xo", "x[baprs]-"),
    _compiled("akia", "AK", "IA[0-9A-Z]{16}"),
    _compiled("glpat", "gl", "pat-"),
    _compiled("hex64", "0x", "[0-9a-fA-F]{64}", r"\b"),
)

PROBE = r"""
import importlib
import importlib.metadata as metadata
import json
import os
import pkgutil
import sys
import tempfile
from pathlib import Path

from eth_account import Account
from x402 import PaymentRequired, SettleResponse
from x402.extensions.payment_identifier import (
    PAYMENT_IDENTIFIER,
    declare_payment_identifier_extension,
)
from x402.http.utils import (
    decode_payment_signature_header,
    encode_payment_required_header,
    encode_payment_response_header,
)

import grounded_screen
from grounded_screen import ExtractClient, ScreenClient
from grounded_screen.client import HttpResponse

expect = os.environ["GS_EXPECT_VERSION"]
failures = []

def redact(text):
    raw = "" if text is None else str(text)
    key = os.environ.get("GS_REDACT_KEY", "")
    forms = [key, key[2:] if key.startswith("0x") else key]
    home = os.path.expanduser("~")
    for item in forms:
        if item:
            raw = raw.replace(item, "<key>")
    if home:
        raw = raw.replace(home, "<home>")
    raw = raw.replace("toa" + "sty", "<person>")
    return raw

def fail(message):
    failures.append(redact(message))
    print("FAIL", redact(message))

print("version", grounded_screen.__version__)
if grounded_screen.__version__ != expect:
    fail("version %s != %s" % (grounded_screen.__version__, expect))
requires = metadata.requires("grounded-screen") or []
x402_reqs = [item for item in requires if item.lower().startswith("x402")]
print("requires_x402", " | ".join(x402_reqs))
if not any("extensions" in item and "evm" in item for item in x402_reqs):
    fail("x402 requirement does not name evm and extensions")
try:
    import jsonschema
    print("jsonschema", metadata.version("jsonschema"))
except Exception as exc:
    fail("jsonschema import: %s" % type(exc).__name__)

names = []
for dist in metadata.distributions():
    name = dist.metadata["Name"]
    if name:
        names.append("%s %s" % (name, dist.version))
print("distributions", "; ".join(sorted(names)))

imported = []
extra_roots = {
    "litellm": "litellm",
    "langchain": "langchain",
    "fastmcp": "fastmcp",
    "mcp": "mcp",
    "coinbase_agentkit": "agentkit",
    "agents": "openai-agents",
}
for module in pkgutil.walk_packages(grounded_screen.__path__, grounded_screen.__name__ + "."):
    try:
        importlib.import_module(module.name)
    except ImportError as exc:
        missing = getattr(exc, "name", None) or ""
        extra = extra_roots.get(missing.split(".")[0])
        if extra:
            print("import_skip", module.name, "extra", extra)
            continue
        fail("import %s %s %s" % (module.name, type(exc).__name__, exc))
        continue
    imported.append(module.name)
    print("import_ok", module.name)
print("import_ok", "grounded_screen")
print("import_count", len(imported) + 1)

account = Account.create()
key = account.key.hex()
os.environ["GS_REDACT_KEY"] = key
pay_to = "0x" + ("ab" * 20)
asset = "0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913"
os.environ["GROUNDED_SCREEN_KEY"] = key
os.environ["GROUNDED_SCREEN_PAY_TO"] = pay_to
os.environ["GROUNDED_SCREEN_TIMEOUT"] = "5"
schema = {
    "type": "object",
    "additionalProperties": False,
    "required": ["note"],
    "properties": {"note": {"type": "string"}},
}

def challenge(amount, offer_extension):
    body = {
        "x402Version": 2,
        "error": "Payment required",
        "resource": {"url": "http://127.0.0.1/mock", "description": "mock", "mimeType": "application/json"},
        "accepts": [{
            "scheme": "exact",
            "network": "eip155:8453",
            "amount": amount,
            "asset": asset,
            "payTo": pay_to,
            "maxTimeoutSeconds": 300,
            "extra": {"name": "USD Coin", "version": "2"},
        }],
    }
    if offer_extension:
        body["extensions"] = {PAYMENT_IDENTIFIER: declare_payment_identifier_extension(required=False)}
    required = PaymentRequired.model_validate(body)
    return HttpResponse(402, {"PAYMENT-REQUIRED": encode_payment_required_header(required)}, b"{}")

def paid_body(kind):
    if kind == "screen":
        payload = {"verdict": "clean", "spans": [], "grounded": {"verdict": True, "spans": []}}
        amount = "3000"
    else:
        payload = {"object": {"note": "ok"}, "grounded": {"note": True}}
        amount = "5000"
    settle = SettleResponse(success=True, transaction="0x" + ("cd" * 32), network="eip155:8453", amount=amount)
    raw = json.dumps(payload).encode("utf-8")
    return HttpResponse(200, {"PAYMENT-RESPONSE": encode_payment_response_header(settle)}, raw), amount

def run_case(kind, offer_extension):
    seen = {"unpaid": 0, "paid": 0, "decoded": 0}
    amount = "3000" if kind == "screen" else "5000"

    def post(url, body, headers, timeout):
        signature = None
        for name, value in headers.items():
            if name.lower() == "payment-signature":
                signature = value
        if not signature:
            seen["unpaid"] += 1
            return challenge(amount, offer_extension)
        seen["paid"] += 1
        decode_payment_signature_header(signature)
        seen["decoded"] += 1
        response, _amount = paid_body(kind)
        return response

    state = Path(tempfile.mkdtemp(prefix="gs-plain-state-")) / "spend.json"
    os.environ["GROUNDED_SCREEN_STATE_FILE"] = str(state)
    if kind == "screen":
        client = ScreenClient(post=post, state_file=state, url="http://127.0.0.1/screen")
        result = client.screen("plain install screen %s" % int(offer_extension))
        ok = result.screened is True and result.verdict == "clean" and result.paid_atomic == 3000
        detail = "screened %s verdict %s reason %s error %s paid %s" % (
            result.screened, result.verdict, result.reason, result.error, result.paid_atomic,
        )
    else:
        client = ExtractClient(post=post, state_file=state, url="http://127.0.0.1/extract")
        result = client.extract("plain install extract %s" % int(offer_extension), schema)
        ok = result.extracted is True and result.paid_atomic == 5000 and result.object == {"note": "ok"}
        detail = "extracted %s reason %s error %s paid %s" % (
            result.extracted, result.reason, result.error, result.paid_atomic,
        )
    line = "case %s extension %s unpaid %s payments %s decoded %s %s" % (
        kind, "on" if offer_extension else "off", seen["unpaid"], seen["paid"], seen["decoded"], detail,
    )
    print(redact(line))
    if seen["unpaid"] != 1 or seen["paid"] != 1 or seen["decoded"] != 1 or not ok:
        fail(line)

for kind in ("screen", "extract"):
    for offer in (False, True):
        run_case(kind, offer)

if failures:
    print("PLAIN_INSTALL FAIL", len(failures))
    sys.exit(1)
print("PLAIN_INSTALL PASS")
"""


def _redact_line(line: str, secrets: list[str]) -> str | None:
    markers = ("/" + "home" + "/", "/" + "Users" + "/", "toa" + "sty")
    lowered = line.lower()
    if any(marker in line or marker in lowered for marker in markers):
        return None
    for secret in secrets:
        if secret and secret in line:
            return None
    return line


def _run(cmd: list[str], *, cwd: Path | None = None, env: dict | None = None, secrets: list[str] | None = None) -> int:
    proc = subprocess.run(cmd, cwd=cwd, env=env, text=True, capture_output=True)
    hidden = 0
    for stream in (proc.stdout, proc.stderr):
        for line in stream.splitlines():
            shown = _redact_line(line, secrets or [])
            if shown is None:
                hidden += 1
                continue
            print(shown)
    print("hidden", hidden)
    print("rc", proc.returncode)
    return proc.returncode


def _wheel_version(wheel: Path) -> str:
    match = re.fullmatch(r"grounded_screen-([0-9]+\.[0-9]+\.[0-9]+)-py3-none-any\.whl", wheel.name)
    if not match:
        raise SystemExit("BLOCKED wheel name is not grounded_screen-X.Y.Z-py3-none-any.whl")
    return match.group(1)


def _secrets() -> list[str]:
    found = []
    home = Path.home()
    pypirc = home / ".pypirc"
    if pypirc.is_file():
        for line in pypirc.read_text(errors="replace").splitlines():
            if "=" not in line:
                continue
            name, value = line.split("=", 1)
            if name.strip().lower() == "password":
                token = value.strip()
                if len(token) >= 8:
                    found.append(token)
    npmrc = home / ".npmrc"
    if npmrc.is_file():
        for line in npmrc.read_text(errors="replace").splitlines():
            if "_authToken" in line and "=" in line:
                token = line.split("=", 1)[1].strip()
                if len(token) >= 8:
                    found.append(token)
    key_file = home / ".config" / "json-endpoint-client-mainnet" / "client.key"
    if key_file.is_file():
        key = key_file.read_text(errors="replace").strip()
        if key:
            found.append(key)
            if key.startswith("0x"):
                found.append(key[2:])
    return found


def _scan_text(label: str, text: str, secrets: list[str]) -> int:
    hits = 0
    for name, pattern in RULES:
        if pattern.search(text):
            print("scan_hit", "rule", name, "file", label)
            hits += 1
    for secret in secrets:
        if secret and secret in text:
            print("scan_hit", "rule", "stored_secret", "file", label)
            hits += 1
            break
    return hits


def _member_text(payload: bytes) -> str | None:
    if b"\x00" in payload[:1024]:
        return None
    return payload.decode("utf-8", errors="replace")


def scan(wheel: Path, sdist: Path) -> int:
    secrets = _secrets()
    hits = 0
    with zipfile.ZipFile(wheel) as archive:
        for info in archive.infolist():
            if info.is_dir():
                continue
            text = _member_text(archive.read(info))
            if text is None:
                continue
            hits += _scan_text(info.filename, text, secrets)
    with tarfile.open(sdist, "r:gz") as archive:
        for info in archive.getmembers():
            if not info.isfile():
                continue
            handle = archive.extractfile(info)
            if handle is None:
                continue
            text = _member_text(handle.read())
            if text is None:
                continue
            hits += _scan_text(info.name, text, secrets)
    diff = subprocess.run(
        ["git", "diff", "--find-renames", "origin/main...HEAD"],
        cwd=REPO,
        text=True,
        capture_output=True,
    )
    if diff.returncode != 0:
        print("BLOCKED git diff failed")
        return hits + 1
    shown = _redact_line(diff.stderr, secrets)
    if shown:
        print(shown)
    hits += _scan_text("git-diff", diff.stdout, secrets)
    log = subprocess.run(
        ["git", "log", "--format=%B", "origin/main..HEAD"],
        cwd=REPO,
        text=True,
        capture_output=True,
    )
    if log.returncode != 0:
        print("BLOCKED git log failed")
        return hits + 1
    hits += _scan_text("git-log", log.stdout, secrets)
    print("scan_hits", hits)
    print("secret_files", sum(path.is_file() for path in (
        Path.home() / ".pypirc",
        Path.home() / ".npmrc",
        Path.home() / ".config" / "json-endpoint-client-mainnet" / "client.key",
    )))
    return hits


def check(wheel: Path) -> int:
    version = _wheel_version(wheel)
    root = Path(tempfile.mkdtemp(prefix="gs-plain-"))
    venv = root / "venv"
    print("check_root", root.name)
    print("wheel", wheel.name, "version", version)
    made = subprocess.run(["python3.12", "-m", "venv", str(venv)], text=True, capture_output=True)
    if made.returncode != 0:
        print(made.stderr)
        print("BLOCKED venv")
        return made.returncode or 1
    pip = venv / "bin" / "pip"
    py = venv / "bin" / "python"
    installed = _run([
        str(pip), "install", "--disable-pip-version-check", "--no-input", "--no-cache-dir", str(wheel),
    ])
    if installed != 0:
        print("BLOCKED pip install")
        return installed
    env = os.environ.copy()
    env["GS_EXPECT_VERSION"] = version
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    print("probe")
    proc = subprocess.run([str(py), "-c", PROBE], text=True, capture_output=True, env=env)
    hidden = 0
    for stream in (proc.stdout, proc.stderr):
        for line in stream.splitlines():
            shown = _redact_line(line, [])
            if shown is None:
                hidden += 1
                continue
            print(shown)
    print("probe_hidden", hidden)
    print("probe_rc", proc.returncode)
    if proc.returncode != 0:
        print("BLOCKED plain install")
    return proc.returncode


def _twine() -> Path:
    candidate = Path.home() / ".venvs" / "gs-twine" / "bin" / "twine"
    if candidate.is_file():
        return candidate
    raise SystemExit("BLOCKED twine is missing")


def publish(wheel: Path, sdist: Path) -> int:
    checked = check(wheel)
    if checked != 0:
        return checked
    hits = scan(wheel, sdist)
    if hits != 0:
        print("BLOCKED scan")
        return 2
    twine = _twine()
    print("upload", wheel.name, sdist.name)
    return _run(
        [str(twine), "upload", "--non-interactive", str(wheel), str(sdist)],
        secrets=_secrets(),
    )


def main(argv: list[str]) -> int:
    if len(argv) < 2 or argv[1] not in {"check", "publish"}:
        print("usage: release.py check WHEEL | release.py publish WHEEL SDIST")
        return 2
    wheel = Path(argv[2]).resolve()
    if not wheel.is_file():
        print("BLOCKED missing wheel")
        return 2
    if argv[1] == "check":
        return check(wheel)
    if len(argv) != 4:
        print("usage: release.py publish WHEEL SDIST")
        return 2
    sdist = Path(argv[3]).resolve()
    if not sdist.is_file():
        print("BLOCKED missing sdist")
        return 2
    return publish(wheel, sdist)


if __name__ == "__main__":
    sys.exit(main(sys.argv))
