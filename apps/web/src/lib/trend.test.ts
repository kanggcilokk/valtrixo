import assert from "node:assert/strict";
import { test } from "node:test";

import { lossAtStop, trendCards, trendMode, TREND_MODE } from "./trend.ts";
import type { PaperMode, PaperResponse, PaperTrade, TrendCoin } from "./types";

const btc: TrendCoin = {
  symbol: "BTCUSDT",
  at: "2026-12-24T00:00:00Z",
  close: 47_000,
  averages: [
    { days: 20, value: 47_200, side: "short" },
    { days: 50, value: 59_000, side: "short" },
    { days: 100, value: 70_500, side: "short" },
  ],
  agreed: "short",
  agreed_days: 2,
  late: false,
  long_above: 71_900,
  short_below: null,
  out_long: null,
  out_short: 60_180,
};
const eth: TrendCoin = { ...btc, symbol: "ETHUSDT", close: 1500, agreed: null, long_above: 2160, short_below: 1430, out_short: 1760 };
const short = { id: 1, symbol: "BTCUSDT", side: "short", state: "open", entry_price: 47_100, price: 47_000, stop: 52_000, share_pct: 14, exit_reason: null } as PaperTrade;
const mode = { mode: TREND_MODE, active: true, passed: true, running: [short], finished: [] } as unknown as PaperMode;
const paper = { enabled: true, modes: [mode], trend: [btc, eth] } as unknown as PaperResponse;

test("the cards are there only once the mode may trade", () => {
  assert.equal(trendMode(paper), mode);
  const stopped = { ...mode, active: false };
  assert.equal(trendMode({ ...paper, modes: [stopped] }), stopped); // its trade still runs
  assert.equal(trendMode({ ...paper, modes: [{ ...stopped, running: [] }] }), null);
  assert.equal(trendMode({ ...paper, enabled: false }), null);
  assert.equal(trendMode(null), null);
});

test("a running trade names the close that ends it, a waiting coin the closes that start one", () => {
  const [a, b] = trendCards(paper, mode);
  assert.equal(a.word, "SHORT");
  assert.deepEqual(a.turns, [{ what: "Tutup kalau tutup harian di atas", price: 60_180 }]);
  assert.equal(b.word, "TUNGGU");
  assert.deepEqual(
    b.turns.map((t) => t.price),
    [1430, 2160], // the nearest first
  );
  assert.match(b.note, /belum sepakat/);
  assert.ok(Math.abs((lossAtStop(short) ?? 0) - 1.456) < 0.01);
});

test("after a stop it says why it does not go back in", () => {
  const stopped = { ...short, state: "closed", exit_reason: "stop" } as PaperTrade;
  const [a] = trendCards(paper, { ...mode, running: [], finished: [stopped] });
  assert.equal(a.word, "TUNGGU");
  assert.match(a.note, /masih SHORT, tapi trade terakhir kena stop/);
  const [c] = trendCards(paper, { ...mode, running: [], finished: [] });
  assert.match(c.note, /sepakat SHORT\. Masuknya di pengecekan berikutnya/);
});

test("a trend that has run for long is left alone, whoever is not in it", () => {
  const old = { ...paper, trend: [{ ...btc, agreed_days: 45, late: true }] };
  assert.match(trendCards(old, { ...mode, running: [] })[0].note, /sudah jalan 45 hari\. Mode ini cuma masuk di awal trend/);
  assert.match(trendCards(old, mode)[0].note, /Kalau belum ikut, tunggu yang berikutnya/);
  assert.equal(trendCards(old, { ...mode, running: [{ ...short, followed: true }] })[0].note, "");
});
