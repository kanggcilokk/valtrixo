"use client";

import Link from "next/link";
import { useState } from "react";

import { Button, Field, isDecimal, Message } from "@/components/Form";
import { useLiveData } from "@/components/LiveData";
import { PageHeader } from "@/components/PageHeader";
import { ErrorNote, Loading } from "@/components/States";
import { price, usdt } from "@/lib/format";
import { apiSend } from "@/lib/send";
import type { Asset, Market, RiskCalculation, RiskSettings, RiskSettingsInput, RiskStatus, Side } from "@/lib/types";
import { useApi } from "@/lib/useApi";

const LIMIT_FIELDS: { key: keyof RiskSettingsInput; label: string; suffix?: string; hint?: string; int?: boolean }[] = [
  { key: "trading_capital", label: "Trading capital", suffix: "USDT", hint: "The amount you are willing to trade with" },
  { key: "risk_per_trade_pct", label: "Risk per trade", suffix: "%" },
  { key: "max_open_positions", label: "Maximum open positions", int: true },
  { key: "daily_loss_limit_pct", label: "Daily loss limit", suffix: "%", hint: "Resets at 00:00 UTC" },
  { key: "min_risk_reward", label: "Minimum reward per 1 risk", suffix: "R", hint: "2 means a 1:2 risk/reward" },
  { key: "max_portfolio_exposure_pct", label: "Maximum portfolio exposure", suffix: "%" },
  { key: "consecutive_loss_warning", label: "Warn after consecutive losses", int: true },
  { key: "fee_rate_pct", label: "Trading fee per side", suffix: "%", hint: "Check your Binance fee tier" },
  { key: "slippage_bps", label: "Expected slippage per fill", suffix: "bps", hint: "1 bps = 0.01%" },
  { key: "max_leverage", label: "Futures: maximum leverage", suffix: "x", int: true, hint: "The app never recommends more" },
  { key: "futures_fee_rate_pct", label: "Futures taker fee", suffix: "%", hint: "Market orders and stops; 0.05% for regular users" },
  { key: "futures_maker_fee_pct", label: "Futures maker fee", suffix: "%", hint: "Take-profit limit orders; 0.02% for regular users" },
  { key: "maintenance_margin_pct", label: "Futures maintenance margin", suffix: "%", hint: "For the liquidation estimate; higher for small coins" },
];

function trim(v: string): string {
  return v.includes(".") ? v.replace(/0+$/, "").replace(/\.$/, "") : v;
}

function LimitsForm({ settings, onSaved }: { settings: RiskSettings; onSaved: () => void }) {
  const [form, setForm] = useState<Record<string, string>>(() =>
    Object.fromEntries(LIMIT_FIELDS.map((f) => [f.key, trim(String(settings[f.key]))])),
  );
  const [state, setState] = useState<{ tone: "ok" | "error"; text: string } | null>(null);
  const [saving, setSaving] = useState(false);

  const save = async () => {
    const bad = LIMIT_FIELDS.find((f) => !(f.int ? /^\d+$/.test(form[f.key]) : isDecimal(form[f.key])));
    if (bad) {
      setState({ tone: "error", text: `${bad.label}: enter a number.` });
      return;
    }
    setSaving(true);
    try {
      const body = Object.fromEntries(LIMIT_FIELDS.map((f) => [f.key, f.int ? Number(form[f.key]) : form[f.key]]));
      await apiSend<RiskSettings>("PUT", "settings/risk", body);
      setState({ tone: "ok", text: "Limits saved." });
      onSaved();
    } catch (err) {
      setState({ tone: "error", text: err instanceof Error ? err.message : "Could not save the limits." });
    } finally {
      setSaving(false);
    }
  };

  return (
    <section aria-labelledby="limits-heading">
      <h2 id="limits-heading" className="heading border-b border-rule pb-2">
        Your limits
      </h2>
      <div className="mt-4 grid gap-4 sm:grid-cols-2">
        {LIMIT_FIELDS.map((f) => (
          <Field
            key={f.key}
            label={f.label}
            suffix={f.suffix}
            hint={f.hint}
            inputMode={f.int ? "numeric" : "decimal"}
            value={form[f.key]}
            onChange={(e) => setForm((s) => ({ ...s, [f.key]: e.target.value }))}
          />
        ))}
      </div>
      <div className="mt-5 flex flex-wrap items-center gap-4">
        <Button onClick={save} disabled={saving}>
          {saving ? "Saving…" : "Save limits"}
        </Button>
        {state ? <Message tone={state.tone}>{state.text}</Message> : null}
      </div>
    </section>
  );
}

