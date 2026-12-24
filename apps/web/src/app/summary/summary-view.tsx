"use client";

import Link from "next/link";

import { Explain } from "@/components/Explain";
import { Ladder, MarketGauge } from "@/components/Ladder";
import { useLiveData } from "@/components/LiveData";
import { ErrorNote, Loading } from "@/components/States";
import { TrendCards } from "@/components/TrendCards";
import { ActionLink, Chip, DecisionChip, Figure, Figures, gainTone, inlineLink, Mark, Notice, PaperChip, Panel, type Tone } from "@/components/ui";
import { usdt, when } from "@/lib/format";
import { afterChoice, PURPOSE_NAME } from "@/lib/purpose";
import { MODE_NAMES, paperMarket } from "@/lib/paper";
import { climb, headline, ladderOf, needLabel, needText, resultOf, todos, type Todo } from "@/lib/summary";
import { TREND_MODE, trendMode } from "@/lib/trend";
import type { AlertSettings, Decision, DecisionList, GuardState, PaperMode, PaperNeed, PaperResponse, PortfolioOverview, RiskStatus } from "@/lib/types";
import { useApi, useNow } from "@/lib/useApi";

const pct = (v: number | null) => (v === null ? "—" : `${v > 0 ? "+" : ""}${v.toFixed(1)}%`);

/* --------------------------------------------------------------------------------------- what to do */
function Item({ x }: { x: Todo }) {
  const tone: Tone = x.rank === "problem" ? "down" : (x.tone ?? "brass");
  return (
    <li className="space-y-3">
      <div>
        <p className="flex flex-wrap items-center gap-x-2.5 gap-y-1">
          <Chip tone={tone}>{x.word ?? "MASALAH"}</Chip>
          <span className="text-md font-semibold">{x.title}</span>
          {x.rank === "signal" ? <PaperChip /> : null}
        </p>
        <p className="mt-1.5 max-w-3xl text-muted">{x.text}</p>
      </div>
      {x.ladder ? <Ladder {...x.ladder} /> : null}
      <div className="flex flex-wrap items-center gap-2">
        <ActionLink href={x.href} primary={x.rank === "act"}>
          {x.link}
        </ActionLink>
        {x.subject ? <Explain subject={x.subject} /> : null}
      </div>
    </li>
  );
}

/** What can wait: one line each, folded into one sheet. */
function Tidy({ list }: { list: Todo[] }) {
  return (
    <Panel title="Rapikan kalau sempat" flush>
      <ul className="divide-y divide-rule">
        {list.map((x) => (
          <li key={x.key} className="flex flex-wrap items-center justify-between gap-x-6 gap-y-2 px-4 py-3 md:px-5">
            <span className="max-w-3xl">{x.text}</span>
            <Link href={x.href} className={inlineLink}>
              {x.link}
            </Link>
          </li>
        ))}
      </ul>
    </Panel>
  );
}

/** What the modes wait for: BTC on the right side of its 200-day average. */
function MarketNow({ modes }: { modes: PaperMode[] }) {
  const m = paperMarket(modes);
  const known = modes.find((x) => x.strong !== null && x.distance_pct !== null);
  const distance = known?.distance_pct ?? null;
  return (
    <Panel
      title="Pasar"
      help={
        <p>
          Mode yang cuma beli hanya membuka trade baru kalau harga penutupan harian BTC di atas rata-rata 200 harinya. Di histori, sinyal beli di luar kondisi itu jauh
          lebih sering rugi. Rata-ratanya ikut bergerak tiap hari.
        </p>
      }
    >
      {distance !== null ? <MarketGauge distance={distance} /> : null}
      <p className="text-muted">
        <span className="text-paper">{m.text}</span> {m.then}
        {known && !known.strong ? (
          <>
            {" "}
            BTC perlu naik sekitar <span className="num text-paper">{climb(known.distance_pct ?? 0).toFixed(0)}%</span> dulu.
          </>
        ) : null}
      </p>
      <div className="flex flex-wrap items-center gap-2">
        <Explain subject="today" label="Jelaskan keadaan sekarang" />
      </div>
    </Panel>
  );
}

