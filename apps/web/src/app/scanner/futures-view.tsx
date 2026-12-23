"use client";

import { useMemo, useState } from "react";

import { Message, Search } from "@/components/Form";
import { Figure, Figures, Panel } from "@/components/ui";
import { Empty, ErrorNote, Loading } from "@/components/States";
import { ago, avgPrice, bps, compactNumber, direction, percent, secondsSince, when } from "@/lib/format";
import type { CandleState, FuturesContract, FuturesUniverse } from "@/lib/types";
import { useApi, useNow } from "@/lib/useApi";

const TFS = ["15m", "1h", "4h", "1d"] as const;
const CELL: Record<CandleState, string> = { ok: "bg-up/80", stale: "bg-brass", missing: "bg-down" };
const STATE_TEXT: Record<CandleState, string> = { ok: "terbaru", stale: "telat", missing: "belum ada" };

type SortKey = "rank" | "symbol" | "change" | "volume" | "funding" | "basis" | "oi";
/** The columns a phone has room for. */
const ON_PHONE = new Set<SortKey>(["symbol", "change", "funding"]);

function sortValue(c: FuturesContract, key: SortKey): number | string {
  switch (key) {
    case "rank":
      return c.rank ?? 9999;
    case "symbol":
      return c.symbol;
    case "change":
      return Number(c.price_change_pct ?? -Infinity);
    case "volume":
      return Number(c.quote_volume_24h ?? -Infinity);
    case "funding":
      return Number(c.funding_rate ?? -Infinity);
    case "basis":
      return Number(c.basis_bps ?? -Infinity);
    case "oi":
      return Number(c.open_interest_usdt ?? -Infinity);
  }
}

/** Funding per settlement as a percent; positive means longs pay shorts. */
function funding(rate: string | null): { text: string; tone: string; title: string } {
  if (rate == null) return { text: "—", tone: "text-muted", title: "" };
  const pct = Number(rate) * 100;
  return {
    text: `${pct > 0 ? "+" : ""}${pct.toFixed(4)}%`,
    tone: Math.abs(pct) >= 0.05 ? "text-brass" : "",
    title: pct > 0 ? "Positif: long membayar short" : pct < 0 ? "Negatif: short membayar long" : "Nol",
  };
}

