"use client";

import { AreaSeries, ColorType, createChart, type UTCTimestamp } from "lightweight-charts";
import { useEffect, useRef } from "react";

/** Account equity over time from a backtest: [[ms, value], ...]. */
export function EquityChart({ points, start }: { points: [number, number][]; start: number }) {
  const host = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!host.current || points.length === 0) return;
    const chart = createChart(host.current, {
      autoSize: true,
      layout: {
        background: { type: ColorType.Solid, color: "#15171a" },
        textColor: "#8e9299",
        fontFamily: "'Archivo Variable', ui-sans-serif, system-ui",
        fontSize: 11,
        attributionLogo: true,
      },
      grid: { vertLines: { color: "#1f2226" }, horzLines: { color: "#1f2226" } },
      rightPriceScale: { borderColor: "#2a2e34" },
      timeScale: { borderColor: "#2a2e34", timeVisible: true, secondsVisible: false },
      crosshair: { vertLine: { color: "#5f646b" }, horzLine: { color: "#5f646b" } },
    });
    const end = points[points.length - 1][1];
    const color = end >= start ? "#4dae8c" : "#d46a64";
    const series = chart.addSeries(AreaSeries, {
      lineColor: color,
      topColor: `${color}33`,
      bottomColor: `${color}00`,
      lineWidth: 2,
      priceLineVisible: false,
    });
    const seen = new Set<number>();
    const data = points
      .map(([t, v]) => ({ time: Math.floor(t / 1000) as UTCTimestamp, value: v }))
      .filter((d) => (seen.has(d.time) ? false : (seen.add(d.time), true)));
    series.setData(data);
    series.createPriceLine({ price: start, color: "#5f646b", lineWidth: 1, lineStyle: 2, axisLabelVisible: false, title: "start" });
    chart.timeScale().fitContent();
    return () => chart.remove();
  }, [points, start]);

  return <div ref={host} className="h-72 w-full" role="img" aria-label="Equity curve of the backtest" />;
}
