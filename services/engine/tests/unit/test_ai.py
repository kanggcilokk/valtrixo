"""AI analyst pieces that need no database: key encryption, answer parsing, rule checks, scoring and the
two provider clients (against a fake HTTP transport)."""

import json
from decimal import Decimal
from typing import Any

import httpx
import numpy as np
import pytest

from tests.synthetic import T0, frames_from_15m, manual_bars, trending_15m
from valtrixo.ai.checks import check_prediction, score
from valtrixo.ai.context import build_context, check_fresh, system_prompt, user_prompt
from valtrixo.ai.crypto import KeyBox, KeyBoxError, key_hint
from valtrixo.ai.providers import AIClient, ProviderConfig, ProviderError
from valtrixo.ai.schema import PREDICTION_SCHEMA, PredictionParseError, parse_prediction
from valtrixo.core.timeframes import HOUR_MS, Timeframe
from valtrixo.risk.sizing import CostModel, PortfolioState, RiskLimits, SymbolRules

SECRET = "x" * 40
KEY = "sk-test-0123456789abcdefWXYZ"
M15 = Timeframe.M15.milliseconds


def answer(**kw: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "action": "BUY",
        "confidence": 62,
        "entry": 100.2,
        "stop_loss": 96.0,
        "take_profits": [{"price": 109.0, "sell_percent": 50}, {"price": 115.0, "sell_percent": 50}],
        "max_hold_hours": 48,
        "summary": "Pullback ke EMA20 di tren naik.",
        "reasons": ["4H di atas EMA50"],
        "risks": ["BTC melemah"],
        "invalidation": "Close 1H di bawah 96",
    }
    return base | kw


# ------------------------------------------------------------------------------------------ crypto
def test_keybox_round_trip_and_binding() -> None:
    box = KeyBox(SECRET)
    token = box.encrypt("openai", KEY)
    assert KEY not in token and token.startswith("v1:")
    assert box.decrypt("openai", token) == KEY
    assert box.encrypt("openai", KEY) != token  # fresh nonce every time
    with pytest.raises(KeyBoxError):
        box.decrypt("anthropic", token)  # bound to its provider
    with pytest.raises(KeyBoxError, match="changed"):
        KeyBox("y" * 40).decrypt("openai", token)
    with pytest.raises(KeyBoxError, match="32"):
        KeyBox("short")
    assert key_hint(KEY) == "WXYZ"


# ------------------------------------------------------------------------------------------ parsing
def test_parse_prediction() -> None:
    p = parse_prediction(json.dumps(answer(action="buy", confidence=140)))
    assert p.action == "BUY" and p.confidence == 100 and p.take_profits[1].price == 115
    for bad in (
        "not json",
        json.dumps([1]),
        json.dumps(answer(action="SELL")),
        json.dumps(answer(entry="100")),
    ):
        with pytest.raises(PredictionParseError):
            parse_prediction(bad)
    assert set(PREDICTION_SCHEMA["required"]) == set(PREDICTION_SCHEMA["properties"])


# ------------------------------------------------------------------------------------------- checks
def check(p: dict[str, Any], price: float = 100.0, min_rr: str = "1.5", **kw: Any):  # type: ignore[no-untyped-def]
    limits = RiskLimits(Decimal(1), 3, Decimal(3), Decimal(min_rr), Decimal(100), 3)
    return check_prediction(
        parse_prediction(json.dumps(p)),
        price=price,
        capital=Decimal(kw.get("capital", 10_000)),
        limits=limits,
        costs=CostModel(Decimal("0.001"), Decimal("0.0005")),
        rules=SymbolRules(min_notional=Decimal(5)),
        portfolio=PortfolioState(),
    )


def test_accepted_buy_is_sized() -> None:
    r = check(answer())
    assert r.status == "accepted" and r.reasons == []
    assert r.sizing is not None and Decimal(r.sizing["risk_amount"]) <= 100
    assert r.sizing["stop_pct"] == pytest.approx(4.192, abs=0.001)
    assert r.sizing["targets"][0]["pct"] == pytest.approx(8.782, abs=0.001)


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"entry": 101.5}, "di atas harga sekarang"),
        ({"entry": 97.0, "stop_loss": 95.0}, "di bawah harga sekarang"),
        ({"stop_loss": 101.0}, "tidak di bawah entry"),
        ({"stop_loss": 100.0}, "cuma"),
        ({"stop_loss": 70.0}, "batasnya 20%"),
        (
            {"take_profits": [{"price": 115, "sell_percent": 50}, {"price": 109, "sell_percent": 50}]},
            "urut naik",
        ),
        (
            {"take_profits": [{"price": 109, "sell_percent": 80}, {"price": 115, "sell_percent": 40}]},
            "maksimal 100%",
        ),
        ({"take_profits": []}, "tanpa take profit"),
        ({"max_hold_hours": 300}, "Lama tahan"),
        ({"take_profits": [{"price": 101, "sell_percent": 100}]}, "Risk/reward"),
    ],
)
def test_rejected_buys_explain_why(change: dict[str, Any], message: str) -> None:
    r = check(answer(**change))
    assert r.status == "rejected"
    assert any(message in x for x in r.reasons), r.reasons


