"use client";

import Link from "next/link";
import { useState } from "react";

import { Button, Field, isDecimal, Message, selectClass } from "@/components/Form";
import { Ladder } from "@/components/Ladder";
import { useLiveData } from "@/components/LiveData";
import { PageHeader } from "@/components/PageHeader";
import { Loading } from "@/components/States";
import { ActionLink, Chip, Figure, Figures, gainTone, inlineLink, Panel, Segments } from "@/components/ui";
import { price, usdt } from "@/lib/format";
import { apiSend } from "@/lib/send";
import type { Asset, Market, RiskCalculation, RiskStatus, Side } from "@/lib/types";
import { useApi } from "@/lib/useApi";

function trim(v: string): string {
  return v.includes(".") ? v.replace(/0+$/, "").replace(/\.$/, "") : v;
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

  const change = (f: () => void) => {
    f();
    setResult(null);
  };

  return (
    <div className="grid items-start gap-5 xl:grid-cols-[minmax(0,1fr)_minmax(0,1.1fr)]">
      <Panel title="Rencana trade">
        <form
          className="space-y-4"
          onSubmit={(e) => {
            e.preventDefault();
            void calculate();
          }}
        >
          <div className="flex flex-wrap gap-3">
            <Segments
              label="Market"
              value={market}
              options={[
                ["spot", "Spot"],
                ["futures", "Futures"],
              ]}
              onChange={(v) =>
                change(() => {
                  setMarket(v);
                  if (v === "spot") setSide("long");
                })
              }
            />
            {market === "futures" ? (
              <Segments
                label="Arah"
                value={side}
                options={[
                  ["long", "Long"],
                  ["short", "Short"],
                ]}
                onChange={(v) => change(() => setSide(v))}
              />
            ) : null}
          </div>
          <label className="block">
            <span className="block text-muted">Koin</span>
            <select value={symbol} onChange={(e) => change(() => setSymbol(e.target.value))} className={`mt-1 w-full ${selectClass}`}>
              {assets.map((a) => (
                <option key={a.symbol} value={a.symbol}>
                  {a.symbol}
                </option>
              ))}
            </select>
          </label>
          <div className="grid grid-cols-2 gap-4">
            <div>
              <Field label="Harga entry" inputMode="decimal" value={entry} onChange={(e) => setEntry(e.target.value)} />
              {last ? (
                <button type="button" onClick={() => setEntry(trim(last))} className="num mt-1 text-xs text-muted underline decoration-faint underline-offset-4 hover:text-paper">
                  Pakai harga terakhir, {price(last)}
                </button>
              ) : null}
            </div>
            <Field label="Stop loss" inputMode="decimal" value={stop} onChange={(e) => setStop(e.target.value)} hint={side === "short" ? "Di atas entry untuk short" : "Di bawah entry"} />
          </div>
          <div className="grid grid-cols-3 gap-4">
            {tps.map((tp, i) => (
              <Field
                key={i}
                label={`TP${i + 1}`}
                placeholder={i === 0 ? undefined : "opsional"}
                inputMode="decimal"
                value={tp}
                onChange={(e) => setTps((s) => s.map((x, j) => (j === i ? e.target.value : x)))}
              />
            ))}
          </div>
          <Button type="submit" disabled={busy}>
            {busy ? "Menghitung…" : "Hitung ukuran posisi"}
          </Button>
          {error ? <Message tone="error">{error}</Message> : null}
        </form>
      </Panel>
      <div aria-live="polite">
        <Panel
          title="Hasil"
          rows={result !== null}
          help={
            <>
              <p>Rugi di stop loss sama di leverage berapa pun; leverage cuma menentukan berapa margin yang terkunci. Yang disarankan adalah leverage terkecil yang muat di margin per trade.</p>
              <p>Likuidasi hanya perkiraan: Binance memakai maintenance margin bertingkat. Leverage yang likuidasinya kurang dari dua kali jarak stop tidak pernah disarankan.</p>
            </>
          }
        >
          {result ? <Outcome r={result} entry={entry} stop={stop} side={market === "spot" ? "long" : side} href={journalHref} /> : <p className="text-muted">Isi entry dan stop loss, nanti muncul berapa yang boleh dibeli supaya ruginya tetap sesuai batasmu.</p>}
        </Panel>
      </div>
    </div>
  );
}

