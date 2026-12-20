"use client";

import { ago, secondsSince } from "@/lib/format";
import { useNow } from "@/lib/useApi";

import { useLiveData } from "./LiveData";

const SCANNER_TONE: Record<string, string> = {
  running: "text-up",
  degraded: "text-brass",
  starting: "text-brass",
  error: "text-down",
  stopped: "text-muted",
};

function Field({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div className="flex items-baseline gap-2 whitespace-nowrap">
      <span className="text-xs text-muted">{label}</span>
      <span className="num">{children}</span>
    </div>
  );
}

export function StatusStrip() {
  const { status, tickers } = useLiveData();
  const now = useNow(1000);
  const s = status.data;
  const t = tickers.data;
  const current = t?.tickers.filter((x) => x.data_status === "ok").length ?? 0;
  const total = t?.tickers.length ?? 0;
  const scanAge = secondsSince(t?.captured_at, now);
  const utc = now === null ? "--:--:--" : new Date(now).toISOString().slice(11, 19);

  return (
    <header className="flex flex-wrap items-center gap-x-7 gap-y-1.5 border-b border-rule px-5 py-2.5 md:px-8">
      {status.error ? (
        <span className="text-down">API unreachable: {status.error}</span>
      ) : (
        <>
          <Field label="Scanner">
            <span className={SCANNER_TONE[s?.observed_state ?? "stopped"]}>
              {s ? s.observed_state.charAt(0).toUpperCase() + s.observed_state.slice(1) : "Checking"}
            </span>
          </Field>
          <Field label="Market data">
            {t === null ? (
              "Checking"
            ) : total === 0 ? (
              <span className="text-muted">No scan yet</span>
            ) : (
              <span className={t.is_stale || current < total ? "text-brass" : "text-paper"}>
                {current} of {total} assets current
              </span>
            )}
          </Field>
          <Field label="Last scan">
            <span className={t?.is_stale ? "text-brass" : undefined}>{ago(scanAge)}</span>
          </Field>
          <Field label="Binance stream">
            {s?.details.ws_connections ? `${s.details.ws_connected ?? 0} of ${s.details.ws_connections} connected` : "Off"}
          </Field>
          <Field label="Request weight">
            {s?.details.weight_budget_1m ? `${s.details.weight_used_1m ?? 0} / ${s.details.weight_budget_1m}` : "—"}
          </Field>
        </>
      )}
      <span className="num ml-auto text-muted" aria-label="Current UTC time">
        {utc} UTC
      </span>
    </header>
  );
}
