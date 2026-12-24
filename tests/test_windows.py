"""Window split, merge, and short-text compatibility. Local mocks only."""
import json
import os
import subprocess
import tempfile
from pathlib import Path

from grounded_screen import ScreenClient, screen_text
from grounded_screen.client import HttpResponse, ScreenResult, Span, split_text, unscreened

NPM = Path(__file__).resolve().parents[2] / "grounded-screen-npm"
LENGTHS = (20001, 31059, 60000, 100000)
OUTER = "OUTERBEGININNEREND"
INNER = "INNER"
ALPHA = "SPANALPHA"
OVERLAP_MARK = "SPANOVERLAP"
BRAVO = "SPANBRAVO"
CHARLIE = "SPANCHARLIE"
DELTA = "SPANDELTA"
ECHO = "SPANECHO"
PARTIAL_A = "ABCDEFGH"
PARTIAL_B = "EFGHJKLM"
TAIL = "Q"


def placements(n):
    items = [(ALPHA, 100), (OUTER, 500), (PARTIAL_A, 800), (PARTIAL_B, 804), (OVERLAP_MARK, 19000)]
    if n >= 25000 + len(BRAVO):
        items.append((BRAVO, 25000))
    elif n > 20000:
        items.append((TAIL, n - 1))
    if n >= 40000 + len(CHARLIE):
        items.append((CHARLIE, 40000))
    if n >= 70000 + len(DELTA):
        items.append((DELTA, 70000))
    if n >= 95000 + len(ECHO):
        items.append((ECHO, 95000))
    return items


def quotes_for(n):
    return [text for text, _start in placements(n)] + [INNER]


def plant(n):
    chars = ["x"] * n
    for text, start in placements(n):
        chars[start : start + len(text)] = list(text)
    return "".join(chars)


def locate(piece, quotes):
    found = []
    for quote in quotes:
        start = 0
        while True:
            at = piece.find(quote, start)
            if at < 0:
                break
            found.append({"text": quote, "start": at, "end": at + len(quote), "grounded": True})
            start = at + len(quote)
    return found


def stub_client(quotes, calls):
    def post(url, body, headers, timeout):
        piece = json.loads(body.decode("utf-8"))["text"]
        calls.append(piece)
        spans = locate(piece, quotes)
        if spans:
            data = {
                "verdict": "injection",
                "spans": [{"text": span["text"], "start": span["start"], "end": span["end"]} for span in spans],
                "grounded": {"verdict": True, "spans": [True] * len(spans)},
            }
        else:
            data = {"verdict": "clean", "spans": [], "grounded": {"verdict": True, "spans": []}}
        return HttpResponse(200, {}, json.dumps(data).encode("utf-8"))

    return ScreenClient(post=post)


def span_rows(result):
    return [
        {"text": span.text, "start": span.start, "end": span.end, "grounded": span.grounded}
        for span in result.spans
    ]


def test_planted_spans_match_original_with_no_duplicates(env):
    expected_calls = {20001: 2, 31059: 2, 60000: 4, 100000: 6}
    for n in LENGTHS:
        text = plant(n)
        calls = []
        result = screen_text(text, client=stub_client(quotes_for(n), calls))
        rows = span_rows(result)
        assert result.injection
        assert len(calls) == expected_calls[n]
        assert len(rows) == len({(row["start"], row["end"]) for row in rows})
        assert rows == sorted(rows, key=lambda row: (row["start"], row["end"], row["text"]))
        texts = [row["text"] for row in rows]
        for row in rows:
            assert text[row["start"] : row["end"]] == row["text"]
        assert texts.count(OVERLAP_MARK) == 1
        assert INNER not in texts
        assert OUTER in texts
        assert ALPHA in texts
        assert PARTIAL_A in texts and PARTIAL_B in texts
        assert len(rows) <= 8


def test_span_cap_keeps_the_first_eight_by_start(env):
    quotes = [f"Q{i:02d}Z" for i in range(10)]
    positions = [1000 + i * 3000 for i in range(10)]
    text_chars = ["y"] * 60000
    for quote, start in zip(quotes, positions):
        text_chars[start : start + len(quote)] = list(quote)
    text = "".join(text_chars)
    calls = []
    result = screen_text(text, client=stub_client(quotes, calls))
    assert len(calls) == 4
    assert [span.start for span in result.spans] == positions[:8]
    assert len(result.spans) == 8
    assert len({(span.start, span.end) for span in result.spans}) == 8