function Toggle<T extends string>({ label, value, options, onChange }: {
  label: string;
  value: T;
  options: [T, string][];
  onChange: (v: T) => void;
}) {
  return (
    <div role="group" aria-label={label}>
      <span className="block text-muted">{label}</span>
      <div className="mt-1 flex gap-2">
        {options.map(([v, text]) => (
          <button
            key={v}
            type="button"
            aria-pressed={value === v}
            onClick={() => onChange(v)}
            className={`rounded-sm border px-2.5 py-1 ${value === v ? "border-paper text-paper" : "border-rule-strong text-muted hover:text-paper"}`}
          >
            {text}
          </button>
        ))}
      </div>
    </div>
  );
}

function Calculator({ assets }: { assets: Asset[] }) {
  const { tickers } = useLiveData();
  const [symbol, setSymbol] = useState(assets[0]?.symbol ?? "BTCUSDT");
  const [market, setMarket] = useState<Market>("spot");
  const [side, setSide] = useState<Side>("long");
  const [entry, setEntry] = useState("");
  const [stop, setStop] = useState("");
  const [tps, setTps] = useState(["", "", ""]);
  const [result, setResult] = useState<RiskCalculation | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const last = tickers.data?.tickers.find((t) => t.symbol === symbol)?.last_price ?? null;

  const calculate = async () => {
    setError(null);
    const targets = tps.map((t) => t.trim()).filter(Boolean);
    if (!isDecimal(entry) || !isDecimal(stop) || targets.some((t) => !isDecimal(t))) {
      setError("Enter entry, stop and take-profits as numbers, for example 64250.5");
      return;
    }
    setBusy(true);
    try {
      setResult(
        await apiSend<RiskCalculation>("POST", "risk/calculate", {
          symbol,
          entry_price: entry.trim(),
          stop_loss: stop.trim(),
          take_profits: targets,
          market,
          side: market === "spot" ? "long" : side,
        }),
      );
    } catch (err) {
      setResult(null);
      setError(err instanceof Error ? err.message : "Calculation failed.");
    } finally {
      setBusy(false);
    }
  };

  const journalHref = result
    ? `/journal?${new URLSearchParams({
        symbol: result.symbol,
        entry: entry.trim(),
        stop: stop.trim(),
        qty: result.quantity,
        tp: tps.find((t) => t.trim()) ?? "",
        ...(result.market === "futures"
          ? { market: "futures", side: result.side ?? "long", leverage: String(result.futures?.leverage ?? "") }
          : {}),
      }).toString()}`
    : "#";

  return (
    <section aria-labelledby="calc-heading">
      <h2 id="calc-heading" className="heading border-b border-rule pb-2">
        Position size
      </h2>
      <form
        className="mt-4 grid gap-4 sm:grid-cols-2"
        onSubmit={(e) => {
          e.preventDefault();
          void calculate();
        }}
      >
        <label className="block sm:col-span-2">
          <span className="block text-muted">Asset</span>
          <select
            value={symbol}
            onChange={(e) => {
              setSymbol(e.target.value);
              setResult(null);
            }}
            className="mt-1 w-full rounded-sm border border-rule-strong bg-panel px-2 py-1.5 text-paper"
          >
            {assets.map((a) => (
              <option key={a.symbol} value={a.symbol}>
                {a.symbol}
              </option>
            ))}
          </select>
        </label>
        <Toggle
          label="Market"
          value={market}
          options={[["spot", "Spot"], ["futures", "Futures (USDT-M)"]]}
          onChange={(v) => {
            setMarket(v);
            if (v === "spot") setSide("long");
            setResult(null);
          }}
        />
        {market === "futures" ? (
          <Toggle
            label="Direction"
            value={side}
            options={[["long", "Long"], ["short", "Short"]]}
            onChange={(v) => {
              setSide(v);
              setResult(null);
            }}
          />
        ) : (
          <div />
        )}
        <Field label="Entry price" inputMode="decimal" value={entry} onChange={(e) => setEntry(e.target.value)}
          placeholder={last ? `last ${price(last)}` : undefined} />
        <Field label="Stop loss" inputMode="decimal" value={stop} onChange={(e) => setStop(e.target.value)}
          hint={side === "short" ? "Above the entry for a short" : "Below the entry for a long"} />
        {tps.map((tp, i) => (
          <Field
            key={i}
            label={`Take profit ${i + 1}${i === 0 ? "" : " (optional)"}`}
            inputMode="decimal"
            value={tp}
            onChange={(e) => setTps((s) => s.map((x, j) => (j === i ? e.target.value : x)))}
          />
        ))}
        <div className="flex items-end sm:col-span-2">
          <Button type="submit" disabled={busy}>
            {busy ? "Calculating…" : "Calculate size"}
          </Button>
        </div>
      </form>

      {error ? <div className="mt-4"><Message tone="error">{error}</Message></div> : null}

      {result ? (
        <div className="mt-6 border-t border-rule pt-5" aria-live="polite">
          <p className={result.status === "ok" ? "text-up" : "text-down"}>
            {result.status === "ok" ? "Within your limits" : "Blocked by your limits"}
          </p>
          {result.reasons.length ? (
            <ul className="mt-2 space-y-1">
              {result.reasons.map((r) => (
                <li key={r} className="text-down">{r}</li>
              ))}
            </ul>
          ) : null}
          <div className="mt-4 flex flex-wrap items-baseline gap-x-3">
            <span className={`num text-2xl ${result.status === "ok" ? "" : "text-muted line-through"}`} style={{ fontStretch: "100%" }}>
              {price(result.quantity)}
            </span>
            <span className="text-muted">
              {result.symbol.replace(/USDT$/, "")}{" "}
              {result.status !== "ok"
                ? "(not allowed by your limits)"
                : result.side === "short"
                  ? "to sell short"
                  : "to buy"}
            </span>
          </div>
          {result.futures ? (
            <div className="mt-4 border-l-2 border-brass pl-4">
              <p className="text-md">
                Use <span className="num text-paper">{result.futures.leverage}x</span> leverage, isolated margin
              </p>
              <dl className="mt-2 grid grid-cols-2 gap-x-6 gap-y-2 sm:grid-cols-3">
                {[
                  ["Margin locked", `${usdt(result.futures.margin)} USDT`],
                  ["Liquidation ≈", price(result.futures.liquidation_price)],
                  ["Liquidation distance", `${trim(result.futures.liquidation_distance_pct)}%`],
                  ["Stop distance", `${trim(result.futures.stop_distance_pct)}%`],
                  ["Safe up to", `${result.futures.max_safe_leverage}x`],
                  ["Your maximum", `${result.futures.max_leverage}x`],
                ].map(([k, v]) => (
                  <div key={k}>
                    <dt className="text-muted">{k}</dt>
                    <dd className="num">{v}</dd>
                  </div>
                ))}
              </dl>
              <p className="mt-2 text-xs text-faint">
                The loss at the stop is the same at any leverage; leverage only decides how much margin is locked.
                The lowest leverage that fits your margin per trade (capital ÷ maximum positions) is recommended,
                and never one whose liquidation would come less than twice as far as the stop. Liquidation is an
                estimate: Binance uses tiered maintenance margins.
              </p>
            </div>
          ) : null}
          <dl className="mt-4 grid grid-cols-2 gap-x-6 gap-y-2 sm:grid-cols-3">
            {[
              ["Order value", `${usdt(result.notional)} USDT`],
              ["Loss if stopped", `${usdt(result.risk_amount)} USDT`],
              ["Of capital", `${result.risk_pct_of_capital}%`],
              ["Costs if stopped", `${usdt(result.estimated_costs_if_stopped)} USDT`],
              [result.futures ? "Margin in use after" : "Exposure after", `${result.exposure_after_pct}%`],
              ["Spread used", result.inputs.spread_bps ? `${trim(result.inputs.spread_bps)} bps` : "none"],
            ].map(([k, v]) => (
              <div key={k}>
                <dt className="text-muted">{k}</dt>
                <dd className="num">{v}</dd>
              </div>
            ))}
          </dl>
          {result.targets.length ? (
            <table className="grid-table mt-4">
              <thead>
                <tr>
                  <th>Target</th>
                  <th className="r">Price</th>
                  <th className="r">Risk/reward</th>
                  <th className="r">Profit if all exits here</th>
                </tr>
              </thead>
              <tbody>
                {result.targets.map((t, i) => (
                  <tr key={t.price}>
                    <td>TP{i + 1}</td>
                    <td className="r num">{price(t.price)}</td>
                    <td className="r num">1 : {t.risk_reward}</td>
                    <td className="r num">{usdt(t.profit)} USDT</td>
                  </tr>
                ))}
              </tbody>
            </table>
          ) : null}
          {result.warnings.length ? (
            <ul className="mt-4 space-y-1">
              {result.warnings.map((w) => (
                <li key={w} className="text-brass">{w}</li>
              ))}
            </ul>
          ) : null}
          <p className="mt-4 text-xs text-faint">
            Includes {trim(result.inputs.fee_rate_pct)}% fee and {trim(result.inputs.slippage_bps)} bps slippage per
            fill; quantity rounded down to the {result.inputs.step_size ? trim(result.inputs.step_size) : "8-decimal"} step.
          </p>
          {result.status === "ok" ? (
            <Link href={journalHref} className="mt-4 inline-block underline decoration-faint underline-offset-4 hover:decoration-paper">
              Record this trade in the journal
            </Link>
          ) : null}
        </div>
      ) : null}
    </section>
  );
}

