"""The structured answer every provider must return, and its parsing."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from typing import Any

PREDICTION_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "action": {"type": "string", "enum": ["BUY", "WAIT"]},
        "confidence": {"type": "integer", "description": "0-100: chance that TP1 is reached before the stop"},
        "entry": {"type": "number", "description": "buy price; 0 when action is WAIT"},
        "stop_loss": {"type": "number", "description": "stop below entry; 0 when action is WAIT"},
        "take_profits": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "price": {"type": "number"},
                    "sell_percent": {"type": "number", "description": "share of the position sold here"},
                },
                "required": ["price", "sell_percent"],
                "additionalProperties": False,
            },
        },
        "max_hold_hours": {"type": "number"},
        "summary": {"type": "string"},
        "reasons": {"type": "array", "items": {"type": "string"}},
        "risks": {"type": "array", "items": {"type": "string"}},
        "invalidation": {"type": "string"},
    },
    "required": [
        "action",
        "confidence",
        "entry",
        "stop_loss",
        "take_profits",
        "max_hold_hours",
        "summary",
        "reasons",
        "risks",
        "invalidation",
    ],
    "additionalProperties": False,
}


class PredictionParseError(ValueError):
    pass


@dataclass
class TakeProfitView:
    price: float
    sell_percent: float


@dataclass
class Prediction:
    action: str
    confidence: int
    entry: float
    stop_loss: float
    take_profits: list[TakeProfitView] = field(default_factory=list)
    max_hold_hours: float = 0.0
    summary: str = ""
    reasons: list[str] = field(default_factory=list)
    risks: list[str] = field(default_factory=list)
    invalidation: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _num(d: dict[str, Any], key: str) -> float:
    v = d.get(key)
    if isinstance(v, bool) or not isinstance(v, int | float):
        raise PredictionParseError(f"'{key}' must be a number")
    return float(v)


def _strings(d: dict[str, Any], key: str) -> list[str]:
    v = d.get(key, [])
    if not isinstance(v, list) or not all(isinstance(x, str) for x in v):
        raise PredictionParseError(f"'{key}' must be a list of text")
    return [x.strip()[:500] for x in v if x.strip()][:10]


def parse_prediction(text: str) -> Prediction:
    try:
        d = json.loads(text)
    except json.JSONDecodeError as exc:
        raise PredictionParseError("the AI did not return valid JSON") from exc
    if not isinstance(d, dict):
        raise PredictionParseError("the AI answer is not a JSON object")
    action = str(d.get("action", "")).upper()  # providers may change enum casing
    if action not in ("BUY", "WAIT"):
        raise PredictionParseError("'action' must be BUY or WAIT")
    tps_raw = d.get("take_profits", [])
    if not isinstance(tps_raw, list):
        raise PredictionParseError("'take_profits' must be a list")
    tps = []
    for t in tps_raw[:5]:
        if not isinstance(t, dict):
            raise PredictionParseError("each take-profit must be an object")
        tps.append(TakeProfitView(_num(t, "price"), _num(t, "sell_percent")))
    return Prediction(
        action=action,
        confidence=max(0, min(100, int(_num(d, "confidence")))),
        entry=_num(d, "entry"),
        stop_loss=_num(d, "stop_loss"),
        take_profits=tps,
        max_hold_hours=_num(d, "max_hold_hours"),
        summary=str(d.get("summary", ""))[:1000],
        reasons=_strings(d, "reasons"),
        risks=_strings(d, "risks"),
        invalidation=str(d.get("invalidation", ""))[:500],
    )


# ------------------------------------------------------------------------------------------ outlook
OUTLOOK_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "direction": {"type": "string", "enum": ["bullish", "bearish", "sideways"]},
        "confidence": {
            "type": "integer",
            "description": "0-100: chance that the direction is right over the horizon",
        },
        "summary": {"type": "string"},
        "reasons": {"type": "array", "items": {"type": "string"}},
        "risks": {"type": "array", "items": {"type": "string"}},
        "support_levels": {"type": "array", "items": {"type": "number"}, "description": "below the price"},
        "resistance_levels": {"type": "array", "items": {"type": "number"}, "description": "above the price"},
        "invalidation_price": {
            "type": "number",
            "description": "price that proves the view wrong; 0 for sideways or when there is none",
        },
        "invalidation": {"type": "string"},
    },
    "required": [
        "direction",
        "confidence",
        "summary",
        "reasons",
        "risks",
        "support_levels",
        "resistance_levels",
        "invalidation_price",
        "invalidation",
    ],
    "additionalProperties": False,
}


@dataclass
class Outlook:
    direction: str
    confidence: int
    summary: str = ""
    reasons: list[str] = field(default_factory=list)
    risks: list[str] = field(default_factory=list)
    support_levels: list[float] = field(default_factory=list)
    resistance_levels: list[float] = field(default_factory=list)
    invalidation_price: float | None = None
    invalidation: str = ""


def _levels(d: dict[str, Any], key: str) -> list[float]:
    v = d.get(key, [])
    if not isinstance(v, list):
        raise PredictionParseError(f"'{key}' must be a list of prices")
    out = []
    for x in v:
        if isinstance(x, bool) or not isinstance(x, int | float):
            raise PredictionParseError(f"'{key}' must be a list of prices")
        out.append(float(x))
    return out


def parse_outlook(text: str, price: float) -> Outlook:
    """Parse the answer and keep only levels on the right side of ``price``: supports below, resistances
    above, an invalidation below the price for bullish and above it for bearish."""
    try:
        d = json.loads(text)
    except json.JSONDecodeError as exc:
        raise PredictionParseError("the AI did not return valid JSON") from exc
    if not isinstance(d, dict):
        raise PredictionParseError("the AI answer is not a JSON object")
    direction = str(d.get("direction", "")).lower()
    if direction not in ("bullish", "bearish", "sideways"):
        raise PredictionParseError("'direction' must be bullish, bearish or sideways")
    supports = sorted({x for x in _levels(d, "support_levels") if 0 < x < price}, reverse=True)[:3]
    resistances = sorted({x for x in _levels(d, "resistance_levels") if x > price})[:3]
    inv = _num(d, "invalidation_price")
    valid_inv = (direction == "bullish" and 0 < inv < price) or (direction == "bearish" and inv > price)
    return Outlook(
        direction=direction,
        confidence=max(0, min(100, int(_num(d, "confidence")))),
        summary=str(d.get("summary", ""))[:1000],
        reasons=_strings(d, "reasons"),
        risks=_strings(d, "risks"),
        support_levels=supports,
        resistance_levels=resistances,
        invalidation_price=inv if valid_inv else None,
        invalidation=str(d.get("invalidation", ""))[:500],
    )
