"use client";

import Link from "next/link";
import { useState } from "react";

import { PageHeader } from "@/components/PageHeader";
import { Empty, ErrorNote, Loading } from "@/components/States";
import { ago, usdt, when } from "@/lib/format";
import type {
  DecisionList,
  LiveSignal,
  LiveStrategiesResponse,
  RiskStatus,
  SignalDetail,
  SignalList,
  SignalState,
} from "@/lib/types";
import { useApi, useNow } from "@/lib/useApi";

import { EngineNote, Held, Pairs, Score } from "./decisions";
import { PaperModes } from "./paper-modes";

export const STATE_WORDS: Record<SignalState, string> = {
  CANDIDATE: "Kandidat",
  PENDING_ENTRY: "Menunggu harga di zona entry",
  ACTIVE: "Masuk di candle berikutnya",
  TRIGGERED: "Posisi berjalan",
  TP1: "TP1 tercapai",
  TP2: "TP2 tercapai",
  TP3: "TP3 tercapai",
  COMPLETED: "Selesai",
  STOPPED: "Kena stop loss",
  EXPIRED: "Waktu habis",
  INVALIDATED: "Batal sebelum entry",
};
const STATE_EDGE: Partial<Record<SignalState, string>> = {
  PENDING_ENTRY: "border-brass",
  ACTIVE: "border-brass",
  TRIGGERED: "border-paper",
  TP1: "border-up",
  TP2: "border-up",
  TP3: "border-up",
};
const CLOSED: SignalState[] = ["COMPLETED", "STOPPED", "EXPIRED", "INVALIDATED"];

/** Prices come as decimal strings or floats from the paper position; show up to 7 significant digits. */
function px(v: string | number | null | undefined): string {
  if (v === null || v === undefined || v === "") return "—";
  return Number(v).toLocaleString("en-US", { maximumSignificantDigits: 7 });
}
function pctFrom(target: string | number | null | undefined, base: string | number | null | undefined): string {
  if (target == null || base == null || Number(base) === 0) return "";
  const v = (Number(target) / Number(base) - 1) * 100;
  return `${v > 0 ? "+" : ""}${v.toFixed(2)}%`;
}
function signed(v: string | number | null | undefined, suffix: string, digits = 2): { text: string; cls: string } {
  if (v === null || v === undefined) return { text: "—", cls: "" };
  const n = Number(v);
  return { text: `${n > 0 ? "+" : ""}${n.toFixed(digits)}${suffix}`, cls: n > 0 ? "text-up" : n < 0 ? "text-down" : "" };
}

/* ----------------------------------------------------------------------------------- engine status */
function EngineStatus({ engine }: { engine: LiveStrategiesResponse["engine"] }) {
  const now = useNow(10_000);
  if (engine.last_error) return <span className="text-down">Cek sinyal gagal: {engine.last_error}</span>;
  if (!engine.last_run_at) return <span>Worker belum memeriksa candle apa pun.</span>;
  const secs = now ? (now - new Date(engine.last_run_at).getTime()) / 1000 : null;
  const stale = engine.details.stale ?? [];
  const futuresStale = engine.details.futures_stale ?? [];
  const futuresError = engine.details.futures_error;
  const bar = engine.last_bar_open
    ? new Date(engine.last_bar_open).toLocaleTimeString("id-ID", { hour: "2-digit", minute: "2-digit" })
    : "—";
  return (
    <span>
      Candle {bar} diperiksa {ago(secs)}
      {stale.length ? <span className="text-brass"> · {stale.length} pair dilewati karena datanya telat</span> : null}
      {futuresStale.length ? (
        <span className="text-brass" title={futuresStale.join(", ")}>
          {" "}
          · {futuresStale.length} kontrak futures menunggu karena candle futures-nya telat
        </span>
      ) : null}
      {futuresError ? <span className="block text-down">Futures: {futuresError}</span> : null}
    </span>
  );
}

