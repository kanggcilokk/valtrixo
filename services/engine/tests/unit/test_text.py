from __future__ import annotations

import pytest

from valtrixo.core.text import price_text


@pytest.mark.parametrize(
    ("x", "shown"),
    [
        (49465.5, "49,465.5"),
        (100123.456, "100,123"),
        (0.12052764, "0.120528"),
        (0.0000042, "0.0000042"),
        (0.00001234567, "0.0000123457"),
        (1.5, "1.5"),
        (120.0, "120"),
        (0, "0"),
        (float("nan"), "-"),
    ],
)
def test_prices_are_readable_at_any_size(x: float, shown: str) -> None:
    assert price_text(x) == shown
