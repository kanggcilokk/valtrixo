import assert from "node:assert/strict";
import { test } from "node:test";

import { cone, halfWidth, listed, paysOff, sideText, signedPct } from "./forecast.ts";
import type { HorizonForecast, SideCall } from "./types.ts";

test("percent changes keep their sign and a readable number of decimals", () => {
  assert.equal(signedPct(1.234), "+1.2%");
  assert.equal(signedPct(-0.345), "-0.34%");
  assert.equal(signedPct(-0.001), "0%");
  assert.equal(signedPct(null), "—");
});

test("a range becomes its half width", () => {
  assert.equal(halfWidth(-0.52, 0.53), "±0.53%");
  assert.equal(halfWidth(-11.2, 12.6), "±11.9%");
});

test("horizons are listed the way people say them", () => {
  assert.equal(listed([]), "");
  assert.equal(listed(["1 jam"]), "1 jam");
  assert.equal(listed(["1 jam", "4 jam", "24 jam"]), "1 jam, 4 jam dan 24 jam");
});

const HOUR = 3600;
const T0 = Date.UTC(2026, 11, 23, 8) / 1000;
const iso = (s: number) => new Date(s * 1000).toISOString();
const range = (hours: number, half: number, ref = T0, expired = false) =>
  ({
    reference_at: iso(ref),
    target_at: iso(ref + hours * HOUR),
    reference_price: "100",
    lower_price: String(100 - half),
    upper_price: String(100 + half),
    expired,
  }) as HorizonForecast;

test("the cone opens from the last closed candle and passes through every horizon", () => {
  const points = cone([range(24, 7), range(1, 1), range(4, 2.5), range(72, 12)], HOUR);
  assert.deepEqual(points[0], { time: T0 - HOUR, lower: 100, upper: 100, lean: null });
  assert.equal(points.length, 25); // 3 days would take 72 candles, more than fits
  const at = (h: number) => points.find((p) => p.time === T0 + (h - 1) * HOUR);
  assert.ok(Math.abs((at(1)?.upper ?? 0) - 101) < 1e-9);
  assert.ok(Math.abs((at(4)?.lower ?? 0) - 97.5) < 1e-9);
  assert.ok(Math.abs((at(24)?.upper ?? 0) - 107) < 1e-9);
  for (let i = 1; i < points.length; i++) {
    assert.equal(points[i].time - points[i - 1].time, HOUR);
    assert.ok(points[i].upper > points[i - 1].upper && points[i].lower < points[i - 1].lower);
  }
});

test("expired forecasts and too small candles draw nothing", () => {
  assert.deepEqual(cone([range(1, 1, T0, true)], HOUR), []);
  assert.deepEqual(cone([range(24, 7)], 60), []);
  assert.deepEqual(cone([], HOUR), []);
});

test("horizons made at different times share one cone", () => {
  const points = cone([range(4, 2.5), range(24, 7, T0 - 3 * HOUR)], HOUR);
  assert.equal(points[points.length - 1].time, T0 + 20 * HOUR);
});

test("on a daily chart the cone starts at today's candle and stays on the grid", () => {
  const day = 24 * HOUR;
  const midnight = T0 - 8 * HOUR;
  const points = cone([range(24, 7), range(168, 20, midnight)], day);
  assert.equal(points[0].time, midnight);
  assert.deepEqual(points.map((p) => (p.time - midnight) / day), [0, 1, 2, 3, 4, 5, 6]);
  assert.ok(Math.abs(points[6].upper - 120) < 1e-9);
});

const call = (up: number, over: Partial<SideCall> = {}): SideCall => ({
  lean: up > 50 ? "up" : "down",
  chance_up_pct: up,
  proven: false,
  right_pct: 53,
  gain_pct: 0.02,
  cost_pct: 0.3,
  reasons: [],
  ...over,
});

test("the likelier side is named with its chance", () => {
  assert.equal(sideText(call(56.2)), "Naik 56%");
  assert.equal(sideText(call(46.6)), "Turun 53%");
  assert.equal(sideText(call(50.9)), "Naik tipis 51%");
  assert.equal(sideText(call(49.8)), "Turun tipis 50%");
  assert.equal(sideText(call(49.8), true), "Turun 50%");
});

test("answers pay off only when a proven one is worth more than its costs", () => {
  assert.equal(paysOff([]), null);
  assert.equal(paysOff([call(56, { gain_pct: null })]), null);
  assert.equal(paysOff([call(56, { proven: true })]), false);
  assert.equal(paysOff([call(56, { gain_pct: 0.5 })]), false);
  assert.equal(paysOff([call(56), call(56, { proven: true, gain_pct: 0.5 })]), true);
});

test("each stretch of the cone leans to the likelier side of its horizon", () => {
  const points = cone([{ ...range(1, 1), side: call(57, { proven: true }) }, { ...range(4, 2.5), side: call(51) }, { ...range(24, 7), side: call(45) }], HOUR);
  const at = (h: number) => points.find((p) => p.time === T0 + (h - 1) * HOUR)?.lean;
  assert.deepEqual(at(0), { side: "up", proven: true });
  assert.deepEqual(at(1), { side: "up", proven: true });
  assert.equal(at(3), null); // as good as even
  assert.deepEqual(at(24), { side: "down", proven: false });
});