/* -------------------------------------------------------------------------------------------- money */
function Money({ p }: { p: PortfolioOverview }) {
  const used = p.holdings.length + p.closed.length > 0 || Number(p.deposited) > 0;
  if (!used) {
    return (
      <>
        <p className="text-muted">Belum ada transaksi. Catat deposit dan pembelianmu, nanti saran HOLD atau JUAL-nya muncul di sini.</p>
        <ActionLink href="/portfolio">Buka Portfolio</ActionLink>
      </>
    );
  }
  const unrealized = Number(p.unrealized_pnl);
  const realized = Number(p.realized_pnl);
  const sign = (v: number) => `${v > 0 ? "+" : ""}${usdt(String(v))}`;
  return (
    <>
      <p className="num text-2xl font-semibold leading-tight">
        {usdt(p.total_value)} <span className="text-md font-normal text-muted">USDT</span>
      </p>
      <Figures className="!grid-cols-2">
        <Figure name={`${unrealized < 0 ? "Rugi" : "Untung"} belum dijual`} value={sign(unrealized)} tone={gainTone(unrealized)} note={p.unrealized_pct ? pct(Number(p.unrealized_pct)) : undefined} />
        <Figure name={`${realized < 0 ? "Rugi" : "Untung"} sudah dijual`} value={sign(realized)} tone={gainTone(realized)} />
        <Figure name="Tertanam di koin" value={usdt(p.invested)} />
        <Figure name="Saldo USDT" value={usdt(p.usdt_balance)} tone={Number(p.usdt_balance) < 0 ? "text-brass" : ""} />
      </Figures>
      {p.warnings.map((w) => (
        <p key={w.message} className="text-xs text-brass">
          {w.message}
        </p>
      ))}
    </>
  );
}

function Journal({ r }: { r: RiskStatus }) {
  const today = Number(r.realized_pnl_today);
  return (
    <Panel title="Futures di Jurnal">
      <Figures className="!grid-cols-2">
        <Figure name="Posisi terbuka" value={`${r.open_positions} dari ${r.settings.max_open_positions}`} />
        <Figure name="Hasil hari ini" value={`${today > 0 ? "+" : ""}${usdt(r.realized_pnl_today)}`} tone={gainTone(today)} />
        <Figure name="Batas rugi harian terpakai" value={`${Number(r.daily_loss_used_pct ?? 0).toFixed(0)}%`} />
        <Figure name="Kalah beruntun" value={r.consecutive_losses} />
      </Figures>
    </Panel>
  );
}