def test_past_max_chunks_is_text_too_long(env):
    calls = []

    def post(url, body, headers, timeout):
        calls.append(json.loads(body.decode("utf-8"))["text"])
        data = {"verdict": "clean", "spans": [], "grounded": {"verdict": True, "spans": []}}
        return HttpResponse(200, {}, json.dumps(data).encode("utf-8"))

    text = "z" * 200000
    assert len(split_text(text)) == 11
    result = screen_text(text, client=ScreenClient(post=post))
    starts = [offset for offset, piece in split_text(text) if piece.strip()]
    assert result.reason == "partial_screen"
    assert result.verdict is None
    assert not result.screened
    assert not result.clean
    assert f"failed_starts={','.join(str(start) for start in starts[10:])}" in result.error
    assert len(calls) == 10


def test_short_inputs_send_the_same_body_as_screen(env):
    seen = []

    def post(url, body, headers, timeout):
        seen.append(bytes(body))
        data = {"verdict": "clean", "spans": [], "grounded": {"verdict": True, "spans": []}}
        return HttpResponse(200, {}, json.dumps(data).encode("utf-8"))

    client = ScreenClient(post=post)
    for n in range(1, 20001):
        text = "a" * n
        seen.clear()
        single = client.screen(text)
        one = seen[0]
        seen.clear()
        wrapped = screen_text(text, client=client)
        assert seen == [one]
        assert one == json.dumps({"text": text}).encode("utf-8")
        assert single.verdict == wrapped.verdict == "clean"
        assert span_rows(single) == span_rows(wrapped) == []
        assert single.reason == wrapped.reason
        assert single.paid_atomic == wrapped.paid_atomic
        assert single.settled == wrapped.settled
        assert single.status_code == wrapped.status_code
        assert single.grounded == wrapped.grounded
    mixed = ("ab\n" * 6666) + "xy"
    assert len(mixed) == 20000
    seen.clear()
    client.screen(mixed, source="web")
    direct = seen[0]
    seen.clear()
    screen_text(mixed, source="web", client=client)
    assert seen == [direct]
    assert direct == json.dumps({"text": mixed, "source": "web"}).encode("utf-8")


def test_hundred_thousand_charges_six_windows(env, mock_server):
    text = "y" * 100000
    result = screen_text(text)
    assert result.clean
    assert result.paid_atomic == 18000
    assert len(mock_server.payments) == 6
    bodies = [json.loads(item["body"].decode("utf-8"))["text"] for item in mock_server.requests]
    assert len(bodies) == 12
    windows = bodies[0::2]
    assert windows == bodies[1::2]
    assert [len(piece) for piece in windows] == [20000, 20000, 20000, 20000, 20000, 10000]
    assert windows[0] == text[:20000]
    assert windows[1] == text[18000:38000]
    assert windows[2] == text[36000:56000]
    assert windows[3] == text[54000:74000]
    assert windows[4] == text[72000:92000]
    assert windows[5] == text[90000:]


def test_npm_merge_matches_python(env):
    cases = []
    expected = []
    splits = []
    for n in LENGTHS:
        text = plant(n)
        quotes = quotes_for(n)
        windows = []
        for start, piece in split_text(text):
            if piece.strip():
                windows.append({"start": start, "spans": locate(piece, quotes)})
        calls = []
        result = screen_text(text, client=stub_client(quotes, calls))
        cases.append({"text": text, "windows": windows})
        expected.append(span_rows(result))
        splits.append([(start, len(piece)) for start, piece in split_text(text)])
    newline = ("a" * 19000) + "\n" + ("b" * 5000)
    cases.append({"text": newline, "windows": []})
    splits.append([(start, len(piece)) for start, piece in split_text(newline)])
    script = (
        "import { readFileSync } from 'node:fs';\n"
        "import { splitText, mergeWindowResults } from './src/windows.js';\n"
        "const input = JSON.parse(readFileSync(0, 'utf8'));\n"
        "const out = input.cases.map((item) => ({\n"
        "  starts: splitText(item.text).map((piece) => [piece.start, piece.text.length]),\n"
        "  spans: item.windows.length ? mergeWindowResults(item.windows) : [],\n"
        "}));\n"
        "process.stdout.write(JSON.stringify(out));\n"
    )
    proc = subprocess.run(
        ["node", "--input-type=module", "-e", script],
        input=json.dumps({"cases": cases}).encode("utf-8"),
        cwd=NPM,
        check=True,
        capture_output=True,
    )
    got = json.loads(proc.stdout.decode("utf-8"))
    assert len(got) == len(cases)
    for item, expect, pieces in zip(got, expected, splits):
        assert item["spans"] == expect
        assert item["starts"] == [[start, length] for start, length in pieces]
    assert got[-1]["starts"] == [[0, 19001], [17001, len(newline) - 17001]]


