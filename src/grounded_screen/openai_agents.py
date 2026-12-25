"""OpenAI Agents SDK tool_output_guardrail for grounded-screen.

Screens every tool output through grounded_screen.screen_text before the
model sees it.

Modes:
  - mode="trip" (default): returns ToolGuardrailFunctionOutput.raise_exception(...)
    when the verdict is "injection" or "partial_screen", causing the OpenAI
    Agents SDK to raise ToolOutputGuardrailTripwireTriggered.
  - mode="redact" (or redact=True): on a complete screened injection, redacts
    ONLY the returned spans in the tool output and returns
    ToolGuardrailFunctionOutput.reject_content(message=redacted, ...) so
    execution continues with the sanitized tool output instead of tripping.
    On partial_screen, when 8 spans (MAX_SPANS) are returned, when any span
    lacks offsets, or when a span's text is not found at its slice, the
    guardrail trips (raise_exception) instead of redacting.
  - Unscreened results never return allow: with fail_closed=False (default),
    the guardrail returns reject_content with a fixed notice naming the reason
    followed by the output; with fail_closed=True, it raises an exception.

All existing per-call cap, daily cap, and payTo checks in ScreenClient are
enforced unchanged.

Install the optional extra to use with the OpenAI Agents SDK:

    pip install "grounded-screen[openai-agents]"
"""
from __future__ import annotations

import inspect
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Literal, Optional, Sequence

from .client import (
    DEFAULT_MAX_CHUNKS,
    MAX_SPANS,
    ScreenClient,
    ScreenResult,
    Span,
    screen_text,
)

REDACTION_MARKER = "[redacted by grounded-screen]"
TRIP_VERDICTS = frozenset({"injection", "partial_screen"})


@dataclass
class _FallbackToolOutputGuardrailData:
    """Fallback matching agents.ToolOutputGuardrailData when openai-agents is absent."""

    context: Any
    agent: Any
    output: Any


@dataclass
class _FallbackToolGuardrailFunctionOutput:
    """Fallback matching agents.ToolGuardrailFunctionOutput when openai-agents is absent."""

    output_info: Any
    behavior: dict[str, Any] = field(default_factory=lambda: {"type": "allow"})

    @classmethod
    def allow(cls, output_info: Any = None) -> "_FallbackToolGuardrailFunctionOutput":
        return cls(output_info=output_info, behavior={"type": "allow"})

    @classmethod
    def reject_content(cls, message: str, output_info: Any = None) -> "_FallbackToolGuardrailFunctionOutput":
        return cls(
            output_info=output_info,
            behavior={"type": "reject_content", "message": message},
        )

    @classmethod
    def raise_exception(cls, output_info: Any = None) -> "_FallbackToolGuardrailFunctionOutput":
        return cls(output_info=output_info, behavior={"type": "raise_exception"})


@dataclass
class _FallbackToolOutputGuardrail:
    """Fallback matching agents.ToolOutputGuardrail when openai-agents is absent."""

    guardrail_function: Callable[[Any], Any]
    name: Optional[str] = None

    def get_name(self) -> str:
        return self.name or getattr(self.guardrail_function, "__name__", "grounded_screen_tool_output")

    async def run(self, data: Any) -> Any:
        result = self.guardrail_function(data)
        if inspect.isawaitable(result):
            return await result
        return result


def _load_openai_agents_types():
    """Return (ToolOutputGuardrail, ToolGuardrailFunctionOutput) from agents or fallback."""
    try:
        from agents import ToolGuardrailFunctionOutput, ToolOutputGuardrail

        return ToolOutputGuardrail, ToolGuardrailFunctionOutput
    except ImportError:
        return _FallbackToolOutputGuardrail, _FallbackToolGuardrailFunctionOutput


def redact_spans(
    text: str,
    spans: Sequence[Span],
    replacement: str = REDACTION_MARKER,
) -> str:
    """Redact ONLY the returned spans from text, leaving all other text untouched."""
    if not text or not spans:
        return text
    n = len(text)
    intervals: list[tuple[int, int]] = []
    fallback_texts: list[str] = []
    for span in spans:
        if span.start is not None and span.end is not None:
            s = max(0, min(int(span.start), n))
            e = max(0, min(int(span.end), n))
            if s < e:
                intervals.append((s, e))
        elif span.text:
            fallback_texts.append(span.text)

    if intervals:
        intervals.sort()
        merged: list[tuple[int, int]] = []
        for s, e in intervals:
            if merged and s <= merged[-1][1]:
                merged[-1] = (merged[-1][0], max(merged[-1][1], e))
            else:
                merged.append((s, e))
        parts: list[str] = []
        cursor = 0
        for s, e in merged:
            parts.append(text[cursor:s])
            parts.append(replacement)
            cursor = e
        parts.append(text[cursor:])
        out = "".join(parts)
    else:
        out = text

    for snippet in fallback_texts:
        if snippet:
            out = out.replace(snippet, replacement)
    return out


