"use client";

import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { useState } from "react";

import { Button, Field, isDecimal, Message } from "@/components/Form";
import { PageHeader } from "@/components/PageHeader";
import { ErrorNote, Loading } from "@/components/States";
import { choices, firstStop, signalLine, signalName } from "@/lib/follow";
import { price, usdt, when } from "@/lib/format";
import { apiSend } from "@/lib/send";
import type { Asset, JournalEntry, JournalList, JournalStats, Linkable, Market, Side } from "@/lib/types";
import { useApi } from "@/lib/useApi";

/** datetime-local value (browser local time) for "now". */
function localNow(): string {
  const d = new Date();
  d.setSeconds(0, 0);
  return new Date(d.getTime() - d.getTimezoneOffset() * 60_000).toISOString().slice(0, 16);
}

/** datetime-local value → ISO string with the browser's offset applied. */
function toIso(local: string): string {
  return new Date(local).toISOString();
}

function signed(v: string | null, suffix = ""): { text: string; tone: string } {
  if (v === null) return { text: "—", tone: "text-muted" };
  const n = Number(v);
  return { text: `${n > 0 ? "+" : ""}${usdt(v)}${suffix}`, tone: n > 0 ? "text-up" : n < 0 ? "text-down" : "" };
}

/** "· short 3x" for futures trades, nothing for Spot. */
function Kind({ e }: { e: JournalEntry }) {
  if (e.market !== "futures") return null;
  return (
    <span className={e.side === "short" ? "text-down" : "text-up"}>
      {" "}
      · {e.side}
      {e.leverage ? ` ${e.leverage}x` : ""}
    </span>
  );
}

function Stats({ s }: { s: JournalStats }) {
  const net = signed(s.net_pnl, " USDT");
  const items: [string, string, string?][] = [
    ["Trade ditutup", String(s.closed_trades)],
    ["Win rate", s.win_rate_pct ? `${s.win_rate_pct}%` : "—"],
    ["Profit/rugi bersih", net.text, net.tone],
    ["Rata-rata R", s.average_r ?? "—"],
    ["Rata-rata per trade", s.expectancy ? `${usdt(s.expectancy)} USDT` : "—"],
    ["Profit factor", s.profit_factor ?? (s.closed_trades ? "belum ada rugi" : "—")],
    ["Kalah beruntun", `${s.current_loss_streak} (terpanjang ${s.longest_loss_streak})`],
    ["Rata-rata lama tahan", s.average_holding_hours ? `${s.average_holding_hours} jam` : "—"],
  ];
  return (
    <dl className="grid grid-cols-2 gap-x-8 gap-y-4 border-b border-rule pb-6 sm:grid-cols-4">
      {items.map(([k, v, tone]) => (
        <div key={k}>
          <dt className="text-muted">{k}</dt>
          <dd className={`num mt-0.5 text-md ${tone ?? ""}`}>{v}</dd>
        </div>
      ))}
    </dl>
  );
}

interface Draft {
  symbol: string;
  market: Market;
  side: Side;
  leverage: string;
  entry_time: string;
  entry_price: string;
  quantity: string;
  stop_loss: string;
  take_profit: string;
  fees: string;
  setup: string;
  notes: string;
  closed: boolean;
  exit_time: string;
  exit_price: string;
  signal: string; // id of the signal it follows, or ""
}

