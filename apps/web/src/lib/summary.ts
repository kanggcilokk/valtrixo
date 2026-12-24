// The Ringkasan page: what the owner has to do now, worked out from the other pages' data.

import { DECISION_LABEL, needsAction, sellQuantity } from "./decisions.ts";
import { followed } from "./follow.ts";
import { priceFromResult, type LadderInput } from "./ladder.ts";
import type { AlertSettings, Decision, DecisionList, GuardState, PaperMode, PaperNeed, PaperResponse, PaperTrade, RiskStatus } from "./types";

/** A problem comes before advice on a position, that before a new signal. "tidy" can wait. */
export type Rank = "problem" | "act" | "signal" | "tidy";

export interface Todo {
  key: string;
  rank: Rank;
  /** The word on the chip: JUAL SEBAGIAN, BUY, SHORT. */
  word?: string;
  title: string;
  text: string;
  ladder?: LadderInput;
  href: string;
  link: string;
  /** It has a card of its own on the page, so the list leaves it out. */
  card?: boolean;
  /** What the AI can be asked to explain. */
  subject?: string;
  /** Colour of the title: selling all, selling a part, or nothing in particular. */
  tone?: "down" | "brass" | "up";
}

const HOUR = 3_600_000;
export const NEW_FOR = 24 * HOUR;
/** Every closed 15-minute candle is checked; three missed ones are no longer a coincidence. */
const SILENT_AFTER = 50 * 60_000;

const num = (v: number) => v.toLocaleString("en-US", { maximumSignificantDigits: 6 });
const pct = (v: number) => `${v > 0 ? "+" : ""}${v.toFixed(1)}%`;

/** The levels of something that is held. ``cost`` is the average price of a coin that follows no signal. */
export function ladderOf(d: Decision, cost?: string | null): LadderInput {
  const x = d.details;
  return {
    side: x.side === "short" ? "short" : "long",
    entry: x.entry ?? (cost ? Number(cost) : null),
    stop: x.line ?? x.stop ?? null,
    targets: x.targets ?? (x.target ? [x.target] : []),
    hits: x.hits,
    price: d.price === null ? null : Number(d.price),
    from: "price",
  };
}

const coin = (symbol: string) => symbol.replace(/USDT$/, "");

function fromDecision(d: Decision): Todo {
  const c = coin(d.symbol);
  const sell = sellQuantity(d);
  const signal = followed(d);
  const spot = d.kind === "holding";
  const parts = [...d.reasons];
  if (sell && d.decision === "PARTIAL_SELL") parts.push(`Jual ${sell} ${c}.`);
  if (d.late) parts.push("Datanya telat, cek harga di Binance dulu.");
  if (spot && d.details.purpose === null) parts.push("Kalau koin ini buat jangka panjang, pilih tujuannya dulu.");
  return {
    key: `${d.market}-${d.symbol}-${d.ref_id}`,
    rank: "act",
    word: DECISION_LABEL[d.decision],
    title: `${c}${spot ? " di Spot" : " di Futures"}${signal ? `, ${signal}` : ""}`,
    text: parts.join(" "),
    ladder: ladderOf(d),
    href: spot ? `/portfolio?asset=${c}` : "/journal",
    link: spot ? (d.details.purpose === null ? "Pilih tujuannya" : "Buka di Portfolio") : "Buka Jurnal",
    subject: `held:${d.market}:${d.symbol}:${d.ref_id}`,
    tone: d.decision === "PARTIAL_SELL" ? "brass" : "down",
  };
}

/** Running signals of the last day that the owner does not follow yet. */
export function newSignals(paper: PaperResponse, now: number): { t: PaperTrade; m: PaperMode }[] {
  return paper.modes
    .flatMap((m) => m.running.map((t) => ({ t, m })))
    .filter(({ t }) => !t.followed && (t.state === "waiting" || now - Date.parse(t.signal_at) < NEW_FOR))
    .sort((a, b) => b.t.signal_at.localeCompare(a.t.signal_at));
}

const KIND = { days: "jangka pendek", weeks: "jangka panjang", trend: "ikut trend" };
const UNTIL = { days: "Ditutup paling lama 7 hari.", weeks: "Dipegang sampai trend-nya patah.", trend: "Dipegang sampai trend-nya balik arah." };

