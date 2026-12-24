"use client";

import Link from "next/link";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { useCallback, useMemo, useState } from "react";

import { CandleChart, toBar, type ChartBar } from "@/components/CandleChart";
import { selectClass } from "@/components/Form";
import { SideBar, SideRecord, SideWord } from "@/components/SideCall";
import { useLiveData } from "@/components/LiveData";
import { PageHeader } from "@/components/PageHeader";
import { ErrorNote, Loading } from "@/components/States";
import { Figure, Figures, inlineLink, Panel, Segments } from "@/components/ui";
import { HORIZON_LABEL, cone, halfWidth, paysOff, signedPct } from "@/lib/forecast";
import { bps, compactNumber, decimalsOf, direction, percent, price, when } from "@/lib/format";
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

/** Higher or lower for every horizon, each with its record on unseen data. */
function SidePanel({ forecasts }: { forecasts: HorizonForecast[] }) {
  const sides = forecasts.flatMap((f) => (f.side ? [f.side] : []));
  const cost = sides.find((s) => s.cost_pct != null)?.cost_pct;
  if (!sides.length) {
    return (
      <Panel title="Naik atau turun">
        <p className="text-muted">Belum ada tebakan. Muncul setelah training mingguan berikutnya di server.</p>
      </Panel>
    );
  }
  return (
    <Panel
      title="Naik atau turun"
      flush
      help={
        <>
          <p>Peluang harga lebih tinggi atau lebih rendah saat waktunya habis. &quot;Belum ada edge&quot; artinya tebakannya belum terbukti lebih baik dari asal tebak.</p>
          {paysOff(sides) === false && cost != null ? (
            <p>Gerak yang ditebak rata-rata masih lebih kecil dari biaya beli lalu jual ({cost.toFixed(2)}%). Pakai untuk membaca pasar, jangan jadi satu-satunya alasan masuk.</p>
          ) : null}
        </>
      }
    >
      <ul className="divide-y divide-rule">
        {forecasts.map((f) => (
          <li key={f.horizon} className={`space-y-1.5 px-4 py-2.5 md:px-5 ${f.expired ? "opacity-60" : ""}`}>
            <div className="flex justify-between gap-3">
              <span className="text-muted">{HORIZON_LABEL[f.horizon]}</span>
              <span className="num font-semibold">{f.side ? <SideWord s={f.side} /> : <span className="font-normal text-faint">menunggu putaran baru</span>}</span>
            </div>
            {f.side ? (
              <>
                <SideBar s={f.side} />
                <div className="num flex justify-between gap-3 text-xs text-faint">
                  <span>{f.expired ? "kedaluwarsa" : <SideRecord s={f.side} />}</span>
                  <span className={f.side.proven ? "text-up" : ""}>{f.side.proven ? "terbukti" : "belum ada edge"}</span>
                </div>
              </>
            ) : null}
          </li>
        ))}
      </ul>
    </Panel>
  );
}

