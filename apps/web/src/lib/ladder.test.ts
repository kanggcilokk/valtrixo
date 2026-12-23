import assert from "node:assert/strict";
import { test } from "node:test";

import { EDGE, ladder, priceFromResult, spread } from "./ladder.ts";

const long = { side: "long" as const, entry: 100, stop: 90, targets: [110, 130], hits: ["tp1"], price: 115 };

test("a long goes from the stop on the left to its last target on the right", () => {
  const l = ladder(long);
  assert.deepEqual(l?.rungs.map((r) => [r.label, r.at, r.hit]), [["Stop", 0, false], ["Entry", 25, false], ["TP1", 50, true], ["TP2", 100, false]]);
  assert.equal(l?.now?.at, 62.5);
  assert.deepEqual(l?.run, { from: 25, to: 62.5, gain: true });
  assert.deepEqual(l?.rungs.map((r) => r.away && Math.round(r.away)), [-10, null, null, 30]);
});

test("a short is mirrored: winning is still to the right", () => {
  const l = ladder({ side: "short", entry: 100, stop: 109, targets: [94, 87], price: 97 });
  assert.deepEqual(l?.rungs.map((r) => r.label), ["Stop", "Entry", "TP1", "TP2"]);
  assert.equal(l?.rungs[0].at, 0);
  assert.equal(l?.rungs[3].at, 100);
  assert.ok(l?.run?.gain && l.now && Math.round(l.now.away ?? 0) === 3);
});

test("a price below the stop stays on the line, and a loss runs to the left", () => {
  const l = ladder({ ...long, hits: [], price: 85 });
  assert.equal(l?.now?.at, 0);
  assert.ok(l && l.rungs[0].at > 0 && l.run && !l.run.gain);
});

test("a stop that moved to the entry is one mark, not two", () => {
  assert.deepEqual(ladder({ ...long, stop: 100 })?.rungs.map((r) => r.label), ["Stop di entry", "TP1", "TP2"]);
});

test("without targets there is room above the price; without a stop there is nothing to draw", () => {
  const l = ladder({ ...long, targets: [], hits: [] });
  assert.ok(l?.now && l.now.at < 80);
  assert.equal(ladder({ ...long, stop: null }), null);
  assert.equal(ladder({ side: "long", entry: 100, stop: 100, targets: [], price: 100 }), null);
});

test("what is held counts from the price now, a target that was reached no longer", () => {
  const l = ladder({ ...long, from: "price", price: 120 });
  assert.deepEqual(l?.rungs.map((r) => r.away && Math.round(r.away)), [-25, null, null, 8]);
  assert.equal(Math.round(l?.now?.away ?? 0), 20);
});

test("four labels never lie on each other or outside the line", () => {
  // the box a label covers: from its place when aligned to an end, around it otherwise
  const box = (x: number, w: number) => (x < EDGE ? [x, x + w] : x > 100 - EDGE ? [x - w, x] : [x - w / 2, x + w / 2]);
  for (const width of [13, 24]) {
    for (const at of [[0, 1, 4, 100], [0, 3, 97, 100], [0, 40, 55, 100], [0, 74], [0, 50, 100], [0, 90, 95, 100]]) {
      const got = spread(at, width).map((x) => box(x, width));
      assert.ok(got[0][0] >= 0 && got[got.length - 1][1] <= 100.001, `${at} ${width}: ${JSON.stringify(got)}`);
      got.forEach((b, i) => assert.ok(i === 0 || b[0] >= got[i - 1][1] - 0.001, `${at} ${width}: ${JSON.stringify(got)}`));
    }
  }
});

test("the price of a PAPER trade follows from its result", () => {
  assert.equal(priceFromResult(100, 5, "long"), 105);
  assert.equal(priceFromResult(100, 5, "short"), 95);
  assert.equal(priceFromResult(null, 5, "long"), null);
});
