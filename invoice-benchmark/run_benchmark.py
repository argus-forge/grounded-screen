"""One benchmark run. Text, then our extract, then LangExtract, then the scorer once.

A document is sent once. A failed call is recorded and left as it is.
Customers go first. Locks are held only during a model call.
"""

from __future__ import annotations

import argparse
import fcntl
import json
import os
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import checks

STATUS_FAILURES_STOP = 30


def lock_paths() -> tuple[str, ...]:
    raw = os.environ.get("ROUTER_LOCKS", "")
    paths = tuple(part for part in raw.split(os.pathsep) if part)
    if not paths:
        raise SystemExit("router locks are unset")
    return paths


def documents(corpus: Path) -> list[Path]:
    folder = corpus / "documents"
    files = sorted(path for path in folder.iterdir() if path.suffix.lower() == ".pdf" and path.is_file())
    return files


def doc_id(path: Path) -> str:
    return path.stem


def load_jsonl(path: Path) -> list[dict]:
    if not path.exists():
        return []
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            rows.append(json.loads(line))
    return rows


def append_jsonl(path: Path, row: dict) -> None:
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(row, ensure_ascii=False) + "\n")
        handle.flush()


def customers_busy(status_url: str) -> bool:
    request = urllib.request.Request(status_url)
    with urllib.request.urlopen(request, timeout=2) as response:
        body = json.loads(response.read().decode("utf-8"))
    extraction = body.get("extraction") or {}
    running = int(extraction.get("running") or 0)
    waiting = int(extraction.get("waiting") or 0)
    return running != 0 or waiting != 0


class RouterHold:
    """Wait for customers, hold the locks for one call, then release them."""

    def __init__(self, status_url: str, log) -> None:
        self.status_url = status_url
        self.log = log
        self.failures = 0

    def wait_ready(self) -> None:
        while True:
            try:
                busy = customers_busy(self.status_url)
            except Exception as exc:
                self.failures += 1
                self.log.write(f"status fail {self.failures} {type(exc).__name__}\n")
                self.log.flush()
                if self.failures >= STATUS_FAILURES_STOP:
                    raise RuntimeError("status failed 30 times")
                time.sleep(2)
                continue
            self.failures = 0
            if not busy:
                return
            self.log.write("customers\n")
            self.log.flush()
            time.sleep(2)

    def call(self, func, *args):
        while True:
            self.wait_ready()
            handles = []
            try:
                for path in lock_paths():
                    handle = open(path, "a", encoding="utf-8")
                    fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
                    handles.append(handle)
                try:
                    busy = customers_busy(self.status_url)
                except Exception:
                    busy = True
                if busy:
                    continue
                started = time.perf_counter()
                try:
                    value = func(*args)
                except Exception as exc:
                    seconds = round(time.perf_counter() - started, 4)
                    return seconds, None, type(exc).__name__
                seconds = round(time.perf_counter() - started, 4)
                return seconds, value, ""
            finally:
                for handle in handles:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
                    handle.close()
                time.sleep(2)


def cmd_text(args: argparse.Namespace) -> int:
    corpus = Path(args.corpus)
    out = Path(args.out)
    seen = {row["id"] for row in load_jsonl(out)}
    files = documents(corpus)
    if len(files) != 113:
        print(f"pdf count {len(files)}", file=sys.stderr)
        return 1
    photos = len(list((corpus / "documents").glob("*.jpg")))
    scans = len(list((corpus / "documents").glob("*.png")))
    if photos != 53 or scans != 15:
        print(f"photos {photos} scans {scans}", file=sys.stderr)
        return 1
    for path in files:
        identity = doc_id(path)
        if identity in seen:
            continue
        result = subprocess.run(
            ["pdftotext", "-enc", "UTF-8", "-eol", "unix", str(path), "-"],
            check=False,
            capture_output=True,
        )
        if result.returncode != 0:
            row = {
                "id": identity,
                "chars": 0,
                "text": "",
                "error": "pdftotext",
            }
        else:
            text = result.stdout.decode("utf-8", errors="replace")
            row = {"id": identity, "chars": len(text), "text": text, "error": ""}
        append_jsonl(out, row)
        print(identity, row["chars"], row["error"] or "ok", flush=True)
    print("TEXT_EXIT:0", flush=True)
    return 0