function ForecastPanel({ symbol, forecasts, shown, onShow }: { symbol: string; forecasts: HorizonForecast[]; shown: boolean; onShow: (v: boolean) => void }) {
  return (
    <Panel
      title="Rentang wajar"
      flush
      help={
        <p>
          Harga diperkirakan tetap di dalam rentang sekitar 8 dari 10 kali. Di chart, garis di sisi yang lebih mungkin berwarna.{" "}
          <Link href={`/forecast?symbol=${symbol}`} className={inlineLink}>
            Rincian
          </Link>
        </p>
      }
    >
      <dl className="divide-y divide-rule">
        {forecasts.map((f) => (
          <div key={f.horizon} className={`flex justify-between gap-3 px-4 py-2 md:px-5 ${f.expired ? "opacity-60" : ""}`}>
            <dt className="text-muted">{HORIZON_LABEL[f.horizon]}</dt>
            <dd className="num text-right">
              <span className="font-medium">{halfWidth(f.lower_pct, f.upper_pct)}</span>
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
      <label className="flex cursor-pointer items-center gap-2 border-t border-rule px-4 py-3 md:px-5">
        <input type="checkbox" checked={shown} onChange={(e) => onShow(e.target.checked)} />
        <span>Gambar di chart</span>
      </label>
    </Panel>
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
    <div className="space-y-5">
      <PageHeader title={symbol.replace(/USDT$/, "/USDT")}>
        <span className={`text-xs ${stream === "live" ? "text-up" : ""}`}>{STREAM_TEXT[stream]}</span>
        <select aria-label="Koin" value={symbol} onChange={(e) => select({ symbol: e.target.value })} className={selectClass}>
          {!asset ? <option value={symbol}>{symbol}</option> : null}
          {(assets.data ?? []).map((a) => (
            <option key={a.symbol} value={a.symbol}>
              {a.symbol}
            </option>
          ))}
        </select>
        <Segments label="Timeframe" options={timeframes.map((t) => [t, t] as const)} value={tf} onChange={(t) => select({ tf: t })} />
      </PageHeader>

      {rest.error && !restData ? <ErrorNote message={rest.error} /> : null}

      <Panel>
        <Figures>
          <Figure name="Harga terakhir" value={<span className="text-lg">{price(ticker?.last_price)}</span>} />
          <Figure name="Perubahan 24 jam" value={percent(ticker?.price_change_pct_24h)} tone={dir === "up" ? "text-up" : dir === "down" ? "text-down" : ""} />
          <Figure
            name="Rentang 24 jam"
            value={
              <>
                {price(ticker?.low_24h)} – {price(ticker?.high_24h)}
              </>
            }
          />
          <Figure name="Volume 24 jam" value={`${compactNumber(ticker?.quote_volume_24h)} USDT`} />
          <Figure name="Spread" value={bps(ticker?.spread_bps)} />
        </Figures>
      </Panel>

      <div className="grid items-start gap-5 xl:grid-cols-[minmax(0,1fr)_19rem]">
        <div className="panel min-w-0">
          {restData || bars.length ? (
            bars.length ? (
              <CandleChart bars={bars} precision={precision} resetKey={`${key}|${restData ? 1 : 0}`} cone={ahead} />
            ) : (
              <p className="p-6 text-muted">
                Belum ada candle {tf} yang tersimpan untuk {symbol}.
              </p>
            )
          ) : (
            <div className="p-6">
              <Loading label="Memuat candle" />
            </div>
          )}
        </div>

        {ranges.length ? (
          <div className="xl:row-span-2">
            <SidePanel forecasts={ranges} />
          </div>
        ) : null}

        <div className="grid items-start gap-5 md:grid-cols-2">
          {ranges.length ? <ForecastPanel symbol={symbol} forecasts={ranges} shown={showCone} onShow={setShowCone} /> : null}
          <Panel title={`Data ${tf}`}>
            <dl className="space-y-2">
              <div className="flex justify-between gap-3">
                <dt className="text-muted">Kesegaran</dt>
                <dd className={restData?.data_status === "ok" ? "" : "text-brass"}>{restData ? (FRESH[restData.data_status] ?? restData.data_status) : "—"}</dd>
              </div>
              <div className="flex justify-between gap-3">
                <dt className="text-muted">Candle terakhir</dt>
                <dd className="num">{when(lastCandle?.open_time)}</dd>
              </div>
              <div className="flex justify-between gap-3">
                <dt className="text-muted">Sumber</dt>
                <dd className="text-right">{lastCandle ? (lastCandle.source === "aggregated" ? "candle 1m, menunggu cek" : "kline Binance") : "—"}</dd>
              </div>
            </dl>
            {forming?.is_partial ? (
              <p className="text-xs text-brass">Candle yang sedang berjalan kehilangan beberapa menit awal. Ditampilkan pudar dan tidak pernah dipakai untuk sinyal.</p>
            ) : null}
          </Panel>
        </div>
      </div>
    </div>
  );
}
