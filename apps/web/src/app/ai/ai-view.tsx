"use client";

import Link from "next/link";
import { useState } from "react";

import { Button, Message } from "@/components/Form";
import { useLiveData } from "@/components/LiveData";
import { PageHeader } from "@/components/PageHeader";
import { Empty, ErrorNote, Loading } from "@/components/States";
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
  const verdict =
    p.status === "error"
      ? { text: "Request gagal", cls: "border-down" }
      : buy
        ? accepted
          ? { text: "Setup BUY, lolos semua cek", cls: "border-up" }
          : { text: "AI bilang BUY, ditolak aturanmu", cls: "border-brass" }
        : { text: "WAIT: jangan masuk sekarang", cls: "border-rule-strong" };
  const tp = p.sizing?.targets ?? [];
  const journalHref =
    buy && accepted && p.entry && p.stop_loss && p.sizing
      ? `/journal?symbol=${p.symbol}&entry=${p.entry}&qty=${p.sizing.quantity}&stop=${p.stop_loss}&tp=${tp[0]?.price ?? ""}`
      : null;

  return (
    <article className={`border-l-2 pl-4 ${verdict.cls}`} aria-live="polite">
      <div className="flex flex-wrap items-baseline justify-between gap-3">
        <h3 className="heading">
          {p.symbol} · {verdict.text}
        </h3>
        <span className="text-muted">
          {NAMES[p.provider]} {p.model} · {when(p.created_at)}
        </span>
      </div>
      {p.error ? <p className="mt-2 text-down">{p.error}</p> : null}
      {p.summary ? <p className="mt-2 max-w-prose">{p.summary}</p> : null}
      {p.check_reasons.length ? (
        <ul className="mt-3 space-y-1">
          {p.check_reasons.map((r) => (
            <li key={r} className="text-brass">
              {r}
            </li>
          ))}
        </ul>
      ) : null}

      {buy && p.entry ? (
        <dl className="num mt-4 grid grid-cols-2 gap-x-8 gap-y-3 sm:grid-cols-4">
          <div>
            <dt className="text-muted">Entry</dt>
            <dd className="text-md">{price(p.entry)}</dd>
          </div>
          <div>
            <dt className="text-muted">Stop loss</dt>
            <dd className="text-md text-down">
              {price(p.stop_loss)} <span className="text-sm">({pct(-(p.sizing?.stop_pct ?? 0))})</span>
            </dd>
          </div>
          {tp.map((t, i) => (
            <div key={t.price}>
              <dt className="text-muted">
                TP{i + 1} · jual {p.take_profits[i]?.sell_percent ?? "—"}%
              </dt>
              <dd className="text-md text-up">
                {price(t.price)} <span className="text-sm">({pct(t.pct)}, 1:{t.risk_reward})</span>
              </dd>
            </div>
          ))}
          <div>
            <dt className="text-muted">Ukuran posisi</dt>
            <dd className="text-md">
              {p.sizing ? `${p.sizing.quantity} (risiko ${p.sizing.risk_amount} USDT)` : "—"}
            </dd>
          </div>
          <div>
            <dt className="text-muted">Tahan maksimal</dt>
            <dd className="text-md">{p.max_hold_hours ? `${Number(p.max_hold_hours)} jam` : "—"}</dd>
          </div>
          <div>
            <dt className="text-muted">Keyakinan AI</dt>
            <dd className="text-md">{p.confidence ?? "—"} / 100</dd>
          </div>
        </dl>
      ) : null}

      {p.reasons.length || p.risks.length ? (
        <div className="mt-4 grid gap-6 md:grid-cols-2">
          {p.reasons.length ? (
            <div>
              <h4 className="text-muted">Alasan</h4>
              <ul className="mt-1 list-disc space-y-1 pl-5">
                {p.reasons.map((r) => (
                  <li key={r}>{r}</li>
                ))}
              </ul>
            </div>
          ) : null}
          {p.risks.length ? (
            <div>
              <h4 className="text-muted">Risiko</h4>
              <ul className="mt-1 list-disc space-y-1 pl-5">
                {p.risks.map((r) => (
                  <li key={r}>{r}</li>
                ))}
              </ul>
            </div>
          ) : null}
        </div>
      ) : null}
      {p.invalidation ? (
        <p className="mt-3">
          <span className="text-muted">Ide ini salah kalau: </span>
          {p.invalidation}
        </p>
      ) : null}
      {p.check_warnings.length ? <p className="mt-2 text-brass">{p.check_warnings.join(" ")}</p> : null}
      <p className="mt-3 text-xs text-faint">
        Berdasarkan candle yang tutup sampai {when(p.data_as_of)} di harga {price(p.price_at_request)}.
        {p.input_tokens ? ` ${p.input_tokens + (p.output_tokens ?? 0)} token, ${((p.latency_ms ?? 0) / 1000).toFixed(1)} dtk.` : ""}
      </p>
      {journalHref ? (
        <Link href={journalHref} className="mt-3 inline-block underline decoration-faint underline-offset-4 hover:decoration-paper">
          Saya ambil trade ini: catat di jurnal
        </Link>
      ) : null}
    </article>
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
        <Link href="/settings/ai" className="text-paper underline decoration-faint underline-offset-4">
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
          className="mt-1 w-44 rounded-sm border border-rule-strong bg-panel px-2 py-1.5"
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
          className="mt-1 w-52 rounded-sm border border-rule-strong bg-panel px-2 py-1.5"
        >
          {configured.map((p) => (
            <option key={p.provider} value={p.provider}>
              {NAMES[p.provider]} · {p.model}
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
  if (!rows.length) return null;
  return (
    <div className="mt-3 overflow-x-auto">
    <table className="grid-table">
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
            <td className="r">{s.requests}</td>
            <td className="r">{s.buy_accepted}</td>
            <td className="r">{s.buy_rejected}</td>
            <td className="r">{s.wait}</td>
            <td className="r">{s.resolved}</td>
            <td className="r">{s.tp1_rate_pct !== null ? `${s.tp1_rate_pct}%` : "—"}</td>
            <td className={`r ${tone(s.avg_return_pct)}`}>{pct(s.avg_return_pct)}</td>
            <td className="r">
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
      <table className="grid-table">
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
            <tr key={p.id} className="cursor-pointer" onClick={() => onPick(p)}>
              <td>{when(p.created_at)}</td>
              <td>{p.symbol}</td>
              <td className="text-muted">{p.model}</td>
              <td>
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
              <td className="r">{p.confidence ?? "—"}</td>
              <td className="r">{p.entry ? price(p.entry) : "—"}</td>
              <td className="r">{p.stop_loss ? price(p.stop_loss) : "—"}</td>
              <td className="r">{p.take_profits[0] ? price(String(p.take_profits[0].price)) : "—"}</td>
              <td>{p.outcome ? (OUTCOMES[p.outcome] ?? p.outcome) : "—"}</td>
              <td className={`r ${tone(p.outcome_return_pct)}`}>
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
    <div className="max-w-5xl space-y-12">
      <PageHeader title="AI analyst">
        <span>
          AI (pakai key-mu sendiri) membaca data pasar dan mengusulkan trade. Aturanmu yang memutuskan.{" "}
          <Link href="/settings/ai" className="underline decoration-faint underline-offset-4 hover:text-paper">
            Atur key AI
          </Link>
        </span>
      </PageHeader>
      <p className="max-w-prose border-l-2 border-brass py-1 pl-4">
        Halaman ini eksperimen lama: entry, stop dan target di sini usulan AI, bukan hitungan mesin Valtrixo, dan belum terbukti untung. Jangan dipakai buat trading. Sinyal dari mesin ada di{" "}
        <Link href="/signals" className="underline decoration-faint underline-offset-4 hover:decoration-paper">
          Trading › Sinyal
        </Link>
        .
      </p>

      {settings.error ? <ErrorNote message={settings.error} /> : null}
      {settings.loading && !s ? <Loading /> : null}

      {s ? (
        <>
          <section aria-labelledby="ask-heading">
            <h2 id="ask-heading" className="heading border-b border-rule pb-2">
              Tanya soal satu pair
            </h2>
            <p className="mt-3 max-w-prose text-muted">
              AI menerima candle yang sudah tutup di 1D, 4H, 1H dan 15m, nilai indikator, dan apa yang dilihat
              strategi. Jawabannya lalu dicek: entry dekat harga sekarang, stop di bawah entry, target di atasnya,
              dan batas risikomu. BUY yang gagal cek ditandai ditolak. Tidak ada yang dikirim kalau data pasar telat.
            </p>
            <div className="mt-4">
              <Ask
                settings={s}
                onDone={(p) => {
                  setCurrent(p);
                  history.reload();
                  settings.reload();
                }}
              />
            </div>
            {current ? (
              <div className="mt-8">
                <PredictionCard p={current} />
              </div>
            ) : null}
          </section>

          <section aria-labelledby="track-heading">
            <h2 id="track-heading" className="heading border-b border-rule pb-2">
              Rekam jejak
            </h2>
            <p className="mt-3 max-w-prose text-muted">
              Setiap BUY yang lolos diikuti di candle 15m sejak open berikutnya: TP1 duluan, stop duluan, atau
              waktu habis. Jawaban WAIT menunjukkan seberapa jauh harga naik dan turun dalam 24 jam berikutnya.
              Nilai AI-nya setelah puluhan jawaban, bukan beberapa.
            </p>
            {history.data ? <Track stats={history.data.stats} /> : null}
            <div className="mt-6">
              {history.error ? <ErrorNote message={history.error} /> : null}
              {history.data ? <History list={history.data.predictions} onPick={setCurrent} /> : null}
            </div>
          </section>
        </>
      ) : null}
    </div>
  );
}
