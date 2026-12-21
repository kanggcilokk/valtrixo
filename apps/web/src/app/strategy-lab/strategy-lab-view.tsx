"use client";

import Link from "next/link";
import { useState } from "react";

import { PageHeader } from "@/components/PageHeader";
import { ErrorNote, Loading } from "@/components/States";
import { apiSend } from "@/lib/send";
import { byCategory } from "@/lib/strategies";
import type { LiveStrategiesResponse, LiveStrategy, SignalList, SignalStats, StrategiesResponse } from "@/lib/types";
import { useApi } from "@/lib/useApi";

const PRESET_NOTES: Record<string, string> = {
  quick: "Profit kecil tapi sering. Stop ketat, semua ditutup dalam 2 hari.",
  standard: "Target pertama setara risiko, kedua dua kali risiko, sisanya trailing.",
  patient: "Stop lebih lebar dengan posisi lebih kecil, jadi koreksi punya ruang. Ditahan sampai seminggu.",
  atr: "Stop 2× rata-rata range candle, jadi menyesuaikan seberapa liar koinnya. Target 1R dan 2R.",
  structure: "Stop tepat di bawah low setup-nya; kalau low itu jebol, idenya salah.",
  reversion: "Untuk pantulan: exit cepat di 1R dan 2R, ditutup dalam sehari.",
  trend: "Tanpa target tetap: stop mengikuti 3× ATR di belakang harga terbaik, sampai 14 hari. Win rate rendah, profit besar sesekali.",
  long_term: "Untuk jangka panjang: stop 2,5× ATR harian, tanpa target, trailing 4× ATR, ditahan sampai 6 bulan.",
};
const PRESET_ORDER = ["quick", "standard", "patient", "atr", "structure", "reversion", "trend", "long_term"];
const TF_WORDS: Record<string, string> = { "15m": "15 menit", "1h": "1 jam", "4h": "4 jam", "1d": "harian" };

function presetKeys(presets: Record<string, unknown>): string[] {
  return [...PRESET_ORDER.filter((k) => k in presets), ...Object.keys(presets).filter((k) => !PRESET_ORDER.includes(k))];
}
function holdText(hours: number): string {
  return hours >= 72 ? `maks ${+(hours / 24).toFixed(0)} hari` : `maks ${hours} jam`;
}
function signed(v: number | null | undefined): { text: string; cls: string } {
  if (v === null || v === undefined) return { text: "—", cls: "" };
  return { text: `${v > 0 ? "+" : ""}${v.toFixed(2)}`, cls: v > 0 ? "text-up" : v < 0 ? "text-down" : "" };
}

