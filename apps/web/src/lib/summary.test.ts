import assert from "node:assert/strict";
import { test } from "node:test";

import { climb, headline, needText, newSignals, resultOf, todos, type Known, type Todo } from "./summary.ts";
import type { AlertSettings, Decision, DecisionList, GuardState, PaperMode, PaperResponse, PaperTrade, RiskStatus } from "./types.ts";

const NOW = Date.parse("2026-12-23T12:00:00Z");
const at = (minutesAgo: number) => new Date(NOW - minutesAgo * 60_000).toISOString();

const trade = (over: Partial<PaperTrade>): PaperTrade => ({
  id: 5,
  market: "spot",
  symbol: "SOLUSDT",
  side: "long",
  state: "waiting",
  signal_at: at(30),
  until: null,
  price: 100,
  order: false,
  limit: null,
  share_pct: 10,
  entry_price: null,
  stop: 90,
  targets: [110, 125],
  hits: [],
  potential: null,
  exit_at: null,
  exit_price: null,
  exit_reason: null,
  result_pct: null,
  followed: false,
  ...over,
});
const mode = (running: PaperTrade[], orders: PaperTrade[] = []) => ({ mode: "spot_hours", term: "days", active: true, ready: false, orders, running }) as unknown as PaperMode;
const paper = (...running: PaperTrade[]): PaperResponse => ({ enabled: true, version: "4.0-uji", modes: [mode(running)], trend: [], trials: [] });
const advice = (over: Partial<Decision>): Decision => ({
  market: "spot",
  symbol: "ETHUSDT",
  kind: "holding",
  ref_id: 0,
  decision: "HOLD",
  since: at(60),
  data_as_of: at(5),
  late: false,
  price: "3000",
  score: null,
  signal_id: null,
  reasons: ["Harga di bawah garis stop."],
  risks: [],
  details: { quantity: "2", sell_pct: null },
  ...over,
});
const risk = (over: Partial<RiskStatus> = {}) => ({ settings: { trading_capital: "1000" }, alerts: [], ...over }) as unknown as RiskStatus;
const guard: GuardState = {
  active: true,
  checked_at: at(2),
  problems: [],
  outside: false,
  outside_error: null,
  backup: { at: at(300), bytes: 1, copies: true, copy_at: at(300), copy_error: null },
};
const alerts = { telegram_configured: true, enabled: true } as AlertSettings;
const known = (over: Partial<Known> = {}, list: Decision[] = []): Known => ({
  decisions: { enabled: true, last_run_at: at(5), last_error: null, decisions: list } as unknown as DecisionList,
  paper: paper(),
  risk: risk(),
  guard,
  alerts,
  workerAlive: true,
  ...over,
});
const ranks = (list: Todo[]) => list.map((x) => x.rank);

test("nothing to do is only said when everything could be read", () => {
  const none = todos(known({}, [advice({}), advice({ kind: "pair", decision: "BUY" })]), NOW);
  assert.deepEqual(none, []);
  assert.equal(headline(none, "ok"), "Tidak ada yang perlu kamu lakukan sekarang.");
  assert.match(headline(none, "failed"), /tidak bisa dibaca/);
  assert.equal(headline(none, "off"), "Mesin sinyal belum dinyalakan.");
});

test("problems come first, then selling all, selling a part, new signals and what can wait", () => {
  const list = todos(
    known(
      {
        guard: { ...guard, problems: [{ code: "disk", text: "Disk hampir penuh.", since: at(10), told: true }], backup: { ...guard.backup, copies: false } },
        paper: paper(trade({})),
        alerts: { ...alerts, enabled: false },
        risk: risk({ settings: { trading_capital: "0" } as RiskStatus["settings"], alerts: [{ level: "warning", message: "Isi modal trading supaya ukuran posisi bisa dihitung." }] }),
      },
      [advice({ decision: "PARTIAL_SELL", details: { quantity: "2", sell_pct: 0.3 } }), advice({ kind: "position", market: "futures", ref_id: 4, decision: "CLOSE_LONG" })],
    ),
    NOW,
  );
  assert.deepEqual(ranks(list), ["problem", "act", "act", "signal", "tidy", "tidy", "tidy"]);
  assert.deepEqual([list[1].word, list[1].title], ["TUTUP LONG", "ETH di Futures"]);
  assert.match(list[2].text, /Jual 0\.6 ETH\./);
  assert.deepEqual([list[3].word, list[3].title], ["BUY", "SOL, Spot jangka pendek"]);
  assert.match(list[3].text, /Harga saat sinyal 100\./);
  assert.deepEqual(list[3].ladder?.targets, [110, 125]);
  assert.equal(headline(list, "ok"), "Ada masalah yang perlu dibereskan dulu. 2 posisi perlu kamu jual atau tutup, ada 1 sinyal baru.");
});

