"use client";

import Link from "next/link";

import { IntegrityMatrix } from "@/components/IntegrityMatrix";
import { useLiveData } from "@/components/LiveData";
import { PageHeader } from "@/components/PageHeader";
import { Empty, ErrorNote, Loading } from "@/components/States";
import { ago, compactNumber, direction, percent, price, secondsSince, usdt } from "@/lib/format";
import type { RiskStatus, ScannerRun, Ticker } from "@/lib/types";
import { useApi, useNow } from "@/lib/useApi";

function Movers({ title, rows }: { title: string; rows: Ticker[] }) {
  return (
    <div>
      <h3 className="pb-2 text-muted">{title}</h3>
      <table className="grid-table">
        <tbody>
          {rows.map((t) => (
            <tr key={t.symbol}>
              <td>
                <Link href={`/analysis?symbol=${t.symbol}`} className="hover:underline">
                  {t.symbol}
                </Link>
              </td>
              <td className="r num">{price(t.last_price)}</td>
              <td className={`r num ${direction(t.price_change_pct_24h) === "up" ? "text-up" : "text-down"}`}>
                {percent(t.price_change_pct_24h)}
              </td>
              <td className="r num text-muted">{compactNumber(t.quote_volume_24h)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

const LATER = [
  { what: "Active and recent signals, with Telegram alerts", phase: 4 },
  { what: "Watchlist", phase: 4 },
  { what: "Signal performance from paper trading", phase: 4 },
];

function RiskSummary() {
  const risk = useApi<RiskStatus>("risk/status", 30_000);
  const r = risk.data;
  if (risk.error) return <p className="mt-3 text-muted">{risk.error}</p>;
  if (!r) return null;
  const pnl = Number(r.realized_pnl_today);
  return (
    <div className="mt-3 grid gap-6 lg:grid-cols-[minmax(0,1fr)_minmax(0,1fr)]">
      <dl className="grid grid-cols-3 gap-x-6 gap-y-2">
        <div>
          <dt className="text-muted">Open positions</dt>
          <dd className="num">{r.open_positions} of {r.settings.max_open_positions}</dd>
        </div>
        <div>
          <dt className="text-muted">Exposure</dt>
          <dd className="num">{r.exposure_pct ? `${r.exposure_pct}%` : "—"}</dd>
        </div>
        <div>
          <dt className="text-muted">Today (UTC)</dt>
          <dd className={`num ${pnl > 0 ? "text-up" : pnl < 0 ? "text-down" : ""}`}>{usdt(r.realized_pnl_today)} USDT</dd>
        </div>
      </dl>
      <ul className="space-y-1">
        {r.alerts.length === 0 ? (
          <li className="text-muted">No risk alerts.</li>
        ) : (
          r.alerts.map((a) => (
            <li key={a.message} className={a.level === "danger" ? "text-down" : "text-brass"}>{a.message}</li>
          ))
        )}
      </ul>
    </div>
  );
}

export function OverviewView() {
  const { status, tickers, timeframes } = useLiveData();
  const runs = useApi<ScannerRun[]>("scanner/runs?limit=8", 30_000);
  const now = useNow(5000);
  const list = tickers.data?.tickers ?? [];
  const priced = list.filter((t) => t.price_change_pct_24h !== null);
  const gainers = [...priced].sort((a, b) => Number(b.price_change_pct_24h) - Number(a.price_change_pct_24h)).slice(0, 5);
  const losers = [...priced].sort((a, b) => Number(a.price_change_pct_24h) - Number(b.price_change_pct_24h)).slice(0, 5);
  const s = status.data;

  return (
    <div className="space-y-12">
      <PageHeader title="Overview">
        <span>Binance Spot, USDT pairs</span>
      </PageHeader>

      {status.error ? (
        <ErrorNote
          message={status.error}
          hint="Check VALTRIXO_API_URL and VALTRIXO_API_READ_TOKEN in the dashboard environment."
        />
      ) : null}

      <dl className="grid grid-cols-2 gap-x-8 gap-y-5 border-b border-rule pb-8 sm:grid-cols-4">
        <div>
          <dt className="text-muted">Scanner</dt>
          <dd className="mt-1 text-lg">
            {s ? (s.worker_alive ? s.observed_state.charAt(0).toUpperCase() + s.observed_state.slice(1) : "Worker offline") : "—"}
          </dd>
          {s?.last_error ? <dd className="mt-1 text-xs text-down">{s.last_error}</dd> : null}
        </div>
        <div>
          <dt className="text-muted">Assets in universe</dt>
          <dd className="num mt-1 text-lg">{s ? s.universe_size : "—"}</dd>
        </div>
        <div>
          <dt className="text-muted">Assets scanned</dt>
          <dd className="num mt-1 text-lg">{s?.last_run ? s.last_run.assets_scanned : "—"}</dd>
          {s?.last_run ? (
            <dd className="mt-1 text-xs text-muted">{ago(secondsSince(s.last_run.started_at, now))}</dd>
          ) : null}
        </div>
        <div>
          <dt className="text-muted">Data current</dt>
          <dd className="num mt-1 text-lg">
            {s?.last_run ? `${s.last_run.assets_ok} of ${s.last_run.assets_scanned}` : "—"}
          </dd>
        </div>
      </dl>

      {tickers.loading && !tickers.data ? (
        <Loading label="Loading the latest scan" />
      ) : list.length === 0 ? (
        <Empty>
          No completed scan yet. The worker writes its first scan about a minute after it finishes backfilling
          market data. Check the scanner state in the status bar above.
        </Empty>
      ) : (
        <>
          <IntegrityMatrix tickers={list} timeframes={timeframes} />
          <section aria-labelledby="movers-heading">
            <h2 id="movers-heading" className="heading border-b border-rule pb-2">
              Largest 24-hour moves
            </h2>
            <div className="mt-4 grid gap-8 lg:grid-cols-2">
              <Movers title="Up" rows={gainers} />
              <Movers title="Down" rows={losers} />
            </div>
          </section>
        </>
      )}

      <section aria-labelledby="risk-heading">
        <div className="flex items-baseline justify-between border-b border-rule pb-2">
          <h2 id="risk-heading" className="heading">Risk</h2>
          <Link href="/risk" className="text-muted hover:text-paper">Position size and limits</Link>
        </div>
        <RiskSummary />
      </section>

      <section aria-labelledby="runs-heading">
        <h2 id="runs-heading" className="heading border-b border-rule pb-2">
          Recent scanner runs
        </h2>
        {runs.data && runs.data.length > 0 ? (
          <table className="grid-table mt-2">
            <thead>
              <tr>
                <th>Started</th>
                <th>Result</th>
                <th className="r">Scanned</th>
                <th className="r">Current</th>
                <th className="r">Degraded</th>
                <th>Note</th>
              </tr>
            </thead>
            <tbody>
              {runs.data.map((r) => (
                <tr key={r.id}>
                  <td className="num">{ago(secondsSince(r.started_at, now))}</td>
                  <td className={r.status === "completed" ? "" : "text-brass"}>{r.status}</td>
                  <td className="r num">{r.assets_scanned}</td>
                  <td className="r num">{r.assets_ok}</td>
                  <td className={`r num ${r.assets_degraded ? "text-brass" : "text-muted"}`}>{r.assets_degraded}</td>
                  <td className="max-w-md truncate text-muted">{r.error ?? ""}</td>
                </tr>
              ))}
            </tbody>
          </table>
        ) : (
          <p className="mt-3 text-muted">{runs.error ?? "No scanner runs recorded yet."}</p>
        )}
      </section>

      <section aria-labelledby="later-heading" className="max-w-2xl">
        <h2 id="later-heading" className="heading border-b border-rule pb-2">
          Not available yet
        </h2>
        <table className="grid-table mt-2">
          <tbody>
            {LATER.map((l) => (
              <tr key={l.what}>
                <td>{l.what}</td>
                <td className="r text-muted">Phase {l.phase}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </section>
    </div>
  );
}
