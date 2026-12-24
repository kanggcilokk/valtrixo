import assert from "node:assert/strict";
import { test } from "node:test";

import { between, cadence, days, paperMarket, percent0, trialState, waitingNote } from "./paper.ts";
import type { PaperMode } from "./types.ts";

const mode = (x: Partial<PaperMode>): PaperMode => ({
  mode: "spot_days",
  market: "spot",
  term: "days",
  passed: true,
  every_hours: 1,
  filtered: true,
  active: true,
  started_at: null,
  checked: null,
  strong: null,
  distance_pct: null,
  since: null,
  note: null,
  results: { closed: 0, win_rate: null, average_pct: null, return_pct: 0, max_drawdown_pct: 0 },
  expected: null,
  ready: false,
  needs: [],
  orders: [],
  listed_at: null,
  running: [],
  finished: [],
  ...x,
});

test("a range of potential reads as one figure when both ends round to the same", () => {
  assert.equal(between(4.6, 17.2), "+5% sampai +17%");
  assert.equal(between(-5.2, -4.9), "sekitar -5%");
  assert.equal(percent0(-0.2), "0%");
  assert.equal(days([0.4, 1.2]), "1 hari");
  assert.equal(days([2.6, 7]), "3 sampai 7 hari");
  assert.equal(cadence({ every_hours: 1 }), "dicek tiap jam");
  assert.match(cadence({ every_hours: 24 }), /sekali sehari/);
  assert.match(cadence({ mode: "spot_orders", every_hours: 1 }), /^order pagi 07:00 WIB/);
});

test("the page says why nothing is bought, or what is still missing", () => {
  const weak = paperMarket([mode({ strong: false, distance_pct: -30.4, since: "2026-11-13T00:00:00Z" })]);
  assert.match(weak.text, /30% di bawah rata-rata 200 harinya, sejak 13 November 2026/);
  assert.match(weak.then, /tetap USDT/);
  // BTC and ETH, long or short, do not wait for the market
  const both = paperMarket([mode({ strong: false, distance_pct: -30.4 }), mode({ mode: "futures_trend", filtered: false })]);
  assert.match(both.then, /LONG\/SHORT di BTC dan ETH tetap jalan/);
  assert.match(paperMarket([mode({ strong: true, distance_pct: 4 })]).then, /boleh membuka/);
  assert.match(paperMarket([mode({})]).text, /belum mulai/);
  assert.match(paperMarket([mode({ passed: false })]).text, /Belum ada mode yang lolos/);
});

test("a trade says what it waits for", () => {
  assert.match(waitingNote({ state: "waiting", until: "2026-12-24T04:00:00Z", hits: [] }, "days"), /zona entry, sampai/);
  assert.equal(waitingNote({ state: "waiting", until: null, hits: [] }, "weeks"), "Dibeli di candle berikutnya");
  assert.equal(waitingNote({ state: "open", until: null, hits: ["tp1"] }, "days"), "TP1 tercapai");
});

test("the trial without the filter says whether it runs, waits or has nothing to do", () => {
  assert.match(trialState([mode({ passed: false })]), /setelah uji histori berikutnya/);
  assert.match(trialState([mode({ strong: null })]), /candle berikutnya/);
  assert.match(trialState([mode({ strong: false })]), /uji ini jalan/);
  assert.match(trialState([mode({ strong: true })]), /tidak membuka trade/);
});
