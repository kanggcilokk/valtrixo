"use client";

import Link from "next/link";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { useCallback, useMemo, useState } from "react";

import { CandleChart, toBar, type ChartBar } from "@/components/CandleChart";
import { useLiveData } from "@/components/LiveData";
import { PageHeader } from "@/components/PageHeader";
import { ErrorNote, Loading } from "@/components/States";
import { HORIZON_LABEL, cone, halfWidth, signedPct } from "@/lib/forecast";
import { bps, compactNumber, decimalsOf, direction, percent, price, utcTime } from "@/lib/format";
import {
  type Asset,
  type CandleRow,
  type Candles,
  type ForecastDetail,
  type FormingCandle,
  type HorizonForecast,
  type MarketStreamMessage,
  type Timeframe,
} from "@/lib/types";
import { useApi } from "@/lib/useApi";
import { useMarketStream } from "@/lib/useMarketStream";

interface LiveState {
  key: string;
  closed: Map<number, CandleRow>;
  forming: FormingCandle | null;
}

const TF_SECONDS: Record<string, number> = { "1m": 60, "5m": 300, "15m": 900, "30m": 1800, "1h": 3600, "4h": 14_400, "1d": 86_400, "1w": 604_800 };
const DIRECTION = { BULLISH: "naik", BEARISH: "turun", NEUTRAL: "netral" } as const;

function ForecastPanel({ symbol, forecasts, shown, onShow }: { symbol: string; forecasts: HorizonForecast[]; shown: boolean; onShow: (v: boolean) => void }) {
  const edge = forecasts.some((f) => f.edge && f.direction);
  return (
    <div className="border-t border-rule pt-4">
      <h2 className="heading pb-2">Forecast</h2>
      <dl className="space-y-2">
        {forecasts.map((f) => (
          <div key={f.horizon} className={`flex justify-between gap-3 ${f.expired ? "opacity-60" : ""}`}>
            <dt className="text-muted">{HORIZON_LABEL[f.horizon]}</dt>
            <dd className="num text-right">
              {halfWidth(f.lower_pct, f.upper_pct)}
              <span className="block text-xs text-faint">{f.expired ? "kedaluwarsa" : `${price(f.lower_price)} – ${price(f.upper_price)}`}</span>
              {f.edge && f.direction ? (
                <span className="block text-xs">
                  {DIRECTION[f.direction]} {signedPct(f.expected_pct)}
                </span>
              ) : null}
            </dd>
          </div>
        ))}
      </dl>
      <label className="mt-3 flex items-center gap-2">
        <input type="checkbox" checked={shown} onChange={(e) => onShow(e.target.checked)} />
        <span>Gambar di chart</span>
      </label>
      <p className="mt-3 text-xs text-faint">
        Harga diperkirakan tetap di dalam rentang sekitar 8 dari 10 kali.{edge ? "" : " Arah belum terbukti, jadi tidak ditampilkan."}{" "}
        <Link href={`/forecast?symbol=${symbol}`} className="underline underline-offset-4 hover:text-paper">
          Detail
        </Link>
      </p>
    </div>
  );
}

const FRESH: Record<string, string> = { ok: "terbaru", stale: "telat", missing: "hilang", incomplete: "tidak lengkap" };
const STREAM_TEXT = { off: "Update tiap 5 dtk", connecting: "Menyambung", live: "Live", retrying: "Menyambung ulang" };