/* ------------------------------------------------------------------------------------- risk today */
function RiskToday() {
  const risk = useApi<RiskStatus>("risk/status", 30_000);
  const r = risk.data;
  if (!r) return null;
  const pnl = Number(r.realized_pnl_today);
  return (
    <div className="space-y-2 border-y border-rule py-3">
      <dl className="num flex flex-wrap gap-x-8 gap-y-2">
        <div className="flex gap-2">
          <dt className="text-muted">Posisi terbuka</dt>
          <dd>
            {r.open_positions} dari {r.settings.max_open_positions}
          </dd>
        </div>
        <div className="flex gap-2">
          <dt className="text-muted">Hasil hari ini</dt>
          <dd className={pnl > 0 ? "text-up" : pnl < 0 ? "text-down" : ""}>{usdt(r.realized_pnl_today)} USDT</dd>
        </div>
        <div className="flex gap-2">
          <dt className="text-muted">Batas rugi harian terpakai</dt>
          <dd>{r.daily_loss_used_pct ? `${r.daily_loss_used_pct}%` : "0%"}</dd>
        </div>
        <div className="flex gap-2">
          <dt className="text-muted">Kalah beruntun</dt>
          <dd>{r.consecutive_losses}</dd>
        </div>
      </dl>
      {r.alerts.map((a) => (
        <p key={a.message} className={a.level === "danger" ? "text-down" : "text-brass"}>
          {a.message}
        </p>
      ))}
    </div>
  );
}

/* -------------------------------------------------------------------------------------- open signals */
function Events({ id }: { id: number }) {
  const res = useApi<SignalDetail>(`signals/${id}`);
  if (res.loading && !res.data) return <Loading label="Memuat riwayat" />;
  if (res.error) return <ErrorNote message={res.error} />;
  return (
    <ol className="mt-2 space-y-1">
      {(res.data?.events ?? []).map((e) => (
        <li key={`${e.occurred_at}-${e.to_state}`} className="num grid grid-cols-[7.5rem_1fr] gap-3">
          <span className="text-muted">{when(e.occurred_at)}</span>
          <span>
            {STATE_WORDS[e.to_state as SignalState] ?? e.to_state}
            <span className="text-muted"> · {e.reason}</span>
          </span>
        </li>
      ))}
    </ol>
  );
}

function journalHref(s: LiveSignal): string {
  const q = new URLSearchParams({
    symbol: s.symbol,
    entry: String(s.entry_price ?? s.price_at_signal ?? ""),
    qty: s.sizing?.quantity ?? "",
    stop: String(s.current_stop ?? s.stop_loss ?? ""),
    tp: s.take_profits[0] ?? "",
    signal: String(s.id),
    setup: s.strategy_name,
    ...(s.market === "futures"
      ? { market: "futures", side: s.side, leverage: String(s.sizing?.leverage ?? "") }
      : {}),
  });
  return `/journal?${q.toString()}`;
}

/** BUY for Spot; LONG or SHORT for futures. */
function Direction({ s }: { s: LiveSignal }) {
  const short = s.market === "futures" && s.side === "short";
  return (
    <span className={short ? "text-down" : "text-up"}>
      {s.market === "futures" ? (short ? "SHORT" : "LONG") : "BUY"}
      <span className="text-muted"> · {s.market === "futures" ? "Futures" : "Spot"}</span>
    </span>
  );
}

/** What only the decision engine's signals have: the entry zone's time limit, risks, forecast and score. */
function EngineDetail({ s }: { s: LiveSignal }) {
  const [open, setOpen] = useState(false);
  const ranges = s.forecast?.ranges ?? [];
  const pc = (v: number) => `${v > 0 ? "+" : ""}${v.toFixed(1)}%`;
  return (
    <div className="mt-3 max-w-prose space-y-2">
      {s.state === "PENDING_ENTRY" ? (
        <p>
          Masuk hanya kalau harga ada di zona entry, paling lambat <span className="num">{when(s.entry_until)}</span>. Lewat itu, jangan dikejar.
        </p>
      ) : null}
      {s.risks.length ? <p className="text-brass">{s.risks.join(" ")}</p> : null}
      {ranges.length ? (
        <p className="num text-muted">
          Rentang forecast 80%: {ranges.map((r) => `${r.horizon} ${pc(r.lower_pct)} sampai ${pc(r.upper_pct)}`).join(", ")}.{" "}
          {s.forecast?.agreement === "with"
            ? "Arah yang terbukti: searah."
            : s.forecast?.agreement === "against"
              ? "Arah yang terbukti: berlawanan."
              : "Arahnya belum terbukti, jadi tidak ikut dihitung."}
        </p>
      ) : null}
      {s.score_breakdown ? (
        <div>
          <button
            type="button"
            aria-expanded={open}
            onClick={() => setOpen((x) => !x)}
            className="text-muted underline decoration-faint underline-offset-4 hover:text-paper"
          >
            Skor {s.score.toFixed(0)} dari 100{open ? "" : ": lihat rinciannya"}
          </button>
          {open ? (
            <>
              <Score card={s.score_breakdown} />
              <p className="mt-1 text-xs text-faint">Skor membandingkan setup. Itu bukan peluang menang.</p>
            </>
          ) : null}
        </div>
      ) : null}
    </div>
  );
}

