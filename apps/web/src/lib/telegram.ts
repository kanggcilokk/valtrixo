/** Telegram messages use a little HTML. This reads it into pieces, so the page never has to insert HTML itself. */

export interface Piece {
  kind: "text" | "b" | "i" | "code" | "pre";
  text: string;
}

const KNOWN = new Set(["b", "i", "code", "pre"]);

const unescape = (t: string) => t.replaceAll("&lt;", "<").replaceAll("&gt;", ">").replaceAll("&quot;", '"').replaceAll("&amp;", "&");

/** The message without its markup. */
export function plain(html: string): string {
  return unescape(html.replace(/<[^>]*>/g, ""));
}

/** The first line is what happened, the rest is the detail. */
export function headline(html: string): { first: string; rest: string } {
  const at = html.indexOf("\n");
  return at < 0 ? { first: plain(html), rest: "" } : { first: plain(html.slice(0, at)), rest: html.slice(at + 1).replace(/^\n+/, "") };
}

export function pieces(html: string): Piece[] {
  const out: Piece[] = [];
  const open: Piece["kind"][] = [];
  for (const m of html.matchAll(/<(\/?)([a-z-]+)[^>]*>|[^<]+|</g)) {
    const [part, closes, tag] = m;
    if (tag) {
      if (!KNOWN.has(tag)) continue;
      if (closes) open.splice(open.lastIndexOf(tag as Piece["kind"]), open.includes(tag as Piece["kind"]) ? 1 : 0);
      else open.push(tag as Piece["kind"]);
      continue;
    }
    out.push({ kind: open.at(-1) ?? "text", text: unescape(part) });
  }
  // a box stands on lines of its own: the line breaks next to it would add empty ones
  out.forEach((p, i) => {
    if (p.kind !== "pre") return;
    if (i > 0) out[i - 1].text = out[i - 1].text.replace(/\n$/, "");
    if (i + 1 < out.length) out[i + 1].text = out[i + 1].text.replace(/^\n/, "");
  });
  return out.filter((p) => p.text);
}
