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