/* --------------------------------------------------------------------------------- what is being held */
function Holding({ list, p }: { list: Decision[]; p: PortfolioOverview | null }) {
  if (!list.length) {
    return (
      <Panel title="Yang kamu pegang">
        <p className="text-muted">
          {p?.holdings.some((h) => h.tracked) ? (
            "Koinmu belum dicek. Sarannya muncul setelah candle 15 menit berikutnya tutup."
          ) : (
            <>
              Belum ada. Koin dari{" "}
              <Link href="/portfolio" className={inlineLink}>
                Portfolio
              </Link>{" "}
              dan posisi futures dari{" "}
              <Link href="/journal" className={inlineLink}>
                Jurnal
              </Link>{" "}
              muncul di sini dengan sarannya: HOLD, JUAL atau TUTUP.
            </>
          )}
        </p>
      </Panel>
    );
  }
  return (
    <Panel
      title="Yang kamu pegang"
      flush
      help={
        <p>
          Kiri garis = stop, kanan = target, kotak putih = harga sekarang. Persen di stop dan target dihitung dari harga sekarang. Kalau harga lewat stop, sarannya berubah jadi JUAL atau TUTUP. Koin yang tidak ikut sinyal
          dinilai sesuai tujuan yang kamu pilih di Portfolio.
        </p>
      }
    >
      <ul className="divide-y divide-rule">
        {list.map((d) => {
          const coin = d.symbol.replace(/USDT$/, "");
          const held = p?.holdings.find((h) => h.asset === coin);
          const alone = list.filter((x) => x.kind === "holding" && x.symbol === d.symbol).length === 1;
          const result = resultOf(d, list, held?.unrealized_pct);
          const spot = d.kind === "holding";
          const where = spot ? "Spot" : `Futures ${d.details.side ?? ""}${d.details.leverage ? ` ${d.details.leverage}x` : ""}`;
          const notes = [...d.risks, ...(d.late ? [`Datanya telat, dari ${when(d.data_as_of)}.`] : [])];
          return (
            <li key={`${d.market}-${d.symbol}-${d.ref_id}`} className="grid gap-x-8 gap-y-3 px-4 py-4 md:grid-cols-[15rem_minmax(0,1fr)] md:px-5">
              <div className="flex items-start justify-between gap-4">
                <div>
                  <p className="flex flex-wrap items-center gap-2">
                    <Link href={spot ? `/portfolio?asset=${coin}` : "/journal"} className="text-md font-semibold hover:underline">
                      {coin}
                    </Link>
                    <DecisionChip d={d.decision} />
                  </p>
                  <p className="mt-1 text-xs text-muted">
                    {where}
                    {d.details.mode ? `, sinyal ${MODE_NAMES[d.details.mode] ?? d.details.mode}` : spot ? `, ${d.details.purpose ? PURPOSE_NAME[d.details.purpose] : "tujuan belum dipilih"}` : ""}
                  </p>
                  {notes.length ? <p className="mt-1 text-xs text-brass">{notes.join(" ")}</p> : null}
                </div>
                {result !== null ? <span className={`num text-md font-semibold ${gainTone(result)}`}>{pct(result)}</span> : null}
              </div>
              {d.details.purpose === "long" || d.details.purpose === "keep" ? (
                <p className="max-w-3xl text-muted">{d.reasons.join(" ")}</p>
              ) : (
                <Ladder {...ladderOf(d, spot && alone ? held?.avg_cost : null)} />
              )}
            </li>
          );
        })}
      </ul>
    </Panel>
  );
}

/* ----------------------------------------------------------------------------------- before real money */
function Need({ n, m }: { n: PaperNeed; m: PaperMode }) {
  const counted = (n.code === "days" || n.code === "trades") && n.have !== null && n.need !== null;
  const share = counted ? Math.min(1, (n.have ?? 0) / (n.need ?? 1)) : 0;
  return (
    <li className="flex items-start gap-2.5">
      <Mark met={n.met === false && counted ? null : n.met} />
      <span className="min-w-0 flex-1">
        <span className="block text-xs text-muted">{needLabel(n, m)}</span>
        <span className="num block font-medium">{needText(n)}</span>
        {counted ? (
          <span className="mt-1 block h-1 max-w-28 overflow-hidden rounded-full bg-rule-strong" aria-hidden>
            <span className={`block h-full ${n.met ? "bg-up" : "bg-paper"}`} style={{ width: `${share * 100}%` }} />
          </span>
        ) : null}
      </span>
    </li>
  );
}