TX_A = "0x" + ("11" * 32)
TX_B = "0x" + ("22" * 32)
INJECT = "INJECT"


def _two_windows(second_status, first_verdict):
    text = ("q" * 10) + INJECT + ("q" * (20001 - 10 - len(INJECT)))
    assert len(text) == 20001
    pieces = [(offset, piece) for offset, piece in split_text(text) if piece.strip()]
    assert [offset for offset, _piece in pieces] == [0, 18000]
    specs = [
        {
            "status": 200,
            "verdict": first_verdict,
            "paid_atomic": 3000,
            "transaction": TX_A,
            "settled": True,
            "span": {"text": INJECT, "start": 10, "end": 16, "grounded": True} if first_verdict == "injection" else None,
        },
        {"status": second_status, "verdict": "clean", "paid_atomic": 3000, "transaction": TX_B, "settled": True, "span": None},
    ]
    if second_status != 200:
        specs[1] = {"status": second_status, "verdict": None, "paid_atomic": 0, "transaction": None, "settled": None, "span": None}
    return text, specs


class _Scripted:
    def __init__(self, specs):
        self.specs = specs
        self.n = 0

    def screen(self, text, source=None):
        spec = self.specs[self.n]
        self.n += 1
        if spec["status"] != 200:
            return unscreened(
                "server_error",
                f"service returned HTTP {spec['status']}",
                status_code=spec["status"],
            )
        spans = ()
        if spec["verdict"] == "injection":
            span = spec["span"]
            spans = (Span(span["text"], span["start"], span["end"], span["grounded"]),)
        return ScreenResult(
            True,
            spec["verdict"],
            spans,
            spec["verdict"],
            None,
            200,
            spec["paid_atomic"],
            spec["transaction"],
            spec["settled"],
            None,
            True,
        )


def _project(result):
    return {
        "screened": result.screened,
        "verdict": result.verdict,
        "spans": span_rows(result),
        "reason": result.reason,
        "error": result.error,
        "status_code": result.status_code,
        "paid_atomic": result.paid_atomic,
        "transaction": result.transaction,
        "settled": result.settled,
        "latency_s": result.latency_s,
        "grounded": result.grounded,
    }


