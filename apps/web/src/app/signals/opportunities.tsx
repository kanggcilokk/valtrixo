"use client";

import { Fragment, useState, type ReactNode } from "react";

import { PageHeader } from "@/components/PageHeader";
import { Empty, ErrorNote, Loading } from "@/components/States";
import { Chip, Figure, Figures, gainTone, Mark, More, Notice, Panel, Segments, type Tone } from "@/components/ui";
import { ago, day, secondsSince, when } from "@/lib/format";
import {
  answer,
  CATEGORY_WORD,
  conditionWords,
  DIMENSIONS,
  FILTER_WORD,
  flow,
  grouped,
  missing,
  profitFactor,
  stageWord,
  stateWord,
  throughWord,
} from "@/lib/opportunities";
import { regimeWord, signedR } from "@/lib/regimes";
import type {
  FilterVerdict,
  Opportunity,
  OpportunityDetail,
  OpportunityDimension,
  OpportunityEvaluation,
  OpportunityFilter,
  OpportunityPage,
  OpportunityResults,
} from "@/lib/types";
import { useApi, useNow } from "@/lib/useApi";

type Market = "all" | "spot" | "futures";
const MARKETS = [
  ["all", "Semua"],
  ["spot", "Spot"],
  ["futures", "Futures"],
] as const;
const count = (v: number) => v.toLocaleString("en-US");
const px = (v: number | null) => (v === null ? "—" : v.toLocaleString("en-US", { maximumSignificantDigits: 7 }));
const pct = (v: number | null) => (v === null ? "—" : `${v > 0 ? "+" : ""}${(v * 100).toFixed(1)}%`);
/** What a row opens: on a phone a sheet inside its block. */
const INSIDE = "bg-ground max-sm:rounded-sm max-sm:p-3! max-sm:[font-size:inherit]!";
const opener = "text-left font-medium underline decoration-faint underline-offset-4 hover:decoration-paper";

/* -------------------------------------------------------------------------------- how far they came */
function Flow({ e }: { e: OpportunityEvaluation }) {
  const rows = flow(e.funnel.issued, e.funnel.refused);
  const mean = (r: OpportunityResults) =>
    r.enough ? <span className={gainTone(r.mean_r)}>{signedR(r.mean_r)}</span> : <span className="text-faint">{r.closed} dari {e.needs.shown}</span>;
  return (
    <Panel
      title="Alur peluang"
      flush
      aside={e.first_at ? <span className="text-xs text-muted">Sejak {day(e.first_at)}</span> : null}
      help={
        <>
          <p>Peluang adalah setiap setup yang ditemukan strategi, termasuk yang tidak kamu terima sebagai sinyal. Yang ditolak tetap diikuti sampai selesai, dengan stop, target, dan biaya yang sama.</p>
          <p>R membandingkan hasil dengan risikonya: +1R untung sebesar jarak ke stop, -1R rugi sebesar itu. Rata-rata baru ditampilkan setelah {e.needs.shown} peluang selesai.</p>
        </>
      }
    >
      <table className="grid-table">
        <thead>
          <tr>
            <th>
              <span className="sr-only">Tahap</span>
            </th>
            <th className="r">Jadi sinyal</th>
            <th className="r">Ditolak</th>
          </tr>
        </thead>
        <tbody className="num">
          {rows.map((r) => (
            <tr key={r.label}>
              <td className={r.end ? "!pl-9 text-muted" : ""} style={{ whiteSpace: "normal" }}>
                {r.label}
              </td>
              <td className={`r ${r.issued ? "" : "text-faint"}`}>{count(r.issued)}</td>
              <td className={`r ${r.refused ? "" : "text-faint"}`}>{count(r.refused)}</td>
            </tr>
          ))}
          <tr className="font-medium">
            <td>Rata-rata hasil</td>
            <td className="r">{mean(e.issued)}</td>
            <td className="r">{mean(e.refused)}</td>
          </tr>
        </tbody>
      </table>
      {e.categories.enabled ? (
        <p className="border-t border-rule px-4 py-3 text-muted md:px-5">
          Watchlist 7 hari terakhir: {count(e.categories.listed)} koin dicatat, {count(e.categories.complete)} jadi setup lengkap.
        </p>
      ) : null}
    </Panel>
  );
}

/* ------------------------------------------------------------------------------- is a filter too strict */
const VERDICT_TONE: Record<FilterVerdict, Tone> = { review: "brass", keep: "up", few: "plain" };
const FIRST = 8;

