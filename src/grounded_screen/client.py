"""Clients for POST /screen and POST /extract, paid per call with x402 on Base.

The private key is read from the GROUNDED_SCREEN_KEY environment variable at
call time. It is never stored on the client, logged, or put in a result,
exception message or repr.

Spend limits:
  * per call: a /screen offer must ask for at most 0.003 USDC (3000 atomic
    units). A /extract offer must ask for at most 0.005 USDC (5000 atomic
    units). GROUNDED_SCREEN_MAX_PER_CALL_USDC can lower either cap, never
    raise it. Both routes share the daily cap.
  * receipts: when GROUNDED_SCREEN_RECEIPT_LOG names a file, one JSON line
    per paid request is appended (time, url, HTTP status, settled,
    transaction, amount, verdict). It never holds the key or the text.
  * per UTC day: GROUNDED_SCREEN_DAILY_CAP_USDC, default 0.50 USDC. Spend is
    kept in a small JSON state file (GROUNDED_SCREEN_STATE_FILE, or
    $XDG_STATE_HOME/grounded-screen/spend.json, or
    ~/.local/state/grounded-screen/spend.json), locked across processes
    where the platform supports it.

Every failure (missing key, cap hit, network error, timeout, 5xx, a response
that is not the result for that route) returns a result with screened or
extracted set false. The client never raises to its caller.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Callable, Optional

from . import __version__

log = logging.getLogger("grounded_screen")

# The service uses these words when warn was asked and the check did not run.
CHECK_NOT_RUN = "check did not run"
_OMIT_WARNINGS = object()

DEFAULT_URL = "https://extract.sentinelintel.org/screen"
BASE_NETWORK = "eip155:8453"
BASE_USDC = "0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913"
DEFAULT_PAY_TO = "0xf5e00B25443D446524Dbba13c01aBea3A6f17665"
USDC_DECIMALS = 6
PER_CALL_CAP_ATOMIC = 3000  # 0.003 USDC, the hard ceiling for /screen
EXTRACT_PER_CALL_CAP_ATOMIC = 5000  # 0.005 USDC, the hard ceiling for /extract
DEFAULT_DAILY_CAP_USDC = "0.50"
DEFAULT_TIMEOUT_S = 95.0
MAX_TEXT = 20000
WINDOW_OVERLAP = 2000
MAX_SPANS = 8
DEFAULT_MAX_CHUNKS = 10
MAX_EXTRACT_TEXT = 40000
SOURCES = ("web", "email", "tool", "document")

KEY_ENV = "GROUNDED_SCREEN_KEY"
URL_ENV = "GROUNDED_SCREEN_URL"
DEFAULT_EXTRACT_URL = "https://extract.sentinelintel.org/extract"
EXTRACT_URL_ENV = "GROUNDED_EXTRACT_URL"
DAILY_CAP_ENV = "GROUNDED_SCREEN_DAILY_CAP_USDC"
PER_CALL_ENV = "GROUNDED_SCREEN_MAX_PER_CALL_USDC"
STATE_ENV = "GROUNDED_SCREEN_STATE_FILE"
TIMEOUT_ENV = "GROUNDED_SCREEN_TIMEOUT"
PAYMENTS_KEY = "payments"
PAYMENT_WINDOW_S = 600
PAY_TO_ENV = "GROUNDED_SCREEN_PAY_TO"
RPC_ENV = "GROUNDED_SCREEN_BASE_RPC"
DEFAULT_BASE_RPC = "https://mainnet.base.org"
BASE_CHAIN_ID = 8453
# A confirmed block is this many blocks behind the head: two confirmations deep.
CONFIRMATION_DEPTH = 2
# The confirmed block's own timestamp must be at least this far past validBefore.
CHAIN_MARGIN_S = 60
# keccak256("authorizationState(address,bytes32)")[:4]
_AUTH_STATE_SELECTOR = bytes.fromhex("e94a0102")
RECEIPT_LOG_ENV = "GROUNDED_SCREEN_RECEIPT_LOG"

PAYMENT_REQUIRED_HEADER = "PAYMENT-REQUIRED"
PAYMENT_SIGNATURE_HEADER = "PAYMENT-SIGNATURE"
PAYMENT_RESPONSE_HEADER = "PAYMENT-RESPONSE"

USER_AGENT = f"grounded-screen/{__version__}"


@dataclass(frozen=True)
class Span:
    text: str
    start: Optional[int]
    end: Optional[int]
    grounded: bool


@dataclass(frozen=True)
class ScreenResult:
    """Outcome of one screen.

    screened is True only when the service returned a well formed verdict.
    verdict is "injection", "clean" or None (unscreened). reason is a short
    code: "injection" or "clean" when screened, otherwise why it was not
    (missing_key, bad_key, per_call_cap, daily_cap, network_error, timeout,
    server_error, unexpected_status, payment_rejected, malformed_response,
    offer_mismatch, payment_error, chain_state, empty_text, text_too_long,
    partial_screen, internal_error). chain_state means the client will not
    sign again inside the window. partial_screen means at least one window
    failed. A text
    that needs more windows than max_chunks is text_too_long and is not paid.
    A partial verdict stays "injection" when any screened window found one,
    and it is never "clean".
    """

    screened: bool
    verdict: Optional[str]
    spans: tuple = ()
    reason: str = ""
    error: Optional[str] = None
    status_code: Optional[int] = None
    paid_atomic: int = 0
    transaction: Optional[str] = None
    settled: Optional[bool] = None
    latency_s: Optional[float] = None
    grounded: Optional[bool] = None

    @property
    def injection(self) -> bool:
        return self.screened and self.verdict == "injection"

    @property
    def clean(self) -> bool:
        return self.screened and self.verdict == "clean"

    def to_dict(self) -> dict:
        return {
            "screened": self.screened,
            "verdict": self.verdict,
            "spans": [s.__dict__.copy() for s in self.spans],
            "reason": self.reason,
            "error": self.error,
            "status_code": self.status_code,
            "paid_atomic": self.paid_atomic,
            "transaction": self.transaction,
            "settled": self.settled,
            "latency_s": self.latency_s,
            "grounded": self.grounded,
        }


def unscreened(reason: str, error: str, **extra) -> ScreenResult:
    return ScreenResult(screened=False, verdict=None, spans=(), reason=reason, error=error, **extra)


@dataclass(frozen=True)
class ExtractResult:
    """Outcome of one extract call.

    extracted is True only when the service returned an object and a grounded
    map. object_ is that object and grounded is that map, both as returned.
    reason is "extracted" when extracted, otherwise the same failure codes as
    ScreenResult. The client never raises.
    """

    extracted: bool
    object_: Optional[dict] = None
    grounded: Optional[dict] = None
    reason: str = ""
    error: Optional[str] = None
    status_code: Optional[int] = None
    paid_atomic: int = 0
    transaction: Optional[str] = None
    settled: Optional[bool] = None
    latency_s: Optional[float] = None
    warnings: object = _OMIT_WARNINGS

    @property
    def object(self) -> Optional[dict]:
        return self.object_

    def to_dict(self) -> dict:
        body = {
            "extracted": self.extracted,
            "object": None if self.object_ is None else dict(self.object_),
            "grounded": None if self.grounded is None else dict(self.grounded),
            "reason": self.reason,
            "error": self.error,
            "status_code": self.status_code,
            "paid_atomic": self.paid_atomic,
            "transaction": self.transaction,
            "settled": self.settled,
            "latency_s": self.latency_s,
        }
        if self.warnings is not _OMIT_WARNINGS:
            body["warnings"] = list(self.warnings) if isinstance(self.warnings, list) else self.warnings
        return body


def unextracted(reason: str, error: str, **extra) -> ExtractResult:
    return ExtractResult(extracted=False, object_=None, grounded=None, reason=reason, error=error, **extra)


# ---------------------------------------------------------------- amounts


def usdc_to_atomic(value: str) -> int:
    """Convert a USDC decimal string to atomic units (6 decimals). Raises ValueError."""
    try:
        amount = Decimal(str(value).strip())
    except (InvalidOperation, ValueError) as exc:
        raise ValueError("not a decimal amount") from exc
    if not amount.is_finite() or amount < 0:
        raise ValueError("amount must be a finite number of 0 or more")
    atomic = amount * (Decimal(10) ** USDC_DECIMALS)
    if atomic != atomic.to_integral_value():
        raise ValueError("amount has more than 6 decimals")
    return int(atomic)


def per_call_cap_atomic(env: Optional[dict] = None, ceiling: int = PER_CALL_CAP_ATOMIC) -> int:
    """Per-call cap in atomic units. The ceiling is the hard maximum.

    GROUNDED_SCREEN_MAX_PER_CALL_USDC can lower the cap, never raise it.
    /screen uses 3000 (0.003 USDC). /extract uses 5000 (0.005 USDC).
    Both routes share the daily cap.
    """
    env = os.environ if env is None else env
    raw = env.get(PER_CALL_ENV, "").strip()
    if not raw:
        return ceiling
    try:
        return min(ceiling, usdc_to_atomic(raw))
    except ValueError:
        if ceiling == PER_CALL_CAP_ATOMIC:
            log.warning("%s is not a valid USDC amount; using 0.003", PER_CALL_ENV)
        else:
            log.warning("%s is not a valid USDC amount; using %s atomic units", PER_CALL_ENV, ceiling)
        return ceiling


def daily_cap_atomic(env: Optional[dict] = None) -> int:
    env = os.environ if env is None else env
    raw = env.get(DAILY_CAP_ENV, "").strip() or DEFAULT_DAILY_CAP_USDC
    try:
        return usdc_to_atomic(raw)
    except ValueError:
        log.warning("%s is not a valid USDC amount; using the default %s", DAILY_CAP_ENV, DEFAULT_DAILY_CAP_USDC)
        return usdc_to_atomic(DEFAULT_DAILY_CAP_USDC)


# ---------------------------------------------------------------- spend ledger


def default_state_file(env: Optional[dict] = None) -> Path:
    env = os.environ if env is None else env
    explicit = env.get(STATE_ENV, "").strip()
    if explicit:
        return Path(explicit).expanduser()
    base = env.get("XDG_STATE_HOME", "").strip()
    root = Path(base).expanduser() if base else Path.home() / ".local" / "state"
    return root / "grounded-screen" / "spend.json"


class _FileLock:
    """Advisory lock on a sidecar file. A no-op where fcntl is unavailable."""

    def __init__(self, path: Path):
        self.path = path.with_suffix(path.suffix + ".lock")
        self._fh = None

    def __enter__(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._fh = open(self.path, "a+")
        try:
            import fcntl

            fcntl.flock(self._fh.fileno(), fcntl.LOCK_EX)
        except ImportError:  # pragma: no cover (Windows)
            pass
        return self

    def __exit__(self, *exc):
        try:
            import fcntl

            fcntl.flock(self._fh.fileno(), fcntl.LOCK_UN)
        except ImportError:  # pragma: no cover
            pass
        self._fh.close()
        return False


class ChainUnreadable(Exception):
    """The Base read did not return a usable authorization state."""


def _write_state(path: Path, data: dict) -> None:
    """Write the state file and force mode 600, whatever the umask is."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    payload = json.dumps(data, sort_keys=True).encode("utf-8")
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.fchmod(fd, 0o600)
        os.write(fd, payload)
    finally:
        os.close(fd)
    os.replace(tmp, path)
    os.chmod(path, 0o600)


