"use client";

import Link from "next/link";
import type { ReactNode } from "react";

import { Explain } from "@/components/Explain";
import { useLiveData } from "@/components/LiveData";
import { ErrorNote, Loading } from "@/components/States";
import { DECISION_LABEL, decisionTone, needsAction } from "@/lib/decisions";
import { followed } from "@/lib/follow";
import { usdt, when } from "@/lib/format";
import { MODE_NAMES, cadence, paperMarket } from "@/lib/paper";
import { NEED_LABEL, climb, headline, needText, newSignals, resultOf, todos, type Todo } from "@/lib/summary";
import type { AlertSettings, Decision, DecisionList, GuardState, PaperMode, PaperNeed, PaperResponse, PortfolioOverview, RiskStatus } from "@/lib/types";
import { useApi, useNow } from "@/lib/useApi";

const link = "underline decoration-faint underline-offset-4 hover:decoration-paper";
const pct = (v: number | null) => (v === null ? "—" : `${v > 0 ? "+" : ""}${v.toFixed(1)}%`);
const tone = (v: number | null) => (v === null || Math.abs(v) < 0.005 ? "" : v > 0 ? "text-up" : "text-down");

function Section({ id, title, children }: { id: string; title: string; children: ReactNode }) {
  return (
    <section aria-labelledby={id} className="space-y-4">
      <h2 id={id} className="heading border-b border-rule pb-2">
        {title}
      </h2>
      {children}
    </section>
  );
}

/* --------------------------------------------------------------------------------------- what to do */
const EDGE = { down: "border-down", brass: "border-brass", up: "border-up" };
const INK = { down: "text-down", brass: "text-brass", up: "text-up" };

function Item({ x }: { x: Todo }) {
  const colour = x.rank === "problem" ? "down" : (x.tone ?? "brass");
  return (
    <li className={`border-l-2 py-0.5 pl-4 ${EDGE[colour]}`}>
      <p className="flex flex-wrap items-baseline gap-x-3 gap-y-1">
        <span className={`text-md font-medium ${INK[colour]}`}>{x.title}</span>
        {x.rank === "signal" ? <span className="border border-brass px-1.5 py-0.5 text-xs font-medium text-brass">PAPER</span> : null}
      </p>
      <p className="mt-1 max-w-prose">{x.text}</p>
      <Link href={x.href} className={`mt-1 inline-block text-muted ${link}`}>
        {x.link}
      </Link>
      {x.subject ? <Explain subject={x.subject} /> : null}
    </li>
  );
}

function ToDo({ list, state, unproven, children }: { list: Todo[]; state: "ok" | "failed" | "off"; unproven: boolean; children: ReactNode }) {
  const now = list.filter((x) => x.rank !== "tidy");
  const later = list.filter((x) => x.rank === "tidy");
  return (
    <section aria-labelledby="todo-heading" className="space-y-6">
      <h1 id="todo-heading" className="title max-w-2xl !leading-snug">
        {headline(list, state)}
      </h1>
      {now.length ? (
        <ul className="space-y-6">
          {now.map((x) => (
            <Item key={x.key} x={x} />
          ))}
        </ul>
      ) : null}
      {unproven && now.some((x) => x.rank === "signal") ? (
        <p className="max-w-prose text-brass">PAPER artinya masih uji coba. Jangan pakai uang asli sebelum syarat di bagian bawah halaman ini terpenuhi.</p>
      ) : null}
      {children}
      {later.length ? (
        <div>
          <p className="text-muted">Belum mendesak, tapi rapikan kalau sempat:</p>
          <ul className="mt-2 space-y-1.5">
            {later.map((x) => (
              <li key={x.key} className="max-w-prose">
                {x.text}{" "}
                <Link href={x.href} className={`whitespace-nowrap text-muted ${link}`}>
                  {x.link}
                </Link>
              </li>
            ))}
          </ul>
        </div>
      ) : null}
    </section>
  );
}