function FilterDetail({ f }: { f: OpportunityFilter }) {
  return (
    <div className="space-y-3 whitespace-normal">
      <ul className="space-y-1.5">
        {conditionWords(f).map((c) => (
          <li key={c.code} className="flex items-start gap-2">
            <Mark met={c.met} />
            <span>
              {c.text}
              <span className="num text-muted">, {c.note}</span>
            </span>
          </li>
        ))}
      </ul>
      {f.by === "strategy" ? <p className="max-w-3xl text-muted">Syarat ini diperiksa paling awal. Tanpa syarat ini pun, peluangnya masih harus lolos filter yang lain.</p> : null}
      {f.verdict === "review" ? <p className="max-w-3xl text-muted">Filter ini belum berubah. Melonggarkannya butuh uji histori dulu, lalu persetujuanmu.</p> : null}
    </div>
  );
}

function Filters({ e }: { e: OpportunityEvaluation }) {
  const [open, setOpen] = useState<string | null>(null);
  const [all, setAll] = useState(false);
  const list = all ? e.filters : e.filters.slice(0, FIRST);
  return (
    <Panel
      title="Filter yang menolak"
      flush={e.filters.length > 0}
      help={
        <>
          <p>Satu peluang bisa ditolak beberapa filter sekaligus. Yang dinilai cuma peluang yang ditolak oleh filter itu saja, karena cuma itu yang akan lolos kalau filternya dilonggarkan. Jumlahnya ada di kolom &ldquo;Cuma karena ini&rdquo;.</p>
          <p>
            Penilaian butuh {e.needs.trades} peluang selesai di {e.needs.weeks} minggu yang berbeda. Sebelum itu, untung atau ruginya masih bisa kebetulan.
          </p>
        </>
      }
    >
      {e.filters.length ? (
        <>
          <table className="grid-table stack">
            <thead>
              <tr>
                <th>Filter</th>
                <th className="r">Menolak</th>
                <th className="r">Cuma karena ini</th>
                <th className="r">Selesai</th>
                <th className="r">Rata-rata hasil</th>
                <th>Kesimpulan</th>
              </tr>
            </thead>
            <tbody>
              {list.map((f) => {
                const id = `${f.by}:${f.code}`;
                return (
                  <Fragment key={id}>
                    <tr>
                      <td>
                        <button type="button" aria-expanded={open === id} onClick={() => setOpen(open === id ? null : id)} className={opener}>
                          {f.name}
                        </button>
                        <span className="block text-xs text-faint">
                          {f.by_name}, {f.kind}
                        </span>
                      </td>
                      <td data-label="Menolak" className="r num">{count(f.refused)}</td>
                      <td data-label="Cuma karena ini" className="r num">{count(f.alone.found)}</td>
                      <td data-label="Selesai" className="r num">{count(f.alone.closed)}</td>
                      <td data-label="Rata-rata hasil" className={`r num ${gainTone(f.alone.mean_r)}`}>{signedR(f.alone.mean_r)}</td>
                      <td data-label="Kesimpulan">
                        {f.verdict === "few" ? (
                          <span className="text-muted">
                            {FILTER_WORD.few}
                            <span className="num block text-xs text-faint">{missing(f)}</span>
                          </span>
                        ) : (
                          <Chip tone={VERDICT_TONE[f.verdict]}>{FILTER_WORD[f.verdict]}</Chip>
                        )}
                      </td>
                    </tr>
                    {open === id ? (
                      <tr>
                        <td colSpan={6} className={INSIDE}>
                          <FilterDetail f={f} />
                        </td>
                      </tr>
                    ) : null}
                  </Fragment>
                );
              })}
            </tbody>
          </table>
          {e.filters.length > FIRST ? (
            <div className="border-t border-rule px-4 py-3 md:px-5">
              <button type="button" onClick={() => setAll((x) => !x)} className="font-medium text-muted hover:text-paper">
                {all ? `Tampilkan ${FIRST} saja` : `Tampilkan semua (${e.filters.length})`}
              </button>
            </div>
          ) : null}
        </>
      ) : (
        <Empty>Belum ada peluang yang ditolak filter.</Empty>
      )}
    </Panel>
  );
}