function Ready({ modes }: { modes: PaperMode[] }) {
  return (
    <Panel
      title="Kapan boleh pakai uang asli?"
      flush
      help={
        <>
          <p>
            Lima syarat ini ditulis sebelum ada hasil PAPER, jadi tidak bisa digeser belakangan. Buat mode yang cuma beli, hari waktu BTC di bawah rata-rata 200 harinya
            tidak dihitung, karena mode-nya memang diam.
          </p>
          <p>Kalau semua terpenuhi, artinya mode-nya berjalan seperti di uji histori. Itu bukan jaminan untung: mulai kecil, risiko 1% per trade.</p>
        </>
      }
    >
      <ul className="divide-y divide-rule">
        {[...modes]
          .sort((a, b) => Number(b.mode === TREND_MODE) - Number(a.mode === TREND_MODE))
          .filter((m) => m.active || !m.passed)
          .map((m) => {
            const met = m.needs.filter((n) => n.met).length;
            return (
              <li key={m.mode} className="grid gap-x-6 gap-y-3 px-4 py-4 md:grid-cols-[13rem_minmax(0,1fr)] md:px-5">
                <div className="flex items-center justify-between gap-3 md:block">
                  <h3 className="font-semibold">{MODE_NAMES[m.mode] ?? m.mode}</h3>
                  <p className="md:mt-1.5">
                    <Chip tone={m.ready ? "up" : "plain"}>{m.ready ? "Boleh mulai kecil" : `${met} dari ${m.needs.length} syarat`}</Chip>
                  </p>
                </div>
                <ul className="grid grid-cols-2 gap-x-4 gap-y-3 lg:grid-cols-5">
                  {m.needs.map((n) => (
                    <Need key={n.code} n={n} m={m} />
                  ))}
                </ul>
              </li>
            );
          })}
      </ul>
    </Panel>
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

  const d = decisions.data && { ...decisions.data, decisions: afterChoice(decisions.data.decisions, portfolio.data?.holdings ?? []) };
  const errors = [decisions.error, paper.error, risk.error, status.error].filter((x): x is string => x !== null);
  const known =
    d && paper.data && risk.data && status.data && now !== null
      ? todos({ decisions: d, paper: paper.data, risk: risk.data, guard: guard.data, alerts: alerts.data, workerAlive: status.data.worker_alive }, now)
      : null;
  const urgent = known?.filter((x) => x.rank !== "tidy" && !x.card) ?? [];
  // next to a list of things to do it is a side note; with nothing to do it says why
  const market = paper.data?.enabled ? <MarketNow modes={paper.data.modes} /> : null;
  const tidy = known?.filter((x) => x.rank === "tidy") ?? [];
  const trend = trendMode(paper.data);

  return (
    <div className="space-y-5">
      <h1 className="title max-w-3xl pb-1">{known ? headline(known, errors.length ? "failed" : d?.enabled ? "ok" : "off") : "Ringkasan"}</h1>
      {errors.length ? <ErrorNote message={[...new Set(errors)].join(" ")} /> : null}
      {!known && !errors.length ? <Loading /> : null}
      {d && !d.enabled ? (
        <Notice>
          <p>
            Jadi belum ada saran atau sinyal. Set <code>DECISION_ENGINE_ENABLED=true</code> di <code>.env</code> backend, lalu restart worker dan API.
          </p>
        </Notice>
      ) : null}

      {paper.data && trend ? <TrendCards paper={paper.data} mode={trend} /> : null}

      <div className="grid items-start gap-5 lg:grid-cols-[minmax(0,1fr)_21rem]">
        <div className="space-y-5">
          {urgent.length ? (
            <section aria-label="Yang perlu dilakukan" className="panel">
              <ul className="panel-rows">
                {urgent.map((x) => (
                  <Item key={x.key} x={x} />
                ))}
              </ul>
              {urgent.some((x) => x.rank === "signal") ? (
                <p className="border-t border-rule bg-brass/10 px-4 py-2.5 text-xs text-brass md:px-5">PAPER artinya uji coba. Jangan pakai uang asli sebelum syarat di bawah terpenuhi.</p>
              ) : null}
            </section>
          ) : null}
          {market && !urgent.length ? market : null}
          {tidy.length ? <Tidy list={tidy} /> : null}
        </div>
        <div className="grid gap-5 sm:grid-cols-2 lg:grid-cols-1">
          <Panel title="Uangmu">
            {portfolio.error ? <ErrorNote message={portfolio.error} /> : null}
            {portfolio.data ? <Money p={portfolio.data} /> : portfolio.error ? null : <Loading />}
          </Panel>
          {market && urgent.length ? market : null}
          {risk.data ? <Journal r={risk.data} /> : null}
        </div>
      </div>

      {d?.enabled ? <Holding list={d.decisions.filter((x) => x.kind !== "pair")} p={portfolio.data} /> : null}
      {paper.data?.enabled && paper.data.modes.length ? <Ready modes={paper.data.modes} /> : null}
    </div>
  );
}