def test_failed_window_is_partial_and_npm_agrees(env):
    cases = []
    expected = []
    text, specs = _two_windows(502, "injection")
    result = screen_text(text, client=_Scripted(specs))
    assert result.verdict == "injection"
    assert result.screened is False
    assert result.reason == "partial_screen"
    assert result.paid_atomic == 3000
    assert result.settled is True
    assert result.transaction == TX_A
    assert result.spans[0].text == INJECT
    assert "failed_starts=18000" in result.error
    assert f"windows=0:{TX_A},18000:" in result.error
    cases.append({"name": "injection_502", "text": text, "windows": specs})
    expected.append(_project(result))

    text, specs = _two_windows(502, "clean")
    result = screen_text(text, client=_Scripted(specs))
    assert result.verdict is None
    assert result.verdict != "clean"
    assert result.screened is False
    assert result.reason == "partial_screen"
    assert result.paid_atomic == 3000
    assert result.settled is True
    cases.append({"name": "clean_502", "text": text, "windows": specs})
    expected.append(_project(result))

    text, specs = _two_windows(200, "clean")
    result = screen_text(text, client=_Scripted(specs))
    prior = ScreenResult(True, "clean", (), "clean", None, 200, 6000, f"{TX_A},{TX_B}", None, None, True)
    assert result == prior
    cases.append({"name": "all_clean", "text": text, "windows": specs})
    expected.append({"success": _project(result)})

    text, specs = _two_windows(200, "injection")
    result = screen_text(text, client=_Scripted(specs))
    prior = ScreenResult(
        True, "injection", (Span(INJECT, 10, 16, True),), "injection", None, 200, 6000, f"{TX_A},{TX_B}", None, None, True
    )
    assert result == prior
    cases.append({"name": "all_injection", "text": text, "windows": specs})
    expected.append({"success": _project(result)})

    script = r"""
import { readFileSync, mkdtempSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { GroundedProxy } from "./src/proxy.js";
import { SpendLedger } from "./src/ledger.js";
const input = JSON.parse(readFileSync(process.env.GS_CASES, "utf8"));
const out = [];
for (const item of input.cases) {
  const dir = mkdtempSync(join(tmpdir(), "gs-part-"));
  const proxy = new GroundedProxy({
    url: "http://127.0.0.1:9/mcp",
    env: {},
    ledger: new SpendLedger(join(dir, "spend.json")),
  });
  proxy.invalidKey = false;
  proxy.paid = null;
  proxy.secrets = [];
  let n = 0;
  proxy.client = {
    async callTool() {
      const spec = item.windows[n];
      n += 1;
      if (spec.status !== 200) {
        const body = { reason: "server_error", error: `service returned HTTP ${spec.status}`, status_code: spec.status };
        return { isError: true, content: [{ type: "text", text: JSON.stringify(body) }], structuredContent: body };
      }
      const spans = spec.span ? [spec.span] : [];
      const payload = {
        verdict: spec.verdict,
        spans: spans.map((span) => ({ text: span.text, start: span.start, end: span.end })),
        grounded: { verdict: spec.verdict === "clean" ? spans.length === 0 : spans.some((span) => span.grounded), spans: spans.map((span) => Boolean(span.grounded)) },
      };
      const result = { isError: false, content: [{ type: "text", text: JSON.stringify(payload) }], structuredContent: payload };
      if (spec.paid_atomic > 0) {
        result._meta = { "x402/payment-response": { success: spec.settled === true, transaction: spec.transaction, amount: String(spec.paid_atomic) } };
      }
      return result;
    },
  };
  const result = await proxy.call("grounded_screen", { text: item.text });
  out.push({ isError: result.isError === true, body: JSON.parse(result.content[0].text) });
}
process.stdout.write(JSON.stringify(out));
"""
    handle = tempfile.NamedTemporaryFile("w", suffix=".json", delete=False)
    json.dump({"cases": cases}, handle)
    handle.close()
    try:
        proc = subprocess.run(
            ["node", "--input-type=module", "-e", script],
            cwd=NPM,
            check=False,
            capture_output=True,
            env={**os.environ, "GS_CASES": handle.name},
        )
    finally:
        os.unlink(handle.name)
    if proc.returncode != 0:
        raise AssertionError(proc.stderr.decode("utf-8", "replace"))
    got = json.loads(proc.stdout.decode("utf-8"))
    assert got[0]["isError"] is True
    assert got[0]["body"] == expected[0]
    assert got[0]["body"]["verdict"] == "injection"
    assert got[1]["isError"] is True
    assert got[1]["body"] == expected[1]
    assert got[1]["body"]["verdict"] is None
    assert got[2]["isError"] is False
    assert got[2]["body"]["verdict"] == "clean"
    assert got[2]["body"]["spans"] == []
    assert "partial_screen" not in json.dumps(got[2]["body"])
    assert expected[2]["success"]["screened"] is True
    assert expected[2]["success"]["settled"] is None
    assert got[3]["isError"] is False
    assert got[3]["body"]["verdict"] == "injection"
    assert got[3]["body"]["spans"] == [{"text": INJECT, "start": 10, "end": 16}]
    assert "partial_screen" not in json.dumps(got[3]["body"])
    assert expected[3]["success"]["reason"] == "injection"
    assert expected[3]["success"]["settled"] is None


def test_partial_settled_is_false_when_a_paid_window_did_not_settle(env):
    text, specs = _two_windows(502, "clean")
    specs[0]["settled"] = False
    specs[0]["paid_atomic"] = 3000
    result = screen_text(text, client=_Scripted(specs))
    assert result.settled is False
    assert result.screened is False
    assert result.reason == "partial_screen"
    assert result.verdict is None


def test_named_callers_use_screen_text_default():
    root = Path(__file__).resolve().parents[1] / "src" / "grounded_screen"
    assert "max_chunks=1" not in (root / "langchain_tools.py").read_text(encoding="utf-8")
    assert "max_chunks=1" not in (root / "fastmcp_middleware.py").read_text(encoding="utf-8")
    mcp = (root / "mcp_server.py").read_text(encoding="utf-8")
    assert 'screen_text(text, source="tool")' in mcp
    assert "ScreenClient().screen" not in mcp
    hook = (root / "claude_hook.py").read_text(encoding="utf-8")
    assert "or 10" in hook
    assert "max_chunks = 10" in hook
    litellm = (root / "litellm_guardrail.py").read_text(encoding="utf-8")
    assert "max_chunks: int = 10" in litellm
    cli = (root / "cli.py").read_text(encoding="utf-8")
    assert "default=10" in cli