def _set_aside(path: Path) -> None:
    """Rename a corrupt state file and leave an unknown marker in its place."""
    dest = path.with_name(path.name + ".aside")
    n = 0
    while dest.exists():
        n += 1
        dest = path.with_name(path.name + ".aside-%d" % n)
    try:
        os.replace(path, dest)
    except OSError:
        return
    try:
        _write_state(path, {"unknown": True})
    except OSError:
        return


def _read_state(path: Path) -> dict:
    """Load the state file. A corrupt file is set aside and becomes unknown.

    Unknown means a payment cannot be ruled out, so the caller must not sign.
    A missing file is empty, not corrupt.
    """
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError):
        _set_aside(path)
        return {"unknown": True}
    if not isinstance(data, dict):
        _set_aside(path)
        return {"unknown": True}
    return data


def _auth_state_data(authorizer: str, nonce: str) -> str:
    """ABI calldata for USDC authorizationState(authorizer, nonce)."""
    addr = authorizer.lower().removeprefix("0x")
    raw = nonce.lower().removeprefix("0x")
    if len(addr) != 40 or raw == "" or len(raw) > 64 or any(c not in "0123456789abcdef" for c in addr + raw):
        raise ChainUnreadable("fields")
    encoded = _AUTH_STATE_SELECTOR + bytes.fromhex(addr).rjust(32, b"\x00") + bytes.fromhex(raw.rjust(64, "0"))
    return "0x" + encoded.hex()


def decide_resign(
    chain_id: int,
    head: int,
    block_timestamp: int,
    confirmed_used: bool,
    pending_used: bool,
    valid_before: int,
    window_until: int,
) -> dict:
    """Resign only when the confirmed block and the pending block both say unused.

    The confirmed block is already chosen two confirmations back. Its timestamp
    has to be at least 60 seconds past validBefore. Used, unreadable inputs, or
    a timestamp inside that margin refuse a new signature. The local clock is
    not an input.
    """
    margin_at = int(valid_before) + CHAIN_MARGIN_S
    if chain_id != BASE_CHAIN_ID or head < CONFIRMATION_DEPTH:
        return {"action": "deny", "retry_at": margin_at}
    if confirmed_used:
        return {"action": "deny", "retry_at": int(window_until)}
    if int(block_timestamp) < margin_at:
        return {"action": "deny", "retry_at": margin_at}
    if pending_used:
        return {"action": "deny", "retry_at": margin_at}
    if not confirmed_used and not pending_used:
        return {"action": "resign", "retry_at": margin_at}
    return {"action": "deny", "retry_at": margin_at}


