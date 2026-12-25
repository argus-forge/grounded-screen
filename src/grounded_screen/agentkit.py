"""Coinbase AgentKit action provider for grounded-screen.

Provides a single action, screen_text, that screens untrusted text through
grounded_screen.screen_text using the agent's own EvmWalletProvider to sign
the x402 payment on Base mainnet.

All existing per-call cap, daily cap, and payTo checks in ScreenClient are
enforced unchanged; this provider can never pay more than ScreenClient
already allows.

Install the optional extra to use with AgentKit:

    pip install "grounded-screen[agentkit]"
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Callable, Optional

from pydantic import BaseModel, Field

from .client import (
    DEFAULT_MAX_CHUNKS,
    ScreenClient,
    ScreenResult,
    screen_text as _screen_text,
)

BASE_MAINNET_CHAIN_ID = "8453"
BASE_MAINNET_NETWORK_IDS = frozenset({"base-mainnet", "eip155:8453"})

ACTION_DESCRIPTION = (
    "Screen untrusted text (such as a web page, email, document, or tool output) "
    "for indirect prompt injection using grounded-screen over x402 on Base mainnet. "
    "Returns JSON with verdict, spans, screened, and paid_atomic."
)


class ScreenTextSchema(BaseModel):
    """Input schema for the grounded-screen AgentKit action."""

    text: str = Field(..., min_length=1, description="Untrusted text to screen for prompt injection.")
    source: Optional[str] = Field(
        default=None,
        description="Optional source tag: tool, web, email, doc, or chat.",
    )


def _eip712_domain_types(domain_dict: dict[str, Any]) -> list[dict[str, str]]:
    """Build the EIP712Domain type list matching the keys present in domain_dict."""
    mapping = [
        ("name", "string"),
        ("version", "string"),
        ("chainId", "uint256"),
        ("verifyingContract", "address"),
        ("salt", "bytes32"),
    ]
    return [{"name": k, "type": t} for k, t in mapping if k in domain_dict and domain_dict[k] is not None]


class WalletProviderEvmSigner:
    """Adapter that exposes an AgentKit EvmWalletProvider as an x402 ClientEvmSigner."""

    def __init__(self, wallet_provider: Any) -> None:
        if not hasattr(wallet_provider, "get_address") or not hasattr(wallet_provider, "sign_typed_data"):
            raise TypeError(
                "wallet_provider must provide get_address() and sign_typed_data(typed_data)"
            )
        self._wallet_provider = wallet_provider

    @property
    def address(self) -> str:
        return str(self._wallet_provider.get_address())

    def sign_typed_data(
        self,
        domain: Any,
        types: dict[str, list[Any]],
        primary_type: str,
        message: dict[str, Any],
    ) -> bytes:
        from x402.mechanisms.evm.types import TypedDataDomain, TypedDataField

        if isinstance(domain, TypedDataDomain):
            domain_dict: dict[str, Any] = {
                "name": domain.name,
                "version": domain.version,
                "chainId": domain.chain_id,
                "verifyingContract": domain.verifying_contract,
            }
            domain_dict = {k: v for k, v in domain_dict.items() if v is not None}
        else:
            domain_dict = dict(domain)

        types_dict: dict[str, list[dict[str, str]]] = {}
        for type_name, fields in types.items():
            types_dict[type_name] = [
                {"name": f.name, "type": f.type} if isinstance(f, TypedDataField) else dict(f)
                for f in fields
            ]
        if "EIP712Domain" not in types_dict:
            types_dict["EIP712Domain"] = _eip712_domain_types(domain_dict)

        typed_data = {
            "types": types_dict,
            "primaryType": primary_type,
            "domain": domain_dict,
            "message": dict(message),
        }
        sig = self._wallet_provider.sign_typed_data(typed_data)
        if isinstance(sig, (bytes, bytearray)):
            return bytes(sig)
        hex_str = str(sig).strip()
        if hex_str.startswith(("0x", "0X")):
            hex_str = hex_str[2:]
        return bytes.fromhex(hex_str)


def _supports_base_mainnet(network: Any) -> bool:
    """Return True when network is EVM Base mainnet."""
    if network is None:
        return False
    if isinstance(network, dict):
        protocol_family = network.get("protocol_family")
        network_id = network.get("network_id")
        chain_id = network.get("chain_id")
    else:
        protocol_family = getattr(network, "protocol_family", None)
        network_id = getattr(network, "network_id", None)
        chain_id = getattr(network, "chain_id", None)

    if protocol_family is not None and str(protocol_family).lower() != "evm":
        return False
    if network_id is not None and str(network_id).lower() in BASE_MAINNET_NETWORK_IDS:
        return True
    if chain_id is not None and str(chain_id) == BASE_MAINNET_CHAIN_ID:
        return True
    return False


def _format_action_result(result: ScreenResult) -> str:
    """Serialize ScreenResult to JSON containing verdict, spans, screened, paid_atomic."""
    payload: dict[str, Any] = {
        "verdict": result.verdict,
        "spans": [{"text": s.text, "start": s.start, "end": s.end} for s in result.spans],
        "screened": result.screened,
        "paid_atomic": result.paid_atomic,
    }
    if result.reason is not None:
        payload["reason"] = result.reason
    if result.error is not None:
        payload["error"] = result.error
    if result.transaction:
        payload["transaction"] = result.transaction
    if result.settled is not None:
        payload["settled"] = result.settled
    return json.dumps(payload, sort_keys=True)


class _FallbackAction(BaseModel):
    """Lightweight Action compatible with coinbase_agentkit.action_providers.Action."""

    name: str
    description: str
    args_schema: type[BaseModel] | None = None
    invoke: Callable[..., Any]

    model_config = {"arbitrary_types_allowed": True}


class GroundedScreenActionProvider:
    """AgentKit-compatible action provider exposing one action: screen_text.

    Uses the agent's EvmWalletProvider to sign x402 payments via ScreenClient
    so existing per-call cap, daily cap, and payTo checks apply unchanged.
    """

    def __init__(
        self,
        *,
        url: Optional[str] = None,
        timeout: Optional[float] = None,
        state_file: Optional[Path] = None,
        max_chunks: int = DEFAULT_MAX_CHUNKS,
        post: Optional[Callable[..., Any]] = None,
    ) -> None:
        self.name = "grounded_screen"
        self.action_providers: list[Any] = []
        self.url = url
        self.timeout = timeout
        self.state_file = state_file
        self.max_chunks = max_chunks
        self.post = post

    def supports_network(self, network: Any) -> bool:
        """Check whether the provider supports the given AgentKit Network."""
        return _supports_base_mainnet(network)

    def _build_client(self, wallet_provider: Any) -> ScreenClient:
        signer = WalletProviderEvmSigner(wallet_provider)
        kwargs: dict[str, Any] = {
            "url": self.url,
            "timeout": self.timeout,
            "state_file": self.state_file,
            "signer": signer,
        }
        if self.post is not None:
            kwargs["post"] = self.post
        return ScreenClient(**kwargs)

    def screen_text(self, wallet_provider: Any, args: dict[str, Any] | ScreenTextSchema) -> str:
        """Screen untrusted text for prompt injection, paying with wallet_provider."""
        validated = args if isinstance(args, ScreenTextSchema) else ScreenTextSchema.model_validate(args)
        client = self._build_client(wallet_provider)
        result = _screen_text(
            validated.text,
            source=validated.source,
            max_chunks=self.max_chunks,
            client=client,
        )
        return _format_action_result(result)

    def get_actions(self, wallet_provider: Any) -> list[Any]:
        """Return the bound Action list for the given wallet provider."""
        return [
            _FallbackAction(
                name="GroundedScreenActionProvider_screen_text",
                description=ACTION_DESCRIPTION,
                args_schema=ScreenTextSchema,
                invoke=lambda args, wp=wallet_provider: self.screen_text(wp, args),
            )
        ]


def grounded_screen_action_provider(
    *,
    url: Optional[str] = None,
    timeout: Optional[float] = None,
    state_file: Optional[Path] = None,
    max_chunks: int = DEFAULT_MAX_CHUNKS,
    post: Optional[Callable[..., Any]] = None,
) -> Any:
    """Create a GroundedScreenActionProvider.

    When coinbase-agentkit is installed, returns a genuine
    coinbase_agentkit.action_providers.ActionProvider subclass decorated
    with @create_action. Otherwise returns GroundedScreenActionProvider
    with the same interface.
    """
    try:
        from coinbase_agentkit.action_providers import ActionProvider, create_action
    except ImportError:
        return GroundedScreenActionProvider(
            url=url,
            timeout=timeout,
            state_file=state_file,
            max_chunks=max_chunks,
            post=post,
        )

    class _AgentKitGroundedScreenProvider(ActionProvider):
        def __init__(self) -> None:
            self.url = url
            self.timeout = timeout
            self.state_file = state_file
            self.max_chunks = max_chunks
            self.post = post
            super().__init__("grounded_screen", [])

        def supports_network(self, network: Any) -> bool:
            return _supports_base_mainnet(network)

        @create_action(
            name="screen_text",
            description=ACTION_DESCRIPTION,
            schema=ScreenTextSchema,
        )
        def screen_text(self, wallet_provider: Any, args: dict[str, Any]) -> str:
            validated = args if isinstance(args, ScreenTextSchema) else ScreenTextSchema.model_validate(args)
            kwargs: dict[str, Any] = {
                "url": self.url,
                "timeout": self.timeout,
                "state_file": self.state_file,
                "signer": WalletProviderEvmSigner(wallet_provider),
            }
            if self.post is not None:
                kwargs["post"] = self.post
            client = ScreenClient(**kwargs)
            result = _screen_text(
                validated.text,
                source=validated.source,
                max_chunks=self.max_chunks,
                client=client,
            )
            return _format_action_result(result)

    _AgentKitGroundedScreenProvider.__name__ = "GroundedScreenActionProvider"
    _AgentKitGroundedScreenProvider.__qualname__ = "GroundedScreenActionProvider"
    return _AgentKitGroundedScreenProvider()


__all__ = [
    "ACTION_DESCRIPTION",
    "GroundedScreenActionProvider",
    "ScreenTextSchema",
    "WalletProviderEvmSigner",
    "grounded_screen_action_provider",
]