def test_wait_and_missing_capital() -> None:
    assert (
        check(answer(action="WAIT", entry=0, stop_loss=0, take_profits=[], max_hold_hours=0)).status == "wait"
    )
    assert "modal trading" in check(answer(), capital=0).reasons[0]


# ------------------------------------------------------------------------------------------ scoring
def bars(rows: list[tuple[float, float, float, float]]):  # type: ignore[no-untyped-def]
    return manual_bars(rows, start=T0)


def run_score(rows, action="BUY", stop=95.0, tp1=105.0, hold=1.0, now=None):  # type: ignore[no-untyped-def]
    b = bars(rows)
    return score(
        action,
        T0 - 60_000,
        stop=stop,
        tp1=tp1,
        max_hold_hours=hold,
        bars=b,
        now_ms=now or T0 + 10 * HOUR_MS,
        cost_per_side=0.0,
    )


def test_scoring_outcomes() -> None:
    flat = (100, 101, 99, 100)
    tp = run_score([flat, (100, 106, 99, 105), flat, flat])
    assert tp.outcome == "tp1" and tp.return_pct == pytest.approx(5.0) and tp.resolved_at_ms == T0 + 2 * M15
    both = run_score([flat, (100, 106, 94, 100), flat, flat])
    assert both.outcome == "stop" and both.return_pct == pytest.approx(-5.0)  # stop assumed first
    gap = run_score([flat, (90, 91, 89, 90), flat, flat])
    assert gap.outcome == "stop" and gap.return_pct == pytest.approx(-10.0)  # filled at the gap open
    exp = run_score([flat, flat, flat, (100, 101, 99, 102)])
    assert exp.outcome == "expired" and exp.return_pct == pytest.approx(2.0)
    assert run_score([flat, flat]).outcome == "open"  # one hour not finished yet
    assert run_score([(94, 95, 93, 94)] + [flat] * 3).outcome == "no_entry"
    wait = run_score([flat] * 96, action="WAIT", now=T0 + 30 * HOUR_MS)
    assert wait.outcome == "wait_reviewed" and wait.mfe_pct == pytest.approx(1.0) and wait.return_pct is None


# ---------------------------------------------------------------------------------------- context
def test_context_freshness_and_content() -> None:
    m15 = trending_15m(7000)
    frames = frames_from_15m(m15)
    now = int(m15.open_time[-1]) + M15 + 60_000
    assert check_fresh(frames, now) == []
    assert any("sudah telat" in p for p in check_fresh(frames, now + 2 * HOUR_MS))
    ctx = build_context(
        "ETHUSDT",
        frames,
        price=float(m15.close[-1]),
        now_ms=now,
        spread_bps=2.1,
        fee_rate_pct=0.1,
        slippage_bps=5,
        risk_per_trade_pct=1,
        min_risk_reward=1.5,
    )
    assert set(ctx["timeframes"]) == {"15m", "1h", "4h", "1d"}
    assert len(ctx["recent_closed_candles"]["15m"]) == 96
    assert "pullback" in ctx["rule_based_strategies"]
    assert ctx["timeframes"]["1d"]["ema50"] is not None
    assert "Bahasa Indonesia" in system_prompt("id") and "English" in system_prompt("en")
    assert len(user_prompt(ctx)) < 40_000
    frames.pop(Timeframe.D1)
    assert "1d: belum ada candle tutup yang tersimpan" in check_fresh(frames, now)
    assert np.isfinite(ctx["current_price"])


# --------------------------------------------------------------------------------------- providers
class Recorder:
    def __init__(self, responses: list[httpx.Response]) -> None:
        self.responses = responses
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return self.responses.pop(0)


def client(rec: Recorder) -> AIClient:
    return AIClient(ProviderConfig(), httpx.AsyncClient(transport=httpx.MockTransport(rec)))


async def test_openai_responses_api() -> None:
    body = {
        "status": "completed",
        "usage": {"input_tokens": 900, "output_tokens": 120},
        "output": [
            {"type": "reasoning"},
            {"type": "message", "content": [{"type": "output_text", "text": json.dumps(answer())}]},
        ],
    }
    rec = Recorder([httpx.Response(200, json=body)])
    reply = await client(rec).complete_json("openai", KEY, "gpt-test", "sys", "user", PREDICTION_SCHEMA, 2000)
    assert parse_prediction(reply.text).entry == 100.2 and reply.input_tokens == 900
    req = rec.requests[0]
    assert req.url.path == "/v1/responses" and req.headers["authorization"] == f"Bearer {KEY}"
    sent = json.loads(req.content)
    assert sent["text"]["format"]["type"] == "json_schema" and sent["text"]["format"]["strict"] is True
    assert sent["instructions"] == "sys" and sent["max_output_tokens"] == 2000


