import assert from "node:assert/strict";
import { test } from "node:test";

import { headline, pieces, plain } from "./telegram.ts";

const MESSAGE = "🟢 <b>BUY ETH</b> (PAPER)\nSpot, jangka pendek.\n\n<pre>Stop  90\nTP1  120</pre>\nJual 30%.\n\n<i>A &amp; B</i>";

test("the first line stands alone", () => {
  assert.deepEqual(headline(MESSAGE).first, "🟢 BUY ETH (PAPER)");
  assert.ok(headline(MESSAGE).rest.startsWith("Spot, jangka pendek."));
  assert.deepEqual(headline("<b>x</b>"), { first: "x", rest: "" });
});

test("a message becomes pieces, with a box on its own lines", () => {
  assert.deepEqual(pieces(headline(MESSAGE).rest), [
    { kind: "text", text: "Spot, jangka pendek.\n" },
    { kind: "pre", text: "Stop  90\nTP1  120" },
    { kind: "text", text: "Jual 30%.\n\n" },
    { kind: "i", text: "A & B" },
  ]);
});

test("unknown, unclosed and escaped tags are harmless", () => {
  assert.deepEqual(pieces("BUY</b> <blockquote expandable>x</blockquote>"), [
    { kind: "text", text: "BUY" },
    { kind: "text", text: " " },
    { kind: "text", text: "x" },
  ]);
  assert.equal(plain("<b>a</b> &lt;script&gt;"), "a <script>");
  assert.deepEqual(pieces("&lt;script&gt;"), [{ kind: "text", text: "<script>" }]);
});
