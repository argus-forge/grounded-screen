"""LiteLLM guardrail that screens MCP tool results with grounded-screen.

Uses only the interface LiteLLM defines for custom guardrails:
  * subclass litellm.integrations.custom_guardrail.CustomGuardrail
  * implement apply_guardrail(inputs, request_data, input_type, logging_obj)
  * run in mode post_mcp_call, where LiteLLM passes every text block and
    structuredContent string of the CallToolResult as inputs["texts"] with
    input_type "response"
  * block by raising GuardrailRaisedException, mask by returning rewritten
    texts (same count), or return inputs unchanged to let the result through

References (LiteLLM 1.111.1):
  https://docs.litellm.ai/docs/proxy/guardrails/custom_guardrail
  https://docs.litellm.ai/docs/mcp_guardrail
  litellm/integrations/custom_guardrail.py (CustomGuardrail.__init__ line 417,
    get_supported_event_hooks line 854, apply_guardrail line 1670)
  litellm/types/guardrails.py (GuardrailEventHooks line 941, post_mcp_call line 948,
    mcp_block_behavior line 1054)
  litellm/proxy/utils.py (ProxyLogging.post_mcp_call_hook line 4915)
  litellm/proxy/mcp_server/guardrail_translation/handler.py
    (process_output_response line 228, apply_guardrail call line 274)
  litellm/proxy/guardrails/guardrail_registry.py (InMemoryGuardrailHandler line 734,
    initialize_custom_guardrail line 910, extra litellm_params passed as keyword arguments lines 945 to 955)
  litellm/proxy/types_utils/utils.py (get_instance_fn line 15, import of an
    installed module path line 58)
  litellm/exceptions.py (GuardrailRaisedException line 1235)

config.yaml litellm_params read here (besides LiteLLM's own):
  on_injection: "block" (default), "mask" or "flag"
      block  raise GuardrailRaisedException, so LiteLLM rejects the tool result
      mask   replace each suspicious span with a marker and let the rest through
      flag   log a warning and let the result through unchanged
  fail_closed: false (default). true blocks results that could not be screened.
  max_chunks: 10. Windows of 20000 characters screened per tool result.
  screen_url: override the endpoint URL (default https://extract.sentinelintel.org/screen).
"""
from __future__ import annotations

import asyncio
import logging
from typing import Literal, Optional

from litellm.exceptions import GuardrailRaisedException
from litellm.integrations.custom_guardrail import CustomGuardrail
from litellm.types.guardrails import GuardrailEventHooks

from .client import ScreenClient, ScreenResult, screen_text

log = logging.getLogger("grounded_screen.litellm")

MASK = "[removed by grounded-screen: suspected prompt injection]"
SEPARATOR = "\n\n"
ACTIONS = ("block", "mask", "flag")


def join_texts(texts):
    """Join texts with a blank line and return (joined, [(start, end), ...])."""
    bounds, parts, pos = [], [], 0
    for i, t in enumerate(texts):
        if i:
            parts.append(SEPARATOR)
            pos += len(SEPARATOR)
        parts.append(t)
        bounds.append((pos, pos + len(t)))
        pos += len(t)
    return "".join(parts), bounds


def mask_texts(texts, bounds, result: ScreenResult):
    """Replace every located span with MASK inside the text it falls in."""
    cuts = {i: [] for i in range(len(texts))}
    for span in result.spans:
        if span.start is None or span.end is None:
            continue
        for i, (b0, b1) in enumerate(bounds):
            s, e = max(span.start, b0), min(span.end, b1)
            if s < e:
                cuts[i].append((s - b0, e - b0))
    out = []
    for i, t in enumerate(texts):
        pieces, last = [], 0
        for s, e in sorted(cuts[i]):
            if s < last:
                s = last
            if s >= e:
                continue
            pieces.append(t[last:s])
            pieces.append(MASK)
            last = e
        pieces.append(t[last:])
        out.append("".join(pieces))
    return out


class GroundedScreenGuardrail(CustomGuardrail):
    def __init__(
        self,
        on_injection: str = "block",
        fail_closed: bool = False,
        max_chunks: int = 10,
        screen_url: Optional[str] = None,
        **kwargs,
    ):
        action = str(on_injection or "block").strip().lower()
        if action not in ACTIONS:
            raise ValueError(f"on_injection must be one of {', '.join(ACTIONS)}")
        self.on_injection = action
        self.fail_closed = bool(fail_closed)
        self.max_chunks = int(max_chunks)
        self.screen_client = ScreenClient(url=screen_url)
        kwargs.setdefault("supported_event_hooks", [GuardrailEventHooks.post_mcp_call])
        super().__init__(**kwargs)

    @classmethod
    def get_supported_event_hooks(cls):
        return [GuardrailEventHooks.post_mcp_call]

    async def _screen(self, text: str) -> ScreenResult:
        return await asyncio.to_thread(
            screen_text, text, source="tool", max_chunks=self.max_chunks, client=self.screen_client
        )

    async def apply_guardrail(
        self,
        inputs,
        request_data: dict,
        input_type: Literal["request", "response"],
        logging_obj=None,
    ):
        if input_type != "response":
            return inputs
        texts = list(inputs.get("texts") or [])
        if not any(isinstance(t, str) and t.strip() for t in texts):
            return inputs
        texts = [t if isinstance(t, str) else "" for t in texts]
        joined, bounds = join_texts(texts)
        result = await self._screen(joined)
        tool = (request_data or {}).get("mcp_tool_name") or (request_data or {}).get("name") or "MCP tool"

        if not result.screened:
            if self.fail_closed:
                raise GuardrailRaisedException(
                    guardrail_name=self.guardrail_name,
                    message=f"grounded-screen could not screen the {tool} result ({result.reason}); fail_closed is on",
                    blocked_content=False,
                )
            log.info("grounded-screen: %s result not screened (%s)", tool, result.reason)
            return inputs

        if not result.injection:
            return inputs

        n = len(result.spans)
        quotes = "; ".join(repr(s.text[:200]) for s in result.spans) or "(no span located)"
        if self.on_injection == "flag":
            log.warning("grounded-screen flagged the %s result: %d suspicious span(s): %s", tool, n, quotes)
            return inputs
        if self.on_injection == "mask":
            masked = mask_texts(texts, bounds, result)
            new_inputs = dict(inputs)
            new_inputs["texts"] = masked
            log.warning("grounded-screen masked %d span(s) in the %s result", n, tool)
            return new_inputs
        raise GuardrailRaisedException(
            guardrail_name=self.guardrail_name,
            message=(
                f"grounded-screen blocked the {tool} result as a likely prompt injection. "
                f"Suspicious spans: {quotes}"
            ),
            blocked_content=True,
        )