function AddTrade({ assets, signals, isPaper, onDone }: { assets: Asset[]; signals: Linkable[]; isPaper: boolean; onDone: () => void }) {
  const params = useSearchParams();
  const from = signals.find((s) => String(s.id) === params.get("sinyal"));
  const [draft, setDraft] = useState<Draft>(() => ({
    signal: from ? String(from.id) : "",
    symbol: from?.symbol ?? params.get("symbol") ?? assets[0]?.symbol ?? "",
    market: from || params.get("market") === "futures" ? "futures" : "spot",
    side: (from?.side ?? params.get("side")) === "short" ? "short" : "long",
    leverage: from ? "1" : (params.get("leverage") ?? ""),
    entry_time: localNow(),
    entry_price: params.get("entry") ?? "",
    quantity: params.get("qty") ?? "",
    stop_loss: (from ? firstStop(from) : params.get("stop")) ?? "",
    take_profit: params.get("tp") ?? "",
    fees: "0",
    setup: params.get("setup") ?? "",
    notes: "",
    closed: false,
    exit_time: localNow(),
    exit_price: "",
  }));
  const [error, setError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const offered = isPaper || draft.market !== "futures" ? [] : choices(signals, { symbol: draft.symbol, side: draft.side });
  const link = offered.find((s) => String(s.id) === draft.signal)?.id ?? null;
  const signalId = /^\d+$/.test(params.get("signal") ?? "") ? Number(params.get("signal")) : null;
  const set = (k: keyof Draft) => (e: React.ChangeEvent<HTMLInputElement | HTMLTextAreaElement | HTMLSelectElement>) =>
    setDraft((d) => ({ ...d, [k]: e.target.type === "checkbox" ? (e.target as HTMLInputElement).checked : e.target.value }));

  const save = async () => {
    setError(null);
    const required: [string, string][] = [["Harga entry", draft.entry_price], ["Jumlah", draft.quantity], ["Fee", draft.fees]];
    const optional: [string, string][] = [["Stop loss", draft.stop_loss], ["Take profit", draft.take_profit]];
    if (draft.market === "futures" && draft.leverage.trim() && !/^\d{1,3}$/.test(draft.leverage.trim())) {
      setError("Leverage: isi bilangan bulat, misalnya 3.");
      return;
    }
    if (draft.closed) required.push(["Harga exit", draft.exit_price]);
    const bad = required.find(([, v]) => !isDecimal(v)) ?? optional.find(([, v]) => v.trim() && !isDecimal(v));
    if (bad) {
      setError(`${bad[0]}: isi dengan angka.`);
      return;
    }
    setSaving(true);
    try {
      await apiSend("POST", "journal", {
        symbol: draft.symbol,
        is_paper: isPaper,
        signal_id: signalId,
        mode_trade_id: link,
        market: draft.market,
        side: draft.market === "futures" ? draft.side : "long",
        leverage: draft.market === "futures" && draft.leverage.trim() ? Number(draft.leverage) : null,
        entry_time: toIso(draft.entry_time),
        entry_price: draft.entry_price.trim(),
        quantity: draft.quantity.trim(),
        stop_loss: draft.stop_loss.trim() || null,
        take_profit: draft.take_profit.trim() || null,
        fees: draft.fees.trim(),
        setup: draft.setup.trim() || null,
        notes: draft.notes.trim() || null,
        exit_time: draft.closed ? toIso(draft.exit_time) : null,
        exit_price: draft.closed ? draft.exit_price.trim() : null,
      });
      onDone();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Gagal menyimpan trade.");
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
      <h2 className="heading pb-4">Catat trade{isPaper ? " paper" : ""}</h2>
      <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
        <label className="block">
          <span className="block text-muted">Koin</span>
          <select value={draft.symbol} onChange={set("symbol")}
            className="mt-1 w-full rounded-sm border border-rule-strong bg-panel px-2 py-1.5 text-paper">
            {!assets.some((a) => a.symbol === draft.symbol) && draft.symbol ? <option>{draft.symbol}</option> : null}
            {assets.map((a) => (
              <option key={a.symbol} value={a.symbol}>{a.symbol}</option>
            ))}
          </select>
        </label>
        <label className="block">
          <span className="block text-muted">Market</span>
          <select value={draft.market} onChange={set("market")}
            className="mt-1 w-full rounded-sm border border-rule-strong bg-panel px-2 py-1.5 text-paper">
            <option value="spot">Spot</option>
            <option value="futures">Futures (USDT-M)</option>
          </select>
        </label>
        {draft.market === "futures" ? (
          <>
            <label className="block">
              <span className="block text-muted">Arah</span>
              <select value={draft.side} onChange={set("side")}
                className="mt-1 w-full rounded-sm border border-rule-strong bg-panel px-2 py-1.5 text-paper">
                <option value="long">Long</option>
                <option value="short">Short</option>
              </select>
            </label>
            <Field label="Leverage" suffix="x" inputMode="numeric" value={draft.leverage} onChange={set("leverage")} />
          </>
        ) : null}
        <Field label="Waktu entry (jam lokal)" type="datetime-local" value={draft.entry_time} onChange={set("entry_time")} />
        <Field label="Harga entry" inputMode="decimal" value={draft.entry_price} onChange={set("entry_price")} />
        <Field label="Jumlah" inputMode="decimal" value={draft.quantity} onChange={set("quantity")} />
        <Field label="Stop loss" inputMode="decimal" value={draft.stop_loss} onChange={set("stop_loss")}
          hint={draft.market === "futures" && draft.side === "short" ? "Di atas entry untuk short" : "Perlu untuk mengukur trade dalam R"} />
        <Field label="Take profit" inputMode="decimal" value={draft.take_profit} onChange={set("take_profit")}
          hint={link !== null ? "Kosongkan kalau ikut sinyal: TP1 cuma menutup sebagian" : undefined} />
        <Field label="Fee dibayar" suffix="USDT" inputMode="decimal" value={draft.fees} onChange={set("fees")} />
        <Field label="Setup" placeholder="mis. breakout 4H retest" maxLength={80} value={draft.setup} onChange={set("setup")} />
        {offered.length ? (
          <label className="block sm:col-span-2 lg:col-span-4">
            <span className="block text-muted">Ikut sinyal?</span>
            <select value={link === null ? "" : String(link)} onChange={set("signal")}
              className="mt-1 w-full rounded-sm border border-rule-strong bg-panel px-2 py-1.5 text-paper">
              <option value="">Bukan dari sinyal</option>
              {offered.map((s) => (
                <option key={s.id} value={s.id}>{signalLine(s)}</option>
              ))}
            </select>
            <span className="mt-1 block text-xs text-faint">
              Kalau dipilih, saran TUTUP-nya ikut aturan sinyal itu, dihitung dari harga dan waktu entry-mu. Stop dan target yang kamu isi di atas tetap dihitung juga.
            </span>
          </label>
        ) : null}
        <label className="block sm:col-span-2 lg:col-span-4">
          <span className="block text-muted">Catatan</span>
          <textarea value={draft.notes} onChange={set("notes")} rows={2} maxLength={4000}
            className="mt-1 w-full rounded-sm border border-rule-strong bg-panel px-2.5 py-1.5 text-paper" />
        </label>
        <label className="flex items-center gap-2 sm:col-span-2 lg:col-span-4">
          <input type="checkbox" checked={draft.closed} onChange={set("closed")} className="accent-[var(--color-paper)]" />
          <span>Trade ini sudah ditutup</span>
        </label>
        {draft.closed ? (
          <>
            <Field label="Waktu exit" type="datetime-local" value={draft.exit_time} onChange={set("exit_time")} />
            <Field label="Harga exit" inputMode="decimal" value={draft.exit_price} onChange={set("exit_price")} />
          </>
        ) : null}
      </div>
      <div className="mt-5 flex flex-wrap items-center gap-4">
        <Button type="submit" disabled={saving}>{saving ? "Menyimpan…" : "Simpan trade"}</Button>
        <Button variant="quiet" onClick={onDone}>Batal</Button>
        {error ? <Message tone="error">{error}</Message> : null}
      </div>
    </form>
  );
}

function CloseRow({ entry, onDone }: { entry: JournalEntry; onDone: () => void }) {
  const [exitTime, setExitTime] = useState(localNow);
  const [exitPrice, setExitPrice] = useState("");
  const [fees, setFees] = useState(entry.fees.replace(/\.?0+$/, "") || "0");
  const [funding, setFunding] = useState("0");
  const [error, setError] = useState<string | null>(null);
  const futures = entry.market === "futures";
  const close = async () => {
    if (!isDecimal(exitPrice) || !isDecimal(fees) || (futures && !/^-?\d+([.,]\d+)?$/.test(funding.trim()))) {
      setError("Isi harga exit, total fee dan funding dengan angka.");
      return;
    }
    try {
      await apiSend("PATCH", `journal/${entry.id}`, {
        exit_time: toIso(exitTime),
        exit_price: exitPrice.trim(),
        fees: fees.trim(),
        ...(futures ? { funding: funding.trim().replace(",", ".") } : {}),
      });
      onDone();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Gagal menutup trade.");
    }
  };
  return (
    <tr>
      <td colSpan={9} className="bg-panel">
        <div className="flex flex-wrap items-end gap-4 py-2">
          <Field label="Waktu exit" type="datetime-local" value={exitTime} onChange={(e) => setExitTime(e.target.value)} />
          <Field label="Harga exit" inputMode="decimal" value={exitPrice} onChange={(e) => setExitPrice(e.target.value)} />
          <Field label="Total fee" suffix="USDT" inputMode="decimal" value={fees} onChange={(e) => setFees(e.target.value)} />
          {futures ? (
            <Field label="Funding dibayar" suffix="USDT" inputMode="decimal" value={funding}
              onChange={(e) => setFunding(e.target.value)} hint="Minus kalau kamu yang menerima" />
          ) : null}
          <Button onClick={close}>Tutup trade</Button>
          <Button variant="quiet" onClick={onDone}>Batal</Button>
          {error ? <Message tone="error">{error}</Message> : null}
        </div>
      </td>
    </tr>
  );
}

export function JournalView() {
  const params = useSearchParams();
  const router = useRouter();
  const pathname = usePathname();
  const [isPaper, setIsPaper] = useState(params.get("paper") === "1");
  const [adding, setAdding] = useState(params.has("entry") || params.has("sinyal"));
  const [closing, setClosing] = useState<number | null>(null);
  const journal = useApi<JournalList>(`journal?is_paper=${isPaper}`);
  const assets = useApi<Asset[]>("market/assets?universe_only=true");
  const linkable = useApi<Linkable[]>(adding ? "decisions/linkable?market=futures" : null);

  const remove = async (e: JournalEntry) => {
    if (!window.confirm(`Hapus trade ${e.symbol} dari ${when(e.entry_time)}? Tidak bisa dibatalkan.`)) return;
    try {
      await apiSend("DELETE", `journal/${e.id}`);
      journal.reload();
    } catch (err) {
      window.alert(err instanceof Error ? err.message : "Gagal menghapus trade.");
    }
  };

  const open = journal.data?.entries.filter((e) => e.status === "open") ?? [];
  const closed = journal.data?.entries.filter((e) => e.status === "closed") ?? [];

  return (
    <div className="space-y-10">
      <PageHeader title="Jurnal">
        <div role="radiogroup" aria-label="Jenis jurnal" className="flex border border-rule-strong">
          {[false, true].map((p) => (
            <button key={String(p)} type="button" role="radio" aria-checked={isPaper === p} onClick={() => setIsPaper(p)}
              className={`px-3 py-1.5 ${isPaper === p ? "bg-paper text-ground" : "text-muted hover:text-paper"}`}>
              {p ? "Paper" : "Live"}
            </button>
          ))}
        </div>
        {!adding ? <Button onClick={() => setAdding(true)}>Catat trade</Button> : null}
      </PageHeader>

      {journal.error ? <ErrorNote message={journal.error} /> : null}
      {adding && assets.data && (linkable.data || linkable.error) ? (
        <AddTrade
          assets={assets.data}
          signals={linkable.data ?? []}
          isPaper={isPaper}
          onDone={() => {
            setAdding(false);
            journal.reload();
            if (params.size) router.replace(pathname, { scroll: false }); // drop the calculator's prefill
          }}
        />
      ) : null}
      {journal.loading && !journal.data ? <Loading label="Memuat trade" /> : null}
      {journal.data ? <Stats s={journal.data.stats} /> : null}

      <section aria-labelledby="open-heading">
        <h2 id="open-heading" className="heading border-b border-rule pb-2">Terbuka</h2>
        {open.length === 0 ? (
          <p className="mt-3 text-muted">Tidak ada trade{isPaper ? " paper" : ""} yang terbuka.</p>
        ) : (
          <div className="overflow-x-auto">
            <table className="grid-table mt-2">
              <thead>
                <tr>
                  <th>Koin</th><th>Dibuka</th><th className="r">Entry</th><th className="r">Jumlah</th>
                  <th className="r">Nilai</th><th className="r">Stop</th><th className="r">Risiko</th><th>Setup</th><th />
                </tr>
              </thead>
              <tbody>
                {open.map((e) => (
                  <FragmentRows key={e.id} entry={e} closing={closing === e.id}
                    onClose={() => setClosing(e.id)} onDone={() => { setClosing(null); journal.reload(); }}
                    onDelete={() => remove(e)} />
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>

      <section aria-labelledby="closed-heading">
        <h2 id="closed-heading" className="heading border-b border-rule pb-2">Ditutup</h2>
        {closed.length === 0 ? (
          <p className="mt-3 text-muted">Belum ada trade yang ditutup. Hasil, win rate dan R muncul setelah kamu menutup satu.</p>
        ) : (
          <div className="overflow-x-auto">
            <table className="grid-table mt-2">
              <thead>
                <tr>
                  <th>Koin</th><th>Ditutup</th><th className="r">Entry</th><th className="r">Exit</th>
                  <th className="r">Jumlah</th><th className="r">Profit/rugi</th><th className="r">R</th><th className="r">Lama</th><th>Setup</th><th />
                </tr>
              </thead>
              <tbody>
                {closed.map((e) => {
                  const pnl = signed(e.realized_pnl);
                  return (
                    <tr key={e.id}>
                      <td>{e.symbol}<Kind e={e} /></td>
                      <td className="num">{when(e.exit_time)}</td>
                      <td className="r num">{price(e.entry_price)}</td>
                      <td className="r num">{price(e.exit_price)}</td>
                      <td className="r num">{price(e.quantity)}</td>
                      <td className={`r num ${pnl.tone}`}>{pnl.text}</td>
                      <td className={`r num ${signed(e.r_multiple).tone}`}>{e.r_multiple ?? "—"}</td>
                      <td className="r num text-muted">{e.holding_hours ? `${e.holding_hours} jam` : "—"}</td>
                      <td className="max-w-48 truncate text-muted" title={e.notes ?? undefined}>
          {e.setup ?? ""}
          {e.follows ? <span className="block text-xs">ikut sinyal {signalName(e.follows)}</span> : null}
        </td>
                      <td className="r">
                        <button type="button" onClick={() => remove(e)} className="text-faint hover:text-down">Hapus</button>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </section>
    </div>
  );
}

function FragmentRows({ entry: e, closing, onClose, onDone, onDelete }: {
  entry: JournalEntry; closing: boolean; onClose: () => void; onDone: () => void; onDelete: () => void;
}) {
  return (
    <>
      <tr>
        <td>{e.symbol}<Kind e={e} /></td>
        <td className="num">{when(e.entry_time)}</td>
        <td className="r num">{price(e.entry_price)}</td>
        <td className="r num">{price(e.quantity)}</td>
        <td className="r num">
          {usdt(e.notional)}
          {e.margin ? <span className="block text-xs text-faint">margin {usdt(e.margin)}</span> : null}
        </td>
        <td className={`r num ${e.stop_loss ? "" : "text-brass"}`}>{e.stop_loss ? price(e.stop_loss) : "tidak ada"}</td>
        <td className="r num text-muted">{e.initial_risk ? usdt(e.initial_risk) : "—"}</td>
        <td className="max-w-48 truncate text-muted" title={e.notes ?? undefined}>
          {e.setup ?? ""}
          {e.follows ? <span className="block text-xs">ikut sinyal {signalName(e.follows)}</span> : null}
        </td>
        <td className="r whitespace-nowrap">
          <button type="button" onClick={onClose} className="mr-4 hover:underline">Tutup</button>
          <button type="button" onClick={onDelete} className="text-faint hover:text-down">Hapus</button>
        </td>
      </tr>
      {closing ? <CloseRow entry={e} onDone={onDone} /> : null}
    </>
  );
}
