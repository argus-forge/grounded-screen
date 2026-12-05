"""grounded-screen: screen tool results, and extract grounded JSON, before an agent trusts them."""

__version__ = "0.3.0"

from .client import (  # noqa: E402
    ExtractClient,
    ExtractResult,
    ScreenClient,
    ScreenResult,
    Span,
    screen_text,
)

__all__ = [
    "ExtractClient",
    "ExtractResult",
    "ScreenClient",
    "ScreenResult",
    "Span",
    "screen_text",
    "__version__",
]
