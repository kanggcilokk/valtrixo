"""Numbers as people read them, for messages and reasons."""

from __future__ import annotations

import math


def price_text(x: float, digits: int = 6) -> str:
    """A price with ``digits`` significant digits, grouped, never in scientific notation: 49,465.5, 0.120528,
    0.0000042."""
    if not math.isfinite(x) or x == 0:
        return "0" if x == 0 else "-"
    decimals = max(0, digits - 1 - math.floor(math.log10(abs(x))))
    out = f"{x:,.{decimals}f}"
    return out.rstrip("0").rstrip(".") if "." in out else out