/** What the modes wait for, in one or two sentences. */
function MarketNow({ modes }: { modes: PaperMode[] }) {
  const m = paperMarket(modes);
  const known = modes.find((x) => x.strong !== null && x.distance_pct !== null);
  const below = known && !known.strong ? climb(known.distance_pct ?? 0) : null;
  return (
    <p className="max-w-prose text-muted">
      <span className="text-paper">{m.text}</span> {m.then}
      {below !== null ? (
        <>
          {" "}
          Dengan rata-rata sekarang, BTC perlu naik sekitar <span className="num">{below.toFixed(0)}%</span>. Rata-ratanya sendiri ikut bergerak tiap hari.
        </>
      ) : null}
    </p>
  );
}

/* -------------------------------------------------------------------------------------------- money */
function Fact({ name, value, note, cls = "" }: { name: string; value: ReactNode; note?: ReactNode; cls?: string }) {
  return (
    <div>
      <dt className="text-muted">{name}</dt>
      <dd className={`num text-md ${cls}`}>{value}</dd>
      {note ? <dd className="num text-xs text-muted">{note}</dd> : null}
    </div>
  );
}

function Money({ p }: { p: PortfolioOverview }) {
  const used = p.holdings.length + p.closed.length > 0 || Number(p.deposited) > 0;
  if (!used) {
    return (
      <p className="max-w-prose text-muted">
        Belum ada transaksi. Catat deposit dan pembelianmu di{" "}
        <Link href="/portfolio" className={`text-paper ${link}`}>
          Portfolio
        </Link>
        , nanti saran HOLD atau JUAL-nya muncul di sini.
      </p>
    );
  }
  const unrealized = Number(p.unrealized_pnl);
  const realized = Number(p.realized_pnl);
  const sign = (v: number) => `${v > 0 ? "+" : ""}${usdt(String(v))}`;
  return (
    <>
      <div>
        <p className="num text-2xl font-medium">
          {usdt(p.total_value)} <span className="text-md font-normal text-muted">USDT</span>
        </p>
        <p className="text-muted">Nilai koin sekarang ditambah saldo USDT</p>
      </div>
      <dl className="grid grid-cols-2 gap-x-8 gap-y-3">
        <Fact name={`${unrealized < 0 ? "Rugi" : "Untung"} belum dijual`} value={sign(unrealized)} cls={tone(unrealized)} note={p.unrealized_pct ? pct(Number(p.unrealized_pct)) : undefined} />
        <Fact name={`${realized < 0 ? "Rugi" : "Untung"} sudah dijual`} value={sign(realized)} cls={tone(realized)} />
        <Fact name="Modal tertanam" value={usdt(p.invested)} note="di koin yang dipegang" />
        <Fact name="Saldo USDT" value={usdt(p.usdt_balance)} cls={Number(p.usdt_balance) < 0 ? "text-brass" : ""} />
      </dl>
      {p.warnings.map((w) => (
        <p key={w.message} className="max-w-prose text-xs text-brass">
          {w.message}
        </p>
      ))}
    </>
  );
}

function Journal({ r }: { r: RiskStatus }) {
  const today = Number(r.realized_pnl_today);
  return (
    <dl className="grid grid-cols-2 gap-x-8 gap-y-3 border-t border-rule pt-4">
      <Fact name="Posisi di Jurnal" value={`${r.open_positions} dari ${r.settings.max_open_positions}`} note="terbuka sekarang" />
      <Fact name="Hasil hari ini" value={`${today > 0 ? "+" : ""}${usdt(r.realized_pnl_today)}`} cls={tone(today)} note="trade yang ditutup" />
      <Fact name="Batas rugi harian" value={`${r.daily_loss_used_pct ?? 0}%`} note="sudah terpakai" />
      <Fact name="Kalah beruntun" value={r.consecutive_losses} />
    </dl>
  );
}

