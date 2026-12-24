"use client";

import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { Fragment, useState } from "react";

import { Explain } from "@/components/Explain";
import { Button, Field, Message } from "@/components/Form";
import { PageHeader } from "@/components/PageHeader";
import { Ladder } from "@/components/Ladder";
import { ErrorNote, Loading } from "@/components/States";
import { DecisionChip, Figure, Figures, More, Panel, Segments } from "@/components/ui";
import { DECISION_LABEL, sellQuantity } from "@/lib/decisions";
import { byCoin, followed, signalName } from "@/lib/follow";
import { avgPrice, day, price, usdt, when } from "@/lib/format";
import { afterChoice, PURPOSES, PURPOSES_SHORT, PURPOSE_TEXT } from "@/lib/purpose";
import { apiSend } from "@/lib/send";
import { ladderOf } from "@/lib/summary";
import type {
  Decision,
  DecisionEvent,
  DecisionList,
  Linkable,
  PortfolioAssetDetail,
  PortfolioAudit,
  PortfolioHolding,
  PortfolioOverview,
  PortfolioTransaction,
  PortfolioTransactionList,
  Purpose,
} from "@/lib/types";
import { useApi } from "@/lib/useApi";

import { Outlook } from "./outlook";
import { TransactionForm } from "./tx-form";

function signed(v: string | null | undefined, suffix = ""): { text: string; tone: string } {
  if (v == null) return { text: "—", tone: "text-muted" };
  const n = Math.round(Number(v) * 100) / 100; // what is shown, so -0.002 is "0.00", not a red "-0.00"
  if (n === 0) return { text: `${usdt("0")}${suffix}`, tone: "" };
  return { text: `${n > 0 ? "+" : ""}${usdt(String(n))}${suffix}`, tone: n > 0 ? "text-up" : "text-down" };
}

function pct(v: string | null | undefined): string {
  if (v == null) return "";
  const n = Number(v);
  return `${n > 0 ? "+" : ""}${n.toFixed(2)}%`;
}

const KIND_LABEL: Record<string, string> = { BUY: "BUY", SELL: "SELL", DEPOSIT: "Deposit", WITHDRAW: "Withdraw" };
const KIND_TONE: Record<string, string> = { BUY: "text-up", SELL: "text-down", DEPOSIT: "", WITHDRAW: "" };

function Summary({ o }: { o: PortfolioOverview }) {
  const unreal = signed(o.unrealized_pnl);
  const real = signed(o.realized_pnl);
  const cash = Number(o.usdt_balance);
  return (
    <section aria-label="Ringkasan portfolio" className="panel">
      <div className="grid md:grid-cols-[18rem_minmax(0,1fr)]">
        <div className="border-b border-rule bg-raised px-4 py-4 md:border-b-0 md:border-r md:px-5 md:py-5">
          <p className="text-xs text-muted">Total nilai portfolio</p>
          <p className="num text-2xl font-semibold leading-tight">
            {usdt(o.total_value)} <span className="text-md font-normal text-muted">USDT</span>
          </p>
          <p className="num mt-1 text-xs text-muted">
            Koin {usdt(o.market_value)} + USDT {usdt(o.usdt_balance)}
          </p>
        </div>
        <div className="px-4 py-4 md:px-5 md:py-5">
          <Figures className="md:!grid-cols-3">
            <Figure name="Untung/rugi belum dijual" value={unreal.text} tone={unreal.tone} note={o.unrealized_pct ? pct(o.unrealized_pct) : undefined} />
            <Figure name="Untung/rugi sudah dijual" value={real.text} tone={real.tone} />
            <Figure name="Modal tertanam" value={usdt(o.invested)} note="di koin yang belum dijual" />
            <Figure name="Saldo USDT" value={usdt(o.usdt_balance)} tone={cash < 0 ? "text-down" : ""} note={o.usdt_allocation_pct ? `${Number(o.usdt_allocation_pct).toFixed(1)}% dari total` : undefined} />
            <Figure name="Deposit bersih" value={usdt(String(Number(o.deposited) - Number(o.withdrawn)))} note={Number(o.withdrawn) > 0 ? `withdraw ${usdt(o.withdrawn)}` : undefined} />
            <Figure name="Total fee" value={usdt(o.fees_usdt)} />
          </Figures>
        </div>
      </div>
    </section>
  );
}