function Status({ status }: { status: RiskStatus }) {
  const pnl = Number(status.realized_pnl_today);
  return (
    <section aria-labelledby="status-heading">
      <h2 id="status-heading" className="heading border-b border-rule pb-2">
        Right now
      </h2>
      <dl className="mt-3 grid grid-cols-2 gap-x-6 gap-y-3">
        <div>
          <dt className="text-muted">Open positions</dt>
          <dd className="num">{status.open_positions} of {status.settings.max_open_positions}</dd>
        </div>
        <div>
          <dt className="text-muted">Exposure</dt>
          <dd className="num">{status.exposure_pct ? `${status.exposure_pct}%` : "—"} of {trim(status.settings.max_portfolio_exposure_pct)}%</dd>
        </div>
        <div>
          <dt className="text-muted">Realised today (UTC)</dt>
          <dd className={`num ${pnl > 0 ? "text-up" : pnl < 0 ? "text-down" : ""}`}>{usdt(status.realized_pnl_today)} USDT</dd>
        </div>
        <div>
          <dt className="text-muted">Daily loss limit used</dt>
          <dd className="num">{status.daily_loss_used_pct ? `${status.daily_loss_used_pct}%` : "—"}</dd>
        </div>
        <div>
          <dt className="text-muted">Losses in a row</dt>
          <dd className="num">{status.consecutive_losses}</dd>
        </div>
      </dl>
      <div className="mt-4 space-y-2">
        {status.alerts.length === 0 ? (
          <p className="text-muted">No risk alerts.</p>
        ) : (
          status.alerts.map((a) => (
            <Message key={a.message} tone={a.level === "danger" ? "error" : "warn"}>
              {a.message}
            </Message>
          ))
        )}
      </div>
    </section>
  );
}

export function RiskView() {
  const settings = useApi<RiskSettings>("settings/risk");
  const status = useApi<RiskStatus>("risk/status", 30_000);
  const assets = useApi<Asset[]>("market/assets");

  return (
    <div>
      <PageHeader title="Risk management" />
      {settings.error ? <ErrorNote message={settings.error} /> : null}
      <div className="grid gap-12 xl:grid-cols-[minmax(0,1fr)_minmax(0,26rem)]">
        <div className="space-y-12">
          {assets.data && assets.data.length > 0 ? (
            <Calculator assets={assets.data} />
          ) : assets.loading ? (
            <Loading label="Loading assets" />
          ) : (
            <p className="text-muted">
              The calculator needs the asset list from the scanner. Start the worker so it can load Binance symbols.
            </p>
          )}
        </div>
        <div className="space-y-12">
          {status.data ? <Status status={status.data} /> : status.loading ? <Loading /> : null}
          {settings.data ? (
            <LimitsForm
              key={settings.data.updated_at}
              settings={settings.data}
              onSaved={() => {
                settings.reload();
                status.reload();
              }}
            />
          ) : null}
        </div>
      </div>
    </div>
  );
}