test("a server that stopped looking is never shown as a quiet market", () => {
  assert.deepEqual(todos(known({ workerAlive: false }), NOW).map((x) => x.title), ["Worker mati"]);
  const silent = known();
  silent.decisions.last_run_at = at(70);
  assert.deepEqual(todos(silent, NOW).map((x) => x.key), ["silent"]);
  // the guard said it already
  const told = { ...guard, problems: [{ code: "worker", text: "Worker mati.", since: at(10), told: true }] };
  assert.deepEqual(todos(known({ workerAlive: false, guard: told }), NOW).map((x) => x.key), ["guard-worker"]);
});

test("a signal is new for a day, or while its entry is open, and not once the owner follows it", () => {
  const list = [trade({ id: 1, state: "open", signal_at: at(60 * 30) }), trade({ id: 2, state: "open" }), trade({ id: 3, followed: true }), trade({ id: 4, signal_at: at(60 * 30) })];
  assert.deepEqual(newSignals(paper(...list), NOW).map((x) => x.t.id), [2, 4]);
});

test("BTC 30% below its average has to rise by more than 30%", () => {
  assert.equal(Math.round(climb(-30)), 43);
  assert.equal(Math.round(climb(-50)), 100);
});

test("a coin's own result is left out when a part of it follows a signal", () => {
  const rest = advice({});
  const part = advice({ ref_id: 7, details: { mode: "spot_hours", result_pct: 6.1 } });
  assert.equal(resultOf(rest, [rest], "12.5"), 12.5);
  assert.equal(resultOf(rest, [rest, part], "12.5"), null);
  assert.equal(resultOf(part, [rest, part], "12.5"), 6.1);
});

test("a condition says how far it is, or that it cannot be judged yet", () => {
  assert.equal(needText({ code: "days", met: false, have: 12, need: 60 }), "12 dari 60");
  assert.equal(needText({ code: "average", met: null, have: null, need: null }), "Belum bisa dinilai");
  assert.equal(needText({ code: "average", met: true, have: 1.24, need: 0 }), "+1.2%, minimal di atas 0%");
  assert.equal(needText({ code: "fall", met: true, have: 6.4, need: 24.1 }), "-6.4%, batas -24%");
});

test("a coin without a purpose asks for one, once", () => {
  const quiet = todos(known({}, [advice({ details: { purpose: null } }), advice({ details: { purpose: "long" } })]), NOW);
  assert.deepEqual(ranks(quiet), ["tidy"]);
  assert.match(quiet[0].text, /Pilih tujuan buat ETH:/);
  const sell = todos(known({}, [advice({ decision: "FULL_SELL", details: { purpose: null, quantity: "2", sell_pct: 1 } })]), NOW);
  assert.deepEqual(ranks(sell), ["act"]);
  assert.match(sell[0].text, /jangka panjang, pilih tujuannya dulu/);
  assert.equal(sell[0].link, "Pilih tujuannya");
  const chosen = todos(known({}, [advice({ decision: "FULL_SELL", details: { purpose: "short" } })]), NOW);
  assert.equal(chosen[0].link, "Buka di Portfolio");
});

test("orders that wait are one thing to do, after new signals", () => {
  const orders = [trade({ id: 7, order: true, limit: 101 }), trade({ id: 8, symbol: "BNBUSDT", order: true, limit: 851 })];
  const k = { decisions: { enabled: true, last_run_at: at(5), last_error: null, decisions: [] }, risk: risk(), guard, alerts, workerAlive: true } as unknown as Known;
  const list = todos({ ...k, paper: { ...paper(), modes: [mode([trade({ id: 9, symbol: "ETHUSDT" })], orders)] } }, NOW);
  assert.deepEqual(
    list.map((x) => [x.rank, x.word]),
    [
      ["signal", "BUY"],
      ["signal", "ORDER"],
    ],
  );
  assert.match(list[1].title, /SOL, BNB$/);
  assert.match(list[1].text, /^2 order beli/);
  assert.equal(headline(list, "ok"), "Ada 1 sinyal baru, ada order pagi yang bisa dipasang.");
  assert.equal(headline(list.slice(1), "ok"), "Ada order pagi yang bisa dipasang.");
  assert.ok(!todos({ ...k, paper: paper() }, NOW).some((x) => x.word === "ORDER"));
});