function OpenSignal({ s }: { s: LiveSignal }) {
  const [history, setHistory] = useState(false);
  const engine = s.source === "engine";
  const base = s.entry_price ?? s.price_at_signal;
  const plan = s.exit_plan;
  const stop = s.current_stop ?? s.stop_loss;
  const movedToEntry = s.entry_price !== null && s.current_stop !== null && Math.abs(s.current_stop - s.entry_price) < 1e-9;
  const short = s.side === "short";
  return (
    <article className={`border-l-2 pl-4 ${STATE_EDGE[s.state] ?? "border-rule-strong"}`}>
      <div className="flex flex-wrap items-baseline justify-between gap-x-4 gap-y-1">
        <h3 className="heading">
          {s.symbol.replace(/USDT$/, "")}
          <span className="text-faint">/USDT</span> <Direction s={s} />
          {engine ? <span className="ml-3 border border-brass px-1.5 py-0.5 text-xs font-medium text-brass">PAPER</span> : null}
        </h3>
        <span className={s.state === "ACTIVE" || s.state === "PENDING_ENTRY" ? "text-brass" : s.state.startsWith("TP") ? "text-up" : ""}>
          {STATE_WORDS[s.state]}
        </span>
      </div>
      <p className="mt-1 text-muted">
        {s.strategy_name} · candle {when(s.data_as_of)}
      </p>
      <dl className="num mt-4 grid grid-cols-2 gap-x-8 gap-y-3 sm:grid-cols-4">
        <div>
          <dt className="text-muted">
            {s.entry_price !== null ? "Entry (paper)" : s.market === "futures" ? "Mark price saat sinyal" : "Harga saat sinyal"}
          </dt>
          <dd className="text-md">{px(base)}</dd>
        </div>
        {s.state === "PENDING_ENTRY" ? (
          <div>
            <dt className="text-muted">Zona entry</dt>
            <dd className="text-md">
              {px(s.entry_low)} – {px(s.entry_high)}
            </dd>
          </div>
        ) : null}
        <div>
          <dt className="text-muted">{movedToEntry ? "Stop loss (sudah di entry)" : "Stop loss"}</dt>
          <dd className="text-md text-down">
            {px(stop)} <span className="text-sm">{movedToEntry ? "" : pctFrom(stop, base)}</span>
          </dd>
        </div>
        {s.take_profits.map((tp, i) => (
          <div key={tp}>
            <dt className="text-muted">
              TP{i + 1} · {short ? "tutup" : "jual"}{" "}
              {plan.take_profits[i] ? `${+(plan.take_profits[i].fraction * 100).toFixed(0)}%` : "—"}
              {s.targets_hit.includes(`tp${i + 1}`) ? " · tercapai" : ""}
            </dt>
            <dd className="text-md text-up">
              {px(tp)} <span className="text-sm">{pctFrom(tp, base)}</span>
            </dd>
          </div>
        ))}
        {engine && s.risk_reward ? (
          <div>
            <dt className="text-muted">Reward/risk rata-rata</dt>
            <dd className="text-md">1:{Number(s.risk_reward).toFixed(1)}</dd>
          </div>
        ) : null}
        {!s.take_profits.length ? (
          <div>
            <dt className="text-muted">Take profit</dt>
            <dd className="text-md">Trailing stop</dd>
          </div>
        ) : null}
        <div>
          <dt className="text-muted">Ukuran posisi</dt>
          <dd className="text-md">
            {s.sizing ? `${s.sizing.quantity} (≈${Number(s.sizing.notional).toFixed(0)} USDT)` : "—"}
          </dd>
        </div>
        <div>
          <dt className="text-muted">Tutup paling lambat</dt>
          <dd className="text-md">{when(s.expires_at)}</dd>
        </div>
        {s.market === "futures" && s.sizing?.leverage ? (
          <>
            <div>
              <dt className="text-muted">Leverage</dt>
              <dd className="text-md text-brass">{s.sizing.leverage}x isolated</dd>
            </div>
            <div>
              <dt className="text-muted">Margin</dt>
              <dd className="text-md">{Number(s.sizing.margin).toFixed(2)} USDT</dd>
            </div>
            <div>
              <dt className="text-muted">Likuidasi ≈</dt>
              <dd className="text-md">{px(s.sizing.liquidation_price)}</dd>
            </div>
            {s.sizing.funding_rate != null ? (
              <div>
                <dt className="text-muted">Funding sekarang</dt>
                <dd className="text-md">
                  {(s.sizing.funding_rate * 100).toFixed(4)}%{" "}
                  <span className="text-sm text-muted">
                    {s.sizing.funding_rate > 0 ? "long bayar" : s.sizing.funding_rate < 0 ? "short bayar" : ""}
                  </span>
                </dd>
              </div>
            ) : null}
          </>
        ) : null}
      </dl>
      <p className="mt-3 max-w-prose text-muted">{s.explanation}</p>
      {engine ? <EngineDetail s={s} /> : null}
      {s.sizing?.nominal_capital ? (
        <p className="mt-2 text-xs text-faint">
          Ukuran dihitung dari modal contoh 1.000 USDT karena modal trading belum diisi di Pengaturan › Modal & risiko.
        </p>
      ) : null}
      {s.sizing?.status === "blocked" ? (
        <p className="mt-2 text-brass">Batas risikomu akan menolak trade ini: {s.sizing.reasons.join(" ")}</p>
      ) : null}
      {s.ai ? (
        <p className="mt-3">
          <span className="text-muted">Pendapat AI ({s.ai.model}): </span>
          <span className={s.ai.action === "BUY" && s.ai.status === "accepted" ? "text-up" : "text-brass"}>
            {s.ai.action}
            {s.ai.confidence !== null ? ` ${s.ai.confidence}/100` : ""}
          </span>
          {s.ai.summary ? <span className="text-muted"> · {s.ai.summary}</span> : null}
        </p>
      ) : null}
      <div className="mt-3 flex flex-wrap gap-x-6 gap-y-2">
        <Link href={journalHref(s)} className="underline decoration-faint underline-offset-4 hover:decoration-paper">
          Saya ambil trade ini: catat di jurnal
        </Link>
        <button
          type="button"
          aria-expanded={history}
          className="text-muted underline decoration-faint underline-offset-4 hover:text-paper"
          onClick={() => setHistory((x) => !x)}
        >
          {history ? "Sembunyikan riwayat" : "Riwayat"}
        </button>
      </div>
      {history ? <Events id={s.id} /> : null}
    </article>
  );
}