/* --------------------------------------------------------------------------------- what is being held */
function Holding({ list, p }: { list: Decision[]; p: PortfolioOverview | null }) {
  const shown = (v: number | null | undefined) => (v == null ? "—" : v.toLocaleString("en-US", { maximumSignificantDigits: 6 }));
  if (!list.length && p?.holdings.some((h) => h.tracked)) {
    return <p className="max-w-prose text-muted">Koinmu belum dicek. Sarannya muncul setelah candle 15 menit berikutnya tutup.</p>;
  }
  if (!list.length) {
    return (
      <p className="max-w-prose text-muted">
        Belum ada. Koin dari{" "}
        <Link href="/portfolio" className={`text-paper ${link}`}>
          Portfolio
        </Link>{" "}
        dan posisi futures dari{" "}
        <Link href="/journal" className={`text-paper ${link}`}>
          Jurnal
        </Link>{" "}
        muncul di sini dengan sarannya: HOLD, JUAL atau TUTUP.
      </p>
    );
  }
  return (
    <div className="overflow-x-auto">
      <table className="grid-table">
        <thead>
          <tr>
            <th>Aset</th>
            <th>Saran</th>
            <th className="r">Hasil</th>
            <th className="r">Harga</th>
            <th className="r" title="Kalau harga lewat angka ini, sarannya berubah jadi JUAL atau TUTUP">
              Garis stop
            </th>
            <th>Catatan</th>
          </tr>
        </thead>
        <tbody>
          {list.map((d) => {
            const coin = d.symbol.replace(/USDT$/, "");
            const line = d.details.line ?? d.details.stop;
            const away = line != null && d.price ? (line / Number(d.price) - 1) * 100 : null;
            const result = resultOf(d, list, p?.holdings.find((h) => h.asset === coin)?.unrealized_pct);
            const where = d.kind === "holding" ? "Spot" : `Futures ${d.details.side ?? ""}${d.details.leverage ? ` ${d.details.leverage}x` : ""}`;
            const act = needsAction(d);
            const notes = [...(d.details.mode && !act ? d.reasons.slice(1, -1) : []), ...d.risks, ...(d.late ? [`Datanya telat, dari ${when(d.data_as_of)}.`] : [])];
            return (
              <tr key={`${d.market}-${d.symbol}-${d.ref_id}`} className="align-top">
                <td>
                  <Link href={d.kind === "holding" ? `/portfolio?asset=${coin}` : "/journal"} className="font-medium hover:underline">
                    {coin}
                  </Link>
                  <span className="block text-xs text-muted">{[where, followed(d)].filter(Boolean).join(", ")}</span>
                </td>
                <td className={decisionTone(d.decision)}>{DECISION_LABEL[d.decision]}</td>
                <td className={`r num ${tone(result)}`}>{pct(result)}</td>
                <td className="r num">{shown(d.price === null ? null : Number(d.price))}</td>
                <td className="r num">
                  {shown(line)}
                  {away !== null ? <span className="block text-xs text-muted">{pct(away)}</span> : null}
                </td>
                <td className="min-w-64 !whitespace-normal text-xs text-muted">{act ? "Lihat di atas." : notes.join(" ")}</td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

/* ----------------------------------------------------------------------------------- before real money */
function Need({ n }: { n: PaperNeed }) {
  const counted = (n.code === "days" || n.code === "trades") && n.have !== null && n.need !== null;
  const share = counted ? Math.min(1, (n.have ?? 0) / (n.need ?? 1)) : 0;
  return (
    <div className="flex items-baseline justify-between gap-4 md:block">
      <dt className="text-muted md:sr-only">{NEED_LABEL[n.code]}</dt>
      <dd className={`num ${n.met === true ? "text-up" : n.met === false && !counted ? "text-down" : counted ? "" : "text-muted"}`}>
        {needText(n)}
        {counted ? (
          <span className="mt-1 hidden h-0.5 w-24 bg-rule-strong md:block" aria-hidden>
            <span className={`block h-full ${n.met ? "bg-up" : "bg-paper"}`} style={{ width: `${share * 100}%` }} />
          </span>
        ) : null}
      </dd>
    </div>
  );
}

function Ready({ modes }: { modes: PaperMode[] }) {
  const shown = modes.filter((m) => m.active || !m.passed);
  const columns = "md:grid md:grid-cols-[13rem_7rem_8rem_8rem_1fr_1fr] md:gap-x-4";
  const codes = shown[0]?.needs.map((n) => n.code) ?? [];
  return (
    <>
      <p className="max-w-prose text-muted">
        Syaratnya ditulis sebelum hasil PAPER ada, jadi tidak bisa digeser belakangan. Hari waktu BTC di bawah rata-rata 200 harinya tidak dihitung, karena mode-nya memang diam.
      </p>
      <div>
        <div className={`hidden border-b border-rule-strong pb-2 text-xs text-muted ${columns}`} aria-hidden>
          <span>Mode</span>
          {codes.map((c) => (
            <span key={c}>{NEED_LABEL[c]}</span>
          ))}
        </div>
        {shown.map((m) => (
          <div key={m.mode} className={`space-y-2 border-b border-rule py-3 md:space-y-0 ${columns}`}>
            <h3>
              <span className="font-medium">{MODE_NAMES[m.mode] ?? m.mode}</span>
              <span className={`block text-xs ${m.ready ? "text-up" : "text-muted"}`}>{m.ready ? "Boleh mulai kecil, risiko 1%" : m.passed ? `Belum, ${cadence(m)}` : "Belum"}</span>
            </h3>
            <dl className="space-y-1 md:contents">
              {m.needs.map((n) => (
                <Need key={n.code} n={n} />
              ))}
            </dl>
          </div>
        ))}
      </div>
      <p className="max-w-prose text-xs text-faint">
        Kalau semua hijau, artinya mode-nya berjalan seperti di uji histori. Itu bukan jaminan untung: mulai kecil, risiko 1% per trade, dan berhenti kalau hasilnya jauh dari histori.
      </p>
    </>
  );
}

/* --------------------------------------------------------------------------------------------- page */
export function SummaryView() {
  const now = useNow(30_000);
  const { status } = useLiveData();
  const decisions = useApi<DecisionList>("decisions?held=true", 30_000);
  const paper = useApi<PaperResponse>("decisions/paper", 60_000);
  const risk = useApi<RiskStatus>("risk/status", 60_000);
  const portfolio = useApi<PortfolioOverview>("portfolio/overview", 60_000);
  const guard = useApi<GuardState>("guard", 60_000);
  const alerts = useApi<AlertSettings>("alerts/settings", 300_000);

  const d = decisions.data;
  const errors = [decisions.error, paper.error, risk.error, status.error].filter((x): x is string => x !== null);
  const known =
    d && paper.data && risk.data && status.data && now !== null
      ? todos({ decisions: d, paper: paper.data, risk: risk.data, guard: guard.data, alerts: alerts.data, workerAlive: status.data.worker_alive }, now)
      : null;

  return (
    <div className="space-y-10">
      <div className="space-y-10 lg:grid lg:grid-cols-[minmax(0,1fr)_21rem] lg:gap-14 lg:space-y-0">
        <div className="space-y-6">
          {known ? (
            <ToDo list={known} state={errors.length ? "failed" : d?.enabled ? "ok" : "off"} unproven={now !== null && paper.data !== null && newSignals(paper.data, now).some(({ m }) => !m.ready)}>
              {paper.data?.enabled ? (
                <div>
                  <MarketNow modes={paper.data.modes} />
                  <Explain subject="today" label="Jelaskan keadaan sekarang pakai AI" />
                </div>
              ) : null}
              {d && !d.enabled ? (
                <p className="max-w-prose text-muted">
                  Jadi belum ada saran atau sinyal. Set <code>DECISION_ENGINE_ENABLED=true</code> di <code>.env</code> backend, lalu restart worker dan API.
                </p>
              ) : null}
            </ToDo>
          ) : (
            <>
              <h1 className="title">Ringkasan</h1>
              {errors.length ? null : <Loading />}
            </>
          )}
          {errors.length ? <ErrorNote message={[...new Set(errors)].join(" ")} /> : null}
        </div>
        <Section id="money-heading" title="Uangmu">
          {portfolio.error ? <ErrorNote message={portfolio.error} /> : null}
          {portfolio.data ? <Money p={portfolio.data} /> : portfolio.error ? null : <Loading />}
          {risk.data ? <Journal r={risk.data} /> : null}
        </Section>
      </div>

      {d?.enabled ? (
        <Section id="held-heading" title="Yang kamu pegang">
          <Holding list={d.decisions.filter((x) => x.kind !== "pair")} p={portfolio.data} />
        </Section>
      ) : null}

      {paper.data?.enabled && paper.data.modes.length ? (
        <Section id="ready-heading" title="Kapan boleh pakai uang asli?">
          <Ready modes={paper.data.modes} />
        </Section>
      ) : null}
    </div>
  );
}
