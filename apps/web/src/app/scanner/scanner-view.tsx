"use client";

import { useRouter } from "next/navigation";
import { useMemo, useState } from "react";

import { useLiveData } from "@/components/LiveData";
import { MarketSwitch } from "@/components/MarketSwitch";
import { PageHeader } from "@/components/PageHeader";
import { Search } from "@/components/Form";
import { Panel } from "@/components/ui";
import { Empty, ErrorNote, Loading } from "@/components/States";
import { ago, bps, compactNumber, direction, percent, price, secondsSince } from "@/lib/format";
import type { Ticker } from "@/lib/types";
import { useNow } from "@/lib/useApi";

import { FuturesView } from "./futures-view";

type SortKey = "rank" | "symbol" | "change" | "volume" | "spread";
/** The columns a phone has room for; the rest is on the coin's own page. */
const ON_PHONE = new Set<SortKey>(["symbol", "change"]);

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
    <th className={`${right ? "r" : ""} ${ON_PHONE.has(key) ? "" : "desk"}`} aria-sort={sort.key === key ? (sort.desc ? "descending" : "ascending") : "none"}>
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
    <div className="space-y-5">
      <PageHeader title="Scanner" lead="Harga, volume dan kondisi data semua koin yang dipantau.">
        <MarketSwitch value={market} onChange={setMarket} />
      </PageHeader>

      {market === "futures" ? <FuturesView /> : null}
      {market === "spot" && movers.up.length ? (
        <div className="grid gap-5 sm:grid-cols-2">
          {(
            [
              ["Naik paling tinggi, 24 jam", movers.up],
              ["Turun paling dalam, 24 jam", movers.down],
            ] as const
          ).map(([title, list]) => (
            <Panel key={title} title={title}>
              <ul className="num grid grid-cols-3 gap-x-4 gap-y-2 lg:grid-cols-5">
                {list.map((t) => (
                  <li key={t.symbol}>
                    <a href={`/analysis?symbol=${t.symbol}`} className="block hover:underline">
                      <span className="block font-medium">{t.symbol.replace(/USDT$/, "")}</span>
                      <span className={direction(t.price_change_pct_24h) === "up" ? "text-up" : "text-down"}>{percent(t.price_change_pct_24h)}</span>
                    </a>
                  </li>
                ))}
              </ul>
            </Panel>
          ))}
        </div>
      ) : null}

      {market === "spot" ? (
        <Panel
          title="Semua koin"
          flush={rows.length > 0}
          aside={
            <>
              {tickers.data?.captured_at ? <span className={`text-xs ${tickers.data.is_stale ? "text-brass" : "text-muted"}`}>Discan {ago(secondsSince(tickers.data.captured_at, now))}</span> : null}
              <Search value={query} onChange={setQuery} />
            </>
          }
        >
      {tickers.error ? <ErrorNote message={tickers.error} /> : null}
      {tickers.loading && !tickers.data ? <Loading label="Memuat scan terakhir" /> : null}
      {tickers.data && tickers.data.tickers.length === 0 ? (
        <Empty>Belum ada scan. Setelah worker jalan, daftar koin muncul di sini dalam sekitar satu menit.</Empty>
      ) : null}
      {tickers.data?.tickers.length && !rows.length ? <Empty>Tidak ada koin yang cocok dengan &quot;{query}&quot;.</Empty> : null}

      {rows.length > 0 ? (
        <div className="overflow-x-auto">
          <table className="grid-table slim">
            <thead>
              <tr>
                {header("symbol", "Koin")}
                {header("rank", "Peringkat", true)}
                <th className="r">Harga</th>
                {header("change", "24 jam", true)}
                {header("volume", "Volume (USDT)", true)}
                {header("spread", "Spread", true)}
                <th className="desk">Data</th>
                <th className="desk" title={timeframes.join(" ")}>Timeframe</th>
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
                    <td>
                      <a
                        href={`/analysis?symbol=${t.symbol}`}
                        onClick={(e) => e.stopPropagation()}
                        className="font-semibold hover:underline"
                      >
                        {t.symbol.replace(/USDT$/, "")}
                      </a>
                      {t.data_status === "ok" ? null : <span className={`ml-2 text-xs sm:hidden ${st.tone}`}>{st.label}</span>}
                    </td>
                    <td className="desk r num text-muted">
                      {t.universe_rank ?? "—"}
                    </td>
                    <td className="r num">{price(t.last_price)}</td>
                    <td className={`r num font-medium ${dir === "up" ? "text-up" : dir === "down" ? "text-down" : "text-muted"}`}>
                      {percent(t.price_change_pct_24h)}
                    </td>
                    <td className="desk r num">{compactNumber(t.quote_volume_24h)}</td>
                    <td className="desk r num text-muted">{bps(t.spread_bps)}</td>
                    <td className={`desk ${st.tone}`}>{st.label}</td>
                    <td className="desk">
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
        </Panel>
      ) : null}
    </div>
  );
}
