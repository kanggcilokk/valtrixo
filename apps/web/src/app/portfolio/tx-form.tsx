"use client";

import { useState } from "react";

import { Button, Field, Message } from "@/components/Form";
import { choices, signalLine } from "@/lib/follow";
import { usdt } from "@/lib/format";
import { apiSend } from "@/lib/send";
import type { Linkable, PortfolioKind, PortfolioTransaction } from "@/lib/types";
import { useApi } from "@/lib/useApi";

const KINDS: { value: PortfolioKind; label: string; hint: string }[] = [
  { value: "BUY", label: "BUY", hint: "Beli koin pakai USDT" },
  { value: "SELL", label: "SELL", hint: "Jual koin ke USDT" },
  { value: "DEPOSIT", label: "Deposit USDT", hint: "USDT masuk ke akun" },
  { value: "WITHDRAW", label: "Withdraw USDT", hint: "USDT keluar dari akun" },
];

type FeeChoice = "USDT" | "COIN" | "BNB" | "OTHER";

interface Draft {
  kind: PortfolioKind;
  asset: string;
  quantity: string;
  price: string;
  fee: string;
  feeChoice: FeeChoice;
  feeOther: string;
  manualFee: boolean;
  feeUsdt: string;
  executedAt: string;
  note: string;
  signal: string; // id of the signal it follows, or ""
}

/** datetime-local value (browser local time) for an ISO time, or for now. */
export function toLocalInput(iso?: string): string {
  const d = iso ? new Date(iso) : new Date();
  if (!iso) d.setSeconds(0, 0);
  return new Date(d.getTime() - d.getTimezoneOffset() * 60_000).toISOString().slice(0, 16);
}

/** "1,5" and "1.5" both mean one and a half; the API gets a dot. */
const clean = (v: string) => v.trim().replace(",", ".");
const isNumber = (v: string) => /^\d+(\.\d+)?$/.test(clean(v));

function fromTransaction(t: PortfolioTransaction): Draft {
  const trade = t.kind === "BUY" || t.kind === "SELL";
  const feeAsset = t.fee_asset ?? "USDT";
  const feeChoice: FeeChoice =
    feeAsset === "USDT" ? "USDT" : trade && feeAsset === t.asset ? "COIN" : feeAsset === "BNB" ? "BNB" : "OTHER";
  return {
    kind: t.kind,
    asset: trade ? t.asset : "",
    quantity: t.quantity,
    price: t.price ?? "",
    fee: t.fee,
    feeChoice,
    feeOther: feeChoice === "OTHER" ? feeAsset : "",
    manualFee: t.fee_usdt_source === "manual",
    feeUsdt: t.fee_usdt_source === "manual" ? (t.fee_usdt ?? "") : "",
    executedAt: toLocalInput(t.executed_at),
    note: t.note ?? "",
    signal: t.mode_trade_id ? String(t.mode_trade_id) : "",
  };
}

function empty(asset?: string, signal?: number): Draft {
  return {
    kind: "BUY",
    asset: asset ?? "",
    quantity: "",
    price: "",
    fee: "0",
    feeChoice: "USDT",
    feeOther: "",
    manualFee: false,
    feeUsdt: "",
    executedAt: toLocalInput(),
    note: "",
    signal: signal ? String(signal) : "",
  };
}

