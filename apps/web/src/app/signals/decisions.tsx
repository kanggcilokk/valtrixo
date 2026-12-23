"use client";

import Link from "next/link";
import { useState } from "react";

import { MarketSwitch, type Market } from "@/components/MarketSwitch";
import { Empty } from "@/components/States";
import { DECISION_LABEL, decisionTone, needsAction, sellQuantity } from "@/lib/decisions";
import { followed } from "@/lib/follow";
import { when } from "@/lib/format";
import type { Decision, DecisionList, RecordsResponse, ScoreCard } from "@/lib/types";
import { useApi } from "@/lib/useApi";

function sig(v: string | number | null | undefined): string {
  return v == null ? "—" : Number(v).toLocaleString("en-US", { maximumSignificantDigits: 6 });
}

/** Why no signal can appear yet: the engine is off, or the strategy records are missing. */
export function EngineNote({ d }: { d: DecisionList }) {
  const missing = d.enabled && !(d.records_ready.spot || d.records_ready.futures);
  const records = useApi<RecordsResponse>(missing ? "decisions/records" : null, 20_000);
  if (!d.enabled) {
    return (
      <p className="border-l-2 border-rule-strong py-1 pl-4 text-muted">
        Mesin keputusan belum dinyalakan. Set <code>DECISION_ENGINE_ENABLED=true</code> di <code>.env</code> backend, lalu restart worker dan API.
      </p>
    );
  }
  if (!missing) return null;
  const run = records.data?.evaluation;
  return (
    <div className="border-l-2 border-brass py-1 pl-4">
      <p>Belum ada sinyal dari mesin: rekam jejak strategi belum dihitung.</p>
      <p className="mt-1 text-muted">
        {run?.state === "running" ? (
          <>Sedang dihitung: {run.stage}.</>
        ) : run?.state === "failed" || run?.state === "interrupted" ? (
          <>Perhitungan terakhir gagal: {run.error ?? run.stage}</>
        ) : (
          <>
            Jalankan <code>systemctl start --no-block valtrixo-evaluate</code> di VPS.
          </>
        )}
      </p>
    </div>
  );
}

function subject(d: Decision): { coin: string; href: string; where: string } {
  const coin = d.symbol.replace(/USDT$/, "");
  const signal = followed(d);
  if (d.kind === "holding") return { coin, href: `/portfolio?asset=${coin}`, where: signal ? `Spot, ${signal}` : "Portfolio Spot" };
  const side = d.details.side === "short" ? "short" : "long";
  return { coin, href: "/journal", where: `Posisi ${side}${d.details.leverage ? ` ${d.details.leverage}x` : ""}${signal ? `, ${signal}` : ""}` };
}

/** SELL or CLOSE: everything at once, because there is something to do. */
function ActRow({ d }: { d: Decision }) {
  const { coin, href, where } = subject(d);
  const sell = sellQuantity(d);
  return (
    <li className={`border-l-2 py-1 pl-4 ${d.decision === "PARTIAL_SELL" ? "border-brass" : "border-down"}`}>
      <div className="flex flex-wrap items-baseline gap-x-4 gap-y-1">
        <Link href={href} className="font-medium hover:underline">
          {coin}
          <span className="text-faint">/USDT</span>
        </Link>
        <span className={`font-medium ${decisionTone(d.decision)}`}>{DECISION_LABEL[d.decision]}</span>
        <span className="text-muted">{where}</span>
        <span className="num text-muted">
          {sig(d.price)} · sejak {when(d.since)}
        </span>
      </div>
      <p className="mt-1 max-w-prose">
        {d.reasons.join(" ")}
        {sell ? (
          <>
            {" "}
            Saran jual {Math.round((d.details.sell_pct ?? 0) * 100)}% = <span className="num">{sell}</span> {coin}.
          </>
        ) : null}
      </p>
      {d.risks.length ? <p className="mt-1 max-w-prose text-xs text-brass">{d.risks.join(" ")}</p> : null}
      {d.late ? <p className="mt-1 text-xs text-brass">Datanya telat: keputusan ini dari {when(d.data_as_of)}.</p> : null}
    </li>
  );
}

/** HOLD: one line, with the price at which that changes. */
function HoldRow({ d }: { d: Decision }) {
  const { coin, href, where } = subject(d);
  const line = d.details.line ?? d.details.stop;
  const away = line != null && d.price ? (line / Number(d.price) - 1) * 100 : null;
  return (
    <tr>
      <td>
        <Link href={href} className="font-medium hover:underline">
          {coin}
        </Link>
        <span className="block text-xs text-muted">{where}</span>
      </td>
      <td>{DECISION_LABEL[d.decision]}</td>
      <td className="r num">{sig(d.price)}</td>
      <td className="r num">
        {sig(line)}
        {away != null ? <span className="block text-xs text-muted">{`${away > 0 ? "+" : ""}${away.toFixed(1)}%`}</span> : null}
      </td>
      <td className="min-w-64 !whitespace-normal text-xs text-brass">
        {d.details.mode ? <span className="text-muted">{d.reasons.slice(1).join(" ")} </span> : null}
        {d.risks.join(" ")}
        {d.late ? ` Datanya telat, dari ${when(d.data_as_of)}.` : ""}
      </td>
    </tr>
  );
}

