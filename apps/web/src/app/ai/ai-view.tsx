"use client";

import Link from "next/link";
import { useState } from "react";

import { Button, Message, selectClass } from "@/components/Form";
import { useLiveData } from "@/components/LiveData";
import { PageHeader } from "@/components/PageHeader";
import { Empty, ErrorNote, Loading } from "@/components/States";
import { ActionLink, Chip, Figure, Figures, inlineLink, Notice, Panel, type Tone } from "@/components/ui";
import { price, when } from "@/lib/format";
import { apiSend } from "@/lib/send";
import type { AIModelStats, AIPrediction, AIPredictionList, AIProvider, AISettings, Asset } from "@/lib/types";
import { useApi } from "@/lib/useApi";

const NAMES: Record<AIProvider, string> = { openai: "OpenAI", anthropic: "Claude (Anthropic)" };
const OUTCOMES: Record<string, string> = {
  open: "Berjalan",
  tp1: "TP1 tercapai",
  stop: "Kena stop loss",
  expired: "Waktu habis",
  no_entry: "Tidak ada entry valid",
  wait_reviewed: "Sudah ditinjau",
};

function pct(v: number | string | null | undefined, digits = 2): string {
  if (v === null || v === undefined) return "—";
  const n = Number(v);
  return `${n > 0 ? "+" : ""}${n.toFixed(digits)}%`;
}

function tone(v: number | string | null | undefined): string {
  if (v === null || v === undefined) return "";
  return Number(v) > 0 ? "text-up" : Number(v) < 0 ? "text-down" : "";
}

/* ---------------------------------------------------------------------------------------- results */
function PredictionCard({ p }: { p: AIPrediction }) {
  const buy = p.action === "BUY";
  const accepted = p.status === "accepted";
  const verdict: { text: string; tone: Tone } =
    p.status === "error"
      ? { text: "Request gagal", tone: "down" }
      : buy
        ? accepted
          ? { text: "Usulan BUY, lolos cek", tone: "up" }
          : { text: "Usulan BUY, ditolak aturanmu", tone: "brass" }
        : { text: "WAIT: jangan masuk sekarang", tone: "plain" };
  const tp = p.sizing?.targets ?? [];
  const journalHref =
    buy && accepted && p.entry && p.stop_loss && p.sizing
      ? `/journal?symbol=${p.symbol}&entry=${p.entry}&qty=${p.sizing.quantity}&stop=${p.stop_loss}&tp=${tp[0]?.price ?? ""}`
      : null;

  return (
    <Panel title={p.symbol} aside={<Chip tone={verdict.tone}>{verdict.text}</Chip>}>
      <div aria-live="polite" className="space-y-4">
        {p.error ? <p className="text-down">{p.error}</p> : null}
        {p.summary ? <p className="max-w-3xl">{p.summary}</p> : null}
        {p.check_reasons.length ? (
          <ul className="space-y-1">
            {p.check_reasons.map((r) => (
              <li key={r} className="text-brass">
                {r}
              </li>
            ))}
          </ul>
        ) : null}

        {buy && p.entry ? (
          <Figures>
            <Figure name="Entry" value={price(p.entry)} />
            <Figure name="Stop loss" value={price(p.stop_loss)} tone="text-down" note={pct(-(p.sizing?.stop_pct ?? 0))} />
            {tp.map((t, i) => (
              <Figure key={t.price} name={`TP${i + 1}, jual ${p.take_profits[i]?.sell_percent ?? "—"}%`} value={price(t.price)} tone="text-up" note={`${pct(t.pct)}, 1:${t.risk_reward}`} />
            ))}
            <Figure name="Ukuran posisi" value={p.sizing ? p.sizing.quantity : "—"} note={p.sizing ? `risiko ${p.sizing.risk_amount} USDT` : undefined} />
            <Figure name="Tahan maksimal" value={p.max_hold_hours ? `${Number(p.max_hold_hours)} jam` : "—"} />
            <Figure name="Keyakinan AI" value={`${p.confidence ?? "—"} / 100`} />
          </Figures>
        ) : null}

        {p.reasons.length || p.risks.length ? (
          <div className="grid gap-5 md:grid-cols-2">
            {p.reasons.length ? (
              <div>
                <h3 className="font-medium">Alasan</h3>
                <ul className="mt-1 list-disc space-y-1 pl-5 text-muted">
                  {p.reasons.map((r) => (
                    <li key={r}>{r}</li>
                  ))}
                </ul>
              </div>
            ) : null}
            {p.risks.length ? (
              <div>
                <h3 className="font-medium">Risiko</h3>
                <ul className="mt-1 list-disc space-y-1 pl-5 text-muted">
                  {p.risks.map((r) => (
                    <li key={r}>{r}</li>
                  ))}
                </ul>
              </div>
            ) : null}
          </div>
        ) : null}
        {p.invalidation ? (
          <p className="max-w-3xl">
            <span className="text-muted">Ide ini salah kalau: </span>
            {p.invalidation}
          </p>
        ) : null}
        {p.check_warnings.length ? <p className="max-w-3xl text-brass">{p.check_warnings.join(" ")}</p> : null}
        <p className="max-w-3xl text-xs text-faint">
          {NAMES[p.provider]} {p.model}, {when(p.created_at)}. Berdasarkan candle yang tutup sampai {when(p.data_as_of)} di harga {price(p.price_at_request)}.
          {p.input_tokens ? ` ${p.input_tokens + (p.output_tokens ?? 0)} token, ${((p.latency_ms ?? 0) / 1000).toFixed(1)} detik.` : ""}
        </p>
        {journalHref ? <ActionLink href={journalHref}>Saya ambil trade ini: catat di jurnal</ActionLink> : null}
      </div>
    </Panel>
  );
}