def _can_safely_redact(text: str, spans: Sequence[Span]) -> bool:
    '''Return True only when every span has valid offsets matching text and span count < MAX_SPANS.'''
    if not spans or len(spans) >= MAX_SPANS:
        return False
    n = len(text)
    for span in spans:
        if span.start is None or span.end is None:
            return False
        s = int(span.start)
        e = int(span.end)
        if s < 0 or e > n or s >= e:
            return False
        if not span.text or text[s:e] != span.text:
            return False
    return True


def _extract_output_text(output: Any) -> str:
    if isinstance(output, str):
        return output
    if output is None:
        return ""
    return json.dumps(output, default=str)


def _result_info(result: ScreenResult, *, redacted: bool = False) -> dict[str, Any]:
    info: dict[str, Any] = {
        "verdict": result.verdict,
        "spans": [{"text": s.text, "start": s.start, "end": s.end} for s in result.spans],
        "screened": result.screened,
        "paid_atomic": result.paid_atomic,
        "redacted": redacted,
    }
    if result.reason is not None:
        info["reason"] = result.reason
    if result.error is not None:
        info["error"] = result.error
    if result.transaction:
        info["transaction"] = result.transaction
    if result.settled is not None:
        info["settled"] = result.settled
    return info


def grounded_screen_tool_output_guardrail(
    *,
    mode: Literal["trip", "redact"] = "trip",
    redact: bool = False,
    replacement: str = REDACTION_MARKER,
    source: Optional[str] = "tool",
    max_chunks: int = DEFAULT_MAX_CHUNKS,
    client: Optional[ScreenClient] = None,
    url: Optional[str] = None,
    timeout: Optional[float] = None,
    state_file: Optional[Path] = None,
    post: Optional[Callable[..., Any]] = None,
    fail_closed: bool = False,
    name: str = "grounded_screen_tool_output",
) -> Any:
    """Create an OpenAI Agents SDK ToolOutputGuardrail backed by grounded-screen."""
    effective_mode = "redact" if redact else mode
    if effective_mode not in ("trip", "redact"):
        raise ValueError(f"mode must be 'trip' or 'redact', got {effective_mode!r}")

    ToolOutputGuardrailCls, ToolGuardrailFunctionOutputCls = _load_openai_agents_types()

    def _resolve_client() -> ScreenClient:
        if client is not None:
            return client
        kwargs: dict[str, Any] = {
            "url": url,
            "timeout": timeout,
            "state_file": state_file,
        }
        if post is not None:
            kwargs["post"] = post
        return ScreenClient(**kwargs)

    def _guardrail(data: Any) -> Any:
        text = _extract_output_text(getattr(data, "output", data))
        if not text.strip():
            return ToolGuardrailFunctionOutputCls.allow(
                output_info={"verdict": None, "spans": [], "screened": False, "paid_atomic": 0, "reason": "empty_text"}
            )

        result = screen_text(
            text,
            source=source,
            max_chunks=max_chunks,
            client=_resolve_client(),
        )

        if result.verdict in TRIP_VERDICTS or result.reason == "partial_screen":
            is_complete_injection = (
                result.screened
                and result.verdict == "injection"
                and result.reason != "partial_screen"
            )
            if effective_mode == "redact" and is_complete_injection and _can_safely_redact(text, result.spans):
                sanitized = redact_spans(text, result.spans, replacement=replacement)
                return ToolGuardrailFunctionOutputCls.reject_content(
                    message=sanitized,
                    output_info=_result_info(result, redacted=True),
                )
            return ToolGuardrailFunctionOutputCls.raise_exception(
                output_info=_result_info(result, redacted=False),
            )

        if not result.screened:
            if fail_closed:
                return ToolGuardrailFunctionOutputCls.raise_exception(
                    output_info=_result_info(result, redacted=False),
                )
            reason = result.reason or "unscreened"
            notice = f"[grounded-screen: this tool result was not screened ({reason})]\n{text}"
            return ToolGuardrailFunctionOutputCls.reject_content(
                message=notice,
                output_info=_result_info(result, redacted=False),
            )

        return ToolGuardrailFunctionOutputCls.allow(
            output_info=_result_info(result, redacted=False),
        )

    return ToolOutputGuardrailCls(guardrail_function=_guardrail, name=name)


__all__ = [
    "REDACTION_MARKER",
    "TRIP_VERDICTS",
    "grounded_screen_tool_output_guardrail",
    "redact_spans",
]