class BaseChain:
    """Read Base USDC authorizationState. Tests pass transport; callers do not."""

    def __init__(self, url: Optional[str] = None, transport: Optional[Callable] = None):
        self.url = (url or os.environ.get(RPC_ENV, "").strip() or DEFAULT_BASE_RPC)
        self.transport = transport

    def rpc(self, method: str, params: list):
        if self.transport is not None:
            return self.transport(method, params)
        body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}).encode("utf-8")
        req = urllib.request.Request(
            self.url,
            data=body,
            headers={"content-type": "application/json", "user-agent": USER_AGENT},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                data = json.loads(resp.read().decode("utf-8"))
        except (OSError, urllib.error.URLError, TimeoutError, ValueError):
            raise ChainUnreadable("rpc") from None
        if not isinstance(data, dict) or data.get("error") is not None or "result" not in data:
            raise ChainUnreadable("rpc")
        return data["result"]

    def _used(self, authorizer: str, nonce: str, block: str) -> bool:
        result = self.rpc("eth_call", [{"to": BASE_USDC, "data": _auth_state_data(authorizer, nonce)}, block])
        if not isinstance(result, str) or not result.startswith("0x"):
            raise ChainUnreadable("call")
        try:
            value = int(result, 16)
        except ValueError:
            raise ChainUnreadable("call") from None
        if value not in (0, 1):
            raise ChainUnreadable("state")
        return value == 1

    def evaluate(self, authorizer: str, nonce: str, valid_before: int, window_until: int) -> dict:
        """Return action resign or deny, and the unix time a retry is allowed."""
        margin_at = int(valid_before) + CHAIN_MARGIN_S
        try:
            chain = self.rpc("eth_chainId", [])
            chain_id = int(chain, 16)
            head = int(self.rpc("eth_blockNumber", []), 16)
            if chain_id != BASE_CHAIN_ID or head < CONFIRMATION_DEPTH:
                return {"action": "deny", "retry_at": margin_at}
            block_hex = hex(head - CONFIRMATION_DEPTH)
            block = self.rpc("eth_getBlockByNumber", [block_hex, False])
            if not isinstance(block, dict) or "timestamp" not in block:
                raise ChainUnreadable("block")
            timestamp = int(block["timestamp"], 16)
            confirmed = self._used(authorizer, nonce, block_hex)
            pending = self._used(authorizer, nonce, "pending")
        except Exception:
            return {"action": "deny", "retry_at": margin_at}
        return decide_resign(chain_id, head, timestamp, confirmed, pending, valid_before, window_until)


def _payment_facts(header: str) -> Optional[dict]:
    """Read authorizer, nonce, and validBefore from a signed payment header.

    Returns None when those fields cannot be read. The caller then resends
    the stored header instead of signing a new one.
    """
    try:
        from x402.http.utils import decode_payment_signature_header

        payload = decode_payment_signature_header(header)
    except Exception:
        return None
    inner = getattr(payload, "payload", None)
    if hasattr(inner, "to_dict"):
        inner = inner.to_dict()
    elif hasattr(inner, "model_dump"):
        inner = inner.model_dump(by_alias=True)
    if not isinstance(inner, dict):
        return None
    auth = inner.get("authorization") or {}
    if hasattr(auth, "model_dump"):
        auth = auth.model_dump(by_alias=True)
    if not isinstance(auth, dict):
        return None
    nonce = auth.get("nonce")
    authorizer = auth.get("from") or auth.get("from_address")
    raw = auth.get("validBefore", auth.get("valid_before"))
    try:
        valid_before = int(raw)
    except (TypeError, ValueError):
        return None
    if valid_before <= 0 or not isinstance(nonce, str) or not nonce:
        return None
    if not isinstance(authorizer, str) or not authorizer:
        return None
    return {"nonce": nonce, "authorizer": authorizer, "valid_before": valid_before}


class SpendLedger:
    """Per UTC day spend, in atomic units, kept in a JSON file."""

    def __init__(self, path: Path, clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc)):
        self.path = Path(path)
        self.clock = clock

    def _today(self) -> str:
        return self.clock().astimezone(timezone.utc).strftime("%Y-%m-%d")

    def _read(self) -> dict:
        return _read_state(self.path)

    def _write(self, data: dict) -> None:
        _write_state(self.path, data)

    def spent_today(self) -> int:
        with _FileLock(self.path):
            data = self._read()
            if data.get("unknown") is True:
                return 0
            return int(data.get(self._today(), 0) or 0)

    def reserve(self, amount: int, cap: int) -> bool:
        """Record amount for today if today's total stays within cap."""
        with _FileLock(self.path):
            data = self._read()
            if data.get("unknown") is True:
                return False
            day = self._today()
            spent = int(data.get(day, 0) or 0)
            if spent + amount > cap:
                return False
            # keep only the last 7 days, and any payment-identifier records
            payments = data.get(PAYMENTS_KEY)
            keep = sorted(k for k in data if k not in (day, PAYMENTS_KEY))[-6:]
            data = {k: data[k] for k in keep}
            if isinstance(payments, dict):
                data[PAYMENTS_KEY] = payments
            data[day] = spent + amount
            self._write(data)
            return True

    def release(self, amount: int) -> None:
        """Undo a reservation for a payment the server did not take."""
        with _FileLock(self.path):
            data = self._read()
            if data.get("unknown") is True:
                return
            day = self._today()
            data[day] = max(0, int(data.get(day, 0) or 0) - amount)
            self._write(data)


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def request_key(url: str, body: bytes) -> str:
    """sha256 of the URL plus the exact body bytes. The text is not kept."""
    return hashlib.sha256(url.encode("utf-8") + b"\n" + body).hexdigest()