function Ask({ settings, onDone }: { settings: AISettings; onDone: (p: AIPrediction | null) => void }) {
  const assets = useApi<Asset[]>("market/assets?universe_only=true");
  const configured = settings.providers.filter((p) => p.configured);
  const [pickedSymbol, setSymbol] = useState("");
  const [pickedProvider, setProvider] = useState<AIProvider | "">("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const symbol = pickedSymbol || assets.data?.[0]?.symbol || "";
  const provider = pickedProvider || settings.active_provider || configured[0]?.provider || "";

  const ask = async () => {
    setError(null);
    setBusy(true);
    try {
      const p = await apiSend<AIPrediction>("POST", "ai/analyze", { symbol, provider: provider || null });
      onDone(p);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Request ke AI gagal.");
      onDone(null);
    } finally {
      setBusy(false);
    }
  };

  if (!configured.length)
    return (
      <Empty>
        Belum ada key AI.{" "}
        <Link href="/settings/ai" className={inlineLink}>
          Simpan key OpenAI atau Claude di Pengaturan › AI
        </Link>
        .
      </Empty>
    );
  return (
    <form
      className="flex flex-wrap items-end gap-3"
      onSubmit={(e) => {
        e.preventDefault();
        void ask();
      }}
    >
      <label className="block">
        <span className="block text-muted">Pair</span>
        <select
          value={symbol}
          onChange={(e) => setSymbol(e.target.value)}
          className={`mt-1 w-44 ${selectClass}`}
        >
          {(assets.data ?? []).map((a) => (
            <option key={a.symbol} value={a.symbol}>
              {a.symbol}
            </option>
          ))}
        </select>
      </label>
      <label className="block">
        <span className="block text-muted">Tanya ke</span>
        <select
          value={provider}
          onChange={(e) => setProvider(e.target.value as AIProvider)}
          className={`mt-1 w-56 ${selectClass}`}
        >
          {configured.map((p) => (
            <option key={p.provider} value={p.provider}>
              {NAMES[p.provider]}, {p.model}
            </option>
          ))}
        </select>
      </label>
      <Button type="submit" disabled={busy || !symbol}>
        {busy ? "Menunggu AI…" : "Analisis dengan AI"}
      </Button>
      {busy ? <span className="text-muted">Bisa sampai dua menit.</span> : null}
      {error ? (
        <div className="basis-full">
          <Message tone="error">{error}</Message>
        </div>
      ) : null}
      {assets.error ? <div className="basis-full text-down">{assets.error}</div> : null}
    </form>
  );
}

function Track({ stats }: { stats: Record<string, AIModelStats> }) {
  const rows = Object.entries(stats);
  if (!rows.length) return <Empty>Belum ada jawaban yang selesai dinilai.</Empty>;
  return (
    <div className="overflow-x-auto">
    <table className="grid-table stack">
      <thead>
        <tr>
          <th>Model</th>
          <th className="r">Request</th>
          <th className="r">BUY lolos</th>
          <th className="r">BUY ditolak</th>
          <th className="r">WAIT</th>
          <th className="r">Selesai</th>
          <th className="r">TP1 duluan</th>
          <th className="r">Rata-rata hasil</th>
          <th className="r">Keyakinan: menang / kalah</th>
        </tr>
      </thead>
      <tbody className="num">
        {rows.map(([k, s]) => (
          <tr key={k}>
            <td>{k}</td>
            <td data-label="Request" className="r">{s.requests}</td>
            <td data-label="BUY lolos" className="r">{s.buy_accepted}</td>
            <td data-label="BUY ditolak" className="r">{s.buy_rejected}</td>
            <td data-label="WAIT" className="r">{s.wait}</td>
            <td data-label="Selesai" className="r">{s.resolved}</td>
            <td data-label="TP1 duluan" className="r">{s.tp1_rate_pct !== null ? `${s.tp1_rate_pct}%` : "—"}</td>
            <td data-label="Rata-rata hasil" className={`r ${tone(s.avg_return_pct)}`}>{pct(s.avg_return_pct)}</td>
            <td data-label="Keyakinan: menang / kalah" className="r">
              {s.avg_confidence_winners ?? "—"} / {s.avg_confidence_losers ?? "—"}
            </td>
          </tr>
        ))}
      </tbody>
    </table>
    </div>
  );
}

function History({ list, onPick }: { list: AIPrediction[]; onPick: (p: AIPrediction) => void }) {
  if (!list.length) return <Empty>Belum ada request AI.</Empty>;
  return (
    <div className="overflow-x-auto">
      <table className="grid-table stack">
        <thead>
          <tr>
            <th>Waktu</th>
            <th>Pair</th>
            <th>Model</th>
            <th>Jawaban</th>
            <th className="r">Yakin</th>
            <th className="r">Entry</th>
            <th className="r">Stop</th>
            <th className="r">TP1</th>
            <th>Akhir</th>
            <th className="r">Hasil</th>
          </tr>
        </thead>
        <tbody className="num">
          {list.map((p) => (
            <tr key={p.id}>
              <td>
                <button type="button" className="underline decoration-faint underline-offset-4 hover:decoration-paper" onClick={() => onPick(p)}>
                  {when(p.created_at)}
                </button>
              </td>
              <td data-label="Pair">{p.symbol}</td>
              <td data-label="Model" className="desk text-muted">{p.model}</td>
              <td data-label="Jawaban">
                {p.status === "error" ? (
                  <span className="text-down">Gagal</span>
                ) : p.action === "BUY" ? (
                  <span className={p.status === "accepted" ? "text-up" : "text-brass"}>
                    BUY{p.status === "rejected" ? " (ditolak)" : ""}
                  </span>
                ) : (
                  "WAIT"
                )}
              </td>
              <td data-label="Yakin" className="r">{p.confidence ?? "—"}</td>
              <td data-label="Entry" data-dash={!p.entry} className="r">{p.entry ? price(p.entry) : "—"}</td>
              <td data-label="Stop" data-dash={!p.stop_loss} className="r">{p.stop_loss ? price(p.stop_loss) : "—"}</td>
              <td data-label="TP1" data-dash={!p.take_profits[0]} className="r">{p.take_profits[0] ? price(Number(p.take_profits[0].price).toPrecision(8)) : "—"}</td>
              <td data-label="Akhir">{p.outcome ? (OUTCOMES[p.outcome] ?? p.outcome) : "—"}</td>
              <td data-label="Hasil" data-dash={p.outcome_return_pct == null && p.outcome !== "wait_reviewed"} className={`r ${tone(p.outcome_return_pct)}`}>
                {p.outcome === "wait_reviewed" ? `${pct(p.mfe_pct, 1)} / ${pct(p.mae_pct, 1)}` : pct(p.outcome_return_pct)}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

export function AIView() {
  const settings = useLiveData().ai;
  const history = useApi<AIPredictionList>("ai/predictions?limit=100", 60_000);
  const [current, setCurrent] = useState<AIPrediction | null>(null);
  const s = settings.data;

  return (
    <div className="space-y-5">
      <PageHeader title="AI analyst">
        <ActionLink href="/settings/ai">Atur key AI</ActionLink>
      </PageHeader>
      <Notice>
        <p>
          Eksperimen lama: entry, stop dan target di sini usulan AI, bukan hitungan mesin Valtrixo, dan belum terbukti untung. Jangan dipakai buat trading. Sinyal dari mesin ada di{" "}
          <Link href="/signals" className={inlineLink}>
            Sinyal
          </Link>
          .
        </p>
      </Notice>

      {settings.error ? <ErrorNote message={settings.error} /> : null}
      {settings.loading && !s ? <Loading /> : null}

      {s ? (
        <>
          <Panel
            title="Tanya soal satu pair"
            help={
              <p>
                AI menerima candle yang sudah tutup di 1D, 4H, 1H dan 15m, nilai indikator, dan apa yang dilihat strategi. Jawabannya lalu dicek: entry dekat harga sekarang, stop di
                bawah entry, target di atasnya, dan batas risikomu. Tidak ada yang dikirim kalau data pasar telat.
              </p>
            }
          >
            <Ask
              settings={s}
              onDone={(p) => {
                setCurrent(p);
                history.reload();
                settings.reload();
              }}
            />
          </Panel>
          {current ? <PredictionCard p={current} /> : null}

          <Panel
            title="Rekam jejak"
            flush
            help={
              <p>
                Setiap BUY yang lolos diikuti di candle 15m sejak open berikutnya: TP1 duluan, stop duluan, atau waktu habis. Jawaban WAIT menunjukkan seberapa jauh harga naik dan turun
                dalam 24 jam berikutnya. Nilai AI-nya setelah puluhan jawaban, bukan beberapa.
              </p>
            }
          >
            {history.data ? <Track stats={history.data.stats} /> : <Loading />}
          </Panel>
          <Panel title="Semua jawaban" flush>
            {history.error ? <ErrorNote message={history.error} /> : null}
            {history.data ? <History list={history.data.predictions} onPick={setCurrent} /> : null}
          </Panel>
        </>
      ) : null}
    </div>
  );
}
