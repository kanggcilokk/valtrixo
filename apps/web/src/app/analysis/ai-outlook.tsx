"use client";

import Link from "next/link";
import { useEffect, useMemo, useState } from "react";

import type { ChartLevel } from "@/components/CandleChart";
import { Button, Message } from "@/components/Form";
import { Empty, ErrorNote } from "@/components/States";
import { price, when } from "@/lib/format";
import { apiSend } from "@/lib/send";
import type { AIOutlook, AIOutlookList, AISettings, OutlookDirection, Timeframe } from "@/lib/types";
import { useApi, useNow } from "@/lib/useApi";

export const OUTLOOK_TIMEFRAMES: Timeframe[] = ["15m", "1h", "4h", "1d"];

const DIRECTION: Record<OutlookDirection, { label: string; cls: string; edge: string; plain: string }> = {
  bullish: { label: "BULLISH", cls: "text-up", edge: "border-up", plain: "cenderung naik" },
  bearish: { label: "BEARISH", cls: "text-down", edge: "border-down", plain: "cenderung turun" },
  sideways: { label: "SIDEWAYS", cls: "text-paper", edge: "border-rule-strong", plain: "belum ada arah jelas" },
};
const RESULT: Record<string, string> = { up: "naik", down: "turun", flat: "datar" };

function horizonText(o: Pick<AIOutlook, "horizon_hours" | "timeframe">): string {
  const h = o.horizon_hours;
  const span = h >= 48 ? `${+(h / 24).toFixed(1)} hari` : `${+h.toFixed(1)} jam`;
  return `24 candle ${o.timeframe} ke depan (± ${span})`;
}
function signedPct(v: string | null): { text: string; cls: string } {
  if (v === null) return { text: "—", cls: "" };
  const n = Number(v);
  return { text: `${n > 0 ? "+" : ""}${n.toFixed(2)}%`, cls: n > 0 ? "text-up" : n < 0 ? "text-down" : "" };
}

/** Levels of an outlook, for drawing on the chart. */
export function outlookLevels(o: AIOutlook | null): ChartLevel[] {
  if (!o || o.status !== "ok") return [];
  return [
    ...o.support_levels.map((p, i) => ({ price: p, title: `S${i + 1}`, kind: "support" as const })),
    ...o.resistance_levels.map((p, i) => ({ price: p, title: `R${i + 1}`, kind: "resistance" as const })),
    ...(o.invalidation_price ? [{ price: Number(o.invalidation_price), title: "Batal", kind: "invalidation" as const }] : []),
  ];
}

