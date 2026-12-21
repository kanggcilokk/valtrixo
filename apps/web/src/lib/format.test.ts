// Run with: pnpm test (Node's built-in test runner with type stripping; no extra dependency).
import assert from "node:assert/strict";
import { test } from "node:test";

import {
  ago,
  avgPrice,
  bps,
  compactNumber,
  decimalsOf,
  direction,
  percent,
  price,
  secondsSince,
  trimDecimal,
  usdt,
  utcTime,
} from "./format.ts";

test("price keeps exchange decimals and groups thousands", () => {
  assert.equal(price("64123.45000000"), "64,123.45");
  assert.equal(price("0.00001234"), "0.00001234");
  assert.equal(price("1000000"), "1,000,000");
  assert.equal(price("-1234.50"), "-1,234.5");
  assert.equal(price(null), "—");
});

test("usdt rounds amounts to the cent", () => {
  assert.equal(usdt("158.3861"), "158.39");
  assert.equal(usdt("-13.28"), "-13.28");
  assert.equal(usdt("1234567.5"), "1,234,567.50");
  assert.equal(usdt(null), "—");
});

test("trimDecimal and decimalsOf", () => {
  assert.equal(trimDecimal("1.2300"), "1.23");
  assert.equal(trimDecimal("5.000"), "5");
  assert.equal(decimalsOf("0.01000000"), 2);
  assert.equal(decimalsOf("1.00000000"), 0);
  assert.equal(decimalsOf(null, 4), 4);
});

test("percent, bps, direction and compact volume", () => {
  assert.equal(percent("4.1789"), "+4.18%");
  assert.equal(percent("-0.5"), "-0.50%");
  assert.equal(percent("0"), "0.00%");
  assert.equal(bps("3.456"), "3.46 bps");
  assert.equal(bps("15.04"), "15.0 bps");
  assert.equal(direction("-1"), "down");
  assert.equal(direction("0"), "flat");
  assert.equal(compactNumber("2000000000"), "2B");
  assert.equal(compactNumber("abc"), "—");
});

test("relative and UTC time", () => {
  assert.equal(ago(3), "baru saja");
  assert.equal(ago(42), "42 dtk lalu");
  assert.equal(ago(600), "10 mnt lalu");
  assert.equal(ago(null), "—");
  assert.equal(secondsSince("2026-01-01T00:00:00Z", Date.parse("2026-01-01T00:01:00Z")), 60);
  assert.equal(secondsSince("2026-01-01T00:00:00Z", null), null);
  assert.equal(utcTime(1_704_067_200_000), "2024-01-01 00:00 UTC");
});

test("average price keeps a readable number of decimals", () => {
  assert.equal(avgPrice("188.688688688689"), "188.6887");
  assert.equal(avgPrice("94945"), "94,945");
  assert.equal(avgPrice("0.000012345678912"), "0.00001235");
  assert.equal(avgPrice(null), "—");
});
