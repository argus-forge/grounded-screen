"""Chain-state resign rule. Offline: mock server and mock chain. No network."""
import json
import os
from datetime import datetime, timezone

from grounded_screen import ScreenClient
from grounded_screen.client import (
    BASE_CHAIN_ID,
    BASE_USDC,
    CHAIN_MARGIN_S,
    CONFIRMATION_DEPTH,
    BaseChain,
    _payment_facts,
    decide_resign,
    urllib_post,
)
from test_client import spend

from test_payment_dedupe import OTHER, TEXT

HEAD = 100
CONFIRMED = hex(HEAD - CONFIRMATION_DEPTH)


def _record(env):
    data = json.loads(env["state"].read_text(encoding="utf-8"))
    return next(iter(data["payments"].values()))


def _chain(holder, calls, *, confirmed=0, pending=0, fail=False, chain_id=None, head=HEAD):
    def transport(method, params):
        calls.append((method, params))
        if fail:
            raise OSError("rpc down")
        if method == "eth_chainId":
            return chain_id or hex(BASE_CHAIN_ID)
        if method == "eth_blockNumber":
            return hex(head)
        if method == "eth_getBlockByNumber":
            stamp = int(holder["valid_before"]) + int(holder.get("offset", CHAIN_MARGIN_S))
            return {"timestamp": hex(stamp)}
        if method == "eth_call":
            call = params[0]
            if str(call.get("to", "")).lower() != BASE_USDC.lower():
                raise RuntimeError("call target")
            if not str(call.get("data", "")).startswith("0xe94a0102"):
                raise RuntimeError("selector")
            value = pending if params[1] == "pending" else confirmed
            return hex(value)
        raise RuntimeError("method")

    return BaseChain(transport=transport)


def _client(env, mock_server, clock, chain, signed, stop_before_server=0):
    def post(url, body, headers, timeout):
        sig = None
        for name, value in headers.items():
            if name.lower() == "payment-signature":
                sig = value
        if sig is None:
            return urllib_post(url, body, headers, timeout)
        signed.append(sig)
        if stop_before_server and len(signed) <= stop_before_server:
            from grounded_screen.client import TransportTimeout

            raise TransportTimeout("t")
        return urllib_post(url, body, headers, timeout)

    return ScreenClient(post=post, clock=clock, chain=chain)


def test_decide_resign_matrix():
    window = 5_000
    valid = 1_000
    ok = dict(
        chain_id=BASE_CHAIN_ID,
        head=HEAD,
        block_timestamp=valid + CHAIN_MARGIN_S,
        confirmed_used=False,
        pending_used=False,
        valid_before=valid,
        window_until=window,
    )
    assert decide_resign(**ok)["action"] == "resign"
    early = dict(ok, block_timestamp=valid + CHAIN_MARGIN_S - 1)
    denied = decide_resign(**early)
    assert denied["action"] == "deny" and denied["retry_at"] == valid + CHAIN_MARGIN_S
    used = decide_resign(**dict(ok, confirmed_used=True))
    assert used["action"] == "deny" and used["retry_at"] == window
    pending = decide_resign(**dict(ok, pending_used=True))
    assert pending["action"] == "deny" and pending["retry_at"] == valid + CHAIN_MARGIN_S
    wrong = decide_resign(**dict(ok, chain_id=1))
    assert wrong["action"] == "deny"
    shallow = decide_resign(**dict(ok, head=CONFIRMATION_DEPTH - 1))
    assert shallow["action"] == "deny"


def test_replay_before_valid_before_does_not_read_the_chain(env, mock_server):
    calls = []

    def transport(method, params):
        calls.append(method)
        raise OSError("rpc down")

    current = {"at": datetime.now(timezone.utc)}
    client = ScreenClient(clock=lambda: current["at"], chain=BaseChain(transport=transport))
    assert client.screen(TEXT).screened
    assert client.screen(TEXT).screened
    assert calls == []
    assert sum(spend(env).values()) == 3000


def test_expired_unused_signs_once_more_and_charges_once(env, mock_server):
    current = {"at": datetime.now(timezone.utc)}
    signed = []
    calls = []
    holder = {"offset": CHAIN_MARGIN_S}
    client = _client(env, mock_server, lambda: current["at"], _chain(holder, calls), signed, stop_before_server=1)
    first = client.screen(TEXT)
    assert first.reason == "timeout" and first.screened is False
    facts = _payment_facts(_record(env)["header"])
    holder["valid_before"] = facts["valid_before"]
    current["at"] = datetime.fromtimestamp(facts["valid_before"] + 1, tz=timezone.utc)
    second = client.screen(TEXT)
    assert second.screened is True
    assert second.verdict == "clean"
    assert len(signed) == 2 and len(set(signed)) == 2
    assert len(mock_server.payments) == 1
    assert sum(spend(env).values()) == 3000
    blocks = [params[0] for method, params in calls if method == "eth_getBlockByNumber"]
    pending = [params[1] for method, params in calls if method == "eth_call"]
    assert blocks == [CONFIRMED]
    assert "pending" in pending
    assert CONFIRMED in pending


