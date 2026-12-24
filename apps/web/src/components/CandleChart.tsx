"use client";

import {
  CandlestickSeries,
  ColorType,
  HistogramSeries,
  LineSeries,
  LineStyle,
  createChart,
  type IChartApi,
  type IPriceLine,
  type ISeriesApi,
  type UTCTimestamp,
} from "lightweight-charts";
import { useEffect, useRef } from "react";

import type { ConePoint } from "@/lib/forecast";
import type { CandleRow, FormingCandle } from "@/lib/types";

const UP = "#58c79f";
const DOWN = "#ee8a80";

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

/** A horizontal price line drawn across the chart (support, resistance, invalidation). */
export interface ChartLevel {
  price: number;
  title: string;
  kind: "support" | "resistance" | "invalidation";
}

const LEVEL_STYLE = {
  support: { color: UP, lineStyle: LineStyle.Dashed },
  resistance: { color: DOWN, lineStyle: LineStyle.Dashed },
  invalidation: { color: "#deb45c", lineStyle: LineStyle.Dotted },
} as const;

const EDGE = "#c9ccd1";
const EDGE_WEAKER = "#7b828d";
const NO_CONE: ConePoint[] = [];

function edgeColor(lean: ConePoint["lean"], edge: "lower" | "upper"): string {
  if (!lean) return EDGE;
  if ((lean.side === "up") !== (edge === "upper")) return EDGE_WEAKER;
  return `${lean.side === "up" ? UP : DOWN}${lean.proven ? "" : "b3"}`;
}

/** The most recent candles and the forecast ahead of them fill the view; older ones are a scroll away. */
function showNewest(chart: IChartApi | null, bars: number, ahead: number) {
  if (bars > 160) chart?.timeScale().setVisibleLogicalRange({ from: bars + ahead - 160, to: bars + ahead + 4 });
  else chart?.timeScale().fitContent();
}

/** Candlestick + volume panes. `bars` must be sorted by time; the last bar may be forming. `cone` draws the
 *  forecast range as two dashed lines ahead of the last candle; the likelier side is coloured. */
export function CandleChart({
  bars,
  precision,
  resetKey,
  levels = [],
  cone = NO_CONE,
}: {
  bars: ChartBar[];
  precision: number;
  resetKey: string;
  levels?: ChartLevel[];
  cone?: ConePoint[];
}) {
  const host = useRef<HTMLDivElement>(null);
  const chart = useRef<IChartApi | null>(null);
  const candles = useRef<ISeriesApi<"Candlestick"> | null>(null);
  const volume = useRef<ISeriesApi<"Histogram"> | null>(null);
  const lastKey = useRef<string>("");
  const lastTime = useRef<number>(0);
  const lines = useRef<IPriceLine[]>([]);
  const edges = useRef<{ lower: ISeriesApi<"Line">; upper: ISeriesApi<"Line"> } | null>(null);
  const ahead = useRef(0); // candles the cone reaches past the last one
  const count = useRef(0);

  useEffect(() => {
    if (!host.current) return;
    const c = createChart(host.current, {
      autoSize: true,
      layout: {
        background: { type: ColorType.Solid, color: "#191c21" },
        textColor: "#b0b6bf",
        fontFamily: "'Archivo Variable', ui-sans-serif, system-ui",
        fontSize: 11,
        panes: { separatorColor: "#333942", separatorHoverColor: "#4c545f" },
        attributionLogo: true,
      },
      grid: { vertLines: { color: "#23272e" }, horzLines: { color: "#23272e" } },
      rightPriceScale: { borderColor: "#333942" },
      timeScale: { borderColor: "#333942", timeVisible: true, secondsVisible: false },
      crosshair: { vertLine: { color: "#8d949f" }, horzLine: { color: "#8d949f" } },
    });
    candles.current = c.addSeries(CandlestickSeries, {
      upColor: UP,
      downColor: DOWN,
      wickUpColor: UP,
      wickDownColor: DOWN,
      borderVisible: false,
    });
    const edge = {
      color: EDGE,
      lineWidth: 2,
      lineStyle: LineStyle.Dashed,
      priceLineVisible: false,
      lastValueVisible: true,
      crosshairMarkerVisible: false,
    } as const;
    edges.current = {
      upper: c.addSeries(LineSeries, { ...edge, title: "atas" }),
      lower: c.addSeries(LineSeries, { ...edge, title: "bawah" }),
    };
    volume.current = c.addSeries(HistogramSeries, { priceFormat: { type: "volume" }, priceLineVisible: false }, 1);
    c.panes()[1]?.setHeight(110);
    chart.current = c;
    return () => {
      c.remove();
      chart.current = null;
      edges.current = null;
    };
  }, []);

  useEffect(() => {
    const priceFormat = { type: "price", precision, minMove: 1 / 10 ** precision } as const;
    candles.current?.applyOptions({ priceFormat });
    edges.current?.upper.applyOptions({ priceFormat });
    edges.current?.lower.applyOptions({ priceFormat });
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
      count.current = bars.length;
      showNewest(chart.current, count.current, ahead.current);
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

  useEffect(() => {
    if (!edges.current) return;
    const line = (side: "lower" | "upper") =>
      cone.map((p) => ({ time: p.time as UTCTimestamp, value: p[side], color: edgeColor(p.lean, side) }));
    edges.current.upper.setData(line("upper"));
    edges.current.lower.setData(line("lower"));
    const appeared = ahead.current === 0 && cone.length > 1;
    ahead.current = Math.max(cone.length - 1, 0);
    if (appeared && count.current > 0) showNewest(chart.current, count.current, ahead.current);
  }, [cone]);

  useEffect(() => {
    const series = candles.current;
    if (!series) return;
    for (const l of lines.current) series.removePriceLine(l);
    lines.current = levels.map((l) =>
      series.createPriceLine({
        price: l.price,
        title: l.title,
        lineWidth: 1,
        axisLabelVisible: true,
        ...LEVEL_STYLE[l.kind],
      }),
    );
  }, [levels]);

  return <div ref={host} className="h-[360px] w-full md:h-[520px]" aria-label="Chart candlestick dengan volume" role="img" />;
}