export function TransactionForm({
  editing,
  presetAsset,
  presetSignal,
  knownAssets,
  onDone,
}: {
  editing: PortfolioTransaction | null;
  presetAsset?: string;
  presetSignal?: number;
  knownAssets: string[];
  onDone: (saved: boolean) => void;
}) {
  const [d, setD] = useState<Draft>(() => (editing ? fromTransaction(editing) : empty(presetAsset, presetSignal)));
  const [error, setError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const trade = d.kind === "BUY" || d.kind === "SELL";
  const coin = d.asset.trim().toUpperCase();
  const feeAsset =
    !trade || d.feeChoice === "USDT"
      ? "USDT"
      : d.feeChoice === "COIN"
        ? coin
        : d.feeChoice === "BNB"
          ? "BNB"
          : d.feeOther.trim().toUpperCase();
  const thirdCoin = trade && feeAsset !== "USDT" && feeAsset !== coin;
  const total = trade && isNumber(d.quantity) && isNumber(d.price) ? Number(clean(d.quantity)) * Number(clean(d.price)) : null;
  const linkable = useApi<Linkable[]>(trade ? "decisions/linkable?market=spot" : null);
  const same = editing?.mode_trade_id && editing.asset === coin && editing.kind === d.kind ? editing.mode_trade_id : null;
  const signals = trade ? choices(linkable.data ?? [], { symbol: `${coin}USDT`, side: "long", selling: d.kind === "SELL" }, same) : [];
  const chosen = signals.find((s) => String(s.id) === d.signal);
  // a signal that is no longer offered (too old, or the list did not load) stays unless something else is chosen
  const kept = !chosen && same !== null && d.signal === String(same);
  const link = chosen ? chosen.id : kept ? same : null;
  const set =
    (k: keyof Draft) => (e: React.ChangeEvent<HTMLInputElement | HTMLTextAreaElement | HTMLSelectElement>) =>
      setD((prev) => ({
        ...prev,
        [k]: e.target.type === "checkbox" ? (e.target as HTMLInputElement).checked : e.target.value,
      }));

  const save = async () => {
    setError(null);
    if (trade && !/^[A-Za-z0-9]{1,20}$/.test(d.asset.trim())) return setError("Isi kode koin, misalnya BTC.");
    if (trade && coin === "USDT") return setError("Untuk USDT pakai Deposit atau Withdraw.");
    if (!isNumber(d.quantity) || Number(clean(d.quantity)) <= 0) return setError("Jumlah: isi angka lebih dari 0.");
    if (trade && (!isNumber(d.price) || Number(clean(d.price)) <= 0)) return setError("Harga per unit: isi angka lebih dari 0.");
    if (!isNumber(d.fee)) return setError("Fee: isi angka (0 kalau tidak ada).");
    if (d.feeChoice === "OTHER" && trade && Number(clean(d.fee)) > 0 && !/^[A-Za-z0-9]{1,20}$/.test(d.feeOther.trim()))
      return setError("Isi kode koin untuk fee, misalnya BNB.");
    if (thirdCoin && d.manualFee && !isNumber(d.feeUsdt)) return setError("Nilai fee dalam USDT: isi angka.");
    if (!d.executedAt) return setError("Isi waktu transaksi.");
    const feePaid = Number(clean(d.fee)) > 0;
    const body = {
      kind: d.kind,
      asset: trade ? coin : "USDT",
      quantity: clean(d.quantity),
      price: trade ? clean(d.price) : null,
      fee: clean(d.fee),
      fee_asset: feePaid ? feeAsset : null,
      fee_usdt: feePaid && thirdCoin && d.manualFee ? clean(d.feeUsdt) : null,
      executed_at: new Date(d.executedAt).toISOString(),
      note: d.note.trim() || null,
      mode_trade_id: trade ? link : null,
    };
    setSaving(true);
    try {
      if (editing) await apiSend("PUT", `portfolio/transactions/${editing.id}`, body);
      else await apiSend("POST", "portfolio/transactions", body);
      onDone(true);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Gagal menyimpan transaksi.");
    } finally {
      setSaving(false);
    }
  };

  return (
    <form
      className="border-b border-rule pb-8"
      onSubmit={(e) => {
        e.preventDefault();
        void save();
      }}
    >
      <h2 className="heading pb-4">{editing ? `Edit transaksi #${editing.id}` : "Catat transaksi"}</h2>
      <div role="radiogroup" aria-label="Jenis transaksi" className="mb-5 flex flex-wrap border border-rule-strong sm:w-fit">
        {KINDS.map((k) => (
          <button
            key={k.value}
            type="button"
            role="radio"
            aria-checked={d.kind === k.value}
            title={k.hint}
            onClick={() => setD((prev) => ({ ...prev, kind: k.value }))}
            className={`flex-1 px-3 py-1.5 sm:flex-none ${d.kind === k.value ? "bg-paper text-ground" : "text-muted hover:text-paper"}`}
          >
            {k.label}
          </button>
        ))}
      </div>
      <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
        {trade ? (
          <Field
            label="Koin"
            placeholder="BTC"
            list="portfolio-coins"
            autoCapitalize="characters"
            value={d.asset}
            onChange={set("asset")}
            hint={coin ? `Pair ${coin}USDT di Binance Spot` : "Kode koinnya saja, lawannya selalu USDT"}
          />
        ) : null}
        <datalist id="portfolio-coins">
          {knownAssets.map((a) => (
            <option key={a} value={a} />
          ))}
        </datalist>
        <Field
          label={trade ? "Jumlah koin" : "Jumlah"}
          suffix={trade ? coin || undefined : "USDT"}
          inputMode="decimal"
          value={d.quantity}
          onChange={set("quantity")}
        />
        {trade ? (
          <Field
            label="Harga per unit"
            suffix="USDT"
            inputMode="decimal"
            value={d.price}
            onChange={set("price")}
            hint={total !== null ? `Total ${usdt(String(total))} USDT` : "Harga eksekusi di Binance"}
          />
        ) : null}
        <Field label="Waktu transaksi (jam lokal)" type="datetime-local" value={d.executedAt} onChange={set("executedAt")} />
        <Field label="Fee" inputMode="decimal" value={d.fee} onChange={set("fee")} hint="0 kalau tidak ada fee" />
        {trade ? (
          <label className="block">
            <span className="block text-muted">Fee dibayar dalam</span>
            <select
              value={d.feeChoice}
              onChange={set("feeChoice")}
              className="mt-1 w-full rounded-sm border border-rule-strong bg-panel px-2 py-1.5 text-paper"
            >
              <option value="USDT">USDT</option>
              <option value="COIN">{coin ? `${coin} (koin ini)` : "koin ini"}</option>
              <option value="BNB">BNB</option>
              <option value="OTHER">Koin lain</option>
            </select>
          </label>
        ) : (
          <p className="self-end pb-2 text-muted">Fee deposit dan withdraw dicatat dalam USDT.</p>
        )}
        {trade && d.feeChoice === "OTHER" ? (
          <Field label="Kode koin fee" placeholder="mis. BNB" value={d.feeOther} onChange={set("feeOther")} />
        ) : null}
        {thirdCoin && Number(clean(d.fee) || "0") > 0 ? (
          <div className="sm:col-span-2">
            <label className="flex items-center gap-2">
              <input type="checkbox" checked={d.manualFee} onChange={set("manualFee")} className="accent-[var(--color-paper)]" />
              <span>Isi nilai fee dalam USDT sendiri</span>
            </label>
            {d.manualFee ? (
              <Field className="mt-2" label="Nilai fee" suffix="USDT" inputMode="decimal" value={d.feeUsdt} onChange={set("feeUsdt")} />
            ) : (
              <p className="mt-1 text-xs text-faint">
                Dihitung otomatis dari harga {feeAsset || "koin itu"} di Binance pada menit transaksi.
              </p>
            )}
          </div>
        ) : null}
        {signals.length || kept ? (
          <label className="block sm:col-span-2 lg:col-span-4">
            <span className="block text-muted">{d.kind === "BUY" ? "Beli karena sinyal?" : "Jual posisi yang mana?"}</span>
            <select
              value={link === null ? "" : String(link)}
              onChange={set("signal")}
              className="mt-1 w-full rounded-sm border border-rule-strong bg-panel px-2 py-1.5 text-paper"
            >
              <option value="">{d.kind === "BUY" ? "Bukan dari sinyal" : "Otomatis: yang bukan dari sinyal dulu"}</option>
              {kept ? <option value={String(same)}>Sinyal yang dicatat sebelumnya</option> : null}
              {signals.map((s) => (
                <option key={s.id} value={s.id}>
                  {signalLine(s)}
                </option>
              ))}
            </select>
            <span className="mt-1 block text-xs text-faint">
              {d.kind === "SELL"
                ? "Pilih sinyalnya kalau ini jual posisi yang kamu beli karena sinyal itu."
                : link !== null
                  ? "Saran jualnya ikut aturan sinyal ini, dihitung dari harga dan waktu belimu. Isi harga belimu yang sebenarnya, bukan harga sinyal."
                  : "Kalau dibeli karena sinyal, pilih sinyalnya. Kalau tidak, saran HOLD/JUAL-nya pakai garis stop umum yang lebih longgar."}
            </span>
          </label>
        ) : null}
        <label className="block sm:col-span-2 lg:col-span-4">
          <span className="block text-muted">Catatan</span>
          <textarea
            value={d.note}
            onChange={set("note")}
            rows={2}
            maxLength={500}
            className="mt-1 w-full rounded-sm border border-rule-strong bg-panel px-2.5 py-1.5 text-paper"
          />
        </label>
      </div>
      <div className="mt-5 flex flex-wrap items-center gap-4">
        <Button type="submit" disabled={saving}>
          {saving ? "Menyimpan…" : editing ? "Simpan perubahan" : "Simpan transaksi"}
        </Button>
        <Button variant="quiet" onClick={() => onDone(false)}>
          Batal
        </Button>
        {error ? <Message tone="error">{error}</Message> : null}
      </div>
      {editing ? (
        <p className="mt-3 text-xs text-faint">
          Semua transaksi sesudahnya dihitung ulang. Nilai lama tetap tersimpan di riwayat perubahan.
        </p>
      ) : null}
    </form>
  );
}