type Advice = Record<string, Decision[]>;

/** The advice for one coin with its reasons, the quantity it is about, and how it changed. */
function CoinDecision({ d, alone, cost }: { d: Decision; alone: boolean; cost: string | null }) {
  const past = useApi<DecisionEvent[]>(`decisions/${d.symbol}/history?market=spot&limit=50`, 120_000);
  const events = (past.data ?? []).filter((e) => e.kind === "holding" && e.ref_id === d.ref_id).slice(0, 8);
  const sell = sellQuantity(d);
  const coin = d.symbol.replace(/USDT$/, "");
  const risks = d.risks.filter((x) => !x.startsWith("Tujuan koin ini belum")); // the panel asks for it above
  return (
    <div className="space-y-3">
      <p className="flex flex-wrap items-center gap-x-2.5 gap-y-1">
        <DecisionChip d={d.decision} />
        <span className="font-medium">
          {followed(d) ? `${price(d.details.quantity)} ${coin} yang ${followed(d)}` : !alone && d.details.quantity ? `${price(d.details.quantity)} ${coin} sisanya` : `Semua ${coin}`}
        </span>
        <span className="num text-xs text-faint">sejak {when(d.since)}</span>
      </p>
      {d.details.purpose === "long" || d.details.purpose === "keep" ? null : <Ladder {...ladderOf(d, alone ? cost : null)} />}
      <p className="max-w-3xl text-muted">{d.reasons.join(" ")}</p>
      {sell ? (
        <p className="max-w-3xl">
          Saran jual <span className="num font-semibold">{sell}</span> {coin} ({Math.round((d.details.sell_pct ?? 0) * 100)}%). Setelah kamu jual di Binance, catat SELL-nya di
          sini{followed(d) ? " dan pilih sinyalnya" : ""}.
        </p>
      ) : null}
      {risks.length ? <p className="max-w-3xl text-brass">{risks.join(" ")}</p> : null}
      {d.late ? <p className="text-brass">Datanya telat: keputusan ini dari {when(d.data_as_of)}.</p> : null}
      <div className="flex flex-wrap items-center gap-2">
        <Explain subject={`held:${d.market}:${d.symbol}:${d.ref_id}`} />
      </div>
      {events.length > 1 ? (
        <More label="Riwayat keputusan">
          <ol className="space-y-1.5 text-xs text-muted">
            {events.map((e) => (
              <li key={`${e.occurred_at}-${e.to_decision}`}>
                <span className="num text-paper">{when(e.occurred_at)}</span> {e.to_decision ? DECISION_LABEL[e.to_decision] : "berhenti"}. {e.reasons.join(" ")}
              </li>
            ))}
          </ol>
        </More>
      ) : null}
    </div>
  );
}