async def test_anthropic_messages_api() -> None:
    body = {
        "stop_reason": "end_turn",
        "usage": {"input_tokens": 800, "output_tokens": 90},
        "content": [{"type": "text", "text": json.dumps(answer(action="WAIT"))}],
    }
    rec = Recorder([httpx.Response(200, json=body)])
    reply = await client(rec).complete_json(
        "anthropic", KEY, "claude-sonnet-5-5", "sys", "u", PREDICTION_SCHEMA, 1000
    )
    assert parse_prediction(reply.text).action == "WAIT"
    req = rec.requests[0]
    assert req.url.path == "/v1/messages" and req.headers["x-api-key"] == KEY
    assert req.headers["anthropic-version"] == "2023-06-01" and "authorization" not in req.headers
    sent = json.loads(req.content)
    assert sent["output_config"]["format"]["schema"] == PREDICTION_SCHEMA and sent["system"] == "sys"


@pytest.mark.parametrize(
    ("provider", "response", "message"),
    [
        ("openai", httpx.Response(401, json={"error": {"message": "Incorrect API key"}}), "rejected"),
        (
            "openai",
            httpx.Response(
                200, json={"status": "incomplete", "incomplete_details": {"reason": "max_output_tokens"}}
            ),
            "cut off",
        ),
        (
            "openai",
            httpx.Response(
                200,
                json={
                    "status": "completed",
                    "output": [{"type": "message", "content": [{"type": "refusal", "refusal": "no"}]}],
                },
            ),
            "refused",
        ),
        ("anthropic", httpx.Response(200, json={"stop_reason": "max_tokens", "content": []}), "cut off"),
        ("anthropic", httpx.Response(200, json={"stop_reason": "refusal", "content": []}), "refused"),
        (
            "anthropic",
            httpx.Response(429, json={"error": {"type": "rate_limit_error", "message": "slow down"}}),
            "quota",
        ),
    ],
)
async def test_provider_errors_never_leak_the_key(
    provider: str, response: httpx.Response, message: str
) -> None:
    with pytest.raises(ProviderError, match=message) as err:
        await client(Recorder([response])).complete_json(provider, KEY, "m", "s", "u", PREDICTION_SCHEMA, 500)  # type: ignore[arg-type]
    assert KEY not in str(err.value)


async def test_list_models() -> None:
    rec = Recorder(
        [
            httpx.Response(
                200, json={"data": [{"id": "gpt-6.3-astra"}, {"id": "text-embedding-3"}, {"id": "o5-mini"}]}
            ),
            httpx.Response(200, json={"data": [{"id": "claude-sonnet-5-5"}, {"id": "claude-haiku-5-5"}]}),
        ]
    )
    c = client(rec)
    assert await c.list_models("openai", KEY) == ["o5-mini", "gpt-6.3-astra"]
    assert await c.list_models("anthropic", KEY) == ["claude-sonnet-5-5", "claude-haiku-5-5"]


def test_outlook_parsing_keeps_levels_on_the_right_side() -> None:
    import json

    from valtrixo.ai.schema import PredictionParseError, parse_outlook

    o = parse_outlook(
        json.dumps(
            {
                "direction": "Bearish",
                "confidence": 140,
                "summary": "s",
                "reasons": ["a"],
                "risks": [],
                "support_levels": [95, 99, 101, 90, 80],
                "resistance_levels": [104, 102, 98],
                "invalidation_price": 105,
                "invalidation": "close above 105",
            }
        ),
        price=100,
    )
    assert o.direction == "bearish" and o.confidence == 100
    assert o.support_levels == [99, 95, 90] and o.resistance_levels == [102, 104]
    assert o.invalidation_price == 105
    wrong_side = parse_outlook(
        json.dumps(
            {
                "direction": "bullish",
                "confidence": 50,
                "summary": "",
                "reasons": [],
                "risks": [],
                "support_levels": [],
                "resistance_levels": [],
                "invalidation_price": 105,
                "invalidation": "",
            }
        ),
        price=100,
    )
    assert wrong_side.invalidation_price is None
    with pytest.raises(PredictionParseError, match="direction"):
        parse_outlook(json.dumps({"direction": "up"}), price=100)


def test_outlook_result_needs_a_move_of_one_atr() -> None:
    import numpy as np

    from tests.synthetic import manual_bars
    from valtrixo.ai.service import outlook_result

    bars = manual_bars([(100, 103, 99, 102), (102, 104, 101, 103), (103, 103, 96, 97)])
    end = int(bars.close_time[1]) + 1  # the third candle closes after the horizon
    up = outlook_result("bullish", 100.0, 2.0, bars, end)
    assert up is not None and up[0] == "up" and up[1] and up[2] == pytest.approx(3.0)
    assert up[3] == pytest.approx(4.0) and up[4] == pytest.approx(-1.0)
    flat = outlook_result("bullish", 100.0, 5.0, bars, end)
    assert flat is not None and flat[0] == "flat" and not flat[1]
    assert outlook_result("sideways", 100.0, 5.0, bars, end)[1] is True  # type: ignore[index]
    assert outlook_result("bearish", 100.0, 1.0, bars, int(bars.open_time[0])) is None
    assert np.isfinite(up[2])
