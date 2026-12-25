import assert from "node:assert/strict";
import { test } from "node:test";

import { CELLS, earnedNow, kindOf, regimeWord, signedR, table } from "./regimes.ts";
import type { Permit, PermitVerdict } from "./types.ts";

const cell = (strategy_key: string, regime: Permit["regime"], verdict: PermitVerdict, market: Permit["market"] = "spot"): Permit => ({
  market,
  strategy_key,
  strategy_name: strategy_key,
  recorded_only: strategy_key === "narrow_range",
  side: "long",
  kind: ["bullish", "bearish", "sideways"].includes(regime) ? "trend" : "volatility",
  regime,
  verdict,
  trades: 100,
  weeks: 30,
  mean_r: 0.1,
  low_r: 0,
  win_rate: 0.4,
  random_r: 0,
  checks: { enough: true, double_cost: true, both_halves: true, better_than_random: null, older_years: null, not_luck: false },
  details: { periods: 5, days: 200, double_cost_r: 0.05, halves_r: [0.1, 0.1], older: null },
});

const permits = [
  cell("trend_4h", "bullish", "failed"),
  cell("trend_1d", "bullish", "candidate"),
  cell("trend_1d", "high", "candidate"),
  cell("mode:spot_orders", "bullish", "failed"),
  cell("mode:spot_weeks", "bullish", "candidate"),
  cell("mode:spot_weeks", "high", "few"),
  cell("trend_1d_short", "bearish", "passed", "futures"),
];

test("one row per strategy of the market, modes first and the best on top", () => {
  const rows = table(permits, "spot");
  assert.deepEqual(
    rows.map((r) => r.key),
    ["mode:spot_weeks", "mode:spot_orders", "trend_1d", "trend_4h"],
  );
  assert.deepEqual(
    rows[0].cells.map((c) => c?.verdict),
    ["candidate", undefined, undefined, "few", undefined, undefined],
  );
  assert.equal(CELLS.length, 6);
});

test("what earned today has to have earned in both parts of the market", () => {
  const rows = table(permits, "spot");
  assert.deepEqual(
    earnedNow(rows, "bullish", "high").map((r) => r.key),
    ["trend_1d"],
  );
  assert.deepEqual(earnedNow(rows, "bearish", "high"), []);
});

test("words and numbers", () => {
  assert.equal(regimeWord("bearish"), "Turun");
  assert.equal(regimeWord("high"), "Bergejolak");
  assert.deepEqual([signedR(0.123), signedR(-0.1), signedR(null)], ["+0.12R", "-0.10R", "—"]);
});

test("a detector is named as one", () => {
  const [row] = table([cell("narrow_range", "sideways", "candidate")], "spot");
  assert.equal(kindOf(row), "Detektor baru, cuma dicatat");
  assert.equal(kindOf({ mode: true, detector: false, side: "short" }), "Mode, SHORT");
  assert.equal(kindOf({ mode: false, detector: false, side: "long" }), "Strategi");
});