class PaymentMemory:
    """One signed payment header per URL-plus-body key, for ten minutes.

    The state file holds the id, the header, the amount, and the expiry.
    It does not hold the request text or the private key. The lock covers
    the check and the write of a new id.
    """

    def __init__(self, path: Path, clock: Callable[[], datetime] = _utc_now):
        self.path = Path(path)
        self.clock = clock

    def _now(self) -> datetime:
        return self.clock()

    def _now_ts(self) -> float:
        return self._now().timestamp()

    def _day(self) -> str:
        return self._now().astimezone(timezone.utc).strftime("%Y-%m-%d")

    def _read(self) -> dict:
        return _read_state(self.path)

    def _write(self, data: dict) -> None:
        _write_state(self.path, data)

    def _payments(self, data: dict) -> dict:
        raw = data.get(PAYMENTS_KEY)
        return raw if isinstance(raw, dict) else {}

    def _drop_expired(self, data: dict, now: float) -> None:
        payments = self._payments(data)
        kept = {}
        for key, rec in payments.items():
            if isinstance(rec, dict) and float(rec.get("until") or 0) > now:
                kept[key] = rec
        data[PAYMENTS_KEY] = kept

    def obtain(self, key: str, amount: int, cap: int, wait_s: float) -> dict:
        """Return a stored header, or reserve the cap and a new id.

        kind is replay, sign, cap, or pending. pending means another process
        is signing and did not finish inside the wait. This process does not
        sign in that case.
        """
        deadline = time.monotonic() + max(0.0, wait_s)
        while True:
            with _FileLock(self.path):
                data = self._read()
                if data.get("unknown") is True:
                    return {"kind": "unknown"}
                now = self._now_ts()
                self._drop_expired(data, now)
                rec = self._payments(data).get(key)
                if isinstance(rec, dict) and rec.get("header"):
                    self._write(data)
                    return {
                        "kind": "replay",
                        "id": rec.get("id"),
                        "header": rec.get("header"),
                        "amount": int(rec.get("amount") or 0),
                        "until": int(float(rec.get("until") or 0)),
                        "released": bool(rec.get("released")),
                    }
                if isinstance(rec, dict):
                    self._write(data)
                else:
                    day = self._day()
                    spent = int(data.get(day) or 0)
                    if spent + amount > cap:
                        self._write(data)
                        return {"kind": "cap"}
                    from x402.extensions.payment_identifier import generate_payment_id

                    payment_id = generate_payment_id()
                    payments = self._payments(data)
                    payments[key] = {
                        "id": payment_id,
                        "until": now + PAYMENT_WINDOW_S,
                        "amount": amount,
                        "day": day,
                    }
                    data[PAYMENTS_KEY] = payments
                    data[day] = spent + amount
                    self._write(self._trim(data, day))
                    return {"kind": "sign", "id": payment_id, "amount": amount}
            if time.monotonic() >= deadline:
                return {"kind": "pending"}
            time.sleep(0.02)

    def _trim(self, data: dict, day: str) -> dict:
        payments = self._payments(data)
        keep = sorted(k for k in data if k not in (day, PAYMENTS_KEY))[-6:]
        kept = {k: data[k] for k in keep}
        kept[day] = data.get(day, 0)
        kept[PAYMENTS_KEY] = payments
        return kept

    def store_header(self, key: str, header: str) -> None:
        with _FileLock(self.path):
            data = self._read()
            if data.get("unknown") is True:
                return
            payments = self._payments(data)
            rec = payments.get(key)
            if not isinstance(rec, dict):
                return
            rec["header"] = header
            payments[key] = rec
            data[PAYMENTS_KEY] = payments
            self._write(data)

    def abort(self, key: str) -> None:
        """Drop an id that was never signed, and release its reservation."""
        with _FileLock(self.path):
            data = self._read()
            if data.get("unknown") is True:
                return
            payments = self._payments(data)
            rec = payments.pop(key, None)
            data[PAYMENTS_KEY] = payments
            if isinstance(rec, dict) and not rec.get("header"):
                day = rec.get("day")
                amount = int(rec.get("amount") or 0)
                if isinstance(day, str):
                    data[day] = max(0, int(data.get(day) or 0) - amount)
            self._write(data)

    def release(self, key: str) -> None:
        """Return the reservation once. The stored header stays for the window."""
        with _FileLock(self.path):
            data = self._read()
            if data.get("unknown") is True:
                return
            payments = self._payments(data)
            rec = payments.get(key)
            if not isinstance(rec, dict) or rec.get("released"):
                return
            day = rec.get("day")
            amount = int(rec.get("amount") or 0)
            if isinstance(day, str):
                data[day] = max(0, int(data.get(day) or 0) - amount)
            rec["released"] = True
            payments[key] = rec
            data[PAYMENTS_KEY] = payments
            self._write(data)

    def claim_resign(self, key: str, old_header: str, cap: int) -> dict:
        """Take the stored header off the record and issue one new payment id.

        The cap reservation stays when it is still held. A released reservation
        is taken again under this same lock. A second caller finds no header
        and waits, instead of signing too.
        """
        with _FileLock(self.path):
            data = self._read()
            if data.get("unknown") is True:
                return {"kind": "unknown"}
            payments = self._payments(data)
            rec = payments.get(key)
            if not isinstance(rec, dict):
                return {"kind": "pending"}
            header = rec.get("header")
            if header != old_header:
                if header:
                    return {
                        "kind": "replay",
                        "id": rec.get("id"),
                        "header": header,
                        "amount": int(rec.get("amount") or 0),
                        "until": int(float(rec.get("until") or 0)),
                        "released": bool(rec.get("released")),
                    }
                return {"kind": "pending"}
            amount = int(rec.get("amount") or 0)
            re_reserved = False
            day = rec.get("day") if isinstance(rec.get("day"), str) else self._day()
            if rec.get("released"):
                spent = int(data.get(day) or 0)
                if spent + amount > cap:
                    return {"kind": "cap"}
                data[day] = spent + amount
                rec["released"] = False
                rec["day"] = day
                re_reserved = True
            from x402.extensions.payment_identifier import generate_payment_id

            old_id = rec.get("id")
            payment_id = generate_payment_id()
            rec["id"] = payment_id
            rec.pop("header", None)
            payments[key] = rec
            data[PAYMENTS_KEY] = payments
            self._write(self._trim(data, day))
            return {
                "kind": "sign",
                "id": payment_id,
                "amount": amount,
                "old_id": old_id,
                "old_header": old_header,
                "re_reserved": re_reserved,
            }

    def abort_resign(self, key: str, claimed: dict) -> None:
        """Put the previous header back when the replacement signature failed."""
        with _FileLock(self.path):
            data = self._read()
            if data.get("unknown") is True:
                return
            payments = self._payments(data)
            rec = payments.get(key)
            if not isinstance(rec, dict):
                return
            if rec.get("header") or rec.get("id") != claimed.get("id"):
                return
            rec["id"] = claimed.get("old_id")
            rec["header"] = claimed.get("old_header")
            if claimed.get("re_reserved"):
                day = rec.get("day")
                amount = int(rec.get("amount") or 0)
                if isinstance(day, str):
                    data[day] = max(0, int(data.get(day) or 0) - amount)
                rec["released"] = True
            payments[key] = rec
            data[PAYMENTS_KEY] = payments
            self._write(data)


# ---------------------------------------------------------------- http


@dataclass
class HttpResponse:
    status: int
    headers: dict
    body: bytes

    def header(self, name: str) -> Optional[str]:
        for k, v in self.headers.items():
            if k.lower() == name.lower():
                return v
        return None


class TransportTimeout(Exception):
    pass


class TransportError(Exception):
    pass


def _explicitly_uncharged(resp: HttpResponse, settle: Optional[dict]) -> bool:
    """A 200 the server marked free, or a success receipt with no transfer."""
    header = resp.header("X-Json-Endpoint-Charged")
    if header is not None and header.strip().lower() == "no":
        return True
    if not settle or not settle.get("success"):
        return False
    transaction = str(settle.get("transaction") or "").strip()
    return transaction == "" and str(settle.get("amount")) == "0"


def _keeps_reservation(resp: HttpResponse, settle: Optional[dict]) -> bool:
    """Keep the daily-cap hold only when a transaction hash shows a charge."""
    if _explicitly_uncharged(resp, settle):
        return False
    if not settle or not settle.get("success"):
        return False
    return bool(str(settle.get("transaction") or "").strip())


def _stamp_transaction(result, settle: Optional[dict]):
    """Put the settled transaction on a result whose body could not be parsed."""
    transaction = str((settle or {}).get("transaction") or "").strip()
    if not transaction or getattr(result, "transaction", None):
        return result
    return replace(result, transaction=transaction, settled=True if (settle or {}).get("success") else result.settled)


