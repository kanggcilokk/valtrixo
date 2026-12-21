"use client";

import Link from "next/link";
import { useState } from "react";

import { Button, Field, isDecimal, Message } from "@/components/Form";
import { useLiveData } from "@/components/LiveData";
import { PageHeader } from "@/components/PageHeader";
import { Loading } from "@/components/States";
import { price, usdt } from "@/lib/format";
import { apiSend } from "@/lib/send";
import type { Asset, Market, RiskCalculation, RiskStatus, Side } from "@/lib/types";
import { useApi } from "@/lib/useApi";

function trim(v: string): string {
  return v.includes(".") ? v.replace(/0+$/, "").replace(/\.$/, "") : v;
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
      setError("Isi entry, stop loss dan take profit dengan angka, misalnya 64250.5");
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
      setError(err instanceof Error ? err.message : "Perhitungan gagal.");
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
        Hitung ukuran posisi
      </h2>
      <form
        className="mt-4 grid gap-4 sm:grid-cols-2"
        onSubmit={(e) => {
          e.preventDefault();
          void calculate();
        }}
      >
        <label className="block sm:col-span-2">
          <span className="block text-muted">Koin</span>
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
            label="Arah"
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
        <Field label="Harga entry" inputMode="decimal" value={entry} onChange={(e) => setEntry(e.target.value)}
          placeholder={last ? `terakhir ${price(last)}` : undefined} />
        <Field label="Stop loss" inputMode="decimal" value={stop} onChange={(e) => setStop(e.target.value)}
          hint={side === "short" ? "Di atas entry untuk short" : "Di bawah entry untuk long"} />
        {tps.map((tp, i) => (
          <Field
            key={i}
            label={`Take profit ${i + 1}${i === 0 ? "" : " (opsional)"}`}
            inputMode="decimal"
            value={tp}
            onChange={(e) => setTps((s) => s.map((x, j) => (j === i ? e.target.value : x)))}
          />
        ))}
        <div className="flex items-end sm:col-span-2">
          <Button type="submit" disabled={busy}>
            {busy ? "Menghitung…" : "Hitung"}
          </Button>
        </div>
      </form>

      {error ? <div className="mt-4"><Message tone="error">{error}</Message></div> : null}

      {result ? (
        <div className="mt-6 border-t border-rule pt-5" aria-live="polite">
          <p className={result.status === "ok" ? "text-up" : "text-down"}>
            {result.status === "ok" ? "Masih dalam batas risikomu" : "Ditolak oleh batas risikomu"}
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
                ? "(tidak diizinkan batas risikomu)"
                : result.side === "short"
                  ? "untuk short"
                  : "untuk dibeli"}
            </span>
          </div>
          {result.futures ? (
            <div className="mt-4 border-l-2 border-brass pl-4">
              <p className="text-md">
                Pakai leverage <span className="num text-paper">{result.futures.leverage}x</span>, isolated margin
              </p>
              <dl className="mt-2 grid grid-cols-2 gap-x-6 gap-y-2 sm:grid-cols-3">
                {[
                  ["Margin terpakai", `${usdt(result.futures.margin)} USDT`],
                  ["Likuidasi ≈", price(result.futures.liquidation_price)],
                  ["Jarak ke likuidasi", `${trim(result.futures.liquidation_distance_pct)}%`],
                  ["Jarak ke stop", `${trim(result.futures.stop_distance_pct)}%`],
                  ["Aman sampai", `${result.futures.max_safe_leverage}x`],
                  ["Batas maksimalmu", `${result.futures.max_leverage}x`],
                ].map(([k, v]) => (
                  <div key={k}>
                    <dt className="text-muted">{k}</dt>
                    <dd className="num">{v}</dd>
                  </div>
                ))}
              </dl>
              <p className="mt-2 text-xs text-faint">
                Rugi di stop loss sama di leverage berapa pun; leverage cuma menentukan berapa margin yang terkunci.
                Yang disarankan adalah leverage terkecil yang muat di margin per trade (modal ÷ maksimal posisi),
                dan tidak pernah yang likuidasinya kurang dari dua kali jarak stop. Likuidasi hanya perkiraan:
                Binance memakai maintenance margin bertingkat.
              </p>
            </div>
          ) : null}
          <dl className="mt-4 grid grid-cols-2 gap-x-6 gap-y-2 sm:grid-cols-3">
            {[
              ["Nilai order", `${usdt(result.notional)} USDT`],
              ["Rugi kalau kena stop", `${usdt(result.risk_amount)} USDT`],
              ["Dari modal", `${result.risk_pct_of_capital}%`],
              ["Biaya kalau kena stop", `${usdt(result.estimated_costs_if_stopped)} USDT`],
              [result.futures ? "Margin terpakai setelahnya" : "Eksposur setelahnya", `${result.exposure_after_pct}%`],
              ["Spread dipakai", result.inputs.spread_bps ? `${trim(result.inputs.spread_bps)} bps` : "tidak ada"],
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
                  <th className="r">Harga</th>
                  <th className="r">Risk/reward</th>
                  <th className="r">Profit kalau semua exit di sini</th>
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
            Sudah termasuk fee {trim(result.inputs.fee_rate_pct)}% dan slippage {trim(result.inputs.slippage_bps)} bps per
            order; jumlah dibulatkan ke bawah ke step {result.inputs.step_size ? trim(result.inputs.step_size) : "8 desimal"}.
          </p>
          {result.status === "ok" ? (
            <Link href={journalHref} className="mt-4 inline-block underline decoration-faint underline-offset-4 hover:decoration-paper">
              Catat trade ini di jurnal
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
        Kondisi sekarang
      </h2>
      <dl className="mt-3 grid grid-cols-2 gap-x-6 gap-y-3">
        <div>
          <dt className="text-muted">Posisi terbuka</dt>
          <dd className="num">{status.open_positions} dari {status.settings.max_open_positions}</dd>
        </div>
        <div>
          <dt className="text-muted">Eksposur</dt>
          <dd className="num">{status.exposure_pct ? `${status.exposure_pct}%` : "0%"} dari {trim(status.settings.max_portfolio_exposure_pct)}%</dd>
        </div>
        <div>
          <dt className="text-muted">Hasil hari ini</dt>
          <dd className={`num ${pnl > 0 ? "text-up" : pnl < 0 ? "text-down" : ""}`}>{usdt(status.realized_pnl_today)} USDT</dd>
        </div>
        <div>
          <dt className="text-muted">Batas rugi harian terpakai</dt>
          <dd className="num">{status.daily_loss_used_pct ? `${status.daily_loss_used_pct}%` : "—"}</dd>
        </div>
        <div>
          <dt className="text-muted">Kalah beruntun</dt>
          <dd className="num">{status.consecutive_losses}</dd>
        </div>
      </dl>
      <div className="mt-4 space-y-2">
        {status.alerts.length === 0 ? (
          <p className="text-muted">Tidak ada peringatan risiko.</p>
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
  const status = useApi<RiskStatus>("risk/status", 30_000);
  const assets = useApi<Asset[]>("market/assets");

  return (
    <div>
      <PageHeader title="Kalkulator posisi">
        <span>
          Berapa yang dibeli supaya rugi di stop loss sesuai risikomu.{" "}
          <Link href="/settings" className="underline decoration-faint underline-offset-4 hover:text-paper">
            Ubah modal dan batas
          </Link>
        </span>
      </PageHeader>
      <div className="grid gap-12 xl:grid-cols-[minmax(0,1fr)_minmax(0,22rem)]">
        <div className="space-y-12">
          {assets.data && assets.data.length > 0 ? (
            <Calculator assets={assets.data} />
          ) : assets.loading ? (
            <Loading label="Memuat daftar koin" />
          ) : (
            <p className="text-muted">
              Kalkulator butuh daftar koin dari scanner. Nyalakan worker supaya bisa memuat simbol Binance.
            </p>
          )}
        </div>
        <div>{status.data ? <Status status={status.data} /> : status.loading ? <Loading /> : null}</div>
      </div>
    </div>
  );
}