def test_expired_used_does_not_sign(env, mock_server):
    current = {"at": datetime.now(timezone.utc)}
    signed = []
    calls = []
    holder = {"offset": CHAIN_MARGIN_S}
    client = _client(env, mock_server, lambda: current["at"], _chain(holder, calls, confirmed=1), signed)
    assert client.screen(TEXT).screened
    facts = _payment_facts(_record(env)["header"])
    until = int(float(_record(env)["until"]))
    holder["valid_before"] = facts["valid_before"]
    current["at"] = datetime.fromtimestamp(facts["valid_before"] + 1, tz=timezone.utc)
    before = len(signed)
    again = client.screen(TEXT)
    assert again.screened is False
    assert again.reason == "chain_state"
    assert again.error == "not signing again inside the window; retry at %d" % until
    assert len(signed) == before
    assert len(mock_server.payments) == 1
    assert sum(spend(env).values()) == 3000


def test_unreadable_chain_names_the_retry_time(env, mock_server):
    current = {"at": datetime.now(timezone.utc)}
    signed = []
    calls = []
    holder = {}
    client = _client(env, mock_server, lambda: current["at"], _chain(holder, calls, fail=True), signed, stop_before_server=1)
    assert client.screen(TEXT).reason == "timeout"
    facts = _payment_facts(_record(env)["header"])
    holder["valid_before"] = facts["valid_before"]
    current["at"] = datetime.fromtimestamp(facts["valid_before"] + 1, tz=timezone.utc)
    again = client.screen(TEXT)
    assert again.screened is False
    assert again.reason == "chain_state"
    assert again.error == "not signing again inside the window; retry at %d" % (facts["valid_before"] + CHAIN_MARGIN_S)
    assert len(signed) == 1
    assert len(mock_server.payments) == 0
    assert sum(spend(env).values()) == 3000


def test_state_file_mode_and_corrupt_file(env, mock_server):
    client = ScreenClient()
    assert client.screen(TEXT).screened
    assert env["state"].stat().st_mode & 0o777 == 0o600
    assert len(mock_server.payments) == 1
    env["state"].write_bytes(b"{")
    os.chmod(env["state"], 0o644)
    again = client.screen(TEXT)
    other = client.screen(OTHER)
    assert again.screened is False and other.screened is False
    assert again.reason == "chain_state" and other.reason == "chain_state"
    assert len(mock_server.payments) == 1
    data = json.loads(env["state"].read_text(encoding="utf-8"))
    assert data == {"unknown": True}
    assert env["state"].stat().st_mode & 0o777 == 0o600
    asides = list(env["state"].parent.glob(env["state"].name + ".aside*"))
    assert len(asides) == 1
    assert asides[0].read_bytes() == b"{"


def test_pending_nonce_does_not_sign(env, mock_server):
    current = {"at": datetime.now(timezone.utc)}
    signed = []
    calls = []
    holder = {"offset": CHAIN_MARGIN_S}
    client = _client(env, mock_server, lambda: current["at"], _chain(holder, calls, confirmed=0, pending=1), signed, stop_before_server=1)
    assert client.screen(TEXT).reason == "timeout"
    facts = _payment_facts(_record(env)["header"])
    holder["valid_before"] = facts["valid_before"]
    current["at"] = datetime.fromtimestamp(facts["valid_before"] + 1, tz=timezone.utc)
    again = client.screen(TEXT)
    assert again.screened is False
    assert again.reason == "chain_state"
    assert again.error == "not signing again inside the window; retry at %d" % (facts["valid_before"] + CHAIN_MARGIN_S)
    assert len(signed) == 1
    assert len(mock_server.payments) == 0
    methods = [method for method, _params in calls]
    assert methods.count("eth_getBlockByNumber") == 1
    assert [params[0] for method, params in calls if method == "eth_getBlockByNumber"] == [CONFIRMED]
    assert [params[1] for method, params in calls if method == "eth_call"] == [CONFIRMED, "pending"]


def test_inside_the_margin_does_not_sign(env, mock_server):
    current = {"at": datetime.now(timezone.utc)}
    signed = []
    calls = []
    holder = {"offset": CHAIN_MARGIN_S - 1}
    client = _client(env, mock_server, lambda: current["at"], _chain(holder, calls), signed, stop_before_server=1)
    assert client.screen(TEXT).reason == "timeout"
    facts = _payment_facts(_record(env)["header"])
    holder["valid_before"] = facts["valid_before"]
    current["at"] = datetime.fromtimestamp(facts["valid_before"] + 1, tz=timezone.utc)
    again = client.screen(TEXT)
    assert again.reason == "chain_state"
    assert again.error == "not signing again inside the window; retry at %d" % (facts["valid_before"] + CHAIN_MARGIN_S)
    assert len(signed) == 1


def test_wrong_chain_id_does_not_sign(env, mock_server):
    current = {"at": datetime.now(timezone.utc)}
    signed = []
    calls = []
    holder = {}
    client = _client(
        env, mock_server, lambda: current["at"], _chain(holder, calls, chain_id=hex(1)), signed, stop_before_server=1
    )
    assert client.screen(TEXT).reason == "timeout"
    facts = _payment_facts(_record(env)["header"])
    holder["valid_before"] = facts["valid_before"]
    current["at"] = datetime.fromtimestamp(facts["valid_before"] + 1, tz=timezone.utc)
    again = client.screen(TEXT)
    assert again.reason == "chain_state"
    assert "retry at %d" % (facts["valid_before"] + CHAIN_MARGIN_S) in again.error
    assert len(signed) == 1
    assert "eth_getBlockByNumber" not in [method for method, _params in calls]