def urllib_post(url: str, body: bytes, headers: dict, timeout: float) -> HttpResponse:
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return HttpResponse(r.status, dict(r.headers.items()), r.read())
    except urllib.error.HTTPError as e:
        try:
            data = e.read()
        except Exception:
            data = b""
        return HttpResponse(e.code, dict(e.headers.items()) if e.headers else {}, data)
    except TimeoutError as e:
        raise TransportTimeout("request timed out") from None
    except urllib.error.URLError as e:
        if isinstance(getattr(e, "reason", None), TimeoutError):
            raise TransportTimeout("request timed out") from None
        raise TransportError(f"network error: {type(getattr(e, 'reason', e)).__name__}") from None
    except OSError as e:
        raise TransportError(f"network error: {type(e).__name__}") from None


# ---------------------------------------------------------------- client


def _parse_spans(raw: object) -> Optional[tuple]:
    if not isinstance(raw, list):
        return None
    out = []
    for item in raw:
        if not isinstance(item, dict) or not isinstance(item.get("text"), str):
            return None
        start, end = item.get("start"), item.get("end")
        if start is not None and not isinstance(start, int):
            return None
        if end is not None and not isinstance(end, int):
            return None
        out.append(Span(item["text"], start, end, start is not None and end is not None))
    return tuple(out)


