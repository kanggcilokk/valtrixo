"use client";

import { useRouter } from "next/navigation";
import { useMemo, useState } from "react";

import { useLiveData } from "@/components/LiveData";
import { PageHeader } from "@/components/PageHeader";
import { Empty, ErrorNote, Loading } from "@/components/States";
import { ago, bps, compactNumber, direction, percent, price, secondsSince } from "@/lib/format";
import type { Ticker } from "@/lib/types";
import { useNow } from "@/lib/useApi";

import { FuturesView } from "./futures-view";

type SortKey = "rank" | "symbol" | "change" | "volume" | "spread";

const STATUS_TEXT: Record<Ticker["data_status"], { label: string; tone: string }> = {
  ok: { label: "Terbaru", tone: "text-paper" },
  stale: { label: "Telat", tone: "text-brass" },
  incomplete: { label: "Tidak lengkap", tone: "text-down" },
  unavailable: { label: "Tidak ada ticker", tone: "text-down" },
};

const CELL = { ok: "bg-up/80", stale: "bg-brass", missing: "bg-down" } as const;

function sortValue(t: Ticker, key: SortKey): number | string {
  switch (key) {
    case "rank":
      return t.universe_rank ?? 9999;
    case "symbol":
      return t.symbol;
    case "change":
      return Number(t.price_change_pct_24h ?? -Infinity);
    case "volume":
      return Number(t.quote_volume_24h ?? -Infinity);
    case "spread":
      return Number(t.spread_bps ?? Infinity);
  }
}

