"use client";

import {
  CandlestickSeries,
  ColorType,
  HistogramSeries,
  createChart,
  type IChartApi,
  type ISeriesApi,
  type UTCTimestamp,
} from "lightweight-charts";
import { useEffect, useRef } from "react";

import type { CandleRow, FormingCandle } from "@/lib/types";

const UP = "#4dae8c";
const DOWN = "#d46a64";

export interface ChartBar {
  time: number; // UTC seconds
  open: number;
  high: number;
  low: number;
  close: number;
  volume: number;
  forming: boolean;
}

export function toBar(c: CandleRow | FormingCandle, forming: boolean): ChartBar {
  return {
    time: Math.floor(c.open_time / 1000),
    open: Number(c.open),
    high: Number(c.high),
    low: Number(c.low),
    close: Number(c.close),
    volume: Number(c.volume),
    forming,
  };
}

/** Candlestick + volume panes. `bars` must be sorted by time; the last bar may be forming. */
export function CandleChart({ bars, precision, resetKey }: { bars: ChartBar[]; precision: number; resetKey: string }) {
  const host = useRef<HTMLDivElement>(null);
  const chart = useRef<IChartApi | null>(null);
  const candles = useRef<ISeriesApi<"Candlestick"> | null>(null);
  const volume = useRef<ISeriesApi<"Histogram"> | null>(null);
  const lastKey = useRef<string>("");
  const lastTime = useRef<number>(0);

  useEffect(() => {
    if (!host.current) return;
    const c = createChart(host.current, {
      autoSize: true,
      layout: {
        background: { type: ColorType.Solid, color: "#15171a" },
        textColor: "#8e9299",
        fontFamily: "'Archivo Variable', ui-sans-serif, system-ui",
        fontSize: 11,
        panes: { separatorColor: "#2a2e34", separatorHoverColor: "#3a3f46" },
        attributionLogo: true,
      },
      grid: { vertLines: { color: "#1f2226" }, horzLines: { color: "#1f2226" } },
      rightPriceScale: { borderColor: "#2a2e34" },
      timeScale: { borderColor: "#2a2e34", timeVisible: true, secondsVisible: false },
      crosshair: { vertLine: { color: "#5f646b" }, horzLine: { color: "#5f646b" } },
    });
    candles.current = c.addSeries(CandlestickSeries, {
      upColor: UP,
      downColor: DOWN,
      wickUpColor: UP,
      wickDownColor: DOWN,
      borderVisible: false,
    });
    volume.current = c.addSeries(HistogramSeries, { priceFormat: { type: "volume" }, priceLineVisible: false }, 1);
    c.panes()[1]?.setHeight(110);
    chart.current = c;
    return () => {
      c.remove();
      chart.current = null;
    };
  }, []);

  useEffect(() => {
    candles.current?.applyOptions({
      priceFormat: { type: "price", precision, minMove: 1 / 10 ** precision },
    });
  }, [precision]);

  useEffect(() => {
    if (!candles.current || !volume.current) return;
    const toCandle = (b: ChartBar) => ({
      time: b.time as UTCTimestamp,
      open: b.open,
      high: b.high,
      low: b.low,
      close: b.close,
      ...(b.forming ? { color: b.close >= b.open ? `${UP}99` : `${DOWN}99` } : {}),
    });
    const toVol = (b: ChartBar) => ({
      time: b.time as UTCTimestamp,
      value: b.volume,
      color: b.close >= b.open ? `${UP}66` : `${DOWN}66`,
    });
    if (resetKey !== lastKey.current) {
      candles.current.setData(bars.map(toCandle));
      volume.current.setData(bars.map(toVol));
      chart.current?.timeScale().fitContent();
      lastKey.current = resetKey;
      lastTime.current = bars.length ? bars[bars.length - 1].time : 0;
    } else {
      // Incremental: only the newest bar may be replaced, and newer bars appended (library rule).
      for (const b of bars) {
        if (b.time < lastTime.current) continue;
        candles.current.update(toCandle(b));
        volume.current.update(toVol(b));
        lastTime.current = b.time;
      }
    }
  }, [bars, resetKey]);

  return <div ref={host} className="h-[520px] w-full" aria-label="Chart candlestick dengan volume" role="img" />;
}