/** How much to buy, and everything that follows from it. */
function Outcome({ r, entry, stop, side, href }: { r: RiskCalculation; entry: string; stop: string; side: Side; href: string }) {
  const ok = r.status === "ok";
  const coin = r.symbol.replace(/USDT$/, "");
  return (
    <>
      <div className="space-y-3">
        <Chip tone={ok ? "up" : "down"}>{ok ? "Masih dalam batas risikomu" : "Ditolak batas risikomu"}</Chip>
        <p>
          <span className={`num text-2xl font-semibold ${ok ? "" : "text-muted line-through"}`}>{price(r.quantity)}</span>{" "}
          <span className="text-md text-muted">
            {coin} {ok ? (r.side === "short" ? "untuk short" : "untuk dibeli") : ""}
          </span>
        </p>
        {r.reasons.map((x) => (
          <p key={x} className="text-down">
            {x}
          </p>
        ))}
        {r.warnings.map((x) => (
          <p key={x} className="text-brass">
            {x}
          </p>
        ))}
        <Ladder side={side} entry={Number(entry)} stop={Number(stop)} targets={r.targets.map((t) => Number(t.price))} price={null} />
        {ok ? (
          <ActionLink href={href} primary>
            Catat trade ini di Jurnal
          </ActionLink>
        ) : null}
      </div>
      <Figures>
        <Figure name="Nilai order" value={`${usdt(r.notional)} USDT`} />
        <Figure name="Rugi kalau kena stop" value={`${usdt(r.risk_amount)} USDT`} tone="text-down" note={`${r.risk_pct_of_capital}% dari modal`} />
        <Figure name={r.futures ? "Margin terpakai setelahnya" : "Eksposur setelahnya"} value={`${r.exposure_after_pct}%`} />
        <Figure name="Biaya kalau kena stop" value={`${usdt(r.estimated_costs_if_stopped)} USDT`} />
      </Figures>
      {r.futures ? (
        <div className="space-y-4">
          <p className="text-md font-semibold">Pakai leverage {r.futures.leverage}x, isolated margin</p>
          <Figures>
            <Figure name="Margin" value={`${usdt(r.futures.margin)} USDT`} />
            <Figure name="Likuidasi ≈" value={price(r.futures.liquidation_price)} note={`${trim(r.futures.liquidation_distance_pct)}% dari entry`} />
            <Figure name="Jarak ke stop" value={`${trim(r.futures.stop_distance_pct)}%`} />
            <Figure name="Aman sampai" value={`${r.futures.max_safe_leverage}x`} note={`batasmu ${r.futures.max_leverage}x`} />
          </Figures>
        </div>
      ) : null}
      {r.targets.length ? (
        <Figures>
          {r.targets.map((t, i) => (
            <Figure key={t.price} name={`Untung kalau semua keluar di TP${i + 1}`} value={`${usdt(t.profit)} USDT`} tone="text-up" note={`risk/reward 1 : ${t.risk_reward}`} />
          ))}
        </Figures>
      ) : null}
      <p className="text-xs text-faint">
        Sudah termasuk fee {trim(r.inputs.fee_rate_pct)}%, slippage {trim(r.inputs.slippage_bps)} bps{r.inputs.spread_bps ? ` dan spread ${trim(r.inputs.spread_bps)} bps` : ""} per order. Jumlah
        dibulatkan ke bawah ke step {r.inputs.step_size ? trim(r.inputs.step_size) : "8 desimal"}.
      </p>
    </>
  );
}

function Status({ status }: { status: RiskStatus }) {
  const pnl = Number(status.realized_pnl_today);
  return (
    <Panel
      title="Kondisi sekarang"
      aside={
        <Link href="/settings" className={`text-xs ${inlineLink}`}>
          Ubah modal dan batas
        </Link>
      }
    >
      <Figures>
        <Figure name="Posisi terbuka" value={`${status.open_positions} dari ${status.settings.max_open_positions}`} />
        <Figure name="Eksposur" value={`${trim(status.exposure_pct ?? "0")}%`} note={`batas ${trim(status.settings.max_portfolio_exposure_pct)}%`} />
        <Figure name="Hasil hari ini" value={usdt(status.realized_pnl_today)} tone={gainTone(pnl)} note="USDT" />
        <Figure name="Batas rugi harian terpakai" value={`${Number(status.daily_loss_used_pct ?? 0).toFixed(0)}%`} />
        <Figure name="Kalah beruntun" value={status.consecutive_losses} />
      </Figures>
      {status.alerts.map((a) => (
        <Message key={a.message} tone={a.level === "danger" ? "error" : "warn"}>
          {a.message}
        </Message>
      ))}
    </Panel>
  );
}

export function RiskView() {
  const status = useApi<RiskStatus>("risk/status", 30_000);
  const assets = useApi<Asset[]>("market/assets");

  return (
    <div className="space-y-5">
      <PageHeader title="Kalkulator posisi" lead="Berapa yang boleh dibeli supaya rugi di stop loss tetap sesuai batasmu." />
      {assets.data && assets.data.length > 0 ? (
        <Calculator assets={assets.data} />
      ) : assets.loading ? (
        <Loading label="Memuat daftar koin" />
      ) : (
        <Panel title="Rencana trade">
          <p className="text-muted">Kalkulator butuh daftar koin dari scanner. Nyalakan worker supaya bisa memuat simbol Binance.</p>
        </Panel>
      )}
      {status.data ? <Status status={status.data} /> : status.loading ? <Loading /> : null}
    </div>
  );
}