function Holdings({
  rows,
  advice,
  onOpen,
  onPurpose,
}: {
  rows: PortfolioHolding[];
  advice: Advice | null;
  onOpen: (asset: string) => void;
  onPurpose: (asset: string, purpose: Purpose) => void;
}) {
  return (
    <div className="overflow-x-auto">
      <table className="grid-table stack">
        <thead>
          <tr>
            <th>Aset</th>
            <th>Tujuan</th>
            {advice ? <th>Saran</th> : null}
            <th className="r">Jumlah</th>
            <th className="r">Harga rata-rata</th>
            <th className="r">Harga terakhir</th>
            <th className="r">Nilai</th>
            <th className="r">Untung/rugi</th>
            <th className="r">Porsi</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((h) => {
            const u = signed(h.unrealized_pnl);
            return (
              <tr key={h.asset}>
                <td>
                  <button type="button" onClick={() => onOpen(h.asset)} className="font-semibold underline decoration-faint underline-offset-4 hover:decoration-paper">
                    {h.asset}
                  </button>
                  {!h.tracked ? <span className="block text-xs text-faint">tidak dipantau</span> : null}
                </td>
                <td data-label="Tujuan">
                  <select
                    aria-label={`Tujuan ${h.asset}`}
                    value={h.purpose ?? ""}
                    onChange={(e) => onPurpose(h.asset, e.target.value as Purpose)}
                    className={`rounded-sm border bg-ground px-2 py-1.5 ${h.purpose ? "border-rule-strong" : "border-brass text-brass"}`}
                  >
                    {h.purpose ? null : (
                      <option value="" disabled>
                        Pilih dulu
                      </option>
                    )}
                    {PURPOSES.map(([k, name]) => (
                      <option key={k} value={k}>
                        {name}
                      </option>
                    ))}
                  </select>
                </td>
                {advice ? (
                  <td data-label="Saran" className="wide">
                    {advice[h.asset] ? (
                      <span className="flex flex-col items-start gap-1.5">
                        {advice[h.asset].map((d) => (
                          <span key={d.ref_id} title={d.reasons.join(" ")}>
                            <DecisionChip d={d.decision} />
                            {d.details.mode ? <span className="ml-1.5 text-xs text-muted">{signalName(d.details.mode)}</span> : null}
                          </span>
                        ))}
                      </span>
                    ) : (
                      <span className="text-faint">{h.tracked ? "belum ada" : "—"}</span>
                    )}
                  </td>
                ) : null}
                <td className="r num" data-label="Jumlah">{price(h.quantity)}</td>
                <td className="r num" data-label="Harga rata-rata">{avgPrice(h.avg_cost)}</td>
                <td className="r num" data-label="Harga terakhir">
                  <span title={h.price_source === "stored" ? `Binance tidak menjawab; candle terakhir yang tersimpan, ${when(h.price_at)}` : undefined} className={h.price_source === "stored" ? "text-brass" : ""}>
                    {price(h.price)}
                  </span>
                </td>
                <td className="r num" data-label="Nilai">{usdt(h.market_value)}</td>
                <td className={`r num font-medium ${u.tone}`} data-label="Untung/rugi">
                  <span>
                    {u.text}
                    {h.unrealized_pct ? <span className="block text-xs font-normal">{pct(h.unrealized_pct)}</span> : null}
                  </span>
                </td>
                <td className="r num text-muted" data-label="Porsi">{h.allocation_pct ? `${Number(h.allocation_pct).toFixed(1)}%` : "—"}</td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

const FIELD_LABEL: Record<string, string> = {
  kind: "jenis",
  asset: "koin",
  quantity: "jumlah",
  price: "harga",
  fee: "fee",
  fee_asset: "mata uang fee",
  fee_usdt: "nilai fee (USDT)",
  fee_usdt_source: "sumber nilai fee",
  executed_at: "waktu",
  note: "catatan",
  mode_trade_id: "sinyal yang diikuti",
};

function shown(field: string, v: string | null | undefined): string {
  if (v == null || v === "") return "kosong";
  if (field === "executed_at") return when(v);
  if (field === "mode_trade_id") return `#${v}`;
  if (/^-?\d+(\.\d+)?$/.test(v)) return price(v);
  return v;
}

function AuditTrail({ audit }: { audit: PortfolioAudit[] }) {
  return (
    <ol className="space-y-1.5 text-xs text-muted">
      {audit.map((a, i) => {
        const changes =
          a.action === "edit" && a.before
            ? Object.keys(FIELD_LABEL)
                .filter((k) => (a.before?.[k] ?? null) !== (a.after[k] ?? null))
                .map((k) => `${FIELD_LABEL[k]} ${shown(k, a.before?.[k])} → ${shown(k, a.after[k])}`)
            : [];
        return (
          <li key={i}>
            <span className="num text-paper">{when(a.at)}</span>{" "}
            {a.action === "create" ? "dicatat" : a.action === "edit" ? "diedit" : "dibatalkan"}
            {changes.length ? `: ${changes.join("; ")}` : ""}
            {a.reason ? ` (${a.reason})` : ""}
          </li>
        );
      })}
    </ol>
  );
}

function feeText(t: PortfolioTransaction): string {
  if (Number(t.fee) === 0) return "—";
  const base = `${price(t.fee)} ${t.fee_asset ?? ""}`;
  if (t.fee_asset === "USDT" || !t.fee_usdt) return base;
  const tag = t.fee_usdt_source === "manual" ? "manual" : t.fee_usdt_source === "auto" ? "otomatis" : "";
  return `${base} ≈ ${usdt(t.fee_usdt)} USDT${tag ? ` (${tag})` : ""}`;
}

function Transactions({
  rows,
  onEdit,
  onReverse,
}: {
  rows: PortfolioTransaction[];
  onEdit: (t: PortfolioTransaction) => void;
  onReverse: (t: PortfolioTransaction) => void;
}) {
  const [open, setOpen] = useState<number | null>(null);
  if (rows.length === 0) return <p className="px-4 py-4 text-muted md:px-5">Belum ada transaksi.</p>;
  return (
    <div className="overflow-x-auto">
      <table className="grid-table stack">
        <thead>
          <tr>
            <th>Transaksi</th>
            <th>Waktu</th>
            <th className="r">Jumlah</th>
            <th className="r">Harga</th>
            <th className="r">Total (USDT)</th>
            <th>Fee</th>
            <th>Catatan</th>
            <th />
          </tr>
        </thead>
        <tbody>
          {rows.map((t) => {
            const reversed = t.status === "reversed";
            return (
              <Fragment key={t.id}>
                <tr className={reversed ? "opacity-50" : ""}>
                  <td>
                    <span className={`font-semibold ${KIND_TONE[t.kind]}`}>{KIND_LABEL[t.kind]}</span> {t.kind === "BUY" || t.kind === "SELL" ? t.asset : ""}
                    {reversed ? <span className="block text-xs text-faint">dibatalkan</span> : null}
                    {t.follows ? <span className="block text-xs text-muted">ikut sinyal {signalName(t.follows)}</span> : null}
                  </td>
                  <td className="num" data-label="Waktu">{when(t.executed_at)}</td>
                  <td className="r num" data-label="Jumlah">{price(t.quantity)}</td>
                  <td className="r num" data-label="Harga" data-dash={!t.price}>{t.price ? price(t.price) : "—"}</td>
                  <td className="r num" data-label="Total (USDT)">{t.total ? usdt(t.total) : usdt(t.quantity)}</td>
                  <td className="num text-muted" data-label="Fee" data-dash={Number(t.fee) === 0}>{feeText(t)}</td>
                  <td className="max-w-48 text-muted sm:truncate" title={t.note ?? undefined} data-label="Catatan" data-dash={!t.note}>
                    {t.note ?? "—"}
                  </td>
                  <td className="r wide">
                    <span className="flex gap-4 sm:justify-end">
                      {!reversed ? (
                        <>
                          <button type="button" onClick={() => onEdit(t)} className="font-medium hover:underline">
                            Edit
                          </button>
                          <button type="button" onClick={() => onReverse(t)} className="text-muted hover:text-down">
                            Batalkan
                          </button>
                        </>
                      ) : null}
                      <button type="button" aria-expanded={open === t.id} onClick={() => setOpen(open === t.id ? null : t.id)} className="text-muted hover:text-paper">
                        Riwayat
                      </button>
                    </span>
                  </td>
                </tr>
                {open === t.id ? (
                  <tr>
                    <td colSpan={8} className="bg-ground">
                      <AuditTrail audit={t.audit} />
                    </td>
                  </tr>
                ) : null}
              </Fragment>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

function AssetPanel({
  asset,
  decisions,
  onClose,
  onChanged,
  onAdd,
}: {
  asset: string;
  decisions: Decision[];
  onClose: () => void;
  onChanged: () => void;
  onAdd: () => void;
}) {
  const detail = useApi<PortfolioAssetDetail>(`portfolio/assets/${asset}`);
  const [note, setNote] = useState<string | null>(null);
  const [invalidation, setInvalidation] = useState<string | null>(null);
  const [message, setMessage] = useState<{ tone: "ok" | "error"; text: string } | null>(null);
  const h = detail.data?.holding;

  const patch = async (body: Record<string, unknown>, done: string) => {
    setMessage(null);
    try {
      await apiSend("PATCH", `portfolio/assets/${asset}`, body);
      detail.reload();
      onChanged();
      setMessage({ tone: "ok", text: done });
    } catch (err) {
      setMessage({ tone: "error", text: err instanceof Error ? err.message : "Gagal menyimpan." });
    }
  };

  const toggle = () => {
    if (!h) return;
    const text = h.tracked
      ? `Berhenti memantau ${asset}? Valtrixo tidak akan memberi saran HOLD atau SELL untuk ${asset}. Transaksinya tetap tersimpan.`
      : `Pantau ${asset} lagi?`;
    if (window.confirm(text)) void patch({ tracked: !h.tracked }, h.tracked ? `${asset} tidak dipantau lagi.` : `${asset} dipantau lagi.`);
  };

  const saveNotes = () => {
    const inv = (invalidation ?? h?.invalidation_price ?? "").trim().replace(",", ".");
    if (inv && !/^\d+(\.\d+)?$/.test(inv)) return setMessage({ tone: "error", text: "Harga invalidasi: isi angka." });
    void patch(
      { note: note ?? h?.note ?? "", ...(inv ? { invalidation_price: inv } : { clear_invalidation: true }) },
      "Catatan disimpan.",
    );
  };

  return (
    <Panel
      title={h && !h.tracked ? `${asset}, tidak dipantau` : asset}
      rows
      aside={
        <span className="flex flex-wrap gap-2">
          <Button onClick={onAdd}>Catat transaksi</Button>
          <Button variant="quiet" onClick={onClose}>
            Tutup
          </Button>
        </span>
      }
    >
      {detail.error ? <ErrorNote message={detail.error} /> : null}
      {detail.loading && !detail.data ? <Loading label={`Memuat ${asset}`} /> : null}
      {h ? (
        <Figures>
          <Figure name="Jumlah" value={price(h.quantity)} />
          <Figure name="Harga rata-rata" value={avgPrice(h.avg_cost)} />
          <Figure name="Nilai sekarang" value={h.market_value ? usdt(h.market_value) : "—"} note={`modal ${usdt(h.cost)}`} />
          <Figure name="Untung/rugi belum dijual" value={signed(h.unrealized_pnl).text} tone={signed(h.unrealized_pnl).tone} note={h.unrealized_pct ? pct(h.unrealized_pct) : undefined} />
          <Figure name="Untung/rugi sudah dijual" value={signed(h.realized_pnl).text} tone={signed(h.realized_pnl).tone} />
          <Figure name="Dipegang sejak" value={day(h.first_at)} note={`fee ${usdt(h.fees_usdt)}`} />
        </Figures>
      ) : null}
      {h ? (
        <div className="space-y-2">
          <div className="flex flex-wrap items-center gap-x-4 gap-y-2">
            <h3 className="font-semibold">Tujuan</h3>
            <Segments
              label={`Tujuan ${asset}`}
              options={PURPOSES_SHORT}
              value={h.purpose ?? ("" as Purpose)}
              onChange={(purpose) => void patch({ purpose }, "Tujuan disimpan. Sarannya dihitung ulang di candle 15 menit berikutnya.")}
            />
          </div>
          <p className={`max-w-3xl ${h.purpose ? "text-muted" : "text-brass"}`}>
            {h.purpose ? PURPOSE_TEXT[h.purpose] : "Belum dipilih, jadi sementara dinilai sebagai jangka pendek."}
          </p>
        </div>
      ) : null}
      {h ? decisions.map((d) => <CoinDecision key={d.ref_id} d={d} alone={decisions.length === 1} cost={h.avg_cost} />) : null}
      {h ? <Outlook asset={asset} cost={h.avg_cost ? Number(h.avg_cost) : null} said={decisions.some((d) => d.details.purpose === "long")} /> : null}
      {h ? (
        <div className="space-y-3">
          <div className="grid gap-4 sm:grid-cols-[2fr_1fr]">
            <label className="block">
              <span className="block text-muted">Alasan memegang (opsional)</span>
              <input
                value={note ?? h.note ?? ""}
                onChange={(e) => setNote(e.target.value)}
                maxLength={1000}
                className="mt-1 w-full rounded-sm border border-rule-strong bg-ground px-3 py-2 text-paper"
              />
            </label>
            <Field
              label="Harga invalidasi (opsional)"
              suffix="USDT"
              inputMode="decimal"
              value={invalidation ?? h.invalidation_price ?? ""}
              onChange={(e) => setInvalidation(e.target.value)}
              hint="Batas JUAL SEMUA buatanmu sendiri"
            />
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <Button variant="quiet" onClick={saveNotes}>
              Simpan catatan
            </Button>
            <Button variant="quiet" onClick={toggle}>
              {h.tracked ? "Berhenti pantau" : "Pantau lagi"}
            </Button>
          </div>
          {message ? <Message tone={message.tone}>{message.text}</Message> : null}
        </div>
      ) : null}
    </Panel>
  );
}

export function PortfolioView() {
  const params = useSearchParams();
  const router = useRouter();
  const pathname = usePathname();
  const selected = /^[A-Z0-9]{1,20}$/.test(params.get("asset") ?? "") ? params.get("asset") : null;
  const overview = useApi<PortfolioOverview>("portfolio/overview", 60_000);
  const txs = useApi<PortfolioTransactionList>("portfolio/transactions?limit=300");
  const decisions = useApi<DecisionList>("decisions?market=spot", 60_000);
  const advice: Advice | null = decisions.data?.enabled ? byCoin(afterChoice(decisions.data.decisions, overview.data?.holdings ?? [])) : null;
  const [opened, setForm] = useState<{ editing: PortfolioTransaction | null; asset?: string; signal?: number } | null>(null);
  // "?catat=12" comes from a signal's card: a purchase that follows that signal
  const wanted = /^\d+$/.test(params.get("catat") ?? "") ? Number(params.get("catat")) : null;
  const linkable = useApi<Linkable[]>(wanted !== null ? "decisions/linkable?market=spot" : null);
  const signal = linkable.data?.find((s) => s.id === wanted);
  const form = opened ?? (signal ? { editing: null, asset: signal.symbol.replace(/USDT$/, ""), signal: signal.id } : null);
  const [notice, setNotice] = useState<{ tone: "ok" | "error"; text: string } | null>(null);
  const [panelKey, setPanelKey] = useState(0);
  const [everything, setEverything] = useState(false);

  const reload = () => {
    overview.reload();
    txs.reload();
    setPanelKey((k) => k + 1);
  };
  const openAsset = (asset: string | null) => {
    const next = new URLSearchParams(params);
    if (asset) next.set("asset", asset);
    else next.delete("asset");
    router.replace(next.size ? `${pathname}?${next}` : pathname, { scroll: false });
  };
  const reverse = async (t: PortfolioTransaction) => {
    const label = `${KIND_LABEL[t.kind]} ${t.kind === "BUY" || t.kind === "SELL" ? t.asset : "USDT"} ${price(t.quantity)} (${when(t.executed_at)})`;
    const reason = window.prompt(`Batalkan ${label}? Transaksi tetap ada di riwayat sebagai dibatalkan.\n\nAlasan (opsional):`, "");
    if (reason === null) return;
    try {
      await apiSend("POST", `portfolio/transactions/${t.id}/reverse`, { reason: reason.trim() || null });
      setNotice({ tone: "ok", text: `${label} dibatalkan.` });
      reload();
    } catch (err) {
      setNotice({ tone: "error", text: err instanceof Error ? err.message : "Gagal membatalkan transaksi." });
    }
  };
  const choose = async (asset: string, purpose: Purpose) => {
    try {
      await apiSend("PATCH", `portfolio/assets/${asset}`, { purpose });
      setNotice({ tone: "ok", text: `Tujuan ${asset} disimpan. Sarannya dihitung ulang di candle 15 menit berikutnya.` });
      reload();
    } catch (err) {
      setNotice({ tone: "error", text: err instanceof Error ? err.message : "Gagal menyimpan tujuan." });
    }
  };
  const edit = (t: PortfolioTransaction) => {
    setForm({ editing: t });
    window.scrollTo({ top: 0, behavior: "smooth" });
  };
  const known = [...new Set([...(overview.data?.holdings ?? []), ...(overview.data?.closed ?? [])].map((h) => h.asset))].sort();
  const o = overview.data;

  // with a coin open the list below shows that coin only, unless asked for all
  const rows = (txs.data?.transactions ?? []).filter((t) => !selected || everything || t.asset === selected);

  return (
    <div className="space-y-5">
      <PageHeader title="Portfolio Spot">{!form ? <Button onClick={() => setForm({ editing: null })}>Catat transaksi</Button> : null}</PageHeader>

      {form ? (
        <TransactionForm
          key={form.editing?.id ?? `new-${form.asset ?? ""}-${form.signal ?? ""}`}
          editing={form.editing}
          presetAsset={form.asset}
          presetSignal={form.signal}
          knownAssets={known}
          onDone={(saved) => {
            if (saved) {
              setNotice({ tone: "ok", text: form.editing ? "Transaksi diperbarui." : "Transaksi dicatat." });
              reload();
            }
            setForm(null);
            if (wanted !== null) router.replace(pathname, { scroll: false });
          }}
        />
      ) : null}
      {notice ? <Message tone={notice.tone}>{notice.text}</Message> : null}
      {overview.error ? <ErrorNote message={overview.error} /> : null}
      {overview.loading && !o ? <Loading label="Menghitung portfolio" /> : null}
      {o?.warnings.map((w) => (
        <Message key={w.message} tone="warn">
          {w.message}
        </Message>
      ))}
      {o ? <Summary o={o} /> : null}

      {selected ? (
        <AssetPanel
          key={`${selected}-${panelKey}`}
          asset={selected}
          decisions={advice?.[selected] ?? []}
          onClose={() => openAsset(null)}
          onChanged={() => overview.reload()}
          onAdd={() => {
            setForm({ editing: null, asset: selected });
            window.scrollTo({ top: 0, behavior: "smooth" });
          }}
        />
      ) : null}

      <Panel
        title="Koin yang dipegang"
        flush={Boolean(o?.holdings.length)}
        help={
          <p>
            Klik nama koinnya untuk rincian. Saran dicek tiap 15 menit: yang ikut sinyal memakai aturan jual sinyal itu, sisanya sesuai tujuan yang kamu pilih. Itu saran,
            Valtrixo tidak pernah menjual sendiri.
          </p>
        }
      >
        {o && o.holdings.length === 0 ? (
          <p className="text-muted">Belum ada koin. Catat BUY pertama, dan deposit USDT kalau mau saldonya ikut benar.</p>
        ) : o ? (
          <Holdings rows={o.holdings} advice={advice} onOpen={openAsset} onPurpose={(asset, purpose) => void choose(asset, purpose)} />
        ) : null}
      </Panel>

      <Panel
        title={selected && !everything ? `Transaksi ${selected}` : "Riwayat transaksi"}
        flush
        aside={
          selected ? (
            <button type="button" onClick={() => setEverything((x) => !x)} className="text-xs text-muted underline decoration-faint underline-offset-4 hover:text-paper">
              {everything ? `Cuma ${selected}` : "Tampilkan semua koin"}
            </button>
          ) : null
        }
        help={<p>Cuma transaksi yang kamu catat di sini yang mengubah portfolio, sinyal tidak pernah. Yang salah bisa diedit atau dibatalkan, dan perubahannya tersimpan.</p>}
      >
        {txs.error ? <ErrorNote message={txs.error} /> : null}
        {txs.data ? <Transactions rows={rows} onEdit={edit} onReverse={(t) => void reverse(t)} /> : null}
      </Panel>

      {o && o.closed.length ? (
        <Panel title="Sudah dijual semua" flush>
          <div className="overflow-x-auto">
            <table className="grid-table stack">
              <thead>
                <tr>
                  <th>Koin</th>
                  <th className="r">Untung/rugi</th>
                  <th className="r">Total fee</th>
                  <th className="r">Terakhir</th>
                </tr>
              </thead>
              <tbody>
                {o.closed.map((h) => {
                  const r = signed(h.realized_pnl);
                  return (
                    <tr key={h.asset}>
                      <td>
                        <button type="button" onClick={() => openAsset(h.asset)} className="font-semibold underline decoration-faint underline-offset-4 hover:decoration-paper">
                          {h.asset}
                        </button>
                      </td>
                      <td className={`r num font-medium ${r.tone}`} data-label="Untung/rugi">
                        {r.text}
                      </td>
                      <td className="r num text-muted" data-label="Total fee">
                        {usdt(h.fees_usdt)}
                      </td>
                      <td className="r num text-muted" data-label="Terakhir">
                        {day(h.last_at)}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        </Panel>
      ) : null}
    </div>
  );
}