export function FuturesView() {
  const data = useApi<FuturesUniverse>("futures/universe", 30_000);
  const now = useNow(5000);
  const [query, setQuery] = useState("");
  const [sort, setSort] = useState<{ key: SortKey; desc: boolean }>({ key: "rank", desc: false });

  const rows = useMemo(() => {
    const q = query.trim().toUpperCase();
    const list = (data.data?.contracts ?? []).filter((c) => !q || c.symbol.includes(q));
    return [...list].sort((a, b) => {
      const va = sortValue(a, sort.key);
      const vb = sortValue(b, sort.key);
      const cmp = typeof va === "string" ? va.localeCompare(String(vb)) : va - (vb as number);
      return sort.desc ? -cmp : cmp;
    });
  }, [data.data, query, sort]);

  const header = (key: SortKey, label: string, right = false, title?: string) => (
    <th className={`${right ? "r" : ""} ${ON_PHONE.has(key) ? "" : "desk"}`} title={title} aria-sort={sort.key === key ? (sort.desc ? "descending" : "ascending") : "none"}>
      <button
        type="button"
        className="sort hover:text-paper"
        aria-pressed={sort.key === key}
        onClick={() => setSort((s) => ({ key, desc: s.key === key ? !s.desc : key !== "rank" && key !== "symbol" }))}
      >
        {label}
        {sort.key === key ? (sort.desc ? " ↓" : " ↑") : ""}
      </button>
    </th>
  );

  const st = data.data?.status;
  return (
    <>
      {data.error ? <ErrorNote message={data.error} /> : null}
      {data.loading && !data.data ? <Loading label="Memuat data futures" /> : null}
      {st && !st.enabled ? <Message tone="warn">Data futures dimatikan (FUTURES_ENABLED=false). Sinyal futures menunggu sampai dinyalakan lagi.</Message> : null}
      {st?.last_error ? (
        <Message tone="warn">
          Binance Futures: {st.last_error}
          {st.paused_until ? ` Dicoba lagi ${when(st.paused_until)}.` : ""}
        </Message>
      ) : null}
      {st?.universe_size ? (
        <Panel title="Kondisi data futures">
          <Figures>
            <Figure name="Kontrak datanya terbaru" value={`${st.fresh} dari ${st.universe_size}`} tone={st.stale.length ? "text-brass" : ""} />
            <Figure name="Funding dan open interest" value={st.metrics_at ? ago(secondsSince(st.metrics_at, now)) : "belum ada"} />
            <Figure name="Daftar kontrak diperbarui" value={st.universe_updated_at ? ago(secondsSince(st.universe_updated_at, now)) : "belum pernah"} />
            {st.pending_fetches > 0 ? <Figure name="Histori candle diunduh" value={`${st.pending_fetches} tersisa`} /> : null}
          </Figures>
        </Panel>
      ) : null}
      <Panel
        title="Semua kontrak"
        flush={rows.length > 0}
        aside={<Search label="Cari kontrak" value={query} onChange={setQuery} />}
        help={
          <p>
            Kontrak perpetual USDT-M, dipilih dari volume futures sendiri, terpisah dari Spot. Funding positif berarti long membayar short. Sinyal futures hanya memakai candle
            dan metrik di sini.
          </p>
        }
      >
      {data.data && data.data.contracts.length === 0 ? (
        <Empty>Belum ada data futures. Setelah worker jalan, daftar kontrak terisi dalam sekitar satu menit dan histori candle diunduh bertahap.</Empty>
      ) : null}
      {data.data?.contracts.length && !rows.length ? <Empty>Tidak ada kontrak yang cocok dengan &quot;{query}&quot;.</Empty> : null}

      {rows.length > 0 ? (
        <div className="overflow-x-auto">
          <table className="grid-table slim">
            <thead>
              <tr>
                {header("symbol", "Kontrak")}
                {header("rank", "#", true)}
                <th className="r">Mark</th>
                {header("change", "24 jam", true)}
                {header("volume", "Volume (USDT)", true)}
                {header("funding", "Funding", true, "Funding terakhir per settlement; positif = long membayar")}
                {header("basis", "Basis", true, "Selisih mark terhadap index (bps)")}
                {header("oi", "Open interest", true, "Dalam USDT")}
                <th className="desk r">Spread</th>
                <th className="desk">Candle</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((c) => {
                const dir = direction(c.price_change_pct);
                const f = funding(c.funding_rate);
                return (
                  <tr key={c.symbol}>
                    <td>
                      <span className="font-semibold">{c.symbol.replace(/USDT$/, "")}</span>
                    </td>
                    <td className="desk r num text-muted">
                      {c.rank ?? "—"}
                    </td>
                    <td className="r num">{avgPrice(c.mark_price ?? c.last_price)}</td>
                    <td className={`r num font-medium ${dir === "up" ? "text-up" : dir === "down" ? "text-down" : "text-muted"}`}>
                      {percent(c.price_change_pct)}
                    </td>
                    <td className="desk r num">{compactNumber(c.quote_volume_24h)}</td>
                    <td className={`r num ${f.tone}`} title={f.title}>
                      {f.text}
                    </td>
                    <td className="desk r num text-muted">{c.basis_bps != null ? `${Number(c.basis_bps).toFixed(1)} bps` : "—"}</td>
                    <td className="desk r num">{compactNumber(c.open_interest_usdt)}</td>
                    <td className="desk r num text-muted">{bps(c.spread_bps)}</td>
                    <td className="desk">
                      <span className="flex gap-[3px]" aria-label={TFS.map((tf) => `${tf} ${STATE_TEXT[c.candles[tf] ?? "missing"]}`).join(", ")}>
                        {TFS.map((tf) => (
                          <span
                            key={tf}
                            title={`${tf}: ${STATE_TEXT[c.candles[tf] ?? "missing"]}`}
                            className={`block h-3 w-[7px] ${CELL[c.candles[tf] ?? "missing"]}`}
                          />
                        ))}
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
    </>
  );
}
