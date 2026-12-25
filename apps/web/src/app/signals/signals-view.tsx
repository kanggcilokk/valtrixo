"use client";

import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { useState, type ReactNode } from "react";

import { Ladder } from "@/components/Ladder";
import { PageHeader } from "@/components/PageHeader";
import { Empty, ErrorNote, Loading } from "@/components/States";
import { ActionLink, Chip, Figure, Figures, inlineLink, More, Notice, PaperChip, Panel, Tabs } from "@/components/ui";
import { ago, when } from "@/lib/format";
import type {
  DecisionList,
  LiveSignal,
  LiveStrategiesResponse,
  SignalDetail,
  SignalList,
  SignalState,
} from "@/lib/types";
import { useApi, useNow } from "@/lib/useApi";

import { EngineNote, Pairs, Score } from "./decisions";
import { OpportunitiesView } from "./opportunities";
import { PaperModes, PaperTrial } from "./paper-modes";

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
const CLOSED: SignalState[] = ["COMPLETED", "STOPPED", "EXPIRED", "INVALIDATED"];

/** Prices come as decimal strings or floats from the paper position; show up to 7 significant digits. */
function px(v: string | number | null | undefined): string {
  if (v === null || v === undefined || v === "") return "—";
  return Number(v).toLocaleString("en-US", { maximumSignificantDigits: 7 });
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
      {stale.length ? <span className="text-brass">, {stale.length} pair dilewati karena datanya telat</span> : null}
      {futuresStale.length ? (
        <span className="text-brass" title={futuresStale.join(", ")}>
          , {futuresStale.length} kontrak futures menunggu karena candle futures-nya telat
        </span>
      ) : null}
      {futuresError ? <span className="block text-down">Futures: {futuresError}</span> : null}
    </span>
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
            <span className="text-muted">, {e.reason}</span>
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
  const futures = s.market === "futures";
  const held = s.risk_engine?.held ?? false;
  return (
    <article className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-x-4 gap-y-2">
        <h3 className="flex flex-wrap items-center gap-2">
          <Chip tone={short ? "down" : "up"}>{futures ? (short ? "SHORT" : "LONG") : "BUY"}</Chip>
          <span className="heading">{s.symbol.replace(/USDT$/, "")}</span>
          <span className="text-muted">
            {futures ? "Futures" : "Spot"}, {s.strategy_name}
          </span>
          {engine ? <PaperChip /> : null}
          {held ? <Chip tone="brass">Ditahan</Chip> : null}
        </h3>
        <span className={`text-xs font-medium ${s.state === "ACTIVE" || s.state === "PENDING_ENTRY" ? "text-brass" : s.state.startsWith("TP") ? "text-up" : "text-muted"}`}>
          {STATE_WORDS[s.state]}, candle {when(s.data_as_of)}
        </span>
      </div>
      {held ? (
        <p className="max-w-3xl text-brass">
          Ditahan Risk Engine, jadi tidak dikirim. Hasilnya tetap diikuti. {s.risk_engine?.reasons.map((r) => r.text).join(" ")}
        </p>
      ) : null}
      <Ladder side={s.side} entry={base === null ? null : Number(base)} stop={stop === null ? null : Number(stop)} targets={s.take_profits.map(Number)} hits={s.targets_hit} price={null} />
      <Figures>
        {s.state === "PENDING_ENTRY" ? (
          <Figure
            name="Zona entry"
            value={
              <>
                {px(s.entry_low)} – {px(s.entry_high)}
              </>
            }
          />
        ) : null}
        <Figure name={movedToEntry ? "Stop loss" : "Take profit"} value={movedToEntry ? "Sudah di entry" : plan.take_profits.length ? plan.take_profits.map((x) => `${+(x.fraction * 100).toFixed(0)}%`).join(" lalu ") : "Trailing stop"} />
        {engine && s.risk_reward ? <Figure name="Reward/risk rata-rata" value={`1:${Number(s.risk_reward).toFixed(1)}`} /> : null}
        <Figure name="Ukuran posisi" value={s.sizing ? `${s.sizing.quantity} (≈${Number(s.sizing.notional).toFixed(0)} USDT)` : "—"} />
        <Figure name="Tutup paling lambat" value={when(s.expires_at)} />
        {futures && s.sizing?.leverage ? (
          <>
            <Figure name="Leverage" value={`${s.sizing.leverage}x isolated`} />
            <Figure name="Margin" value={`${Number(s.sizing.margin).toFixed(2)} USDT`} />
            <Figure name="Likuidasi ≈" value={px(s.sizing.liquidation_price)} />
            {s.sizing.funding_rate != null ? (
              <Figure name="Funding sekarang" value={`${(s.sizing.funding_rate * 100).toFixed(4)}%`} note={s.sizing.funding_rate > 0 ? "long bayar" : s.sizing.funding_rate < 0 ? "short bayar" : undefined} />
            ) : null}
          </>
        ) : null}
      </Figures>
      <p className="max-w-3xl text-muted">{s.explanation}</p>
      {engine ? <EngineDetail s={s} /> : null}
      {s.sizing?.nominal_capital ? (
        <p className="max-w-3xl text-xs text-faint">Ukuran dihitung dari modal contoh 1.000 USDT karena modal trading belum diisi di Pengaturan › Modal & risiko.</p>
      ) : null}
      {s.sizing?.status === "blocked" ? <p className="max-w-3xl text-brass">Batas risikomu akan menolak trade ini: {s.sizing.reasons.join(" ")}</p> : null}
      {s.ai ? (
        <p className="max-w-3xl">
          <span className="text-muted">Pendapat AI ({s.ai.model}): </span>
          <span className={s.ai.action === "BUY" && s.ai.status === "accepted" ? "text-up" : "text-brass"}>
            {s.ai.action}
            {s.ai.confidence !== null ? ` ${s.ai.confidence}/100` : ""}
          </span>
          {s.ai.summary ? <span className="text-muted">. {s.ai.summary}</span> : null}
        </p>
      ) : null}
      <div className="flex flex-wrap items-center gap-2">
        {held ? null : <ActionLink href={journalHref(s)}>Catat di Jurnal</ActionLink>}
        <button type="button" aria-expanded={history} className="min-h-9 rounded-sm border border-rule-strong px-3 py-1.5 font-medium text-muted hover:border-paper hover:text-paper" onClick={() => setHistory((x) => !x)}>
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
      <table className="grid-table stack">
        <thead>
          <tr>
            <th>Pair</th>
            <th>Sinyal</th>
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
              <tr key={s.id}>
                <td>
                  <button
                    type="button"
                    aria-expanded={open === s.id}
                    onClick={() => setOpen(open === s.id ? null : s.id)}
                    className="font-medium underline decoration-faint underline-offset-4 hover:decoration-paper"
                  >
                    {s.symbol.replace(/USDT$/, "")}
                  </button>
                  {s.market === "futures" ? <span className={s.side === "short" ? "text-down" : "text-up"}> {s.side}</span> : null}
                </td>
                <td data-label="Sinyal">{when(s.data_as_of)}</td>
                <td data-label="Strategi" className="text-muted">{s.strategy_name}</td>
                <td data-label="Berakhir">
                  {STATE_WORDS[s.state]}
                  {s.targets_hit.length ? <span className="text-muted">, {s.targets_hit.join(", ").toUpperCase()}</span> : null}
                  {s.risk_engine?.held ? <span className="text-brass">, ditahan Risk Engine</span> : null}
                </td>
                <td data-label="Entry" className="r">{px(s.entry_price)}</td>
                <td data-label="Hasil" className={`r ${res.cls}`}>{res.text}</td>
                <td data-label="R" className={`r ${r.cls}`}>{r.text}</td>
                <td data-label="Ditutup">{when(s.closed_at)}</td>
              </tr>
            );
          })}
        </tbody>
      </table>
      {open !== null ? (
        <div className="border-t border-rule px-4 py-3 md:px-5">
          <Events id={open} />
        </div>
      ) : null}
    </div>
  );
}

