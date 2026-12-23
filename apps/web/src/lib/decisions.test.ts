import assert from "node:assert/strict";
import { test } from "node:test";

import { decisionTone, needsAction, rText, sellQuantity } from "./decisions.ts";
import type { Decision } from "./types.ts";

const base: Decision = {
  market: "spot",
  symbol: "ETHUSDT",
  kind: "holding",
  ref_id: 0,
  decision: "HOLD",
  since: "2026-12-23T00:00:00Z",
  data_as_of: "2026-12-23T00:00:00Z",
  late: false,
  price: "100",
  score: null,
  signal_id: null,
  reasons: [],
  risks: [],
  details: { quantity: "2.5", sell_pct: null },
};

test("only selling or closing something held needs action", () => {
  assert.equal(needsAction(base), false);
  assert.equal(needsAction({ ...base, decision: "PARTIAL_SELL" }), true);
  assert.equal(needsAction({ ...base, kind: "position", decision: "HOLD_SHORT" }), false);
  assert.equal(needsAction({ ...base, kind: "position", decision: "CLOSE_SHORT" }), true);
  assert.equal(needsAction({ ...base, kind: "pair", decision: "BUY" }), false);
});

test("the quantity to sell is the advised share of what is held", () => {
  assert.equal(sellQuantity(base), null);
  assert.equal(sellQuantity({ ...base, details: { quantity: "2.5", sell_pct: 0.3 } }), "0.75");
  assert.equal(sellQuantity({ ...base, details: { quantity: "0.00012345", sell_pct: 1 } }), "0.00012345");
});

test("words and figures", () => {
  assert.equal(decisionTone("FULL_SELL"), "text-down");
  assert.equal(decisionTone("HOLD"), "");
  assert.equal(rText(0.168), "+0.17R");
  assert.equal(rText(-0.13), "-0.13R");
  assert.equal(rText(null), "—");
});