@dataclass
class ScreenClient:
    """Calls POST /screen and pays with x402.

    url, timeout and limits default to the environment. post is the HTTP
    function (url, body, headers, timeout) -> HttpResponse; tests replace it.
    """

    url: Optional[str] = None
    timeout: Optional[float] = None
    state_file: Optional[Path] = None
    post: Callable[..., HttpResponse] = field(default=urllib_post, repr=False)
    signer: Optional[object] = field(default=None, repr=False)
    clock: Callable[[], datetime] = field(default=_utc_now, repr=False)
    chain: Optional[object] = field(default=None, repr=False)

    def __repr__(self) -> str:  # never shows anything secret
        return f"ScreenClient(url={self._url()!r})"

    def _url(self) -> str:
        return self.url or os.environ.get(URL_ENV, "").strip() or DEFAULT_URL

    def _timeout(self) -> float:
        if self.timeout is not None:
            return float(self.timeout)
        try:
            return float(os.environ.get(TIMEOUT_ENV, "") or DEFAULT_TIMEOUT_S)
        except ValueError:
            return DEFAULT_TIMEOUT_S

    def _ledger(self) -> SpendLedger:
        return SpendLedger(Path(self.state_file) if self.state_file else default_state_file())

    def _call_ceiling(self) -> int:
        return PER_CALL_CAP_ATOMIC

    def _fail(self, reason: str, error: str, **extra):
        return unscreened(reason, error, **extra)

    def screen(self, text: str, source: Optional[str] = None) -> ScreenResult:
        """Screen one text of 1 to 20000 characters. Never raises."""
        t0 = time.monotonic()
        try:
            result = self._screen(text, source)
        except Exception as exc:  # last line of defence: never crash the caller
            log.warning("grounded-screen internal error: %s", type(exc).__name__)
            result = unscreened("internal_error", f"internal error: {type(exc).__name__}")
        if result.latency_s is None:
            object.__setattr__(result, "latency_s", round(time.monotonic() - t0, 3))
        return result

    # The body of screen(). Any exception it raises is turned into internal_error.
    def _screen(self, text: str, source: Optional[str]) -> ScreenResult:
        if not isinstance(text, str) or not text.strip():
            return unscreened("empty_text", "text is empty")
        if len(text) > MAX_TEXT:
            return unscreened("text_too_long", f"text is over {MAX_TEXT} characters; use screen_text to split it")
        payload = {"text": text}
        if source in SOURCES:
            payload["source"] = source
        body = json.dumps(payload).encode("utf-8")
        return self._paid(body, self._parse_ok)

    def _paid(self, body: bytes, parse_ok: Callable):
        """POST body, pay the 402, and parse a 200. Never raises out of screen()."""
        base_headers = {"Content-Type": "application/json", "User-Agent": USER_AGENT}
        account = None
        if self.signer is None:
            raw_key = os.environ.get(KEY_ENV, "").strip()
            if not raw_key:
                return self._fail("missing_key", f"{KEY_ENV} is not set")
            try:
                from eth_account import Account

                account = Account.from_key(raw_key)
            except Exception:
                return self._fail("bad_key", f"{KEY_ENV} is not a valid private key")
            finally:
                raw_key = None  # drop the local reference

        url, timeout = self._url(), self._timeout()

        # 1. unpaid request for the 402 challenge
        try:
            first = self.post(url, body, base_headers, timeout)
        except TransportTimeout:
            return self._fail("timeout", f"no response within {timeout:g} s")
        except TransportError as exc:
            return self._fail("network_error", str(exc))
        if first.status == 200:
            return parse_ok(first, paid=0)
        if first.status != 402:
            return self._status_failure(first)

        required = self._decode_required(first)
        if required is None:
            return self._fail("malformed_response", "402 without a readable payment requirement", status_code=402)

        offer, why = self._choose_offer(required)
        if offer is None:
            return why
        amount = int(offer.amount)

        memory = PaymentMemory(self._ledger().path, self.clock)
        key = request_key(url, body)
        cap = daily_cap_atomic()
        decision = memory.obtain(key, amount, cap, self._timeout())
        if decision["kind"] == "cap":
            return self._fail(
                "daily_cap",
                f"daily cap of {cap / 10**USDC_DECIMALS:.6f} USDC would be passed; not paying",
            )
        if decision["kind"] == "pending":
            return self._fail("timeout", "a payment for this request is already being signed")
        if decision["kind"] == "unknown":
            return self._fail("chain_state", "state file is unreadable; not paying")
        if decision["kind"] == "replay":
            return self._replay(
                url, body, base_headers, timeout, amount, parse_ok, memory, key,
                decision, required, offer, account, cap,
            )

        # 2. sign once, keep the header, then send. A repeat resends it.
        required.accepts = [offer]
        try:
            signed = self._sign_payment(required, account, decision["id"])
        except Exception as exc:
            memory.abort(key)
            return self._fail("payment_error", f"could not sign the payment: {type(exc).__name__}")
        memory.store_header(key, signed)
        return self._post_paid(
            url, body, base_headers, signed, timeout, amount, parse_ok, memory, key, True,
        )

    def _replay(self, url, body, base_headers, timeout, amount, parse_ok, memory, key, decision, required, offer, account, cap):
        """Resend a stored header, or sign one replacement when the chain allows it.

        The local clock only decides whether to read the chain. A header whose
        validBefore is still ahead is resent with no chain read. At or past
        validBefore, a new signature is created only when the chain says the
        authorization is unused in a block two confirmations deep, that block's
        timestamp is at least 60 seconds past validBefore, and the pending
        block is unused too.
        """
        header = decision["header"]
        facts = _payment_facts(header)
        if facts is None or memory._now_ts() < facts["valid_before"]:
            return self._post_paid(
                url, body, base_headers, header, timeout,
                int(decision.get("amount") or amount), parse_ok, memory, key, False,
            )
        chain = self.chain if self.chain is not None else BaseChain()
        try:
            verdict = chain.evaluate(
                facts["authorizer"], facts["nonce"], facts["valid_before"], int(decision.get("until") or 0)
            )
        except Exception:
            verdict = {"action": "deny", "retry_at": facts["valid_before"] + CHAIN_MARGIN_S}
        if not isinstance(verdict, dict) or verdict.get("action") != "resign":
            retry_at = verdict.get("retry_at") if isinstance(verdict, dict) else None
            try:
                retry_at = int(retry_at)
            except (TypeError, ValueError):
                retry_at = facts["valid_before"] + CHAIN_MARGIN_S
            return self._fail(
                "chain_state",
                "not signing again inside the window; retry at %d" % retry_at,
            )
        claimed = memory.claim_resign(key, header, cap)
        kind = claimed.get("kind")
        if kind == "cap":
            return self._fail(
                "daily_cap",
                f"daily cap of {cap / 10**USDC_DECIMALS:.6f} USDC would be passed; not paying",
            )
        if kind == "unknown":
            return self._fail("chain_state", "state file is unreadable; not paying")
        if kind == "replay":
            return self._post_paid(
                url, body, base_headers, claimed["header"], timeout,
                int(claimed.get("amount") or amount), parse_ok, memory, key, False,
            )
        if kind != "sign":
            return self._fail("timeout", "a payment for this request is already being signed")
        required.accepts = [offer]
        try:
            signed = self._sign_payment(required, account, claimed["id"])
        except Exception as exc:
            memory.abort_resign(key, claimed)
            return self._fail("payment_error", f"could not sign the payment: {type(exc).__name__}")
        memory.store_header(key, signed)
        return self._post_paid(
            url, body, base_headers, signed, timeout,
            int(claimed.get("amount") or amount), parse_ok, memory, key,
            bool(claimed.get("re_reserved")),
        )

    def _plain_extensions(self, required) -> dict:
        raw = getattr(required, "extensions", None) or {}
        if hasattr(raw, "model_dump"):
            raw = raw.model_dump(by_alias=True)
        out = {}
        for name, value in dict(raw).items():
            if hasattr(value, "model_dump"):
                out[name] = value.model_dump(by_alias=True)
            else:
                out[name] = value
        return out

    def _sign_payment(self, required, account, payment_id: str) -> str:
        from x402 import x402ClientSync
        from x402.extensions.payment_identifier import append_payment_identifier_to_extensions
        from x402.http.utils import encode_payment_signature_header
        from x402.mechanisms.evm.exact import register_exact_evm_client
        from x402.mechanisms.evm.signers import EthAccountSigner

        extensions = self._plain_extensions(required)
        append_payment_identifier_to_extensions(extensions, id=payment_id)
        client = x402ClientSync()
        if self.signer is not None:
            from eth_account.signers.base import BaseAccount

            evm_signer = EthAccountSigner(self.signer) if isinstance(self.signer, BaseAccount) else self.signer
        else:
            evm_signer = EthAccountSigner(account)
        register_exact_evm_client(client, evm_signer, networks=BASE_NETWORK)
        if extensions:
            payload = client.create_payment_payload(required, extensions=extensions)
        else:
            payload = client.create_payment_payload(required)
        return encode_payment_signature_header(payload)

    def _post_paid(self, url, body, base_headers, signed, timeout, amount, parse_ok, memory, key, reserved):
        headers = dict(base_headers)
        headers[PAYMENT_SIGNATURE_HEADER] = signed
        try:
            paid = self.post(url, body, headers, timeout)
        except TransportTimeout:
            # The outcome is unknown. Keep the reservation and do not sign again.
            return self._fail("timeout", f"no response to the paid request within {timeout:g} s")
        except TransportError as exc:
            return self._fail("network_error", str(exc))

        settle = self._decode_settle(paid)
        self._log_receipt(url, paid, settle, amount)
        if paid.status != 200:
            if reserved and not (settle and settle.get("success")):
                memory.release(key)
            if paid.status == 402:
                return self._fail("payment_rejected", "the service refused the payment", status_code=402)
            return self._status_failure(paid)
        keeps = _keeps_reservation(paid, settle)
        result = parse_ok(paid, paid=amount if keeps else 0, settle=settle)
        if reserved and not keeps:
            memory.release(key)
            return result
        return _stamp_transaction(result, settle)

    # ---------------------------------------------------------------- helpers

    def _log_receipt(self, url: str, resp: HttpResponse, settle: Optional[dict], amount: int) -> None:
        path = os.environ.get(RECEIPT_LOG_ENV, "").strip()
        if not path:
            return
        verdict = None
        try:
            body = json.loads(resp.body)
            verdict = body.get("verdict") if isinstance(body, dict) else None
        except ValueError:
            pass
        line = {
            "time_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "url": url,
            "http_status": resp.status,
            "settled": (settle or {}).get("success"),
            "transaction": (settle or {}).get("transaction"),
            "network": (settle or {}).get("network"),
            "offer_atomic": amount,
            "verdict": verdict,
        }
        try:
            p = Path(path).expanduser()
            p.parent.mkdir(parents=True, exist_ok=True)
            with open(p, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(line, sort_keys=True) + "\n")
        except OSError:
            log.warning("grounded-screen could not write the receipt log")

    def _status_failure(self, resp: HttpResponse):
        if resp.status >= 500:
            return self._fail("server_error", f"service returned HTTP {resp.status}", status_code=resp.status)
        return self._fail("unexpected_status", f"service returned HTTP {resp.status}", status_code=resp.status)

    def _decode_required(self, resp: HttpResponse):
        try:
            from x402.http.utils import decode_payment_required_header
            from x402 import PaymentRequired

            header = resp.header(PAYMENT_REQUIRED_HEADER)
            if header:
                return decode_payment_required_header(header)
            data = json.loads(resp.body or b"{}")
            if isinstance(data, dict) and data.get("accepts"):
                return PaymentRequired.model_validate(data)
        except Exception:
            return None
        return None

    def _choose_offer(self, required):
        expected_pay_to = (os.environ.get(PAY_TO_ENV, "").strip() or DEFAULT_PAY_TO).lower()
        cap = per_call_cap_atomic(ceiling=self._call_ceiling())
        def _valid_usdc_extra(offer) -> bool:
            extra = getattr(offer, "extra", None)
            if not isinstance(extra, dict):
                return False
            if extra.get("name") != "USD Coin" or str(extra.get("version")) != "2":
                return False
            if str(extra.get("assetTransferMethod") or "").strip().lower() == "permit2":
                return False
            if extra.get("permit2"):
                return False
            return True

        matching = [
            a
            for a in (getattr(required, "accepts", None) or [])
            if getattr(a, "scheme", None) == "exact"
            and str(getattr(a, "network", "")) == BASE_NETWORK
            and str(getattr(a, "asset", "")).lower() == BASE_USDC.lower()
            and _valid_usdc_extra(a)
        ]
        if not matching:
            return None, self._fail("offer_mismatch", "402 has no exact Base USDC offer", status_code=402)
        priced = []
        for a in matching:
            try:
                priced.append((int(str(a.amount)), a))
            except (TypeError, ValueError):
                continue
        affordable = [(amt, a) for amt, a in priced if 0 < amt <= cap]
        if not affordable:
            asked = min((amt for amt, _ in priced), default=None)
            return None, self._fail(
                "per_call_cap",
                f"offer asks {asked} atomic units, over the per call cap of {cap}; not paying",
                status_code=402,
            )
        amt, offer = min(affordable, key=lambda p: p[0])
        if str(getattr(offer, "pay_to", "")).lower() != expected_pay_to:
            return None, self._fail("offer_mismatch", "402 pay-to address is not the expected one", status_code=402)
        return offer, None

    def _decode_settle(self, resp: HttpResponse) -> Optional[dict]:
        header = resp.header(PAYMENT_RESPONSE_HEADER)
        if not header:
            return None
        try:
            from x402.http.utils import decode_payment_response_header

            st = decode_payment_response_header(header)
            return {
                "success": bool(st.success),
                "transaction": st.transaction or "",
                "network": str(st.network),
                "amount": None if st.amount is None else str(st.amount),
            }
        except Exception:
            return None

    def _parse_ok(self, resp: HttpResponse, paid: int, settle: Optional[dict] = None) -> ScreenResult:
        try:
            data = json.loads(resp.body)
        except ValueError:
            data = None
        if not isinstance(data, dict):
            return unscreened("malformed_response", "200 body is not a JSON object", status_code=resp.status, paid_atomic=paid)
        verdict = data.get("verdict")
        spans = _parse_spans(data.get("spans"))
        grounded = data.get("grounded")
        if verdict not in ("injection", "clean") or spans is None or not isinstance(grounded, dict):
            return unscreened("malformed_response", "200 body is not a screen result", status_code=resp.status, paid_atomic=paid)
        flags = grounded.get("spans")
        if isinstance(flags, list) and len(flags) == len(spans):
            spans = tuple(Span(s.text, s.start, s.end, bool(f)) for s, f in zip(spans, flags))
        return ScreenResult(
            screened=True,
            verdict=verdict,
            spans=spans,
            reason=verdict,
            error=None,
            status_code=resp.status,
            paid_atomic=paid,
            transaction=(settle or {}).get("transaction"),
            settled=(settle or {}).get("success") if settle else None,
            grounded=grounded.get("verdict") is True,
        )


