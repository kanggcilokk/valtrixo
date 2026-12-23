"use client";

import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { useState } from "react";

import { Button, Message } from "@/components/Form";
import { MarketSwitch, type Market } from "@/components/MarketSwitch";
import { PageHeader } from "@/components/PageHeader";
import { Empty, ErrorNote, Loading } from "@/components/States";
import { HORIZONS, HORIZON_LABEL, REGIME_LABEL, halfWidth, listed, signedPct } from "@/lib/forecast";
import { price, when } from "@/lib/format";
import type { ForecastDetail, ForecastHorizon, ForecastList, HorizonForecast } from "@/lib/types";
import { useApi } from "@/lib/useApi";

const UNCERTAINTY = {
  low: { text: "lebih tenang dari biasanya", tone: "text-muted" },
  normal: { text: "normal", tone: "text-muted" },
  high: { text: "lebih liar dari biasanya", tone: "text-brass" },
} as const;
const DIRECTION = {
  BULLISH: { text: "Naik", tone: "text-up" },
  BEARISH: { text: "Turun", tone: "text-down" },
  NEUTRAL: { text: "Netral", tone: "text-muted" },
} as const;

/** The 80% range of every horizon on one shared percent scale, zero in the middle. */
function RangeBar({ f, limit }: { f: HorizonForecast; limit: number }) {
  const x = (pct: number) => 50 + (pct / limit) * 48;
  const left = x(f.lower_pct);
  return (
    <svg
      viewBox="0 0 100 12"
      preserveAspectRatio="none"
      className="block h-3 w-full min-w-40"
      role="img"
      aria-label={`${HORIZON_LABEL[f.horizon]}: ${signedPct(f.lower_pct)} sampai ${signedPct(f.upper_pct)}`}
    >
      <title>{`${signedPct(f.lower_pct)} sampai ${signedPct(f.upper_pct)}`}</title>
      <line x1="50" x2="50" y1="0" y2="12" stroke="var(--color-rule-strong)" vectorEffect="non-scaling-stroke" />
      <rect x={left} y="3" width={x(f.upper_pct) - left} height="6" fill="var(--color-muted)" opacity="0.55" />
      <line x1={x(f.expected_pct)} x2={x(f.expected_pct)} y1="1" y2="11" stroke="var(--color-paper)" strokeWidth="2" vectorEffect="non-scaling-stroke" />
    </svg>
  );
}

function Edge({ f }: { f: HorizonForecast }) {
  if (!f.edge || !f.direction) return <span className="text-faint">belum ada edge</span>;
  const d = DIRECTION[f.direction];
  return (
    <span className={d.tone}>
      {d.text} {signedPct(f.expected_pct)}
    </span>
  );
}