/* --------------------------------------------------------------------------------- live strategies */
function StrategyRow({ s, presets, stats, onSaved }: {
  s: LiveStrategy;
  presets: Record<string, string>;
  stats?: SignalStats;
  onSaved: () => void;
}) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const current = Object.entries(presets).find(([, label]) => label === s.exit_plan_label)?.[0] ?? "custom";

  const save = async (change: Partial<LiveStrategy> & { preset?: string }) => {
    setBusy(true);
    setError(null);
    const next = { ...s, ...change };
    try {
      await apiSend("PUT", `live/strategies/${s.key}`, {
        enabled: next.enabled,
        market: next.market,
        paper_trading: next.paper_trading,
        ai_second_opinion: next.ai_second_opinion,
        alerts: next.alerts,
        ...(change.preset ? { preset: change.preset } : {}),
      });
      onSaved();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Gagal menyimpan.");
    } finally {
      setBusy(false);
    }
  };
  const check = (key: "paper_trading" | "ai_second_opinion" | "alerts", label: string) => (
    <label className="flex items-center gap-2">
      <input type="checkbox" checked={s[key]} disabled={busy} onChange={(e) => void save({ [key]: e.target.checked })} />
      {label}
    </label>
  );
  const select = "rounded-sm border border-rule-strong bg-panel px-2 py-1";
  const avg = signed(stats?.avg_r ?? null);

  return (
    <li className="border-b border-rule py-3">
      <div className="flex flex-wrap items-center gap-x-4 gap-y-1">
        <label className="flex min-w-0 flex-1 items-center gap-3">
          <input
            type="checkbox"
            className="h-4 w-4 shrink-0"
            checked={s.enabled}
            disabled={busy}
            onChange={(e) => void save({ enabled: e.target.checked })}
            aria-label={`Pantau ${s.name}`}
          />
          <span className={s.enabled ? "text-paper" : "text-muted"}>
            {s.name}
            {s.side === "short" ? <span className="text-down"> · short</span> : null}
          </span>
        </label>
        <span className="num text-xs text-muted">
          {stats?.signals ? (
            <>
              {stats.signals} sinyal
              {stats.closed ? (
                <>
                  {" "}
                  · rata-rata <span className={avg.cls}>{avg.text}R</span> dari {stats.closed} selesai
                </>
              ) : (
                " · belum ada yang selesai"
              )}
            </>
          ) : (
            <>
              {TF_WORDS[s.entry_timeframe] ?? s.entry_timeframe} · {holdText(s.exit_plan.max_hold_hours)}
            </>
          )}
        </span>
      </div>
      {s.enabled ? (
        <div className="mt-3 flex flex-wrap items-center gap-x-6 gap-y-3 pl-7">
          {s.markets.length > 1 ? (
            <label className="flex items-center gap-2">
              <span className="text-muted">Market</span>
              <select
                value={s.market}
                disabled={busy}
                onChange={(e) => void save({ market: e.target.value as LiveStrategy["market"] })}
                className={select}
              >
                <option value="spot">Spot</option>
                <option value="futures">Futures</option>
              </select>
            </label>
          ) : (
            <span className="text-muted">Market: Futures</span>
          )}
          <label className="flex items-center gap-2">
            <span className="text-muted">Exit</span>
            <select value={current} disabled={busy} onChange={(e) => void save({ preset: e.target.value })} className={select}>
              {presetKeys(presets).map((k) => (
                <option key={k} value={k}>
                  {k}
                </option>
              ))}
              {current === "custom" ? <option value="custom">custom</option> : null}
            </select>
          </label>
          {check("paper_trading", "Paper trade")}
          {check("ai_second_opinion", "Tanya AI")}
          {check("alerts", "Telegram")}
          <span className="basis-full text-xs text-faint">{s.exit_plan_label}</span>
        </div>
      ) : null}
      {error ? <p className="mt-2 pl-7 text-down">{error}</p> : null}
    </li>
  );
}

function LiveStrategies({ data, stats, onSaved }: {
  data: LiveStrategiesResponse;
  stats: Record<string, SignalStats>;
  onSaved: () => void;
}) {
  return (
    <div className="space-y-8">
      {byCategory(data.strategies).map((g) => (
        <div key={g.key}>
          <h3 className="font-semibold">
            {g.label} <span className="font-normal text-muted">· {g.items.filter((s) => s.enabled).length} dipantau</span>
          </h3>
          <p className="mt-1 max-w-prose text-xs text-faint">{g.note}</p>
          <ul className="mt-2 border-t border-rule">
            {[...g.items.filter((s) => s.enabled), ...g.items.filter((s) => !s.enabled)].map((s) => (
              <StrategyRow key={s.key} s={s} presets={data.presets} stats={stats[s.key]} onSaved={onSaved} />
            ))}
          </ul>
        </div>
      ))}
      <p className="max-w-prose text-xs text-faint">
        Nyalakan hanya strategi yang backtest walk-forward-nya (di market yang sama, dengan 6 bulan terakhir
        disisihkan) tetap di atas nol setelah biaya, dan menang dari masuk acak. Paper trade masuk di open 15m
        berikutnya dengan fee dan slippage-mu, mengikuti exit plan persis, dan muncul di Jurnal › Paper. Tanya AI
        memakai satu jatah request AI harian per sinyal.
      </p>
    </div>
  );
}