function Others({ e }: { e: OpportunityEvaluation }) {
  if (!e.others.length) return null;
  return (
    <More label="Tidak jadi sinyal karena sebab lain">
      <Panel flush>
        <table className="grid-table">
          <thead>
            <tr>
              <th>Sebab</th>
              <th className="r">Peluang</th>
            </tr>
          </thead>
          <tbody>
            {e.others.map((o) => (
              <tr key={`${o.by}:${o.code}`}>
                <td style={{ whiteSpace: "normal" }}>
                  {o.name}
                  <span className="block text-xs text-faint">{o.by_name}</span>
                </td>
                <td className="r num">{count(o.refused)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </Panel>
    </More>
  );
}

/* --------------------------------------------------------------------------------------- how they ended */
function Groups({ e }: { e: OpportunityEvaluation }) {
  const [by, setBy] = useState<OpportunityDimension>("strategy");
  const [part, setPart] = useState<"refused" | "issued">("refused");
  const rows = grouped(e, by, part);
  return (
    <Panel
      title="Hasil per kelompok"
      flush={rows.length > 0}
      aside={
        <>
          <label className="flex items-center gap-2 text-xs text-muted">
            Per
            <select value={by} onChange={(x) => setBy(x.target.value as OpportunityDimension)} className="min-h-9 rounded-sm border border-rule-strong bg-ground px-2 py-1 text-sm text-paper">
              {DIMENSIONS.map(([k, label]) => (
                <option key={k} value={k}>
                  {label}
                </option>
              ))}
            </select>
          </label>
          <Segments
            label="Yang dihitung"
            options={[
              ["refused", "Ditolak"],
              ["issued", "Jadi sinyal"],
            ]}
            value={part}
            onChange={setPart}
          />
        </>
      }
      help={
        <>
          <p>Profit factor: total untung dibagi total rugi, di atas 1 berarti untung. Penurunan terdalam: rugi terbesar dari puncaknya kalau semua diambil satu per satu dengan risiko sama.</p>
          <p>Yang ditolak dan yang jadi sinyal tidak pernah dijumlahkan.</p>
        </>
      }
    >
      {rows.length ? (
        <table className="grid-table stack">
          <thead>
            <tr>
              <th>{DIMENSIONS.find(([k]) => k === by)?.[1]}</th>
              <th className="r">Ditemukan</th>
              <th className="r">Selesai</th>
              <th className="r">Menang</th>
              <th className="r">Rata-rata hasil</th>
              <th className="r">Profit factor</th>
              <th className="r">Penurunan terdalam</th>
            </tr>
          </thead>
          <tbody>
            {rows.map(({ value, name, r }) => (
              <tr key={value}>
                <td className="font-medium" style={{ whiteSpace: "normal" }}>{name}</td>
                <td data-label="Ditemukan" className="r num">{count(r.found)}</td>
                <td data-label="Selesai" className="r num">{count(r.closed)}</td>
                {r.enough ? (
                  <>
                    <td data-label="Menang" className="r num">{((r.win_rate ?? 0) * 100).toFixed(0)}%</td>
                    <td data-label="Rata-rata hasil" className={`r num ${gainTone(r.mean_r)}`}>{signedR(r.mean_r)}</td>
                    <td data-label="Profit factor" className="r num">{profitFactor(r)}</td>
                    <td data-label="Penurunan terdalam" className="r num">{r.fall_r ? `-${r.fall_r.toFixed(1)}R` : "0R"}</td>
                  </>
                ) : (
                  <td colSpan={4} className="r num text-faint">
                    {r.closed} dari {e.needs.shown} yang dibutuhkan
                  </td>
                )}
              </tr>
            ))}
          </tbody>
        </table>
      ) : (
        <Empty>{part === "issued" ? "Belum ada peluang yang jadi sinyal." : "Belum ada peluang yang ditolak."}</Empty>
      )}
    </Panel>
  );
}

/* --------------------------------------------------------------------------------------------- the list */
function OneDetail({ id }: { id: number }) {
  const res = useApi<OpportunityDetail>(`opportunities/${id}`);
  const o = res.data;
  if (res.error) return <ErrorNote message={res.error} />;
  if (!o) return <Loading label="Memuat" />;
  const why = [...o.reasons.map((r) => r.text), ...(o.through.length ? [] : o.category_reasons.map((r) => r.text))];
  return (
    <div className="space-y-4 whitespace-normal">
      <Figures>
        <Figure name={o.entry_price === null ? "Harga saat ditemukan" : "Entry"} value={px(o.entry_price ?? o.price)} />
        <Figure name="Stop loss" value={px(o.stop)} />
        {o.targets.length ? <Figure name="Target" value={o.targets.map(px).join(" / ")} /> : null}
        {o.exit_price !== null ? <Figure name="Keluar" value={px(o.exit_price)} /> : null}
        {o.result !== null ? <Figure name={o.state === "closed" ? "Hasil setelah biaya" : "Hasil sementara"} value={pct(o.result)} tone={gainTone(o.result, 0.0005)} /> : null}
        <Figure name="Kondisi pasar" value={o.regime_trend ? `${regimeWord(o.regime_trend)}, ${regimeWord(o.regime_volatility ?? "").toLowerCase()}` : "—"} />
        {o.category ? <Figure name="Kategori" value={CATEGORY_WORD[o.category]} /> : null}
      </Figures>
      {why.length ? (
        <div>
          <p className="text-xs text-muted">{o.through.length ? "Cara lain yang menolak" : "Kenapa ditolak"}</p>
          <ul className="mt-1 max-w-3xl list-disc space-y-1 pl-4">
            {[...new Set(why)].map((t) => (
              <li key={t}>{t}</li>
            ))}
          </ul>
        </div>
      ) : null}
      <ol className="space-y-1">
        {o.stages.map((s) => (
          <li key={`${s.stage}-${s.occurred_at}`} className="num grid grid-cols-[7.5rem_1fr] gap-3">
            <span className="text-muted">{when(s.occurred_at)}</span>
            <span>
              {stageWord(s.stage)}
              {s.price !== null ? <span className="text-muted"> di {px(s.price)}</span> : null}
            </span>
          </li>
        ))}
      </ol>
    </div>
  );
}

function Why({ o }: { o: Opportunity }) {
  if (o.through.length) return <span className="text-up">Jadi sinyal, {throughWord(o.through)}</span>;
  const first = o.reasons[0]?.text ?? (o.category === "rejected" ? "Buktinya belum cukup di kondisi pasar ini." : "—");
  return (
    <span className="text-muted">
      <span className="line-clamp-2">{first}</span>
      {o.reasons.length > 1 ? <span className="num block text-xs text-faint">+{o.reasons.length - 1} alasan lain</span> : null}
    </span>
  );
}

function List({ market }: { market: Market }) {
  const [which, setWhich] = useState<"all" | "true" | "false">("all");
  const [pages, setPages] = useState<string[]>([]); // where each page after the first one starts
  const [open, setOpen] = useState<number | null>(null);
  const q = new URLSearchParams({ days: "730", limit: "10" });
  if (market !== "all") q.set("market", market);
  if (which !== "all") q.set("signal", which);
  if (pages.length) q.set("before", pages[pages.length - 1]);
  const res = useApi<OpportunityPage>(`opportunities?${q}`, 120_000);
  const items = res.data?.items ?? [];
  const next = res.data?.next ?? null;
  const turn = "min-h-9 rounded-sm border border-rule-strong px-3 py-1.5 font-medium text-muted enabled:hover:border-paper enabled:hover:text-paper disabled:opacity-40";
  return (
    <Panel
      title="Daftar peluang"
      flush={items.length > 0}
      aside={
        <Segments
          label="Yang ditampilkan"
          options={[
            ["all", "Semua"],
            ["true", "Jadi sinyal"],
            ["false", "Ditolak"],
          ]}
          value={which}
          onChange={(v) => {
            setWhich(v);
            setPages([]);
            setOpen(null);
          }}
        />
      }
    >
      {res.error ? <ErrorNote message={res.error} /> : null}
      {!res.data && res.loading ? <Loading label="Memuat daftar" /> : null}
      {res.data && !items.length ? <Empty>{which === "true" ? "Belum ada peluang yang jadi sinyal." : "Belum ada peluang yang dicatat."}</Empty> : null}
      {items.length ? (
        <>
          <table className="grid-table stack">
            <thead>
              <tr>
                <th>Koin</th>
                <th>Ditemukan</th>
                <th>Strategi</th>
                <th>Status</th>
                <th>Kenapa</th>
                <th className="r">Hasil</th>
              </tr>
            </thead>
            <tbody>
              {items.map((o) => (
                <Fragment key={o.id}>
                  <tr>
                    <td>
                      <button type="button" aria-expanded={open === o.id} onClick={() => setOpen(open === o.id ? null : o.id)} className={opener}>
                        {o.symbol.replace(/USDT$/, "")}
                      </button>{" "}
                      <span className={`text-xs ${o.side === "short" ? "text-down" : "text-up"}`}>{o.market === "spot" ? "Spot" : o.side === "short" ? "SHORT" : "LONG"}</span>
                    </td>
                    <td data-label="Ditemukan" className="num">{when(o.signal_at)}</td>
                    <td data-label="Strategi" className="text-muted">{o.strategy_name}</td>
                    <td data-label="Status">{stateWord(o)}</td>
                    <td data-label="Kenapa" className="wide min-w-56 max-w-md" style={{ whiteSpace: "normal" }}>
                      <Why o={o} />
                    </td>
                    <td data-label="Hasil" data-dash={o.result_r === null} className={`r num ${gainTone(o.result_r)}`}>
                      {signedR(o.result_r)}
                      {o.result_r !== null && o.state === "open" ? <span className="block text-xs text-faint">sementara</span> : null}
                    </td>
                  </tr>
                  {open === o.id ? (
                    <tr>
                      <td colSpan={6} className={INSIDE}>
                        <OneDetail id={o.id} />
                      </td>
                    </tr>
                  ) : null}
                </Fragment>
              ))}
            </tbody>
          </table>
          {next || pages.length ? (
            <div className="flex flex-wrap items-center gap-2 border-t border-rule px-4 py-3 md:px-5">
              <button type="button" disabled={!pages.length} onClick={() => setPages((p) => p.slice(0, -1))} className={turn}>
                Lebih baru
              </button>
              <button type="button" disabled={!next} onClick={() => next && setPages((p) => [...p, next])} className={turn}>
                Lebih lama
              </button>
              <span className="num text-xs text-muted">Halaman {pages.length + 1}</span>
            </div>
          ) : null}
        </>
      ) : null}
    </Panel>
  );
}

/* --------------------------------------------------------------------------------------------- the page */
function Tracker({ e }: { e: OpportunityEvaluation }) {
  const now = useNow(30_000);
  const { tracker: t } = e;
  if (!t.looked_until) {
    return (
      <Notice tone="plain">
        <p className="text-muted">
          {t.enabled ? (
            <>Pencatatan peluang sudah dinyalakan. Hasil pertamanya muncul di sini dalam satu jam.</>
          ) : (
            <>
              Pencatatan peluang belum jalan. Nyalakan dengan <code>bash /root/valtrixo/deploy/vps/opportunities.sh on</code> di VPS.
            </>
          )}
        </p>
      </Notice>
    );
  }
  if (t.running) return null;
  return (
    <Notice>
      <p>
        Pencatatan peluang berhenti sejak {when(t.looked_until)} ({ago(secondsSince(t.looked_until, now))}). Angka di bawah belum termasuk yang sesudahnya. Cek dengan{" "}
        <code>opportunities.sh status</code> di VPS.
      </p>
    </Notice>
  );
}

/** Everything of one market. It starts anew for another one, so no figure ever stands under the wrong name. */
function Evaluation({ market }: { market: Market }) {
  const res = useApi<OpportunityEvaluation>(`performance/opportunities${market === "all" ? "" : `?market=${market}`}`, 120_000);
  const e = res.data;
  if (res.error && !e) return <ErrorNote message={res.error} />;
  if (!e) return <Loading label="Menghitung hasil peluang" />;
  const said = answer(e);
  const some = e.funnel.issued.found + e.funnel.refused.found > 0;
  return (
    <>
      {res.error ? <ErrorNote message={res.error} /> : null}
      <Tracker e={e} />
      {some ? (
        <>
          <section aria-label="Kesimpulan">
            <h2 className="heading">{said.title}</h2>
            <p className="mt-1 max-w-3xl text-muted">{said.text}</p>
          </section>
          <Flow e={e} />
          <Filters e={e} />
          <Others e={e} />
          <Groups e={e} />
          <List market={market} />
        </>
      ) : e.tracker.looked_until ? (
        <Empty>Belum ada peluang yang dicatat{market === "all" ? "" : " di market ini"}.</Empty>
      ) : null}
    </>
  );
}

export function OpportunitiesView({ tabs }: { tabs: ReactNode }) {
  const [market, setMarket] = useState<Market>("all");
  return (
    <div className="space-y-5">
      <PageHeader title="Sinyal" lead="Semua setup yang ditemukan, termasuk yang ditolak, dan apa jadinya.">
        <Segments label="Market" options={MARKETS} value={market} onChange={setMarket} />
      </PageHeader>
      {tabs}
      <Evaluation key={market} market={market} />
    </div>
  );
}