def _passed_warnings(data: dict, asked: bool):
    """Pass the service warnings through. A missing field is not an empty list."""
    if not asked:
        return _OMIT_WARNINGS
    if "warnings" not in data:
        return CHECK_NOT_RUN
    value = data["warnings"]
    if isinstance(value, list):
        return list(value)
    return value


class ExtractClient(ScreenClient):
    """Calls POST /extract and pays with x402.

    Same key, same daily cap, and the same failure rule as ScreenClient.
    The per-call ceiling is 0.005 USDC. extract() returns the object and the
    grounded map as the endpoint returned them. It never raises.
    """

    def __repr__(self) -> str:
        return f"ExtractClient(url={self._url()!r})"

    def _url(self) -> str:
        return self.url or os.environ.get(EXTRACT_URL_ENV, "").strip() or DEFAULT_EXTRACT_URL

    def _call_ceiling(self) -> int:
        return EXTRACT_PER_CALL_CAP_ATOMIC

    def _fail(self, reason: str, error: str, **extra):
        return unextracted(reason, error, **extra)

    def screen(self, text: str, source: Optional[str] = None) -> ScreenResult:
        return unscreened("internal_error", "ExtractClient screens nothing; call extract()")

    def extract(self, text: str, schema: object, warn: bool = False) -> ExtractResult:
        """Extract one text against a flat JSON schema. Never raises.

        Set warn to true to check the page for instructions aimed at the extractor.
        The reply then adds warnings: the suspect text, its place, and the fields
        near it. An empty list means nothing was found, not that the page is safe.
        The price does not change.
        """
        t0 = time.monotonic()
        try:
            result = self._extract(text, schema, warn is True)
        except Exception as exc:
            log.warning("grounded-screen internal error: %s", type(exc).__name__)
            result = unextracted("internal_error", f"internal error: {type(exc).__name__}")
        if result.latency_s is None:
            object.__setattr__(result, "latency_s", round(time.monotonic() - t0, 3))
        return result

    def _extract(self, text: str, schema: object, asked: bool = False) -> ExtractResult:
        if not isinstance(text, str) or not text.strip():
            return unextracted("empty_text", "text is empty")
        if len(text) > MAX_EXTRACT_TEXT:
            return unextracted("text_too_long", f"text is over {MAX_EXTRACT_TEXT} characters")
        if not isinstance(schema, dict):
            return unextracted("bad_schema", "schema must be a JSON object")
        payload = {"text": text, "schema": schema}
        if asked:
            payload["warn"] = True
        body = json.dumps(payload).encode("utf-8")

        def parse(resp: HttpResponse, paid: int, settle: Optional[dict] = None) -> ExtractResult:
            return self._parse_extract(resp, paid, settle, asked=asked)

        return self._paid(body, parse)

    def _parse_extract(self, resp: HttpResponse, paid: int, settle: Optional[dict] = None, *, asked: bool = False) -> ExtractResult:
        try:
            data = json.loads(resp.body)
        except ValueError:
            data = None
        if not isinstance(data, dict):
            return unextracted("malformed_response", "200 body is not a JSON object", status_code=resp.status, paid_atomic=paid)
        obj = data.get("object")
        grounded = data.get("grounded")
        if not isinstance(obj, dict) or not isinstance(grounded, dict):
            return unextracted(
                "malformed_response",
                "200 body is not an extract result",
                status_code=resp.status,
                paid_atomic=paid,
            )
        if any(not isinstance(v, bool) for v in grounded.values()):
            return unextracted(
                "malformed_response",
                "grounded map values must be booleans",
                status_code=resp.status,
                paid_atomic=paid,
            )
        return ExtractResult(
            extracted=True,
            object_=obj,
            grounded=grounded,
            reason="extracted",
            error=None,
            status_code=resp.status,
            paid_atomic=paid,
            transaction=(settle or {}).get("transaction"),
            settled=(settle or {}).get("success") if settle else None,
            warnings=_passed_warnings(data, asked),
        )


# ---------------------------------------------------------------- long text


def _shift_span(span: Span, offset: int) -> Span:
    return Span(
        span.text,
        None if span.start is None else span.start + offset,
        None if span.end is None else span.end + offset,
        span.grounded,
    )


def merge_spans(spans: list) -> tuple:
    """Drop duplicate ranges and spans contained in another, then cap at 8.

    A duplicate is the same start and end. grounded stays true if either copy
    is grounded. A span contained in a different span (its start and end lie
    inside the other) is dropped. Partial overlaps stay. Located spans are
    sorted by start, then end, then text. The cap keeps the first 8 after that
    sort. Spans missing an offset are appended after the located spans and
    share the same cap.
    """
    located = []
    missing = []
    for span in spans:
        if span.start is None or span.end is None:
            missing.append(span)
        else:
            located.append(span)
    unique = {}
    for span in located:
        key = (span.start, span.end)
        prev = unique.get(key)
        if prev is None:
            unique[key] = span
        elif span.grounded and not prev.grounded:
            unique[key] = Span(prev.text, prev.start, prev.end, True)
    merged = list(unique.values())
    kept = []
    for span in merged:
        contained = False
        for other in merged:
            if other.start == span.start and other.end == span.end:
                continue
            if span.start >= other.start and span.end <= other.end:
                contained = True
                break
        if not contained:
            kept.append(span)
    kept.sort(key=lambda span: (span.start, span.end, span.text))
    out = list(kept[:MAX_SPANS])
    room = MAX_SPANS - len(out)
    if room > 0:
        out.extend(missing[:room])
    return tuple(out)