function Verdict({ o }: { o: AIOutlook }) {
  const now = useNow(60_000);
  if (o.status !== "ok" || !o.direction) {
    return <ErrorNote message="Request ke AI gagal." hint={o.error ?? undefined} />;
  }
  const d = DIRECTION[o.direction];
  const ends = new Date(o.created_at).getTime() + o.horizon_hours * 3_600_000;
  const running = o.outcome === "open" && (now === null || now < ends);
  const ret = signedPct(o.outcome_return_pct);
  return (
    <article className={`border-l-2 pl-4 ${d.edge}`} aria-live="polite">
      <div className="flex flex-wrap items-baseline gap-x-4 gap-y-1">
        <span className={`text-xl font-semibold ${d.cls}`} style={{ fontStretch: "112%" }}>
          {d.label}
        </span>
        <span className="text-muted">
          {d.plain} · keyakinan <span className="num text-paper">{o.confidence ?? "—"}/100</span>
        </span>
      </div>
      <p className="mt-1 text-muted">
        Untuk {horizonText(o)}, sampai {when(ends)}. Harga saat ditanya {price(o.price_at_request)}.
      </p>
      {o.summary ? <p className="mt-3 max-w-prose">{o.summary}</p> : null}
      {o.reasons.length || o.risks.length ? (
        <div className="mt-4 grid gap-6 md:grid-cols-2">
          {o.reasons.length ? (
            <div>
              <h4 className="text-muted">Alasan</h4>
              <ul className="mt-1 list-disc space-y-1 pl-5">
                {o.reasons.map((r) => (
                  <li key={r}>{r}</li>
                ))}
              </ul>
            </div>
          ) : null}
          {o.risks.length ? (
            <div>
              <h4 className="text-muted">Yang bisa membuatnya salah</h4>
              <ul className="mt-1 list-disc space-y-1 pl-5">
                {o.risks.map((r) => (
                  <li key={r}>{r}</li>
                ))}
              </ul>
            </div>
          ) : null}
        </div>
      ) : null}
      <dl className="num mt-4 grid grid-cols-1 gap-x-8 gap-y-2 sm:grid-cols-3">
        <div>
          <dt className="text-muted">Support (garis hijau)</dt>
          <dd className="text-up">{o.support_levels.length ? o.support_levels.map((p) => price(String(p))).join(" · ") : "—"}</dd>
        </div>
        <div>
          <dt className="text-muted">Resistance (garis merah)</dt>
          <dd className="text-down">
            {o.resistance_levels.length ? o.resistance_levels.map((p) => price(String(p))).join(" · ") : "—"}
          </dd>
        </div>
        <div>
          <dt className="text-muted">Pandangan batal di (garis emas)</dt>
          <dd className="text-brass">{o.invalidation_price ? price(o.invalidation_price) : "—"}</dd>
        </div>
      </dl>
      {o.invalidation ? <p className="mt-2 text-muted">{o.invalidation}</p> : null}
      <p className="mt-3 text-xs text-faint">
        {o.model} · {when(o.created_at)} ·{" "}
        {running
          ? "masih berjalan"
          : o.outcome === "open"
            ? "menunggu dinilai"
            : o.outcome === "no_data"
              ? "tidak bisa dinilai (data kurang)"
              : `harga ${RESULT[o.outcome ?? ""] ?? "—"} ${ret.text}: ${o.correct ? "prediksi benar" : "prediksi salah"}`}
      </p>
    </article>
  );
}

