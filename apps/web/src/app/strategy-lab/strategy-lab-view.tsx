"use client";

import Link from "next/link";
import { useState } from "react";

import { selectClass } from "@/components/Form";
import { PageHeader } from "@/components/PageHeader";
import { ErrorNote, Loading } from "@/components/States";
import { ActionLink, Chip, inlineLink, More, Notice, Panel } from "@/components/ui";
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
  const avg = signed(stats?.avg_r ?? null);

  return (
    <li className="px-4 py-3 md:px-5">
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
          </span>
          {s.side === "short" ? <Chip tone="down">short</Chip> : null}
        </label>
        <span className="num text-xs text-muted">
          {stats?.signals ? (
            <>
              {stats.signals} sinyal
              {stats.closed ? (
                <>
                  , rata-rata <span className={avg.cls}>{avg.text}R</span> dari {stats.closed} selesai
                </>
              ) : (
                ", belum ada yang selesai"
              )}
            </>
          ) : (
            <>
              {TF_WORDS[s.entry_timeframe] ?? s.entry_timeframe}, {holdText(s.exit_plan.max_hold_hours)}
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
                className={selectClass}
              >
                <option value="spot">Spot</option>
                <option value="futures">Futures</option>
              </select>
            </label>
          ) : (
            <Chip>Futures</Chip>
          )}
          <label className="flex items-center gap-2">
            <span className="text-muted">Exit</span>
            <select value={current} disabled={busy} onChange={(e) => void save({ preset: e.target.value })} className={selectClass}>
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
    <>
      {byCategory(data.strategies).map((g) => {
        const on = g.items.filter((s) => s.enabled).length;
        return (
          <Panel key={g.key} title={g.label} flush aside={<Chip tone={on ? "up" : "plain"}>{on} dipantau</Chip>} help={<p>{g.note}</p>}>
            <ul className="divide-y divide-rule">
              {[...g.items.filter((s) => s.enabled), ...g.items.filter((s) => !s.enabled)].map((s) => (
                <StrategyRow key={s.key} s={s} presets={data.presets} stats={stats[s.key]} onSaved={onSaved} />
              ))}
            </ul>
          </Panel>
        );
      })}
    </>
  );
}

/* -------------------------------------------------------------------------------------------- page */
export function StrategyLabView() {
  const meta = useApi<StrategiesResponse>("strategies");
  const live = useApi<LiveStrategiesResponse>("live/strategies", 30_000);
  const signals = useApi<SignalList>("signals?limit=1", 60_000);
  const stats = signals.data?.stats ?? {};

  return (
    <div className="space-y-5">
      <PageHeader title="Strategi" lead="Pilih strategi yang mau dipantau live, dan baca aturan di baliknya." />
      <Notice tone="plain">
        <p className="text-muted">
          Pilihan di sini tidak mengubah sinyal mode PAPER di halaman{" "}
          <Link href="/signals" className={inlineLink}>
            Sinyal
          </Link>
          . Cek dulu backtest-nya sebelum menyalakan sebuah strategi.
        </p>
      </Notice>

      {live.error ? <ErrorNote message={live.error} /> : null}
      {live.data ? <LiveStrategies data={live.data} stats={stats} onSaved={live.reload} /> : <Loading />}
      <More label="Kapan sebuah strategi layak dinyalakan">
        <p className="max-w-3xl text-muted">
          Nyalakan hanya strategi yang backtest walk-forward-nya (di market yang sama, dengan 6 bulan terakhir disisihkan) tetap di atas nol setelah biaya, dan menang dari masuk acak.
        </p>
        <p className="max-w-3xl text-muted">
          Paper trade masuk di open 15m berikutnya dengan fee dan slippage-mu, mengikuti exit plan persis, dan muncul di Jurnal bagian Paper. Tanya AI memakai satu jatah request AI
          harian per sinyal.
        </p>
      </More>

      {meta.error ? <ErrorNote message={meta.error} /> : null}
      {meta.data ? (
        <>
          <Panel
            title="Aturan tiap strategi"
            flush
            help={
              <p>
                Hanya candle yang sudah tutup yang dipakai. Sinyal muncul saat semua aturan terpenuhi di candle timeframe strategi; trade dimulai di open candle 15 menit berikutnya.
                Mengubah aturan atau angka membuat versi baru, jadi backtest lama tetap bisa dibandingkan.
              </p>
            }
          >
            {byCategory(meta.data.strategies).map((g) => (
              <div key={g.key} className="border-b border-rule last:border-b-0">
                <h3 className="bg-ground px-4 py-2 text-xs font-semibold text-muted md:px-5">{g.label}</h3>
                <div className="divide-y divide-rule">
                  {g.items.map((s) => (
                    <details key={s.key} className="group">
                      <summary className="flex cursor-pointer list-none flex-wrap items-center justify-between gap-x-4 gap-y-1 px-4 py-3 hover:bg-raised md:px-5 [&::-webkit-details-marker]:hidden">
                        <span className="flex items-center gap-2.5">
                          <svg aria-hidden width="10" height="10" viewBox="0 0 10 10" className="shrink-0 text-faint transition-transform group-open:rotate-90">
                            <path d="M3 1l4 4-4 4" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" />
                          </svg>
                          <span className="font-medium">{s.name}</span>
                          <span className="text-xs text-faint">v{s.version}</span>
                          {s.side === "short" ? <Chip tone="down">short</Chip> : null}
                        </span>
                        <span className="text-xs text-muted">{TF_WORDS[s.entry_timeframe] ?? s.entry_timeframe}</span>
                      </summary>
                      <div className="space-y-3 border-t border-rule bg-ground px-4 py-4 md:px-5">
                        <p className="max-w-3xl">{s.description}</p>
                        <ol className="max-w-3xl list-decimal space-y-1 pl-6 text-muted">
                          {s.rules.map((r) => (
                            <li key={r}>{r}</li>
                          ))}
                        </ol>
                        <p className="max-w-3xl text-muted">
                          Exit bawaan: <span className="text-paper">{s.default_preset}</span> ({meta.data?.preset_labels?.[s.default_preset]})
                        </p>
                        <ActionLink href={`/backtesting?strategy=${s.key}`}>Backtest strategi ini</ActionLink>
                      </div>
                    </details>
                  ))}
                </div>
              </div>
            ))}
          </Panel>

          <Panel
            title="Exit plan"
            flush
            help={
              <p>
                Stop bisa persentase tetap, kelipatan rata-rata range candle (ATR), atau low setup-nya. Target berupa persen atau kelipatan risiko (R: 1R adalah jarak entry ke stop).
                Ukuran posisi mengikuti risiko per trade, jadi stop yang lebih lebar artinya posisi lebih kecil, bukan rugi lebih besar. Setelah target pertama kena, stop pindah ke
                harga entry.
              </p>
            }
          >
            <div className="overflow-x-auto">
              <table className="grid-table stack">
                <thead>
                  <tr>
                    <th>Preset</th>
                    <th>Rencana</th>
                    <th>Cocok untuk</th>
                  </tr>
                </thead>
                <tbody className="num align-top">
                  {presetKeys(meta.data.presets).map((k) => (
                    <tr key={k}>
                      <td className="font-medium">{k}</td>
                      <td data-label="Rencana" className="wide min-w-64 !whitespace-normal">
                        {meta.data?.preset_labels?.[k] ?? ""}
                      </td>
                      <td data-label="Cocok untuk" className="wide min-w-64 !whitespace-normal text-muted">
                        {PRESET_NOTES[k] ?? ""}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </Panel>
        </>
      ) : meta.loading ? (
        <Loading />
      ) : null}
    </div>
  );
}