export function ScannerView() {
  const { tickers, timeframes } = useLiveData();
  const router = useRouter();
  const now = useNow(5000);
  const [query, setQuery] = useState("");
  const [sort, setSort] = useState<{ key: SortKey; desc: boolean }>({ key: "rank", desc: false });
  const [market, setMarket] = useState<"spot" | "futures">("spot");

  const rows = useMemo(() => {
    const q = query.trim().toUpperCase();
    const list = (tickers.data?.tickers ?? []).filter((t) => !q || t.symbol.includes(q));
    return [...list].sort((a, b) => {
      const va = sortValue(a, sort.key);
      const vb = sortValue(b, sort.key);
      const cmp = typeof va === "string" ? va.localeCompare(String(vb)) : va - (vb as number);
      return sort.desc ? -cmp : cmp;
    });
  }, [tickers.data, query, sort]);

  const movers = useMemo(() => {
    const priced = (tickers.data?.tickers ?? []).filter((t) => t.price_change_pct_24h !== null);
    const byChange = [...priced].sort((a, b) => Number(b.price_change_pct_24h) - Number(a.price_change_pct_24h));
    return { up: byChange.slice(0, 5), down: byChange.slice(-5).reverse() };
  }, [tickers.data]);

  const header = (key: SortKey, label: string, right = false) => (
    <th className={right ? "r" : undefined} aria-sort={sort.key === key ? (sort.desc ? "descending" : "ascending") : "none"}>
      <button
        type="button"
        className="sort hover:text-paper"
        aria-pressed={sort.key === key}
        onClick={() => setSort((s) => ({ key, desc: s.key === key ? !s.desc : key === "change" || key === "volume" }))}
      >
        {label}
        {sort.key === key ? (sort.desc ? " ↓" : " ↑") : ""}
      </button>
    </th>
  );

  return (
    <div>
      <PageHeader title="Scanner">
        <div role="radiogroup" aria-label="Market" className="flex border border-rule-strong">
          {(["spot", "futures"] as const).map((m) => (
            <button
              key={m}
              type="button"
              role="radio"
              aria-checked={market === m}
              onClick={() => setMarket(m)}
              className={`px-3 py-1.5 ${market === m ? "bg-paper text-ground" : "text-muted hover:text-paper"}`}
            >
              {m === "spot" ? "Spot" : "Futures"}
            </button>
          ))}
        </div>
        {market === "spot" && tickers.data?.captured_at ? (
          <span className={tickers.data.is_stale ? "text-brass" : undefined}>
            Discan {ago(secondsSince(tickers.data.captured_at, now))}
          </span>
        ) : null}
      </PageHeader>

      {market === "futures" ? <FuturesView /> : null}
      {market === "spot" && movers.up.length ? (
        <div className="grid gap-x-10 gap-y-3 pb-6 sm:grid-cols-2">
          {(
            [
              ["Naik paling tinggi 24 jam", movers.up],
              ["Turun paling dalam 24 jam", movers.down],
            ] as const
          ).map(([title, list]) => (
            <div key={title}>
              <h2 className="pb-1 text-muted">{title}</h2>
              <ul className="num flex flex-wrap gap-x-4 gap-y-1">
                {list.map((t) => (
                  <li key={t.symbol}>
                    <a href={`/analysis?symbol=${t.symbol}`} className="hover:underline">
                      {t.symbol.replace(/USDT$/, "")}
                    </a>{" "}
                    <span className={direction(t.price_change_pct_24h) === "up" ? "text-up" : "text-down"}>
                      {percent(t.price_change_pct_24h)}
                    </span>
                  </li>
                ))}
              </ul>
            </div>
          ))}
        </div>
      ) : null}

      {market === "spot" ? (
      <>
      <div className="flex flex-wrap items-center gap-4 pb-4">
        <label className="flex items-center gap-3">
          <span className="text-muted">Cari koin</span>
          <input
            type="search"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder="BTC, SOL…"
            className="w-52 rounded-sm border border-rule-strong bg-panel px-2.5 py-1.5 text-paper placeholder:text-faint"
          />
        </label>
      </div>

      {tickers.error ? <ErrorNote message={tickers.error} /> : null}
      {tickers.loading && !tickers.data ? <Loading label="Memuat scan terakhir" /> : null}
      {tickers.data && tickers.data.tickers.length === 0 ? (
        <Empty>Belum ada scan. Setelah worker jalan, daftar koin muncul di sini dalam sekitar satu menit.</Empty>
      ) : null}

      {rows.length > 0 ? (
        <div className="overflow-x-auto">
          <table className="grid-table">
            <thead>
              <tr>
                {header("rank", "#", true)}
                {header("symbol", "Koin")}
                <th className="r">Harga</th>
                {header("change", "24 jam", true)}
                {header("volume", "Volume (USDT)", true)}
                {header("spread", "Spread", true)}
                <th>Data</th>
                <th title={timeframes.join(" ")}>Timeframe</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((t) => {
                const st = STATUS_TEXT[t.data_status];
                const dir = direction(t.price_change_pct_24h);
                return (
                  <tr
                    key={t.symbol}
                    className="cursor-pointer"
                    onClick={() => router.push(`/analysis?symbol=${t.symbol}`)}
                  >
                    <td className="r num text-muted">{t.universe_rank ?? "—"}</td>
                    <td>
                      <a
                        href={`/analysis?symbol=${t.symbol}`}
                        onClick={(e) => e.stopPropagation()}
                        className="font-medium hover:underline"
                      >
                        {t.symbol.replace(/USDT$/, "")}
                      </a>
                      <span className="text-faint">/USDT</span>
                    </td>
                    <td className="r num">{price(t.last_price)}</td>
                    <td className={`r num ${dir === "up" ? "text-up" : dir === "down" ? "text-down" : "text-muted"}`}>
                      {percent(t.price_change_pct_24h)}
                    </td>
                    <td className="r num">{compactNumber(t.quote_volume_24h)}</td>
                    <td className="r num text-muted">{bps(t.spread_bps)}</td>
                    <td className={st.tone}>{st.label}</td>
                    <td>
                      <span className="flex gap-[3px]" aria-label={timeframes.map((tf) => `${tf} ${t.timeframe_health[tf]?.status ?? "tidak dipantau"}`).join(", ")}>
                        {timeframes.map((tf) => {
                          const h = t.timeframe_health[tf];
                          return (
                            <span
                              key={tf}
                              title={`${tf}: ${h?.status ?? "tidak dipantau"}`}
                              className={`block h-3 w-[7px] ${h ? CELL[h.status] : "bg-rule"}`}
                            />
                          );
                        })}
                      </span>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      ) : null}
      </>
      ) : null}
    </div>
  );
}