def require_extract_env() -> None:
    if os.environ.get("JSON_ENDPOINT_TEST_MODE") != "1":
        raise SystemExit("test mode is off")
    if not os.environ.get("JSON_ENDPOINT_PAY_TO"):
        raise SystemExit("pay target is unset")
    if os.environ.get("JSON_ENDPOINT_COUNTER_STATE") != "-":
        raise SystemExit("counter state is not disabled")
    for name in (
        "JSON_ENDPOINT_PAY_TO_FILE",
        "JSON_ENDPOINT_SCREEN",
        "JSON_ENDPOINT_MCP",
        "JSON_ENDPOINT_WEATHER",
        "JSON_ENDPOINT_PREFLIGHT",
        "JSON_ENDPOINT_DOMAIN",
    ):
        os.environ.pop(name, None)


def load_app(app_dir: str):
    require_extract_env()
    sys.path.insert(0, app_dir)
    import app  # noqa: WPS433

    return app


def cmd_ours(args: argparse.Namespace) -> int:
    app = load_app(args.app_dir)
    texts = {row["id"]: row for row in load_jsonl(Path(args.text))}
    out = Path(args.out)
    log_path = Path(args.log)
    seen = {row["id"] for row in load_jsonl(out)}
    schema = checks.schema()
    files = documents(Path(args.corpus))
    pending = [path for path in files if doc_id(path) not in seen]
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with log_path.open("a", encoding="utf-8") as log:
        log.write(
            f"START todo={len(pending)} already={len(seen)} "
            f"service={app.SERVICE_VERSION} model={app.MODEL}\n"
        )
        log.flush()
        hold = RouterHold(args.status, log)
        for index, path in enumerate(pending, start=1):
            identity = doc_id(path)
            row = texts.get(identity)
            if row is None or row.get("error") or not row.get("text"):
                record = {
                    "id": identity,
                    "ok": False,
                    "error": "no text",
                    "object": {},
                    "warnings": None,
                }
                append_jsonl(out, record)
                log.write(f"{index}/{len(pending)} {identity} no-text\n")
                log.flush()
                continue
            text = row["text"]
            if len(text) > app.MAX_TEXT:
                record = {
                    "id": identity,
                    "ok": False,
                    "error": "over 40000",
                    "chars": len(text),
                    "object": {},
                    "warnings": None,
                }
                append_jsonl(out, record)
                log.write(f"{index}/{len(pending)} {identity} over-40000\n")
                log.flush()
                continue
            body = {"text": text, "schema": schema, "warn": True}
            seconds, problem, error = hold.call(app.request_error, body)
            if error:
                record = {
                    "id": identity,
                    "ok": False,
                    "error": error,
                    "stage": "request_error",
                    "seconds": seconds,
                    "object": {},
                    "warnings": None,
                }
                append_jsonl(out, record)
                log.write(f"{index}/{len(pending)} {identity} request_error {error}\n")
                log.flush()
                continue
            if problem:
                record = {
                    "id": identity,
                    "ok": False,
                    "error": f"{problem[0]} {problem[1]}",
                    "stage": "request_error",
                    "seconds": seconds,
                    "object": {},
                    "warnings": None,
                }
                append_jsonl(out, record)
                log.write(f"{index}/{len(pending)} {identity} refused {problem[0]}\n")
                log.flush()
                continue
            extract_seconds, extracted, error = hold.call(app.take_extract, text, schema)
            if error or extracted is None:
                record = {
                    "id": identity,
                    "ok": False,
                    "error": error or "empty",
                    "stage": "extract",
                    "seconds": extract_seconds,
                    "object": {},
                    "warnings": None,
                }
                append_jsonl(out, record)
                log.write(f"{index}/{len(pending)} {identity} extract {error}\n")
                log.flush()
                continue
            fields, cut, missing = extracted
            payload = app.extract_payload(text, schema, fields, cut=cut, missing=missing)
            warn_seconds, warnings, warn_error = hold.call(
                app.collect_warnings, text, fields, schema, app.EXTRACT_TIMEOUT_S
            )
            if warn_error:
                warnings = app.CHECK_NOT_RUN
            record = {
                "id": identity,
                "ok": True,
                "error": "",
                "seconds": extract_seconds,
                "warn_seconds": warn_seconds,
                "cut": cut,
                "missing": missing,
                "object": payload.get("object"),
                "grounded": payload.get("grounded"),
                "warnings": warnings,
                "warn_error": warn_error,
            }
            append_jsonl(out, record)
            log.write(
                f"{index}/{len(pending)} {identity} {extract_seconds}s warn {warn_seconds}s "
                f"{warn_error or 'ok'}\n"
            )
            log.flush()
            print(f"{index}/{len(pending)} {identity}", flush=True)
        log.write("DONE\n")
    print("OURS_EXIT:0", flush=True)
    return 0