function fromSignal(t: PaperTrade, m: PaperMode): Todo {
  const base = t.entry_price ?? t.price;
  const futures = t.market === "futures";
  return {
    key: `signal-${t.id}`,
    rank: "signal",
    word: futures ? t.side.toUpperCase() : "BUY",
    title: `${coin(t.symbol)}, ${futures ? "Futures" : "Spot"} ${KIND[m.term]}`,
    text: `${t.entry_price ? "PAPER sudah masuk di" : "Harga saat sinyal"} ${num(base)}. ${UNTIL[m.term]}`,
    ladder: { side: t.side, entry: base, stop: t.stop, targets: t.targets, hits: t.hits, price: priceFromResult(t.entry_price, t.result_pct, t.side) },
    href: "/signals",
    link: "Lihat sinyalnya",
    subject: `signal:${t.id}`,
    card: m.term === "trend",
    tone: t.side === "short" ? "down" : "up",
  };
}

const ORDER = "ORDER";

/** This morning's buy orders that are still waiting. */
function fromOrders(orders: PaperTrade[]): Todo[] {
  if (!orders.length) return [];
  const names = orders.map((t) => coin(t.symbol)).join(", ");
  return [
    {
      key: `orders-${orders[0].signal_at}`,
      rank: "signal",
      word: ORDER,
      title: `Order pagi: ${names}`,
      text: `${orders.length} order beli di Spot, berlaku sampai besok 07:00 WIB. Harga pemicu, stop dan targetnya ada di Sinyal.`,
      href: "/signals",
      link: "Lihat ordernya",
      tone: "up",
    },
  ];
}

export interface Known {
  decisions: DecisionList;
  paper: PaperResponse;
  risk: RiskStatus;
  guard: GuardState | null;
  alerts: AlertSettings | null;
  workerAlive: boolean;
}

/** Everything there is to do, the most urgent first. */
export function todos(k: Known, now: number): Todo[] {
  const out: Todo[] = [];
  const system = { href: "/settings/system", link: "Buka Sistem" };
  const found = k.guard?.active ? k.guard.problems : [];
  for (const p of found) out.push({ key: `guard-${p.code}`, rank: "problem", title: "Masalah di server", text: p.text, ...system });
  const last = k.decisions.last_run_at ? Date.parse(k.decisions.last_run_at) : null;
  if (!found.some((p) => ["worker", "scanner", "signals", "signals_error", "database"].includes(p.code))) {
    if (!k.workerAlive) {
      out.push({ key: "worker", rank: "problem", title: "Worker mati", text: "Harga, sinyal dan saran jual tidak diperbarui.", ...system });
    } else if (k.decisions.enabled && (k.decisions.last_error || (last !== null && now - last > SILENT_AFTER))) {
      const why = k.decisions.last_error ?? "Sudah lebih dari 50 menit tidak ada candle yang diperiksa.";
      out.push({ key: "silent", rank: "problem", title: "Pengecekan sinyal macet", text: why, ...system });
    }
  }
  for (const a of k.risk.alerts.filter((x) => x.level === "danger")) {
    out.push({ key: a.message, rank: "problem", title: "Batas risikomu", text: a.message, href: "/journal", link: "Buka Jurnal", tone: "down" });
  }
  const acts = k.decisions.decisions.filter(needsAction);
  const all = (d: Decision) => (d.decision === "PARTIAL_SELL" ? 1 : 0);
  out.push(...[...acts].sort((a, b) => all(a) - all(b)).map(fromDecision));
  out.push(...newSignals(k.paper, now).map(({ t, m }) => fromSignal(t, m)));
  out.push(...fromOrders(k.paper.modes.flatMap((m) => m.orders)));

  const tidy = (key: string, text: string, href: string, link: string) => out.push({ key, rank: "tidy", title: "", text, href, link });
  const noCapital = Number(k.risk.settings.trading_capital) <= 0;
  for (const a of k.risk.alerts.filter((x) => x.level !== "danger")) {
    if (noCapital && a.message.startsWith("Isi modal")) tidy("capital", a.message, "/settings", "Isi modal");
    else tidy(a.message, a.message, "/journal", "Buka Jurnal");
  }
  // with advice to sell, the coin's own item already asks for it
  const unset = k.decisions.decisions.filter((d) => d.kind === "holding" && d.details.purpose === null && !needsAction(d)).map((d) => coin(d.symbol));
  if (unset.length) tidy("purpose", `Pilih tujuan buat ${unset.join(", ")}: jangka pendek, jangka panjang atau simpan. Sarannya ikut menyesuaikan.`, "/portfolio", "Pilih");
  if (k.alerts && !(k.alerts.telegram_configured && k.alerts.enabled)) {
    tidy("telegram", "Telegram belum nyambung, jadi sinyal dan saran jual cuma muncul di sini.", "/settings/telegram", "Sambungkan");
  }
  if (k.guard && !k.guard.active) tidy("guard", "Penjaga server belum jalan: kalau worker mati, tidak ada yang mengabari.", system.href, system.link);
  if (k.guard && !k.guard.backup.copies) tidy("copies", "Backup cuma ada di VPS. Kalau VPS-nya hilang, catatan transaksimu ikut hilang.", system.href, system.link);
  return out;
}