function History({ list, current, onPick }: { list: AIOutlook[]; current: number | null; onPick: (o: AIOutlook) => void }) {
  if (!list.length) return null;
  return (
    <div className="overflow-x-auto">
      <table className="grid-table">
        <thead>
          <tr>
            <th>Waktu</th>
            <th>Chart</th>
            <th>Prediksi</th>
            <th className="r">Yakin</th>
            <th className="r">Harga</th>
            <th>Hasil</th>
          </tr>
        </thead>
        <tbody className="num">
          {list.map((o) => {
            const d = o.direction ? DIRECTION[o.direction] : null;
            const ret = signedPct(o.outcome_return_pct);
            return (
              <tr
                key={o.id}
                className={`cursor-pointer ${current === o.id ? "bg-panel" : ""}`}
                onClick={() => onPick(o)}
                aria-selected={current === o.id}
              >
                <td>{when(o.created_at)}</td>
                <td>{o.timeframe}</td>
                <td className={d?.cls ?? "text-down"}>{d ? d.label : "gagal"}</td>
                <td className="r">{o.confidence ?? "—"}</td>
                <td className="r">{price(o.price_at_request)}</td>
                <td>
                  {o.outcome === "open" || o.outcome === null ? (
                    <span className="text-muted">berjalan</span>
                  ) : o.outcome === "no_data" ? (
                    <span className="text-muted">tanpa data</span>
                  ) : (
                    <>
                      <span className={o.correct ? "text-up" : "text-down"}>{o.correct ? "benar" : "salah"}</span>{" "}
                      <span className={`text-muted ${ret.cls}`}>{ret.text}</span>
                    </>
                  )}
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

function Accuracy({ stats }: { stats: AIOutlookList["stats"] }) {
  const rows = Object.entries(stats).filter(([, s]) => s.outlooks > 0);
  if (!rows.length) return null;
  return (
    <ul className="space-y-1 text-muted">
      {rows.map(([model, s]) => (
        <li key={model}>
          <span className="text-paper">{model.split("/")[1] ?? model}</span>:{" "}
          {s.settled
            ? `benar ${s.correct} dari ${s.settled} prediksi yang sudah selesai (${s.hit_rate_pct}%). Kalau selalu menebak hasil yang paling sering: ${s.naive_hit_rate_pct}%.`
            : `belum ada prediksi yang selesai (${s.open} berjalan).`}
        </li>
      ))}
    </ul>
  );
}

/** "Prediksi AI" for the chart on screen: bullish / bearish / sideways with levels, and a track record. */
export function AIOutlookPanel({
  symbol,
  timeframe,
  onLevels,
}: {
  symbol: string;
  timeframe: Timeframe;
  onLevels: (levels: ChartLevel[]) => void;
}) {
  const settings = useApi<AISettings>("ai/settings");
  const list = useApi<AIOutlookList>(`ai/outlooks?symbol=${symbol}&limit=20`, 60_000);
  const [picked, setPicked] = useState<{ symbol: string; outlook: AIOutlook } | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const allowed = OUTLOOK_TIMEFRAMES.includes(timeframe);
  const configured = settings.data?.providers.some((p) => p.configured) ?? false;

  // what to show: the one just asked or picked, else the newest for this chart
  const current = useMemo(() => {
    if (picked?.symbol === symbol) {
      return list.data?.outlooks.find((o) => o.id === picked.outlook.id) ?? picked.outlook;
    }
    return list.data?.outlooks.find((o) => o.timeframe === timeframe && o.status === "ok") ?? null;
  }, [picked, list.data, symbol, timeframe]);

  useEffect(() => {
    onLevels(current && current.timeframe === timeframe ? outlookLevels(current) : []);
  }, [current, timeframe, onLevels]);

  const ask = async () => {
    setBusy(true);
    setError(null);
    try {
      const o = await apiSend<AIOutlook>("POST", "ai/outlook", { symbol, timeframe });
      setPicked({ symbol, outlook: o });
      list.reload();
      settings.reload();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Request ke AI gagal.");
    } finally {
      setBusy(false);
    }
  };

  return (
    <section aria-labelledby="outlook-heading" className="space-y-4">
      <div className="flex flex-wrap items-baseline justify-between gap-3 border-b border-rule pb-2">
        <h2 id="outlook-heading" className="heading">
          Prediksi AI
        </h2>
        {settings.data ? (
          <span className="num text-xs text-muted">
            {settings.data.used_today} dari {settings.data.daily_request_limit} request AI hari ini
          </span>
        ) : null}
      </div>
      {settings.data && !configured ? (
        <Empty>
          Belum ada key AI.{" "}
          <Link href="/settings/ai" className="text-paper underline decoration-faint underline-offset-4">
            Simpan key OpenAI atau Claude di Pengaturan › AI
          </Link>
          .
        </Empty>
      ) : (
        <div className="flex flex-wrap items-center gap-3">
          <Button onClick={() => void ask()} disabled={busy || !allowed || !configured}>
            {busy ? "Menunggu AI…" : `Prediksi arah chart ${timeframe}`}
          </Button>
          <span className="text-muted">
            {!allowed
              ? "Pilih chart 15m, 1h, 4h atau 1d."
              : busy
                ? "Bisa sampai dua menit."
                : `AI membaca chart ${symbol.replace(/USDT$/, "/USDT")} ${timeframe} yang sedang berjalan dan menebak arah 24 candle ke depan.`}
          </span>
        </div>
      )}
      {error ? <Message tone="error">{error}</Message> : null}
      {current ? <Verdict o={current} /> : null}
      {list.data ? (
        <>
          <History
            list={list.data.outlooks}
            current={current?.id ?? null}
            onPick={(o) => setPicked({ symbol, outlook: o })}
          />
          <Accuracy stats={list.data.stats} />
        </>
      ) : null}
      <p className="max-w-prose text-xs text-faint">
        Ini perkiraan, bukan kepastian. Setiap prediksi dinilai otomatis setelah 24 candle: benar kalau harga
        bergerak minimal 1 ATR ke arah yang ditebak (atau tetap dalam 1 ATR untuk sideways). Percayai AI hanya kalau
        akurasinya jelas lebih tinggi dari tebakan &ldquo;selalu hasil yang paling sering&rdquo;, setelah puluhan
        prediksi.
      </p>
    </section>
  );
}