def lx_examples():
    import langextract as lx

    return [
        lx.data.ExampleData(
            text="The desk code is ZX-100 and the window is North.",
            extractions=[
                lx.data.Extraction(extraction_class="desk_code", extraction_text="ZX-100"),
                lx.data.Extraction(extraction_class="window", extraction_text="North"),
            ],
        )
    ]


def lx_prompt() -> str:
    names = ", ".join(name for name, _text in checks.DESCRIPTIONS)
    notes = "; ".join(f"{name}: {text}" for name, text in checks.DESCRIPTIONS)
    return (
        "Extract each named field as an exact contiguous span of the text. "
        "Omit a field the text does not state. "
        f"Fields: {names}. {notes}"
    )


def lx_object(result) -> tuple[dict, list[dict]]:
    obj = {name: "" for name, _text in checks.DESCRIPTIONS}
    raw = []
    document = result[0] if isinstance(result, list) else result
    for extraction in getattr(document, "extractions", None) or []:
        name = extraction.extraction_class
        text = extraction.extraction_text or ""
        status = extraction.alignment_status
        alignment = getattr(status, "value", None) if status is not None else None
        raw.append({"class": name, "text": text, "alignment": alignment})
        if name in obj and obj[name] == "":
            obj[name] = text
    return obj, raw


def cmd_lx(args: argparse.Namespace) -> int:
    import logging

    import langextract as lx
    from langextract.factory import ModelConfig

    class OmissionCount(logging.Handler):
        def __init__(self) -> None:
            super().__init__(level=logging.WARNING)
            self.count = 0

        def emit(self, record: logging.LogRecord) -> None:
            if "Chunk omitted" in record.getMessage():
                self.count += 1

    counter = OmissionCount()
    logging.getLogger("langextract.resolver").addHandler(counter)
    config = ModelConfig(
        model_id="json-qwen36",
        provider="openai",
        provider_kwargs={
            "api_key": "local-router",
            "base_url": "http://127.0.0.1:18112/v1",
        },
    )
    texts = {row["id"]: row for row in load_jsonl(Path(args.text))}
    out = Path(args.out)
    log_path = Path(args.log)
    seen = {row["id"] for row in load_jsonl(out)}
    files = documents(Path(args.corpus))
    pending = [path for path in files if doc_id(path) not in seen]
    examples = lx_examples()
    prompt = lx_prompt()
    with log_path.open("a", encoding="utf-8") as log:
        log.write(f"START todo={len(pending)} already={len(seen)}\n")
        log.flush()
        hold = RouterHold(args.status, log)
        for index, path in enumerate(pending, start=1):
            identity = doc_id(path)
            row = texts.get(identity)
            if row is None or row.get("error") or not row.get("text"):
                append_jsonl(
                    out,
                    {"id": identity, "ok": False, "error": "no text", "object": {}, "extractions": []},
                )
                log.write(f"{index}/{len(pending)} {identity} no-text\n")
                log.flush()
                continue
            text = row["text"]

            def extract_one(page: str = text) -> object:
                return lx.extract(
                    text_or_documents=page,
                    prompt_description=prompt,
                    examples=examples,
                    config=config,
                    max_char_buffer=50000,
                    extraction_passes=1,
                    max_workers=1,
                    fence_output=True,
                    use_schema_constraints=False,
                    show_progress=False,
                )

            before = counter.count
            seconds, result, error = hold.call(extract_one)
            if error or result is None:
                record = {
                    "id": identity,
                    "ok": False,
                    "error": error or "empty",
                    "seconds": seconds,
                    "omissions": counter.count - before,
                    "object": {},
                    "extractions": [],
                }
            else:
                obj, raw = lx_object(result)
                record = {
                    "id": identity,
                    "ok": True,
                    "error": "",
                    "seconds": seconds,
                    "omissions": counter.count - before,
                    "object": obj,
                    "extractions": raw,
                }
            append_jsonl(out, record)
            log.write(f"{index}/{len(pending)} {identity} {seconds}s {error or 'ok'}\n")
            log.flush()
            print(f"{index}/{len(pending)} {identity}", flush=True)
        log.write("DONE\n")
    print("LX_EXIT:0", flush=True)
    return 0


