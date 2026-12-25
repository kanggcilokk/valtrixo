import assert from "node:assert/strict";
import { test } from "node:test";

import { answer, conditionWords, flow, grouped, groupName, missing, stateWord } from "./opportunities.ts";
import type { OpportunityEvaluation, OpportunityFilter, OpportunityFlow, OpportunityResults } from "./types.ts";

const results = (closed: number, mean: number | null = null): OpportunityResults => ({
  found: closed + 5,
  closed,
  weeks: 4,
  enough: closed >= 30,
  win_rate: mean === null ? null : 0.4,
  mean_r: mean,
  low_r: mean,
  high_r: mean,
  profit_factor: mean === null ? null : 0.8,
  average_pct: mean,
  fall_r: mean === null ? null : 3,
});
const flowOf = (over: Partial<OpportunityFlow> = {}): OpportunityFlow => ({
  found: 0,
  entered: 0,
  missed: 0,
  running: 0,
  closed: 0,
  ends: { stop: 0, breakeven: 0, target: 0, time: 0, trend: 0, gone: 0 },
  ...over,
});
const filter = (over: Partial<OpportunityFilter> = {}): OpportunityFilter => ({
  by: "engine",
  by_name: "Mesin lama v1.0",
  code: "score",
  name: "Skor di bawah minimal",
  kind: "bukti",
  refused: 80,
  alone: results(62, 0.1),
  verdict: "few",
  conditions: [
    { code: "trades", met: false, have: 62, need: 100 },
    { code: "weeks", met: false, have: 5, need: 12 },
    { code: "earned", met: null, have: null, need: null },
    { code: "not_worse", met: null, have: null, need: null },
  ],
  ...over,
});
const evaluation = (over: Partial<OpportunityEvaluation>): OpportunityEvaluation => ({
  needs: { shown: 30, trades: 100, weeks: 12 },
  verdict: "early",
  issued: results(0),
  refused: results(23),
  funnel: { issued: flowOf(), refused: flowOf(), by_way: {} },
  filters: [filter()],
  others: [],
  groups: { strategy: [], side: [], trend: [], volatility: [], timeframe: [], category: [] },
  first_at: null,
  tracker: { enabled: true, running: true, looked_until: null, failed: 0 },
  categories: { enabled: false, listed: 0, complete: 0 },
  ...over,
});

test("the answer never gives an average before there are thirty", () => {
  const early = answer(evaluation({}));
  assert.equal(early.title, "Belum bisa dinilai");
  assert.match(early.text, /Baru 23 .* mulai dari 30/);
  assert.doesNotMatch(early.text, /R\b/);
  const fine = answer(evaluation({ verdict: "fine", refused: results(210, -0.31) }));
  assert.match(fine.text, /^210 peluang .* rata-rata -0\.31R\. .* butuh 12 minggu data\.$/);
  assert.doesNotMatch(answer(evaluation({ verdict: "fine", refused: results(210, -0.31), filters: [filter({ verdict: "keep" })] })).text, /minggu/);
  const both = answer(evaluation({ verdict: "watch", refused: results(210, 0.1), issued: results(40, 0.25) }));
  assert.match(both.text, /\+0\.10R, yang jadi sinyal \+0\.25R\./);
});

test("a filter that is worth a review is named, with what it takes to loosen it", () => {
  const review = filter({ verdict: "review" });
  const one = answer(evaluation({ verdict: "review", refused: results(200, 0.2), filters: [review, filter()] }));
  assert.equal(one.title, "Satu filter perlu ditinjau");
  assert.match(one.text, /“Skor di bawah minimal” \(Mesin lama v1\.0\) menolak .* uji histori dan persetujuanmu/);
  const two = answer(evaluation({ verdict: "review", refused: results(200, 0.2), filters: [review, { ...review, name: "Spread" }] }));
  assert.equal(two.title, "2 filter perlu ditinjau");
  assert.match(two.text, /minimal” \(Mesin lama v1\.0\) dan “Spread” \(Mesin lama v1\.0\) menolak/);
});

test("what is missing before a filter can be judged", () => {
  assert.equal(missing(filter()), "62 dari 100 selesai, 5 dari 12 minggu");
  const conditions = filter().conditions.map((c) => (c.code === "trades" ? { ...c, met: true, have: 140 } : c));
  assert.equal(missing(filter({ conditions })), "5 dari 12 minggu");
  assert.deepEqual(
    conditionWords(filter()).map((c) => c.note),
    ["62", "5 minggu", "menunggu data", "belum bisa dibandingkan"],
  );
  const judged = filter({
    conditions: [
      { code: "earned", met: true, have: 0.05, need: 0 },
      { code: "not_worse", met: false, have: 0.2, need: 0.4 },
    ],
  });
  assert.deepEqual(
    conditionWords(judged).map((c) => c.note),
    ["batas bawah +0.05R", "+0.20R lawan +0.40R"],
  );
});

test("the flow leaves out ways to end that never happened", () => {
  const refused = flowOf({ found: 104, running: 60, missed: 21, closed: 23, ends: { stop: 20, breakeven: 0, target: 3, time: 0, trend: 0, gone: 0 } });
  assert.deepEqual(
    flow(flowOf(), refused).map((r) => [r.label, r.refused]),
    [
      ["Ditemukan", 104],
      ["Batal sebelum entry", 21],
      ["Masih berjalan", 60],
      ["Selesai", 23],
      ["Kena target atau trailing stop", 3],
      ["Kena stop loss", 20],
    ],
  );
});

test("groups have names, and refused and issued stay apart", () => {
  assert.equal(groupName("side", { value: "futures:short" }), "Futures SHORT");
  assert.equal(groupName("strategy", { value: "x", name: "Trend 1D" }), "Trend 1D");
  assert.equal(groupName("timeframe", { value: "1d" }), "1D");
  const groups = evaluation({}).groups;
  groups.trend = [
    { value: "bullish", issued: { ...results(0), found: 0 }, refused: results(3) },
    { value: "bearish", issued: results(2), refused: results(9) },
  ];
  const e = evaluation({ groups });
  assert.deepEqual(
    grouped(e, "trend", "refused").map((g) => g.name),
    ["Turun", "Naik"],
  );
  assert.deepEqual(
    grouped(e, "trend", "issued").map((g) => g.name),
    ["Turun"],
  );
});

test("every state in words", () => {
  const s = (state: "waiting" | "open" | "closed" | "missed", exit_reason: string | null = null, hits: string[] = []) => stateWord({ state, exit_reason, hits, waits_for: null });
  assert.equal(s("waiting"), "Menunggu entry");
  assert.equal(s("open", null, ["tp1"]), "Berjalan, TP1 tercapai");
  assert.equal(s("closed", "tp3"), "Semua target tercapai");
  assert.equal(s("closed", "stop"), "Kena stop loss");
  assert.equal(s("missed", "zone"), "Tidak pernah masuk zona entry");
});