function Detail({ symbol, market, onClose }: { symbol: string; market: Market; onClose: () => void }) {
  const [horizon, setHorizon] = useState<ForecastHorizon>("24H");
  const detail = useApi<ForecastDetail>(`forecasts/${symbol}?market=${market}&horizon=${horizon}`, 60_000);
  const d = detail.data;
  const limit = Math.max(0.01, ...(d?.forecasts ?? []).flatMap((f) => [Math.abs(f.lower_pct), Math.abs(f.upper_pct)]));
  const scored = d?.history.filter((h) => h.in_range !== null) ?? [];
  const inside = scored.filter((h) => h.in_range).length;
  const reasoned = d?.forecasts.filter((f) => f.reasons.length) ?? [];
  const leans = { up: d?.evidence.filter((e) => e.lean === "up") ?? [], down: d?.evidence.filter((e) => e.lean === "down") ?? [] };

  return (
    <section aria-labelledby="forecast-detail" className="mb-8 border border-rule-strong p-4 sm:p-5">
      <div className="flex flex-wrap items-baseline justify-between gap-3">
        <h2 id="forecast-detail" className="heading">
          {symbol.replace(/USDT$/, "")}
          <span className="font-normal text-faint">/USDT{market === "futures" ? " perp" : ""}</span>
          {d?.regime ? <span className="ml-3 text-sm font-normal text-muted">{REGIME_LABEL[d.regime] ?? d.regime}</span> : null}
        </h2>
        <Button variant="quiet" onClick={onClose}>
          Tutup
        </Button>
      </div>
      {detail.error ? <ErrorNote message={detail.error} /> : null}
      {detail.loading && !d ? <Loading label={`Memuat ${symbol}`} /> : null}
      {d && d.forecasts.length === 0 ? <p className="mt-3 text-muted">Belum ada forecast untuk {symbol}.</p> : null}
      {d && d.forecasts.length ? (
        <div className="overflow-x-auto">
          <table className="grid-table mt-3">
            <thead>
              <tr>
                <th>Horizon</th>
                <th className="r">Bawah</th>
                <th className="w-2/5">Rentang 80%</th>
                <th className="r">Atas</th>
                <th>Arah</th>
                <th>Rentang dari</th>
                <th>Volatilitas</th>
                <th>Berakhir</th>
              </tr>
            </thead>
            <tbody>
              {d.forecasts.map((f) => (
                <tr key={f.horizon} className={f.expired ? "opacity-60" : ""}>
                  <td className="whitespace-nowrap">
                    {HORIZON_LABEL[f.horizon]}
                    <span className={`num block text-xs ${f.expired ? "text-brass" : "text-faint"}`}>
                      {f.expired ? "kedaluwarsa" : `dari ${when(f.reference_at)}`}
                    </span>
                  </td>
                  <td className="r num whitespace-nowrap">
                    {price(f.lower_price)}
                    <span className="block text-xs text-muted">{signedPct(f.lower_pct)}</span>
                  </td>
                  <td>
                    <RangeBar f={f} limit={limit} />
                  </td>
                  <td className="r num whitespace-nowrap">
                    {price(f.upper_price)}
                    <span className="block text-xs text-muted">{signedPct(f.upper_pct)}</span>
                  </td>
                  <td className="whitespace-nowrap">
                    <Edge f={f} />
                  </td>
                  <td className="whitespace-nowrap text-muted">{f.validated ? "model teruji" : "patokan"}</td>
                  <td className={`whitespace-nowrap ${UNCERTAINTY[f.uncertainty].tone}`}>{UNCERTAINTY[f.uncertainty].text}</td>
                  <td className="num whitespace-nowrap text-muted">{when(f.target_at)}</td>
                </tr>
              ))}
            </tbody>
          </table>
          <p className="mt-2 text-xs text-faint">
            Persen dihitung dari harga acuan, yaitu harga saat forecast dibuat (terakhir {price(d.forecasts[0].reference_price)}). Garis terang =
            nilai tengah forecast.
          </p>
        </div>
      ) : null}

      {reasoned.length ? (
        <div className="mt-6">
          <h3 className="text-muted">Alasan model</h3>
          <dl className="mt-1 space-y-1">
            {reasoned.map((f) => (
              <div key={f.horizon} className="flex gap-3">
                <dt className="w-16 shrink-0 text-muted">{HORIZON_LABEL[f.horizon]}</dt>
                <dd>{f.reasons.map((r) => r.text).join("; ")}</dd>
              </div>
            ))}
          </dl>
        </div>
      ) : null}

      {d && d.evidence.length ? (
        <div className="mt-6 grid gap-x-10 gap-y-4 sm:grid-cols-2">
          {(["up", "down"] as const).map((lean) => (
            <div key={lean}>
              <h3 className="text-muted">{lean === "up" ? "Condong naik" : "Condong turun"}</h3>
              <ul className="mt-1 space-y-1">
                {leans[lean].map((e) => (
                  <li key={e.text}>{e.text}</li>
                ))}
                {leans[lean].length === 0 ? <li className="text-faint">tidak ada</li> : null}
              </ul>
            </div>
          ))}
          <p className="text-xs text-faint sm:col-span-2">Kondisi pasar saat ini, bukan prediksi. Belum terbukti bisa menebak arah.</p>
        </div>
      ) : null}

      {d ? (
        <div className="mt-6">
          <div className="flex flex-wrap items-center gap-3">
            <h3 className="text-muted">Forecast yang sudah selesai</h3>
            <div role="radiogroup" aria-label="Horizon riwayat" className="flex border border-rule-strong">
              {HORIZONS.map((h) => (
                <button
                  key={h}
                  type="button"
                  role="radio"
                  aria-checked={horizon === h}
                  onClick={() => setHorizon(h)}
                  className={`px-2.5 py-1 text-xs ${horizon === h ? "bg-paper text-ground" : "text-muted hover:text-paper"}`}
                >
                  {h}
                </button>
              ))}
            </div>
            {scored.length ? (
              <span className="num text-xs text-muted">
                {inside} dari {scored.length} terakhir masuk rentang
              </span>
            ) : null}
          </div>
          {d.history.length ? (
            <div className="max-h-80 overflow-auto">
              <table className="grid-table mt-2">
                <thead>
                  <tr>
                    <th>Dibuat dari harga</th>
                    <th className="r">Rentang</th>
                    <th className="r">Yang terjadi</th>
                    <th>Hasil</th>
                  </tr>
                </thead>
                <tbody>
                  {d.history.map((h) => (
                    <tr key={h.reference_at}>
                      <td className="num whitespace-nowrap">
                        {price(h.reference_price)} <span className="text-faint">{when(h.reference_at)}</span>
                      </td>
                      <td className="r num whitespace-nowrap">
                        {signedPct(h.lower_pct)} … {signedPct(h.upper_pct)}
                      </td>
                      <td className="r num whitespace-nowrap">
                        {h.actual_price ? `${price(h.actual_price)} (${signedPct(h.actual_pct)})` : "—"}
                      </td>
                      <td className={h.in_range === false ? "text-brass" : "text-muted"}>
                        {h.status === "no_data" ? "tidak ada data" : h.in_range ? "di dalam rentang" : "di luar rentang"}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          ) : (
            <p className="mt-2 text-muted">Belum ada yang selesai untuk horizon {HORIZON_LABEL[horizon]}.</p>
          )}
        </div>
      ) : null}
    </section>
  );
}

export function ForecastView() {
  const params = useSearchParams();
  const router = useRouter();
  const pathname = usePathname();
  const market: Market = params.get("market") === "futures" ? "futures" : "spot";
  const picked = params.get("symbol") ?? "";
  const symbol = /^[A-Z0-9]{2,30}$/.test(picked) ? picked : null;
  const [query, setQuery] = useState("");
  const list = useApi<ForecastList>(`forecasts?market=${market}`, 60_000);

  const go = (next: { market?: Market; symbol?: string | null }) => {
    const q = new URLSearchParams();
    const m = next.market ?? market;
    if (m === "futures") q.set("market", m);
    const s = next.symbol === undefined ? symbol : next.symbol;
    if (s) q.set("symbol", s);
    router.replace(q.size ? `${pathname}?${q}` : pathname, { scroll: false });
  };

  const data = list.data?.market === market ? list.data : undefined;
  const st = data?.status;
  const rows = (data?.assets ?? []).filter((a) => a.symbol.includes(query.trim().toUpperCase()));
  const all = (data?.assets ?? []).flatMap((a) => a.forecasts);
  const directed = HORIZONS.filter((h) => all.some((f) => f.horizon === h && f.edge)).map((h) => HORIZON_LABEL[h]);
  const validated = HORIZONS.filter((h) => all.some((f) => f.horizon === h && f.validated)).map((h) => HORIZON_LABEL[h]);
  const skipped = Object.entries(st?.skipped ?? {});

  return (
    <div>
      <PageHeader title="Forecast">
        <MarketSwitch value={market} onChange={(m) => go({ market: m, symbol: null })} />
      </PageHeader>

      {list.error ? <ErrorNote message={list.error} /> : null}
      {list.loading && !data ? <Loading label="Memuat forecast" /> : null}

      <div className="space-y-3 pb-5">
        {st && !st.enabled ? (
          <Message tone="warn">
            Forecast belum dinyalakan. Set <code>FORECAST_ENABLED=true</code> di <code>.env</code> backend, lalu restart worker.
          </Message>
        ) : null}
        {st?.last_error ? <Message tone="error">Forecast gagal: {st.last_error}</Message> : null}
        {st?.models.error ? <Message tone="warn">Model tidak dipakai, patokan yang tampil: {st.models.error}</Message> : null}
        {all.length ? (
          <Message tone={directed.length ? "ok" : "warn"}>
            {directed.length
              ? `Arah hanya ditampilkan untuk ${listed(directed)}, yang sudah terbukti di data uji. `
              : "Arah naik atau turun belum terbukti di horizon mana pun, jadi tidak ditampilkan. "}
            Angka di bawah adalah rentang wajar: harga diperkirakan tetap di dalamnya sekitar 8 dari 10 kali.
            {validated.length ? ` Rentang ${listed(validated)} dihitung model yang sudah teruji lebih baik dari patokan.` : ""}
          </Message>
        ) : null}
        {st?.reference_at && st.enabled ? (
          <p className="text-muted">
            Putaran terakhir {when(st.reference_at)}
            {st.waiting ? ` · ${st.waiting} koin menunggu datanya` : ""}
            {skipped.length ? (
              <span className="text-brass" title={skipped.map(([s, why]) => `${s}: ${why}`).join("\n")}>
                {" "}
                · {skipped.length} koin dilewati ({skipped[0][0]}: {skipped[0][1]}
                {skipped.length > 1 ? ", …" : ""})
              </span>
            ) : null}
          </p>
        ) : null}
      </div>

      {symbol ? <Detail key={`${market}-${symbol}`} symbol={symbol} market={market} onClose={() => go({ symbol: null })} /> : null}

      {data && data.assets.length === 0 ? (
        <Empty>Belum ada forecast. Setelah dinyalakan, putaran pertama muncul beberapa menit setelah pergantian jam.</Empty>
      ) : null}
      {data && data.assets.length ? (
        <>
          <label className="flex items-center gap-3 pb-4">
            <span className="text-muted">Cari koin</span>
            <input
              type="search"
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              placeholder="BTC, SOL…"
              className="w-52 rounded-sm border border-rule-strong bg-panel px-2.5 py-1.5 text-paper placeholder:text-faint"
            />
          </label>
          <div className="overflow-x-auto">
            <table className="grid-table">
              <thead>
                <tr>
                  <th>Koin</th>
                  <th className="r">Harga acuan</th>
                  {HORIZONS.map((h) => (
                    <th key={h} className="r whitespace-nowrap">
                      {HORIZON_LABEL[h]}
                    </th>
                  ))}
                  <th>Kondisi</th>
                </tr>
              </thead>
              <tbody>
                {rows.map((a) => {
                  const by = new Map(a.forecasts.map((f) => [f.horizon, f]));
                  const newest = a.forecasts.reduce((x, y) => (y.reference_at > x.reference_at ? y : x));
                  return (
                    <tr key={a.symbol} className="cursor-pointer" onClick={() => go({ symbol: a.symbol })}>
                      <td className="whitespace-nowrap">
                        <button
                          type="button"
                          className="font-medium hover:underline"
                          onClick={(e) => {
                            e.stopPropagation();
                            go({ symbol: a.symbol });
                          }}
                        >
                          {a.symbol.replace(/USDT$/, "")}
                        </button>
                        {a.held ? <span className="ml-2 text-xs text-faint">dipegang</span> : null}
                      </td>
                      <td className="r num">{price(newest.reference_price)}</td>
                      {HORIZONS.map((h) => {
                        const f = by.get(h);
                        if (!f) return <td key={h} className="r text-faint">—</td>;
                        const tone = f.expired ? "text-faint" : f.uncertainty === "high" ? "text-brass" : "";
                        return (
                          <td key={h} className={`r num whitespace-nowrap ${tone}`} title={f.expired ? "kedaluwarsa" : UNCERTAINTY[f.uncertainty].text}>
                            {f.edge && f.direction ? (
                              <span className={`block text-xs ${DIRECTION[f.direction].tone}`}>
                                {DIRECTION[f.direction].text} {signedPct(f.expected_pct)}
                              </span>
                            ) : null}
                            {halfWidth(f.lower_pct, f.upper_pct)}
                          </td>
                        );
                      })}
                      <td className="whitespace-nowrap text-muted">{a.regime ? (REGIME_LABEL[a.regime] ?? a.regime) : "—"}</td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
          <p className="mt-3 text-xs text-faint">
            Kuning = koin itu sedang lebih liar dari biasanya. Forecast bukan sinyal beli atau jual, dan setiap forecast dinilai otomatis saat horizonnya
            selesai (Riset › Performa).
          </p>
        </>
      ) : null}
    </div>
  );
}
