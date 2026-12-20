"use client";

import { useLiveData } from "@/components/LiveData";
import { PageHeader } from "@/components/PageHeader";
import { ErrorNote } from "@/components/States";
import { ago } from "@/lib/format";

const COUNTERS: { key: string; label: string; help: string }[] = [
  { key: "closed_1m", label: "Closed 1m candles received", help: "Live candles accepted from the Binance stream" },
  { key: "duplicates", label: "Duplicates ignored", help: "Candles already processed, dropped without effect" },
  { key: "rejected", label: "Candles rejected", help: "Failed validation (OHLC order, timestamps, volumes)" },
  { key: "gaps_detected", label: "Gaps detected", help: "Missed minutes noticed in the live stream" },
  { key: "gap_minutes_filled", label: "Minutes recovered", help: "Missed minutes fetched again from Binance" },
  { key: "gap_minutes_unavailable", label: "Minutes Binance has no data for", help: "Exchange-side gaps, recorded as such" },
  { key: "reconciled", label: "Higher-timeframe candles checked", help: "Locally built candles compared with Binance's own" },
  { key: "reconcile_mismatches", label: "Mismatches corrected", help: "Replaced with Binance's own kline" },
];

export function SettingsView() {
  const { status } = useLiveData();
  const s = status.data;
  const counters = s?.details.counters ?? {};

  return (
    <div className="max-w-3xl space-y-12">
      <PageHeader title="Settings" />
      {status.error ? (
        <ErrorNote
          message={status.error}
          hint="The dashboard reads VALTRIXO_API_URL and VALTRIXO_API_READ_TOKEN on the server."
        />
      ) : null}

      <section>
        <h2 className="heading border-b border-rule pb-2">Scanner worker</h2>
        <dl className="mt-3 grid grid-cols-[12rem_1fr] gap-y-2">
          <dt className="text-muted">Requested state</dt>
          <dd>{s?.desired_state ?? "—"}</dd>
          <dt className="text-muted">Actual state</dt>
          <dd>{s?.observed_state ?? "—"}</dd>
          <dt className="text-muted">Worker</dt>
          <dd className="dense">{s?.worker_id ?? "—"}</dd>
          <dt className="text-muted">Last heartbeat</dt>
          <dd className={s && !s.worker_alive ? "text-down" : undefined}>{ago(s?.heartbeat_age_seconds)}</dd>
          <dt className="text-muted">Last error</dt>
          <dd className={s?.last_error ? "text-down" : "text-muted"}>{s?.last_error ?? "None"}</dd>
        </dl>
        <p className="mt-4 text-muted">
          Starting and stopping the scanner needs the admin token, which the dashboard does not hold. Use{" "}
          <code className="text-paper">POST /api/scanner/start</code> or <code className="text-paper">/stop</code>{" "}
          with <code className="text-paper">Authorization: Bearer $API_ADMIN_TOKEN</code>. The worker picks the
          change up within a few seconds.
        </p>
      </section>

      <section>
        <h2 className="heading border-b border-rule pb-2">Data integrity since the worker started</h2>
        <table className="grid-table mt-2">
          <tbody>
            {COUNTERS.map((c) => (
              <tr key={c.key}>
                <td>
                  <div>{c.label}</div>
                  <div className="text-xs text-muted">{c.help}</div>
                </td>
                <td className="r num align-top">{counters[c.key] ?? "—"}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </section>

      <section>
        <h2 className="heading border-b border-rule pb-2">Risk settings</h2>
        <p className="mt-3 text-muted">
          Capital, risk per trade and every other limit are edited on the{" "}
          <a href="/risk" className="text-paper underline decoration-faint underline-offset-4">Risk management</a> page.
        </p>
      </section>
    </div>
  );
}