/* -------------------------------------------------------------------------------------------- page */
export function StrategyLabView() {
  const meta = useApi<StrategiesResponse>("strategies");
  const live = useApi<LiveStrategiesResponse>("live/strategies", 30_000);
  const signals = useApi<SignalList>("signals?limit=1", 60_000);
  const stats = signals.data?.stats ?? {};

  return (
    <div className="max-w-5xl space-y-12">
      <PageHeader title="Strategi">
        <span>Pilih strategi yang dipantau live, dan baca aturan di balik setiap sinyal.</span>
      </PageHeader>

      <section aria-labelledby="live-heading" className="space-y-3">
        <h2 id="live-heading" className="heading">
          Dipantau live
        </h2>
        <p className="max-w-prose text-muted">
          Centang strategi yang mau dipantau. Sinyalnya muncul di Trading › Sinyal, dan kalau Telegram dicentang,
          juga dikirim ke Telegram (atur bot-nya di Pengaturan › Telegram).
        </p>
        {live.error ? <ErrorNote message={live.error} /> : null}
        {live.data ? <LiveStrategies data={live.data} stats={stats} onSaved={live.reload} /> : <Loading />}
      </section>

      {meta.error ? <ErrorNote message={meta.error} /> : null}
      {meta.data ? (
        <>
          <section aria-labelledby="catalog-heading" className="space-y-3">
            <h2 id="catalog-heading" className="heading border-b border-rule pb-2">
              Aturan tiap strategi
            </h2>
            <p className="max-w-prose text-muted">
              Hanya candle yang sudah tutup yang dipakai. Sinyal muncul saat semua aturan terpenuhi di candle
              timeframe strategi; trade dimulai di open candle 15 menit berikutnya. Mengubah aturan atau angka
              membuat versi baru, jadi backtest lama tetap bisa dibandingkan.
            </p>
            {byCategory(meta.data.strategies).map((g) => (
            <div key={g.key} className="pt-2">
              <h3 className="pb-1 font-semibold">{g.label}</h3>
              {g.items.map((s) => (
                <details key={s.key} className="group border-b border-rule">
                  <summary className="flex cursor-pointer list-none flex-wrap items-baseline justify-between gap-x-4 gap-y-1 py-3">
                    <span>
                      <span className="mr-2 inline-block text-faint transition-transform group-open:rotate-90">›</span>
                      {s.name} <span className="text-faint">v{s.version}</span>
                      {s.side === "short" ? <span className="text-down"> · short, Futures saja</span> : null}
                    </span>
                    <span className="text-muted">{TF_WORDS[s.entry_timeframe] ?? s.entry_timeframe}</span>
                  </summary>
                  <div className="space-y-3 pb-5 pl-5">
                    <p className="max-w-prose">{s.description}</p>
                    <ol className="list-decimal space-y-1 pl-6">
                      {s.rules.map((r) => (
                        <li key={r}>{r}</li>
                      ))}
                    </ol>
                    <p className="text-muted">
                      Exit bawaan: <span className="text-paper">{s.default_preset}</span> (
                      {meta.data?.preset_labels?.[s.default_preset]}) ·{" "}
                      <Link
                        href={`/backtesting?strategy=${s.key}`}
                        className="underline decoration-faint underline-offset-4 hover:text-paper"
                      >
                        Backtest strategi ini
                      </Link>
                    </p>
                  </div>
                </details>
              ))}
            </div>
            ))}
          </section>

          <section aria-labelledby="exit-heading" className="space-y-3">
            <h2 id="exit-heading" className="heading border-b border-rule pb-2">
              Exit plan
            </h2>
            <p className="max-w-prose text-muted">
              Stop bisa persentase tetap, kelipatan rata-rata range candle (ATR), atau low setup-nya. Target berupa
              persen atau kelipatan risiko (R: 1R adalah jarak entry ke stop). Ukuran posisi mengikuti risiko per
              trade, jadi stop yang lebih lebar artinya posisi lebih kecil, bukan rugi lebih besar. Setelah target
              pertama kena, stop pindah ke harga entry.
            </p>
            <div className="overflow-x-auto">
              <table className="grid-table">
                <thead>
                  <tr>
                    <th>Preset</th>
                    <th>Rencana</th>
                    <th>Cocok untuk</th>
                  </tr>
                </thead>
                <tbody className="num">
                  {presetKeys(meta.data.presets).map((k) => (
                    <tr key={k}>
                      <td>{k}</td>
                      <td>{meta.data?.preset_labels?.[k] ?? ""}</td>
                      <td className="min-w-64 whitespace-normal text-muted" style={{ whiteSpace: "normal" }}>
                        {PRESET_NOTES[k] ?? ""}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </section>
        </>
      ) : meta.loading ? (
        <Loading />
      ) : null}
    </div>
  );
}
