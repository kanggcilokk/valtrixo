import assert from "node:assert/strict";
import { test } from "node:test";

import { byCoin, choices, firstStop, followed, signalLine } from "./follow.ts";
import type { Decision, Linkable } from "./types.ts";

const signal = (over: Partial<Linkable>): Linkable => ({
  id: 1,
  mode: "spot_hours",
  term: "days",
  market: "spot",
  symbol: "SOLUSDT",
  side: "long",
  state: "open",
  signal_at: "2026-12-23T07:00:00Z",
  price: 170.25,
  stop: 154,
  held: 0,
  ...over,
});

const advice = (over: Partial<Decision>): Decision => ({
  market: "spot",
  symbol: "SOLUSDT",
  kind: "holding",
  ref_id: 0,
  decision: "HOLD",
  since: "2026-12-23T00:00:00Z",
  data_as_of: "2026-12-23T00:00:00Z",
  late: false,
  price: "170",
  score: null,
  signal_id: null,
  reasons: [],
  risks: [],
  details: {},
  ...over,
});

test("a purchase can name any signal of its coin, a sale only what is still held", () => {
  const all = [signal({ id: 1 }), signal({ id: 2, held: 1.4 }), signal({ id: 3, symbol: "ETHUSDT", held: 1 })];
  const sol = { symbol: "SOLUSDT", side: "long" as const };
  assert.deepEqual(choices(all, sol).map((s) => s.id), [1, 2]);
  assert.deepEqual(choices(all, { ...sol, selling: true }).map((s) => s.id), [2]);
  assert.deepEqual(choices(all, { ...sol, selling: true }, 1).map((s) => s.id), [1, 2]);
  assert.deepEqual(choices(all, { ...sol, side: "short" }), []);
});

test("a signal is named by its mode, time and price, with what is left", () => {
  assert.match(signalLine(signal({})), /^Spot jangka pendek, .*harga 170\.25$/);
  assert.match(signalLine(signal({ held: 1.4 })), /\(sisa 1\.4 SOL\)$/);
});

test("a coin shows what needs doing first, then what follows a signal", () => {
  const hold = advice({});
  const lot = advice({ ref_id: 7, details: { mode: "spot_weeks" } });
  const sell = advice({ ref_id: 9, decision: "PARTIAL_SELL", details: { mode: "spot_hours" } });
  const pair = advice({ kind: "pair", decision: "BUY" });
  const rows = byCoin([hold, lot, pair, sell]).SOL;
  assert.deepEqual(rows.map((d) => d.ref_id), [9, 7, 0]);
  assert.equal(followed(hold), null);
  assert.equal(followed(lot), "ikut sinyal Spot jangka panjang");
});

test("a form starts with the signal's own stop, never with one that has moved to the entry", () => {
  assert.equal(firstStop(signal({})), "154");
  assert.equal(firstStop(signal({ stop: null })), null);
  assert.equal(firstStop(signal({ stop: 170.25 })), null);
  assert.equal(firstStop(signal({ side: "short", stop: 186.123456 })), "186.123");
  assert.equal(firstStop(signal({ side: "short", stop: 170 })), null);
});