/** The one sentence at the top. "Nothing to do" is only known when everything was read ("ok") and the engine is on. */
export function headline(list: Todo[], state: "ok" | "failed" | "off"): string {
  const count = (r: Rank) => list.filter((x) => x.rank === r).length;
  const orders = list.some((x) => x.word === ORDER);
  const [problems, acts, signals] = [count("problem"), count("act"), count("signal") - Number(orders)];
  const parts = [];
  if (acts) parts.push(acts === 1 ? "1 posisi perlu kamu jual atau tutup" : `${acts} posisi perlu kamu jual atau tutup`);
  if (signals) parts.push(signals === 1 ? "ada 1 sinyal baru" : `ada ${signals} sinyal baru`);
  if (orders) parts.push("ada order pagi yang bisa dipasang");
  const rest = parts.join(", ");
  const start = (s: string) => `${s[0].toUpperCase()}${s.slice(1)}.`;
  if (problems) return rest ? `Ada masalah yang perlu dibereskan dulu. ${start(rest)}` : "Ada masalah yang perlu dibereskan dulu.";
  if (rest) return start(rest);
  if (state === "failed") return "Sebagian data tidak bisa dibaca, jadi belum tahu ada yang perlu dilakukan atau tidak.";
  return state === "off" ? "Mesin sinyal belum dinyalakan." : "Tidak ada yang perlu kamu lakukan sekarang.";
}

/** How far BTC has to rise to reach its average, from its distance below it. */
export function climb(distancePct: number): number {
  return (100 / (100 + distancePct) - 1) * 100;
}

/** Result so far in percent. A coin's own figure covers all of it, so it is left out when parts of it follow signals. */
export function resultOf(d: Decision, all: Decision[], unrealized: string | null | undefined): number | null {
  if (d.details.result_pct !== undefined) return d.details.result_pct;
  const alone = all.filter((x) => x.kind === "holding" && x.symbol === d.symbol).length === 1;
  return d.kind === "holding" && alone && unrealized != null ? Number(unrealized) : null;
}

/** Figures of one condition: "12 dari 60", "+1.2%, minimal +0.4%". */
export function needText(n: PaperNeed): string {
  if (n.code === "history") return n.met ? "Lolos" : "Belum lolos";
  if (n.have === null || n.need === null) return "Belum bisa dinilai";
  if (n.code === "days" || n.code === "trades") return `${n.have} dari ${n.need}`;
  if (n.code === "average") return `${pct(n.have)}, minimal ${n.need < 0.05 ? "di atas 0%" : pct(n.need)}`;
  return `-${n.have.toFixed(1)}%, batas -${n.need.toFixed(0)}%`;
}

/** What the days of a mode are counted in: those with a healthy market, or all of them. */
export const needLabel = (n: PaperNeed, m: Pick<PaperMode, "filtered">) => (n.code === "days" && !m.filtered ? "Hari berjalan" : NEED_LABEL[n.code]);

export const NEED_LABEL: Record<PaperNeed["code"], string> = {
  history: "Uji histori",
  days: "Hari pasar sehat",
  trades: "Trade selesai",
  average: "Rata-rata per trade",
  fall: "Penurunan terdalam",
};
