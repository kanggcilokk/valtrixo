import assert from "node:assert/strict";
import { test } from "node:test";

import { halfWidth, signedPct } from "./forecast.ts";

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