/* -------------------------------------------------------------------------------------------- page */
const VIEWS = [
  { key: "sinyal", label: "Sinyal" },
  { key: "peluang", label: "Peluang" },
] as const;

/** What became a signal, and everything that was found, refused or not. */
export function SignalsView() {
  const view = useSearchParams().get("view") === "peluang" ? "peluang" : "sinyal";
  const tabs = <Tabs label="Yang ditampilkan" views={VIEWS} value={view} />;
  return view === "peluang" ? <OpportunitiesView tabs={tabs} /> : <LiveView tabs={tabs} />;
}

function LiveView({ tabs }: { tabs: ReactNode }) {
  const signals = useApi<SignalList>("signals?limit=200", 15_000);
  const live = useApi<LiveStrategiesResponse>("live/strategies", 30_000);
  const decisions = useApi<DecisionList>("decisions", 30_000);
  const d = decisions.data;
  const engineOn = d?.enabled ?? false;
  const list = signals.data?.signals ?? [];
  const watching = (live.data?.strategies ?? []).filter((s) => s.enabled);
  // the engine's own signals and those of strategies the owner switched on are two different things
  const engine = list.filter((s) => s.source === "engine");
  const strategies = list.filter((s) => s.source !== "engine");
  const running = (x: LiveSignal[]) => x.filter((s) => !CLOSED.includes(s.state));
  const ended = (x: LiveSignal[]) => x.filter((s) => CLOSED.includes(s.state));
  const open = running(strategies);
  const oldOpen = running(engine).length;
  const recorded = open.length + oldOpen;
  // strategies switched on under Riset › Strategi: none of them has shown a profit, so they stand apart from the modes
  const own = (
    <>
      {watching.length || open.length || !engineOn ? (
        <Panel title={`Strategi yang kamu pantau${open.length ? ` (${open.length})` : ""}`} rows={open.length > 0} aside={<Link href="/strategy-lab" className={`text-xs ${inlineLink}`}>Atur strategi</Link>}>
          {signals.loading && !signals.data ? <Loading /> : null}
          {signals.data && !open.length ? (
            <Empty>
              {watching.length ? (
                <>Memantau {watching.map((s) => s.name).join(", ")}. Belum ada yang memenuhi syarat.</>
              ) : (
                <>
                  Belum ada strategi yang dinyalakan.{" "}
                  <Link href="/strategy-lab" className={inlineLink}>
                    Pilih di Riset › Strategi
                  </Link>
                  .
                </>
              )}
            </Empty>
          ) : null}
          {open.map((s) => (
            <OpenSignal key={s.id} s={s} />
          ))}
        </Panel>
      ) : null}
      {ended(strategies).length ? (
        <Panel title="Riwayat strategi yang kamu pantau" flush>
          <History list={ended(strategies)} />
        </Panel>
      ) : null}
    </>
  );

  return (
    <div className="space-y-5">
      <PageHeader title="Sinyal" lead="Trade PAPER, tanpa uang asli. Sinyal artinya semua aturan terpenuhi di candle yang sudah tutup, bukan ramalan.">
        <span className="text-xs">{live.data ? <EngineStatus engine={live.data.engine} /> : null}</span>
      </PageHeader>
      {tabs}
      <PaperModes />
      {d && !engineOn ? (
        <Notice>
          <p>
            Mesin keputusan belum dinyalakan. Set <code>DECISION_ENGINE_ENABLED=true</code> di <code>.env</code> backend, lalu restart worker dan API.
          </p>
        </Notice>
      ) : null}
      {decisions.error ? <ErrorNote message={decisions.error} /> : null}
      {signals.error ? <ErrorNote message={signals.error} /> : null}

      {d && !engineOn ? own : null}
      {d && engineOn ? (
        <More label={`Cuma dicatat, jangan diikuti${recorded ? ` (${recorded} berjalan)` : ""}`}>
          <p className="max-w-3xl text-muted">
            Semua di bagian ini belum terbukti untung. Dicatat supaya bisa dinilai, laporannya di{" "}
            <Link href="/performance?view=sinyal" className={inlineLink}>
              Riset › Performa
            </Link>
            .
          </p>
          <PaperTrial />
          {own}
          <h2 className="heading pt-2">Mesin lama v1.0</h2>
          <EngineNote d={d} />
          <Panel title="Sinyal berjalan" rows={oldOpen > 0}>
            {oldOpen ? running(engine).map((s) => <OpenSignal key={s.id} s={s} />) : <Empty>Belum ada setup yang lolos semua syarat mesin ini.</Empty>}
          </Panel>
          <Pairs data={d} />
          <Panel title="Riwayat sinyal" flush={ended(engine).length > 0}>
            <History list={ended(engine)} />
          </Panel>
        </More>
      ) : null}
    </div>
  );
}