/** Advice for what the owner holds: coins from the portfolio, positions from the journal. */
export function Held({ list }: { list: Decision[] }) {
  const act = list.filter(needsAction);
  const hold = list.filter((d) => !needsAction(d));
  const key = (d: Decision) => `${d.market}-${d.symbol}-${d.ref_id}`;
  return (
    <section aria-labelledby="held-heading" className="space-y-4">
      <h2 id="held-heading" className="heading border-b border-rule pb-2">
        Aset dan posisimu
      </h2>
      {act.length ? (
        <ul className="space-y-5">
          {act.map((d) => (
            <ActRow key={key(d)} d={d} />
          ))}
        </ul>
      ) : null}
      {hold.length ? (
        <div className="overflow-x-auto">
          <table className="grid-table">
            <thead>
              <tr>
                <th>Aset</th>
                <th>Keputusan</th>
                <th className="r">Harga</th>
                <th className="r" title="Kalau harga lewat angka ini, sarannya berubah jadi JUAL atau TUTUP">
                  Garis stop
                </th>
                <th>Catatan</th>
              </tr>
            </thead>
            <tbody>
              {hold.map((d) => (
                <HoldRow key={key(d)} d={d} />
              ))}
            </tbody>
          </table>
        </div>
      ) : null}
      {list.length ? null : (
        <Empty>
          HOLD, JUAL dan TUTUP muncul di sini untuk koin di{" "}
          <Link href="/portfolio" className="text-paper underline decoration-faint underline-offset-4">
            Portfolio
          </Link>{" "}
          dan posisi futures terbuka di{" "}
          <Link href="/journal" className="text-paper underline decoration-faint underline-offset-4">
            Jurnal
          </Link>
          .
        </Empty>
      )}
    </section>
  );
}

export function Score({ card }: { card: ScoreCard }) {
  return (
    <table className="mt-2 w-full max-w-2xl">
      <tbody>
        {card.parts.map((p) => (
          <tr key={p.code} className="align-top">
            <td className="py-1 pr-4 sm:whitespace-nowrap">{p.label}</td>
            <td className="num whitespace-nowrap py-1 pr-4 text-right">
              {p.points.toFixed(1)}
              <span className="text-faint"> / {p.max}</span>
            </td>
            <td className="py-1 text-muted">{p.note}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

function PairRow({ d }: { d: Decision }) {
  const [open, setOpen] = useState(false);
  const best = d.details.best;
  return (
    <>
      <tr className="align-top">
        <td>{d.symbol.replace(/USDT$/, "")}</td>
        <td className={decisionTone(d.decision)}>{DECISION_LABEL[d.decision]}</td>
        <td className="r num">
          {best ? (
            <button
              type="button"
              aria-expanded={open}
              aria-label={`Rincian skor ${d.symbol}`}
              onClick={() => setOpen((x) => !x)}
              className="underline decoration-faint underline-offset-4 hover:decoration-paper"
            >
              {best.score.total.toFixed(0)}
            </button>
          ) : (
            <span className="text-faint">—</span>
          )}
        </td>
        <td className="min-w-72 !whitespace-normal text-muted">
          {best ? (
            <span className="text-paper">
              {best.strategy_name}
              {d.market === "futures" ? ` (${best.side})` : ""}.{" "}
            </span>
          ) : null}
          {d.reasons.join(" ")}
        </td>
        <td className={`num ${d.late ? "text-brass" : "text-muted"}`}>{when(d.data_as_of)}</td>
      </tr>
      {open && best ? (
        <tr>
          <td colSpan={5} className="bg-panel !whitespace-normal">
            <Score card={best.score} />
            <p className="mt-2 pb-1 text-xs text-muted">{best.record}</p>
          </td>
        </tr>
      ) : null}
    </>
  );
}

/** Every pair that was checked, and why it is WAIT. */
export function Pairs({ data }: { data: DecisionList }) {
  const [market, setMarket] = useState<Market>("spot");
  const [all, setAll] = useState(false);
  const pairs = data.decisions.filter((d) => d.kind === "pair" && d.market === market);
  const withSetup = pairs.filter((d) => d.details.best || d.decision !== "WAIT");
  const rows = all ? pairs : withSetup;
  return (
    <section aria-labelledby="pairs-heading" className="space-y-3">
      <div className="flex flex-wrap items-end justify-between gap-3 border-b border-rule pb-2">
        <h2 id="pairs-heading" className="heading">
          Pair yang dicek
        </h2>
        <MarketSwitch value={market} onChange={setMarket} />
      </div>
      <p className="text-muted">
        {pairs.length ? (
          <>
            {pairs.length} pair dicek tiap jam, {withSetup.length} punya setup di pengecekan terakhir. Skor minimal {data.min_score.toFixed(0)}.
          </>
        ) : (
          <>Belum ada pengecekan. Mesin mengecek semua pair setiap jam, tepat setelah candle 1 jam tutup.</>
        )}
      </p>
      {rows.length ? (
        <div className="max-h-[32rem] overflow-auto">
          <table className="grid-table">
            <thead>
              <tr>
                <th>Pair</th>
                <th>Keputusan</th>
                <th className="r">Skor</th>
                <th>Alasan</th>
                <th>Data</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((d) => (
                <PairRow key={d.symbol} d={d} />
              ))}
            </tbody>
          </table>
        </div>
      ) : null}
      {pairs.length > withSetup.length ? (
        <button
          type="button"
          onClick={() => setAll((x) => !x)}
          className="text-muted underline decoration-faint underline-offset-4 hover:text-paper"
        >
          {all ? "Tampilkan yang punya setup saja" : `Tampilkan semua ${pairs.length} pair`}
        </button>
      ) : null}
    </section>
  );
}