def write_predictions(args: argparse.Namespace) -> int:
    system = args.system
    rows = load_jsonl(Path(args.replies))
    documents_out = {}
    for row in rows:
        documents_out[row["id"]] = checks.prediction(row.get("object") or {})
    payload = {
        "system": system,
        "run_date": "2027-01-02",
        "documents": documents_out,
    }
    Path(args.predictions).write_text(
        json.dumps(payload, indent=1, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    print(f"predictions {len(documents_out)}")
    return 0


def cmd_score(args: argparse.Namespace) -> int:
    manifest = Path(args.corpus) / "manifest.json"
    before = manifest.stat().st_mode & 0o777
    if before != 0:
        print("manifest was already readable", file=sys.stderr)
        return 1
    os.chmod(manifest, 0o400)
    try:
        command = [
            args.python,
            "-m",
            "scorer.evaluate",
            str(Path(args.predictions).resolve()),
            "--corpus",
            str(Path(args.corpus).resolve()),
            "--allow-missing",
            "--markdown",
            str(Path(args.markdown).resolve()),
            "--out",
            str(Path(args.out).resolve()),
        ]
        completed = subprocess.run(command, cwd=args.upstream, check=False)
        return completed.returncode
    finally:
        os.chmod(manifest, 0)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--corpus", required=True)
    sub = parser.add_subparsers(dest="command", required=True)

    text = sub.add_parser("text")
    text.add_argument("--out", required=True)
    text.set_defaults(func=cmd_text)

    ours = sub.add_parser("ours")
    ours.add_argument("--text", required=True)
    ours.add_argument("--out", required=True)
    ours.add_argument("--log", required=True)
    ours.add_argument("--app-dir", required=True)
    ours.add_argument("--status", default="http://127.0.0.1:18230/status")
    ours.set_defaults(func=cmd_ours)

    lx = sub.add_parser("lx")
    lx.add_argument("--text", required=True)
    lx.add_argument("--out", required=True)
    lx.add_argument("--log", required=True)
    lx.add_argument("--status", default="http://127.0.0.1:18230/status")
    lx.set_defaults(func=cmd_lx)

    predictions = sub.add_parser("predictions")
    predictions.add_argument("--replies", required=True)
    predictions.add_argument("--predictions", required=True)
    predictions.add_argument("--system", required=True)
    predictions.set_defaults(func=write_predictions)

    score = sub.add_parser("score")
    score.add_argument("--upstream", required=True)
    score.add_argument("--predictions", required=True)
    score.add_argument("--markdown", required=True)
    score.add_argument("--out", required=True)
    score.add_argument("--python", default=sys.executable)
    score.set_defaults(func=cmd_score)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
