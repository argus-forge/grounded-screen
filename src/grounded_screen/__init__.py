"""grounded-screen: screen tool results for prompt injection before an agent reads them."""

__version__ = "0.1.0"

from .client import ScreenClient, ScreenResult, Span, screen_text  # noqa: E402

__all__ = ["ScreenClient", "ScreenResult", "Span", "screen_text", "__version__"]
