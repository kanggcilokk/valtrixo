"use client";

import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { Fragment, useState } from "react";

import { Explain } from "@/components/Explain";
import { Button, Field, Message } from "@/components/Form";
import { PageHeader } from "@/components/PageHeader";
import { ErrorNote, Loading } from "@/components/States";
import { DECISION_LABEL, decisionTone, needsAction, sellQuantity } from "@/lib/decisions";
import { byCoin, followed, signalName } from "@/lib/follow";
import { avgPrice, day, price, usdt, when } from "@/lib/format";
import { apiSend } from "@/lib/send";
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
} from "@/lib/types";
import { useApi } from "@/lib/useApi";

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
  const unreal = signed(o.unrealized_pnl, " USDT");
  const real = signed(o.realized_pnl, " USDT");
  const cash = Number(o.usdt_balance);
  const items: [string, string, string, string?][] = [
    ["Total nilai portfolio", `${usdt(o.total_value)} USDT`, "Nilai pasar aset + saldo USDT"],
    ["Nilai pasar aset", `${usdt(o.market_value)} USDT`, o.complete ? "Harga terakhir" : "Sebagian aset belum punya harga"],
    ["Saldo USDT", `${usdt(o.usdt_balance)} USDT`, "Dari deposit, withdraw, BUY dan SELL", cash < 0 ? "text-down" : undefined],
    ["Modal tertanam", `${usdt(o.invested)} USDT`, "Biaya aset yang belum dijual, bukan uang tersedia"],
    ["Unrealized P/L", unreal.text, o.unrealized_pct ? pct(o.unrealized_pct) : "Aset yang masih dipegang", unreal.tone],
    ["Realized P/L", real.text, "Dari penjualan yang sudah terjadi", real.tone],
    ["Total fee", `${usdt(o.fees_usdt)} USDT`, "Semua fee, dinilai dalam USDT"],
    ["Deposit / withdraw", `${usdt(o.deposited)} / ${usdt(o.withdrawn)}`, "USDT"],
  ];
  return (
    <dl className="grid grid-cols-2 gap-x-8 gap-y-5 border-b border-rule pb-6 lg:grid-cols-4">
      {items.map(([k, v, hint, tone]) => (
        <div key={k}>
          <dt className="text-muted">{k}</dt>
          <dd className={`num mt-0.5 text-md ${tone ?? ""}`}>{v}</dd>
          <dd className="text-xs text-faint">{hint}</dd>
        </div>
      ))}
    </dl>
  );
}

type Advice = Record<string, Decision[]>;

/** The advice for one coin with its reasons, the quantity it is about, and how it changed. */
function CoinDecision({ d, alone }: { d: Decision; alone: boolean }) {
  const past = useApi<DecisionEvent[]>(`decisions/${d.symbol}/history?market=spot&limit=50`, 120_000);
  const events = (past.data ?? []).filter((e) => e.kind === "holding" && e.ref_id === d.ref_id).slice(0, 8);
  const sell = sellQuantity(d);
  const coin = d.symbol.replace(/USDT$/, "");
  return (
    <div className={`mt-4 border-l-2 pl-4 ${needsAction(d) ? "border-brass" : "border-rule-strong"}`}>
      <p>
        <span className={`font-medium ${decisionTone(d.decision)}`}>{DECISION_LABEL[d.decision]}</span>{" "}
        {followed(d) ? (
          <span className="text-muted">
            {price(d.details.quantity)} {coin} yang {followed(d)},{" "}
          </span>
        ) : !alone && d.details.quantity ? (
          <span className="text-muted">
            {price(d.details.quantity)} {coin} sisanya,{" "}
          </span>
        ) : null}
        <span className="num text-muted">sejak {when(d.since)}</span>
      </p>
      <p className="mt-1 max-w-prose">{d.reasons.join(" ")}</p>
      {sell ? (
        <p className="mt-1">
          Saran jual {Math.round((d.details.sell_pct ?? 0) * 100)}% dari {price(d.details.quantity)} {coin} = <span className="num">{sell}</span> {coin}. Setelah
          kamu jual di Binance, catat SELL-nya di sini{followed(d) ? " dan pilih sinyalnya" : ""}.
        </p>
      ) : null}
      {d.risks.length ? <p className="mt-1 max-w-prose text-brass">{d.risks.join(" ")}</p> : null}
      {d.late ? <p className="mt-1 text-brass">Datanya telat: keputusan ini dari {when(d.data_as_of)}.</p> : null}
      <Explain subject={`held:${d.market}:${d.symbol}:${d.ref_id}`} label="Jelaskan saran ini pakai AI" />
      {events.length > 1 ? (
        <details className="mt-2 text-muted">
          <summary className="cursor-pointer">Riwayat keputusan</summary>
          <ol className="mt-1 space-y-1 text-xs">
            {events.map((e) => (
              <li key={`${e.occurred_at}-${e.to_decision}`}>
                <span className="num">{when(e.occurred_at)}</span> · {e.to_decision ? DECISION_LABEL[e.to_decision] : "berhenti"} · {e.reasons.join(" ")}
              </li>
            ))}
          </ol>
        </details>
      ) : null}
    </div>
  );
}