/* ------------------------------------------------------------------------------------- history */
function History({ list }: { list: LiveSignal[] }) {
  const [open, setOpen] = useState<number | null>(null);
  if (!list.length) return <Empty>Belum ada sinyal yang selesai.</Empty>;
  return (
    <div className="max-h-[32rem] overflow-auto">
      <table className="grid-table">
        <thead>
          <tr>
            <th>Sinyal</th>
            <th>Pair</th>
            <th>Strategi</th>
            <th>Berakhir</th>
            <th className="r">Entry</th>
            <th className="r">Hasil</th>
            <th className="r">R</th>
            <th>Ditutup</th>
          </tr>
        </thead>
        <tbody className="num">
          {list.map((s) => {
            const res = signed(s.result_pct, "%");
            const r = signed(s.result_r, "", 2);
            return (
              <tr
                key={s.id}
                className="cursor-pointer"
                onClick={() => setOpen(open === s.id ? null : s.id)}
                aria-expanded={open === s.id}
              >
                <td>{when(s.data_as_of)}</td>
                <td>
                  {s.symbol}
                  {s.market === "futures" ? (
                    <span className={s.side === "short" ? "text-down" : "text-up"}> · {s.side}</span>
                  ) : null}
                  {s.source === "engine" ? <span className="text-xs text-brass"> PAPER</span> : null}
                </td>
                <td className="text-muted">{s.strategy_name}</td>
                <td>
                  {STATE_WORDS[s.state]}
                  {s.targets_hit.length ? (
                    <span className="text-muted"> · {s.targets_hit.join(", ").toUpperCase()}</span>
                  ) : null}
                </td>
                <td className="r">{px(s.entry_price)}</td>
                <td className={`r ${res.cls}`}>{res.text}</td>
                <td className={`r ${r.cls}`}>{r.text}</td>
                <td>{when(s.closed_at)}</td>
              </tr>
            );
          })}
        </tbody>
      </table>
      {open !== null ? (
        <div className="mt-3 border-l-2 border-rule-strong pl-4">
          <Events id={open} />
        </div>
      ) : null}
    </div>
  );
}