def _same_spans(result: ScreenResult, spans: tuple) -> ScreenResult:
    """Keep a one-window result unchanged when the merge does not alter spans."""
    if tuple(spans) == tuple(result.spans):
        return result
    return ScreenResult(
        screened=result.screened,
        verdict=result.verdict,
        spans=tuple(spans),
        reason=result.reason,
        error=result.error,
        status_code=result.status_code,
        paid_atomic=result.paid_atomic,
        transaction=result.transaction,
        settled=result.settled,
        latency_s=result.latency_s,
        grounded=result.grounded,
    )


def split_text(text: str, size: int = MAX_TEXT, overlap: int = WINDOW_OVERLAP) -> list:
    """Split text into windows of at most size characters.

    Each window after the first starts `overlap` characters before the
    previous window ended, so the windows share that many characters. When a
    window is not the tail of the text, a newline inside its last `overlap`
    characters ends it (the newline is included). A window that already
    reaches the end of the text is not cut again. The next start always moves
    forward. The first window starts at 0.
    """
    if size < 1:
        raise ValueError("size must be positive")
    if size == 1:
        overlap = 0
    else:
        overlap = max(0, min(int(overlap), size - 1))
    pieces = []
    pos = 0
    n = len(text)
    while pos < n:
        end = min(n, pos + size)
        if end < n and overlap > 0:
            cut = text.rfind("\n", max(pos, end - overlap), end)
            if cut > pos:
                end = cut + 1
        pieces.append((pos, text[pos:end]))
        if end >= n:
            break
        nxt = end - overlap
        if nxt <= pos:
            nxt = end
        pos = nxt
    return pieces


def _window_ok(result: ScreenResult) -> bool:
    """A window counts only when it is a 200 clean or injection screen."""
    if result.reason == "text_too_long":
        return False
    if result.status_code not in (None, 200):
        return False
    return bool(result.injection or result.clean)


def _settled_text(settled: Optional[bool]) -> str:
    if settled is True:
        return "true"
    if settled is False:
        return "false"
    return "null"


def _partial_error(failed_starts: list, paid: int, settled: Optional[bool], window_txs: list) -> str:
    starts = ",".join(str(start) for start in failed_starts)
    windows = ",".join(f"{start}:{tx or ''}" for start, tx in window_txs)
    return (
        f"partial_screen failed_starts={starts} paid_atomic={paid} "
        f"settled={_settled_text(settled)} windows={windows}"
    )


def _success_aggregate(attempted: list, spans: list, hit: bool, paid: int, txs: list) -> ScreenResult:
    """Every attempted window succeeded and nothing was left uncalled.

    A single window returns that call. Several windows use the same aggregate
    as before this failure rule: screened, settled left unset, transactions
    joined with commas.
    """
    one = attempted[0][1]
    if hit:
        merged = merge_spans(spans)
        if len(attempted) == 1:
            return _same_spans(one, merged)
        return ScreenResult(
            True, "injection", merged, "injection", None, 200, paid, ",".join(txs) or None, None, None, True
        )
    if len(attempted) == 1:
        return one
    return ScreenResult(True, "clean", (), "clean", None, 200, paid, ",".join(txs) or None, None, None, True)


def _partial_aggregate(pieces: list, attempted: list, skipped: list, spans: list, hit: bool, paid: int, txs: list) -> ScreenResult:
    """A failed or uncalled window. Never a full clean or injection screen."""
    merged = merge_spans(spans) if hit else ()
    verdict = "injection" if hit else None
    failed_starts = [offset for offset, result in attempted if not _window_ok(result)] + list(skipped)
    by_offset = dict(attempted)
    window_txs = []
    for offset, _piece in pieces:
        result = by_offset.get(offset)
        window_txs.append((offset, result.transaction if result and result.transaction else ""))
    paid_rows = [result for _offset, result in attempted if result.paid_atomic > 0]
    if not paid_rows:
        settled = None
    elif all(result.settled is True for result in paid_rows):
        settled = True
    else:
        settled = False
    status = None
    for _offset, result in attempted:
        if not _window_ok(result):
            status = result.status_code
            break
    grounded = True if verdict == "injection" and merged else None
    return ScreenResult(
        screened=False,
        verdict=verdict,
        spans=merged,
        reason="partial_screen",
        error=_partial_error(failed_starts, paid, settled, window_txs),
        status_code=status,
        paid_atomic=paid,
        transaction=",".join(txs) or None,
        settled=settled,
        latency_s=None,
        grounded=grounded,
    )


def screen_text(
    text: str,
    source: Optional[str] = None,
    max_chunks: int = DEFAULT_MAX_CHUNKS,
    client: Optional[ScreenClient] = None,
) -> ScreenResult:
    """Screen text of any length in windows of up to 20000 characters.

    Windows overlap by 2000 characters. At most max_chunks windows are
    screened, and each window is one paid call. Offsets are shifted by the
    window start. Duplicate and contained spans are merged, the rest are
    sorted by start, and at most 8 spans are returned. When the text needs
    more windows than max_chunks, the result is text_too_long and no window
    is called. When every attempted window succeeds, the result is injection
    if any window is, and clean only if every window was clean. The first
    non-200 or unscreened window stops the loop, so no later window is paid.
    That result is partial_screen when more than one window was attempted:
    screened is false, an injection already found is kept, and a clean window
    is not reported as clean. settled is true only when every window that
    paid has settled. One window and no failure returns that call's result.
    Never raises.
    """
    client = client or ScreenClient()
    try:
        limit = max(1, int(max_chunks))
        pieces = [(offset, piece) for offset, piece in split_text(text or "") if piece.strip()]
        if not pieces:
            return unscreened("empty_text", "text is empty")
        if len(pieces) > limit:
            return unscreened(
                "text_too_long",
                f"text needs {len(pieces)} windows, over the maximum of {limit}",
                paid_atomic=0,
            )
        spans = []
        paid = 0
        txs = []
        attempted = []
        skipped = []
        hit = False
        for offset, piece in pieces:
            result = client.screen(piece, source)
            attempted.append((offset, result))
            paid += result.paid_atomic
            if result.transaction:
                txs.append(result.transaction)
            if _window_ok(result) and result.injection:
                hit = True
                for span in result.spans:
                    spans.append(_shift_span(span, offset))
            if not _window_ok(result):
                break
        failed = [offset for offset, result in attempted if not _window_ok(result)]
        if not failed and not skipped:
            return _success_aggregate(attempted, spans, hit, paid, txs)
        if len(attempted) == 1 and not skipped:
            return attempted[0][1]
        return _partial_aggregate(pieces, attempted, skipped, spans, hit, paid, txs)
    except Exception as exc:
        log.warning("grounded-screen internal error: %s", type(exc).__name__)
        return unscreened("internal_error", f"internal error: {type(exc).__name__}")