function Holdings({ rows, advice, onOpen }: { rows: PortfolioHolding[]; advice: Advice | null; onOpen: (asset: string) => void }) {
  return (
    <div className="overflow-x-auto">
      <table className="grid-table mt-2">
        <thead>
          <tr>
            <th>Aset</th>
            {advice ? <th>Keputusan</th> : null}
            <th className="r">Jumlah</th>
            <th className="r">Harga rata-rata</th>
            <th className="r">Harga terakhir</th>
            <th className="r">Nilai</th>
            <th className="r">Unrealized</th>
            <th className="r">Realized</th>
            <th className="r">Alokasi</th>
            <th />
          </tr>
        </thead>
        <tbody>
          {rows.map((h) => {
            const u = signed(h.unrealized_pnl);
            const r = signed(h.realized_pnl);
            return (
              <tr key={h.asset}>
                <td>
                  <button type="button" onClick={() => onOpen(h.asset)} className="font-medium hover:underline">
                    {h.asset}
                  </button>
                  {!h.tracked ? <span className="block text-xs text-faint">tidak dipantau</span> : null}
                </td>
                {advice ? (
                  <td>
                    {advice[h.asset] ? (
                      advice[h.asset].map((d) => (
                        <span key={d.ref_id} className="block" title={d.reasons.join(" ")}>
                          <span className={decisionTone(d.decision)}>{DECISION_LABEL[d.decision]}</span>
                          {d.details.mode ? <span className="text-xs text-muted"> {signalName(d.details.mode)}</span> : null}
                        </span>
                      ))
                    ) : (
                      <span className="text-faint">{h.tracked ? "belum ada" : "—"}</span>
                    )}
                  </td>
                ) : null}
                <td className="r num">{price(h.quantity)}</td>
                <td className="r num">{avgPrice(h.avg_cost)}</td>
                <td className="r num">
                  {price(h.price)}
                  {h.price_source === "stored" ? (
                    <span className="block text-xs text-brass" title="Binance tidak menjawab; candle terakhir yang tersimpan">
                      tersimpan {when(h.price_at)}
                    </span>
                  ) : null}
                </td>
                <td className="r num">{usdt(h.market_value)}</td>
                <td className={`r num ${u.tone}`}>
                  {u.text}
                  {h.unrealized_pct ? <span className="block text-xs">{pct(h.unrealized_pct)}</span> : null}
                </td>
                <td className={`r num ${r.tone}`}>{r.tone ? r.text : "—"}</td>
                <td className="r num text-muted">{h.allocation_pct ? `${Number(h.allocation_pct).toFixed(1)}%` : "—"}</td>
                <td className="r">
                  <button type="button" onClick={() => onOpen(h.asset)} className="hover:underline">
                    Detail
                  </button>
                </td>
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
            <span className="num">{when(a.at)}</span> ·{" "}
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
  if (rows.length === 0) return <p className="mt-3 text-muted">Belum ada transaksi.</p>;
  return (
    <div className="overflow-x-auto">
      <table className="grid-table mt-2">
        <thead>
          <tr>
            <th>Waktu</th>
            <th>Jenis</th>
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
                  <td className="num whitespace-nowrap">{when(t.executed_at)}</td>
                  <td className="whitespace-nowrap">
                    <span className={KIND_TONE[t.kind]}>{KIND_LABEL[t.kind]}</span> {t.kind === "BUY" || t.kind === "SELL" ? t.asset : ""}
                    {reversed ? <span className="block text-xs text-faint">dibatalkan</span> : null}
                    {t.follows ? <span className="block text-xs text-muted">ikut sinyal {signalName(t.follows)}</span> : null}
                  </td>
                  <td className="r num">{price(t.quantity)}</td>
                  <td className="r num">{t.price ? price(t.price) : "—"}</td>
                  <td className="r num">{t.total ? usdt(t.total) : usdt(t.quantity)}</td>
                  <td className="num text-muted">{feeText(t)}</td>
                  <td className="max-w-48 truncate text-muted" title={t.note ?? undefined}>
                    {t.note ?? ""}
                  </td>
                  <td className="r whitespace-nowrap">
                    <button type="button" onClick={() => setOpen(open === t.id ? null : t.id)} className="mr-4 text-muted hover:text-paper">
                      Riwayat
                    </button>
                    {!reversed ? (
                      <>
                        <button type="button" onClick={() => onEdit(t)} className="mr-4 hover:underline">
                          Edit
                        </button>
                        <button type="button" onClick={() => onReverse(t)} className="text-faint hover:text-down">
                          Batalkan
                        </button>
                      </>
                    ) : null}
                  </td>
                </tr>
                {open === t.id ? (
                  <tr>
                    <td colSpan={8} className="bg-panel">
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
  onEdit,
  onReverse,
  onAdd,
}: {
  asset: string;
  decisions: Decision[];
  onClose: () => void;
  onChanged: () => void;
  onEdit: (t: PortfolioTransaction) => void;
  onReverse: (t: PortfolioTransaction) => void;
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
    <section aria-labelledby="asset-heading" className="border border-rule-strong p-4 sm:p-5">
      <div className="flex flex-wrap items-baseline justify-between gap-3">
        <h2 id="asset-heading" className="heading">
          {asset}
          {h && !h.tracked ? <span className="ml-2 text-sm font-normal text-faint">tidak dipantau</span> : null}
        </h2>
        <div className="flex flex-wrap gap-3">
          <Button variant="quiet" onClick={onAdd}>
            Catat transaksi {asset}
          </Button>
          {h ? (
            <Button variant="quiet" onClick={toggle}>
              {h.tracked ? "Berhenti pantau" : "Pantau lagi"}
            </Button>
          ) : null}
          <Button variant="quiet" onClick={onClose}>
            Tutup
          </Button>
        </div>
      </div>
      {detail.error ? <ErrorNote message={detail.error} /> : null}
      {detail.loading && !detail.data ? <Loading label={`Memuat ${asset}`} /> : null}
      {h && detail.data ? (
        <>
          <dl className="mt-4 grid grid-cols-2 gap-x-8 gap-y-4 sm:grid-cols-4">
            {(
              [
                ["Jumlah", price(h.quantity)],
                ["Harga rata-rata", avgPrice(h.avg_cost)],
                ["Modal tertanam", `${usdt(h.cost)} USDT`],
                ["Nilai sekarang", h.market_value ? `${usdt(h.market_value)} USDT` : "—"],
                ["Unrealized P/L", `${signed(h.unrealized_pnl).text}${h.unrealized_pct ? ` (${pct(h.unrealized_pct)})` : ""}`, signed(h.unrealized_pnl).tone],
                ["Realized P/L", signed(h.realized_pnl).text, signed(h.realized_pnl).tone],
                ["Total fee", `${usdt(h.fees_usdt)} USDT`],
                ["Dipegang sejak", day(h.first_at)],
              ] as [string, string, string?][]
            ).map(([k, v, tone]) => (
              <div key={k}>
                <dt className="text-muted">{k}</dt>
                <dd className={`num mt-0.5 ${tone ?? ""}`}>{v}</dd>
              </div>
            ))}
          </dl>
          {decisions.map((d) => (
            <CoinDecision key={d.ref_id} d={d} alone={decisions.length === 1} />
          ))}
          <div className="mt-5 grid gap-4 sm:grid-cols-[2fr_1fr_auto] sm:items-start">
            <label className="block">
              <span className="block text-muted">Alasan memegang (opsional)</span>
              <input
                value={note ?? h.note ?? ""}
                onChange={(e) => setNote(e.target.value)}
                maxLength={1000}
                className="mt-1 w-full rounded-sm border border-rule-strong bg-panel px-2.5 py-1.5 text-paper"
              />
            </label>
            <Field
              label="Harga invalidasi (opsional)"
              suffix="USDT"
              inputMode="decimal"
              value={invalidation ?? h.invalidation_price ?? ""}
              onChange={(e) => setInvalidation(e.target.value)}
              hint="Kalau diisi, dipakai mesin sebagai batas JUAL SEMUA menggantikan garis otomatis"
            />
            <div className="sm:pt-6">
              <Button variant="quiet" onClick={saveNotes}>
                Simpan
              </Button>
            </div>
          </div>
          {message ? (
            <div className="mt-3">
              <Message tone={message.tone}>{message.text}</Message>
            </div>
          ) : null}
          <h3 className="mt-6 text-muted">Transaksi yang mengubah {asset}</h3>
          <Transactions rows={detail.data.transactions} onEdit={onEdit} onReverse={onReverse} />
        </>
      ) : null}
    </section>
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
  const advice: Advice | null = decisions.data?.enabled
    ? byCoin(decisions.data.decisions)
    : null;
  const [opened, setForm] = useState<{ editing: PortfolioTransaction | null; asset?: string; signal?: number } | null>(null);
  // "?catat=12" comes from a signal's card: a purchase that follows that signal
  const wanted = /^\d+$/.test(params.get("catat") ?? "") ? Number(params.get("catat")) : null;
  const linkable = useApi<Linkable[]>(wanted !== null ? "decisions/linkable?market=spot" : null);
  const signal = linkable.data?.find((s) => s.id === wanted);
  const form = opened ?? (signal ? { editing: null, asset: signal.symbol.replace(/USDT$/, ""), signal: signal.id } : null);
  const [notice, setNotice] = useState<{ tone: "ok" | "error"; text: string } | null>(null);
  const [panelKey, setPanelKey] = useState(0);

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
  const edit = (t: PortfolioTransaction) => {
    setForm({ editing: t });
    window.scrollTo({ top: 0, behavior: "smooth" });
  };
  const known = [...new Set([...(overview.data?.holdings ?? []), ...(overview.data?.closed ?? [])].map((h) => h.asset))].sort();
  const o = overview.data;

  return (
    <div className="space-y-10">
      <PageHeader title="Portfolio Spot">
        {!form ? <Button onClick={() => setForm({ editing: null })}>Catat transaksi</Button> : null}
      </PageHeader>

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
          onEdit={edit}
          onReverse={(t) => void reverse(t)}
          onAdd={() => {
            setForm({ editing: null, asset: selected });
            window.scrollTo({ top: 0, behavior: "smooth" });
          }}
        />
      ) : null}

      <section aria-labelledby="holdings-heading">
        <h2 id="holdings-heading" className="heading border-b border-rule pb-2">
          Aset yang dipegang
        </h2>
        {o && o.holdings.length === 0 ? (
          <p className="mt-3 text-muted">
            Belum ada aset. Catat BUY pertama, dan deposit USDT kalau mau saldo USDT-nya ikut benar.
          </p>
        ) : o ? (
          <Holdings rows={o.holdings} advice={advice} onOpen={openAsset} />
        ) : null}
        {o?.holdings.length && advice ? (
          <p className="mt-2 text-xs text-faint">
            Keputusan dicek tiap 15 menit. Yang ikut sinyal memakai aturan jual sinyal itu, sisanya garis stop umum. Itu saran, bukan perintah jual otomatis.
          </p>
        ) : null}
        {o && o.usdt_allocation_pct ? (
          <p className="mt-2 text-xs text-faint">USDT: {Number(o.usdt_allocation_pct).toFixed(1)}% dari total nilai.</p>
        ) : null}
      </section>

      {o && o.closed.length ? (
        <section aria-labelledby="closed-heading">
          <h2 id="closed-heading" className="heading border-b border-rule pb-2">
            Sudah dijual semua
          </h2>
          <div className="overflow-x-auto">
            <table className="grid-table mt-2">
              <thead>
                <tr>
                  <th>Aset</th>
                  <th className="r">Realized P/L</th>
                  <th className="r">Total fee</th>
                  <th>Terakhir</th>
                </tr>
              </thead>
              <tbody>
                {o.closed.map((h) => {
                  const r = signed(h.realized_pnl, " USDT");
                  return (
                    <tr key={h.asset}>
                      <td>
                        <button type="button" onClick={() => openAsset(h.asset)} className="hover:underline">
                          {h.asset}
                        </button>
                      </td>
                      <td className={`r num ${r.tone}`}>{r.text}</td>
                      <td className="r num text-muted">{usdt(h.fees_usdt)}</td>
                      <td className="num text-muted">{day(h.last_at)}</td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        </section>
      ) : null}

      <section aria-labelledby="tx-heading">
        <h2 id="tx-heading" className="heading border-b border-rule pb-2">
          Riwayat transaksi
        </h2>
        {txs.error ? <ErrorNote message={txs.error} /> : null}
        {txs.data ? <Transactions rows={txs.data.transactions} onEdit={edit} onReverse={(t) => void reverse(t)} /> : null}
        <p className="mt-3 text-xs text-faint">
          Sinyal tidak pernah mengubah portfolio; hanya transaksi yang kamu catat di sini. Transaksi tidak dihapus: yang salah bisa diedit atau
          dibatalkan, dan semuanya tercatat di riwayat.
        </p>
      </section>
    </div>
  );
}