/* -------------------------------------------------------------------------------------------- page */
export function SignalsView() {
  const signals = useApi<SignalList>("signals?limit=200", 15_000);
  const live = useApi<LiveStrategiesResponse>("live/strategies", 30_000);
  const decisions = useApi<DecisionList>("decisions", 30_000);
  const d = decisions.data;
  const engineOn = d?.enabled ?? false;
  const list = signals.data?.signals ?? [];
  const open = list.filter((s) => !CLOSED.includes(s.state));
  const closed = list.filter((s) => CLOSED.includes(s.state));
  const watching = (live.data?.strategies ?? []).filter((s) => s.enabled);

  return (
    <div className="space-y-8">
      <PageHeader title="Sinyal">{live.data ? <EngineStatus engine={live.data.engine} /> : null}</PageHeader>
      <RiskToday />
      <PaperModes />
      {d ? <EngineNote d={d} /> : null}
      {decisions.error ? <ErrorNote message={decisions.error} /> : null}
      {d && engineOn ? <Held list={d.decisions.filter((x) => x.kind !== "pair")} /> : null}
      {signals.error ? <ErrorNote message={signals.error} /> : null}

      <section aria-labelledby="open-heading" className="space-y-5">
        <h2 id="open-heading" className="heading border-b border-rule pb-2">
          {engineOn ? "Sinyal mesin lama" : "Sinyal aktif"} {open.length ? <span className="text-muted">{open.length}</span> : null}
        </h2>
        {engineOn ? (
          <p className="max-w-4xl text-muted">
            Mesin keputusan v1.0, juga PAPER. Di uji histori mesin ini <span className="text-paper">belum untung setelah biaya</span>, jadi jangan diikuti dan tidak dikirim ke Telegram. Rinciannya di{" "}
            <Link href="/performance?view=sinyal" className="text-paper underline decoration-faint underline-offset-4">
              Riset › Performa
            </Link>
            .
          </p>
        ) : null}
        {signals.loading && !signals.data ? <Loading /> : null}
        {signals.data && !open.length ? (
          <Empty>
            {engineOn ? (
              <>Belum ada setup yang lolos semua syarat. Itu wajar: tidak ada target jumlah sinyal per hari.</>
            ) : watching.length ? (
              <>
                Memantau {watching.map((s) => s.name).join(", ")} di setiap candle yang tutup. Belum ada yang memenuhi
                syarat.
              </>
            ) : (
              <>
                Belum ada strategi yang dinyalakan.{" "}
                <Link href="/strategy-lab" className="text-paper underline decoration-faint underline-offset-4">
                  Pilih di Riset › Strategi
                </Link>
                .
              </>
            )}
          </Empty>
        ) : null}
        <div className="space-y-8">
          {open.map((s) => (
            <OpenSignal key={s.id} s={s} />
          ))}
        </div>
        <p className="max-w-prose text-xs text-faint">
          Sinyal artinya semua aturan terpenuhi di candle yang sudah tutup, bukan ramalan. PAPER artinya mesinnya masih
          diuji: hasilnya dicatat tanpa uang sungguhan. Valtrixo tidak memasang order: trade-nya kamu yang eksekusi di
          Binance.{" "}
          <Link href="/strategy-lab" className="underline decoration-faint underline-offset-4 hover:text-paper">
            Atur strategi yang dipantau
          </Link>
        </p>
      </section>

      {d && engineOn ? <Pairs data={d} /> : null}

      <section aria-labelledby="history-heading" className="space-y-3">
        <h2 id="history-heading" className="heading border-b border-rule pb-2">
          Riwayat sinyal
        </h2>
        {signals.data ? <History list={closed} /> : null}
        {engineOn ? (
          <p className="text-muted">
            Hasil paper trading dan uji mesin ada di{" "}
            <Link href="/performance?view=sinyal" className="text-paper underline decoration-faint underline-offset-4">
              Riset › Performa
            </Link>
            .
          </p>
        ) : null}
      </section>
    </div>
  );
}
