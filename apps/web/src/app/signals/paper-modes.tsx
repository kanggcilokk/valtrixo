"use client";

import Link from "next/link";
import { useState } from "react";

import { Explain } from "@/components/Explain";
import { Empty, ErrorNote } from "@/components/States";
import { when } from "@/lib/format";
import { EXIT_WORDS, MODE_NAMES, between, cadence, days, paperMarket, percent0, waitingNote } from "@/lib/paper";
import type { PaperMode, PaperResponse, PaperTrade } from "@/lib/types";
import { useApi } from "@/lib/useApi";

const px = (v: number | null | undefined) => (v == null ? "—" : v.toLocaleString("en-US", { maximumSignificantDigits: 6 }));
const tone = (v: number | null | undefined) => (v == null || Math.abs(v) < 0.05 ? "" : v > 0 ? "text-up" : "text-down");
const pct1 = (v: number | null | undefined) => (v == null ? "—" : `${v > 0 ? "+" : ""}${v.toFixed(1)}%`);
const from = (v: number | null, base: number) => (v == null ? "" : pct1((v / base - 1) * 100));

function Fact({ name, children }: { name: string; children: React.ReactNode }) {
  return (
    <div>
      <dt className="text-muted">{name}</dt>
      <dd className="text-md">{children}</dd>
    </div>
  );
}

function Running({ t, term }: { t: PaperTrade; term: PaperMode["term"] }) {
  const base = t.entry_price ?? t.price;
  const waiting = t.state === "waiting";
  const p = t.potential;
  return (
    <article className={`border-l-2 pl-4 ${waiting ? "border-brass" : t.hits.length ? "border-up" : "border-paper"}`}>
      <div className="flex flex-wrap items-baseline justify-between gap-x-4 gap-y-1">
        <h3 className="heading">
          {t.symbol.replace(/USDT$/, "")}
          <span className="text-faint">/USDT</span> <span className={t.side === "short" ? "text-down" : "text-up"}>{t.market === "futures" ? t.side.toUpperCase() : "BUY"}</span>
          <span className="text-muted">
            {" "}
            · {t.market === "futures" ? "Futures 1x" : "Spot"} · {term === "days" ? "jangka pendek" : "jangka panjang"}
          </span>
        </h3>
        <span className={waiting ? "text-brass" : ""}>{waitingNote(t, term)}</span>
      </div>
      <dl className="num mt-3 grid grid-cols-2 gap-x-8 gap-y-3 sm:grid-cols-4">
        <Fact name={waiting ? "Harga saat sinyal" : "Entry"}>{px(base)}</Fact>
        <Fact name={t.hits.includes("tp1") ? "Stop loss (sudah digeser)" : "Stop loss"}>
          <span className="text-down">{px(t.stop)}</span> <span className="text-sm text-muted">{from(t.stop, base)}</span>
        </Fact>
        {t.targets.map((x, i) => (
          <Fact key={x} name={`TP${i + 1}${t.hits.includes(`tp${i + 1}`) ? " · tercapai" : ""}`}>
            <span className="text-up">{px(x)}</span> <span className="text-sm text-muted">{from(x, base)}</span>
          </Fact>
        ))}
        {waiting ? null : (
          <Fact name="Hasil sejauh ini">
            <span className={tone(t.result_pct)}>{pct1(t.result_pct)}</span>
          </Fact>
        )}
        <Fact name="Ditutup">{term === "weeks" ? "saat trend patah" : t.state === "open" ? `paling lambat ${when(t.until)}` : "maksimal 7 hari"}</Fact>
        <Fact name="Ukuran">{t.share_pct.toFixed(0)}% modal PAPER</Fact>
      </dl>
      {p ? (
        <p className="num mt-3 max-w-prose text-muted">
          Biasanya kalau berhasil <span className="text-paper">{between(p.up_pct[0], p.up_pct[1])}</span> dalam {days(p.up_days)}, kalau gagal{" "}
          <span className="text-paper">{between(p.down_pct[1], p.down_pct[0])}</span> dalam {days(p.down_days)}. Di histori, {(p.win * 100).toFixed(0)} dari 100 trade
          seperti ini untung.
        </p>
      ) : null}
      <p className="mt-3">
        {t.followed ? <span className="text-muted">Kamu punya posisi yang ikut sinyal ini, sarannya ada di Ringkasan. </span> : null}
        <Link
          href={t.market === "futures" ? `/journal?sinyal=${t.id}` : `/portfolio?catat=${t.id}`}
          className="underline decoration-faint underline-offset-4 hover:decoration-paper"
        >
          {t.followed ? (t.market === "futures" ? "Catat posisi lagi" : "Catat pembelian lagi") : t.market === "futures" ? "Sudah buka posisi ini? Catat di Jurnal" : "Sudah beli karena sinyal ini? Catat di Portfolio"}
        </Link>
      </p>
      <Explain subject={`signal:${t.id}`} label="Jelaskan sinyal ini pakai AI" />
    </article>
  );
}

