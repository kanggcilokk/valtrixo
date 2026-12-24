import assert from "node:assert/strict";
import { test } from "node:test";

import { about, afterChoice, big, costNote, count, marketText, marketTitle, place, rangeName, signedPct, wayRows, whyNot } from "./purpose.ts";
import type { CoinOutlook, Decision } from "./types.ts";

const market = { kind: "cheap", hold: true, since: "2026-12-05T00:00:00Z", distance_pct: -34.4, mvrv: 0.969 } as const;

test("the market reads as one sentence", () => {
  assert.equal(marketText(market), "BTC 34% di bawah rata-rata 200 harinya, dan harganya 0,97x harga beli rata-rata semua pemiliknya.");
  assert.match(marketText({ ...market, distance_pct: 12, mvrv: null }), /12% di atas .* telat/);
  assert.deepEqual(
    (["healthy", "cheap", "weak", "unknown"] as const).map((kind) => marketTitle({ ...market, kind }).tone),
    ["up", "brass", "down", "plain"],
  );
});

test("figures are short and never a negative zero", () => {
  assert.deepEqual([signedPct(-0.3), signedPct(4.26, 1), signedPct(-31.6)], ["0%", "+4,3%", "-32%"]);
  assert.deepEqual([big(1.352e12), big(3.5e10), big(2.13e9), big(4.2e8)], ["$1,35 triliun", "$35 miliar", "$2,1 miliar", "$420 juta"]);
  assert.deepEqual([count(637_727), count(1_250_000), count(812)], ["638 ribu", "1,3 juta", "812"]);
  assert.deepEqual([about(68412.33), about(0.352149)], ["68,410", "0.3521"]);
  assert.deepEqual([rangeName(90), rangeName(180), rangeName(365)], ["3 bulan lagi", "6 bulan lagi", "1 tahun lagi"]);
});

test("a price lies on the range by its factor", () => {
  assert.equal(place(50, 200, 100), 50);
  assert.equal(place(50, 200, 500), 100);
  const r = { days: 365, low: 50, high: 200, inside: 0.84 };
  assert.equal(costNote(r, 250), "Harga rata-ratamu 250 di atas rentang 1 tahun.");
  assert.match(costNote(r, 90) ?? "", /masih di dalam/);
  assert.equal(costNote(r, null), null);
  assert.equal(costNote(undefined, 90), null);
});

test("the three ways of leaving are shown only when all were measured", () => {
  const w = { average_pct: 55.5, middle_pct: 0.4, worst_tenth_pct: -68.7, won: 0.5, fall_pct: 67 };
  const base = { verdict: "failed", checks: [], from: 0, to: 1, buys: 900, coins: 60, spells: [] } as const;
  const rows = wayRows({ ...base, checks: [], spells: [], ways: { hold: w, general: { ...w, average_pct: 5.9 }, long: w } });
  assert.deepEqual(rows.map((x) => x.name), ["Simpan terus", "Aturan jangka pendek", "Aturan jangka panjang"]);
  assert.deepEqual(rows[1], { name: "Aturan jangka pendek", average: "+6%", middle: "0%", worst: "-69%" });
  assert.deepEqual(wayRows({ ...base, checks: [], spells: [], ways: { hold: w } }), []);
  assert.deepEqual(wayRows(null), []);
});

test("a verdict says what it lacks", () => {
  const checks = [
    { code: "enough", passed: true },
    { code: "halves", passed: false },
  ];
  assert.match(whyNot({ checks } as unknown as CoinOutlook["test"]) ?? "", /karena di salah satu paruh waktu/);
  assert.equal(whyNot({ checks: [checks[0]] } as unknown as CoinOutlook["test"]), null);
  assert.equal(whyNot(null), null);
});

test("advice for a former purpose is held back until it is new", () => {
  const sell = (details: Decision["details"], symbol = "ETHUSDT") =>
    ({ kind: "holding", symbol, decision: "FULL_SELL", reasons: ["x"], risks: ["y"], details }) as unknown as Decision;
  const eth = (purpose: "short" | "long" | "keep" | null) => [{ asset: "ETH", purpose }];
  const [changed] = afterChoice([sell({ purpose: null, line: 5, quantity: "2", sell_pct: 1 })], eth("long"));
  assert.equal(changed.decision, "HOLD");
  assert.match(changed.reasons[0], /dihitung ulang/);
  assert.deepEqual(changed.details, { quantity: "2", purpose: "long" });
  // the same purpose, none chosen, another coin, or a position that follows a signal: as it is
  for (const [d, purpose] of [
    [sell({ purpose: "short" }), "short"],
    [sell({}), null],
    [sell({ purpose: null }, "SOLUSDT"), "long"],
    [sell({ mode: "spot_hours" }), "long"],
  ] as const) {
    assert.equal(afterChoice([d], eth(purpose))[0], d);
  }
});