export function AnalysisView() {
  const params = useSearchParams();
  const router = useRouter();
  const pathname = usePathname();
  const { tickers, timeframes } = useLiveData();
  const assets = useApi<Asset[]>("market/assets");

  const symbol = (params.get("symbol") ?? "BTCUSDT").toUpperCase();
  const tfParam = params.get("tf") as Timeframe | null;
  const fallbackTf: Timeframe = timeframes.includes("1h") ? "1h" : timeframes[timeframes.length - 1];
  const tf: Timeframe = tfParam && timeframes.includes(tfParam) ? tfParam : fallbackTf;
  const key = `${symbol}|${tf}`;

  const select = (next: { symbol?: string; tf?: Timeframe }) => {
    const q = new URLSearchParams({ symbol: next.symbol ?? symbol, tf: next.tf ?? tf });
    router.replace(`${pathname}?${q.toString()}`, { scroll: false });
  };

  const [live, setLive] = useState<LiveState>({ key: "", closed: new Map(), forming: null });
  const onMessage = useCallback(
    (m: MarketStreamMessage) => {
      if (`${m.symbol}|${m.timeframe}` !== key) return;
      setLive((prev) => {
        const closed = new Map(prev.key === key ? prev.closed : undefined);
        for (const c of m.closed) closed.set(c.open_time, c);
        return { key, closed, forming: m.forming };
      });
    },
    [key],
  );
  const stream = useMarketStream(symbol, tf, onMessage);
  const rest = useApi<Candles>(
    `market/candles?symbol=${symbol}&timeframe=${tf}&limit=500`,
    stream === "live" ? undefined : 5000,
  );

  const restData = rest.data && rest.data.symbol === symbol && rest.data.timeframe === tf ? rest.data : null;
  const bars = useMemo<ChartBar[]>(() => {
    const closed = new Map<number, CandleRow>();
    for (const c of restData?.candles ?? []) closed.set(c.open_time, c);
    if (live.key === key) for (const [t, c] of live.closed) closed.set(t, c);
    const sorted = [...closed.values()].sort((a, b) => a.open_time - b.open_time).map((c) => toBar(c, false));
    const forming = live.key === key && live.forming ? live.forming : restData?.forming ?? null;
    const lastClosed = sorted.length ? sorted[sorted.length - 1].time : -1;
    if (forming && Math.floor(forming.open_time / 1000) > lastClosed) sorted.push(toBar(forming, true));
    return sorted;
  }, [restData, live, key]);

  const [showCone, setShowCone] = useState(true);
  const forecast = useApi<ForecastDetail>(`forecasts/${symbol}?market=spot&limit=1`, 60_000);
  const ranges = useMemo(() => (forecast.data?.symbol === symbol ? forecast.data.forecasts : []), [forecast.data, symbol]);
  const ahead = useMemo(() => (showCone ? cone(ranges, TF_SECONDS[tf] ?? 3600) : []), [ranges, showCone, tf]);

  const asset = assets.data?.find((a) => a.symbol === symbol);
  const ticker = tickers.data?.tickers.find((t) => t.symbol === symbol);
  const precision = decimalsOf(asset?.tick_size, 2);
  const lastCandle = restData?.candles.at(-1);
  const forming = live.key === key && live.forming ? live.forming : restData?.forming ?? null;
  const dir = direction(ticker?.price_change_pct_24h);

  return (
    <div>
      <PageHeader title={symbol.replace(/USDT$/, "/USDT")}>
        <span className={stream === "live" ? "text-up" : undefined}>{STREAM_TEXT[stream]}</span>
      </PageHeader>

      <div className="flex flex-wrap items-center gap-x-6 gap-y-3 pb-4">
        <label className="flex items-center gap-3">
          <span className="text-muted">Koin</span>
          <select
            value={symbol}
            onChange={(e) => select({ symbol: e.target.value })}
            className="rounded-sm border border-rule-strong bg-panel px-2 py-1.5 text-paper"
          >
            {!asset ? <option value={symbol}>{symbol}</option> : null}
            {(assets.data ?? []).map((a) => (
              <option key={a.symbol} value={a.symbol}>
                {a.symbol}
              </option>
            ))}
          </select>
        </label>
        <div role="radiogroup" aria-label="Timeframe" className="flex border border-rule-strong">
          {timeframes.map((t) => (
            <button
              key={t}
              type="button"
              role="radio"
              aria-checked={t === tf}
              onClick={() => select({ tf: t })}
              className={`num px-2.5 py-1.5 ${t === tf ? "bg-paper text-ground" : "text-muted hover:text-paper"}`}
            >
              {t}
            </button>
          ))}
        </div>
      </div>

      {rest.error && !restData ? <ErrorNote message={rest.error} /> : null}

      <div className="grid gap-8 xl:grid-cols-[1fr_17rem]">
        <div className="min-w-0 self-start border border-rule">
          {restData || bars.length ? (
            bars.length ? (
              <CandleChart bars={bars} precision={precision} resetKey={`${key}|${restData ? 1 : 0}`} cone={ahead} />
            ) : (
              <p className="p-6 text-muted">Belum ada candle {tf} yang tersimpan untuk {symbol}.</p>
            )
          ) : (
            <div className="p-6">
              <Loading label="Memuat candle" />
            </div>
          )}
        </div>

        <aside className="space-y-8">
          <dl className="grid grid-cols-2 gap-x-4 gap-y-3 xl:grid-cols-1">
            <div>
              <dt className="text-muted">Harga terakhir</dt>
              <dd className="num text-lg">{price(ticker?.last_price)}</dd>
            </div>
            <div>
              <dt className="text-muted">Perubahan 24 jam</dt>
              <dd className={`num ${dir === "up" ? "text-up" : dir === "down" ? "text-down" : ""}`}>
                {percent(ticker?.price_change_pct_24h)}
              </dd>
            </div>
            <div>
              <dt className="text-muted">Rentang 24 jam</dt>
              <dd className="num">
                {price(ticker?.low_24h)} – {price(ticker?.high_24h)}
              </dd>
            </div>
            <div>
              <dt className="text-muted">Volume 24 jam</dt>
              <dd className="num">{compactNumber(ticker?.quote_volume_24h)} USDT</dd>
            </div>
            <div>
              <dt className="text-muted">Spread</dt>
              <dd className="num">{bps(ticker?.spread_bps)}</dd>
            </div>
          </dl>

          {ranges.length ? <ForecastPanel symbol={symbol} forecasts={ranges} shown={showCone} onShow={setShowCone} /> : null}

          <div className="border-t border-rule pt-4">
            <h2 className="heading pb-2">Data {tf}</h2>
            <dl className="space-y-2">
              <div className="flex justify-between gap-3">
                <dt className="text-muted">Kesegaran</dt>
                <dd className={restData?.data_status === "ok" ? "" : "text-brass"}>
                  {restData ? (FRESH[restData.data_status] ?? restData.data_status) : "—"}
                </dd>
              </div>
              <div className="flex justify-between gap-3">
                <dt className="text-muted">Candle tutup terakhir</dt>
                <dd className="num">{utcTime(lastCandle?.open_time)}</dd>
              </div>
              <div className="flex justify-between gap-3">
                <dt className="text-muted">Sumber</dt>
                <dd>{lastCandle ? (lastCandle.source === "aggregated" ? "dari candle 1m, menunggu cek" : "kline Binance") : "—"}</dd>
              </div>
            </dl>
            {forming?.is_partial ? (
              <p className="mt-3 text-xs text-brass">
                Candle yang sedang berjalan kehilangan beberapa menit awal; ditampilkan pudar dan tidak pernah dipakai untuk sinyal.
              </p>
            ) : null}
          </div>

          <p className="border-t border-rule pt-4 text-muted">
            Sinyal strategi untuk pair ini, lengkap dengan riwayatnya, ada di{" "}
            <Link href="/signals" className="underline decoration-faint underline-offset-4 hover:decoration-paper">
              Trading › Sinyal
            </Link>
            .
          </p>
        </aside>
      </div>
    </div>
  );
}