/** PAPER so far, with what the history test said next to it: the comparison this test is for. */
function Results({ modes }: { modes: PaperMode[] }) {
  return (
    <div className="overflow-x-auto">
      <table className="grid-table">
        <thead>
          <tr>
            <th>Mode</th>
            <th className="r">Trade selesai</th>
            <th className="r">Yang untung</th>
            <th className="r">Rata-rata per trade</th>
            <th className="r">Hasil akun</th>
            <th className="r">Penurunan terdalam</th>
          </tr>
        </thead>
        <tbody className="num">
          {modes.map((m) => {
            const { results: r, expected: e } = m;
            const said = (v: string | null) => <span className="block text-xs text-muted">{v ? `histori ${v}` : " "}</span>;
            return (
              <tr key={m.mode} className="align-top">
                <td>
                  {MODE_NAMES[m.mode] ?? m.mode}
                  <span className="block text-xs text-muted">
                    {m.active ? cadence(m) : m.passed ? "versi lama, tidak membuka trade baru" : "belum lolos uji histori"}
                    {m.active ? (m.started_at ? `, sejak ${when(m.started_at)}` : ", belum mulai") : null}
                  </span>
                </td>
                <td className="r">{r.closed}</td>
                <td className="r">
                  {r.win_rate == null ? "—" : `${(r.win_rate * 100).toFixed(0)}%`}
                  {said(e?.win_rate != null ? `${(e.win_rate * 100).toFixed(0)}%` : null)}
                </td>
                <td className={`r ${tone(r.average_pct)}`}>
                  {pct1(r.average_pct)}
                  {said(e?.average_pct != null ? pct1(e.average_pct) : null)}
                </td>
                <td className={`r ${tone(r.return_pct)}`}>
                  {pct1(r.return_pct)}
                  {said(e?.yearly_pct != null ? `${percent0(e.yearly_pct)} per tahun` : null)}
                </td>
                <td className="r">
                  {r.max_drawdown_pct > 0.05 ? `-${r.max_drawdown_pct.toFixed(1)}%` : "0%"}
                  {said(e?.max_drawdown_pct != null ? `-${e.max_drawdown_pct.toFixed(0)}%` : null)}
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

function Finished({ modes }: { modes: PaperMode[] }) {
  const [open, setOpen] = useState(false);
  const rows = modes
    .flatMap((m) => m.finished.map((t) => ({ t, m })))
    .sort((a, b) => (b.t.exit_at ?? b.t.signal_at).localeCompare(a.t.exit_at ?? a.t.signal_at));
  if (!rows.length) return null;
  return (
    <div className="space-y-3">
      <button
        type="button"
        aria-expanded={open}
        onClick={() => setOpen((x) => !x)}
        className="text-muted underline decoration-faint underline-offset-4 hover:text-paper"
      >
        {open ? "Sembunyikan trade yang selesai" : `Lihat ${rows.length} trade terakhir yang selesai`}
      </button>
      {open ? (
        <div className="max-h-[28rem] overflow-auto">
          <table className="grid-table">
            <thead>
              <tr>
                <th>Sinyal</th>
                <th>Pair</th>
                <th>Mode</th>
                <th>Berakhir</th>
                <th className="r">Entry</th>
                <th className="r">Keluar</th>
                <th className="r">Hasil</th>
              </tr>
            </thead>
            <tbody className="num">
              {rows.map(({ t, m }) => (
                <tr key={t.id}>
                  <td>{when(t.signal_at)}</td>
                  <td>{t.symbol.replace(/USDT$/, "")}</td>
                  <td className="text-muted">{MODE_NAMES[m.mode] ?? m.mode}</td>
                  <td>{t.state === "missed" ? "Batal sebelum entry" : (EXIT_WORDS[t.exit_reason ?? ""] ?? "Target tercapai")}</td>
                  <td className="r">{px(t.entry_price)}</td>
                  <td className="r">{px(t.exit_price)}</td>
                  <td className={`r ${tone(t.result_pct)}`}>{pct1(t.state === "missed" ? null : t.result_pct)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : null}
    </div>
  );
}

/** The modes that passed their history test, tried on live prices without money. */
export function PaperModes() {
  const res = useApi<PaperResponse>("decisions/paper", 30_000);
  const d = res.data;
  if (res.error) return <ErrorNote message={res.error} />;
  if (!d?.enabled) return null;
  const running = d.modes.flatMap((m) => m.running.map((t) => ({ t, m })));
  const market = paperMarket(d.modes);
  const notes = [...new Set(d.modes.map((m) => m.note).filter(Boolean))];
  return (
    <section aria-labelledby="paper-heading" className="space-y-5">
      <h2 id="paper-heading" className="heading border-b border-rule pb-2">
        Uji coba mode <span className="ml-1 border border-brass px-1.5 py-0.5 text-xs font-medium text-brass">PAPER</span>
      </h2>
      <div className="max-w-4xl space-y-1">
        <p>
          {market.text} <span className="text-muted">{market.then}</span>
        </p>
        {notes.map((n) => (
          <p key={n} className="text-xs text-brass">
            {n}
          </p>
        ))}
      </div>
      {running.length ? (
        <div className="space-y-8">
          {running.map(({ t, m }) => (
            <Running key={t.id} t={t} term={m.term} />
          ))}
        </div>
      ) : (
        <Empty>Belum ada trade PAPER yang jalan. Kalau tidak ada setup, tidak ada sinyal.</Empty>
      )}
      <Results modes={d.modes} />
      <Finished modes={d.modes} />
      <p className="max-w-4xl text-xs text-faint">
        Tidak ada yang dibeli atau dijual. Trade-nya diikuti dengan aturan dan biaya yang sama dengan uji histori, supaya hasilnya bisa dibandingkan. Jangan pakai uang
        asli sebelum hasil PAPER mirip dengan historinya.
      </p>
    </section>
  );
}
