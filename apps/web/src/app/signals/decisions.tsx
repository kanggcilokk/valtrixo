"use client";

import { useState } from "react";

import { MarketSwitch, type Market } from "@/components/MarketSwitch";
import { DECISION_LABEL, decisionTone } from "@/lib/decisions";
import { when } from "@/lib/format";
import type { Decision, DecisionList, RecordsResponse, ScoreCard } from "@/lib/types";
import { useApi } from "@/lib/useApi";

/** Why the old engine gives no signal yet: the strategy records are missing. */
export function EngineNote({ d }: { d: DecisionList }) {
  const missing = !(d.records_ready.spot || d.records_ready.futures);
  const records = useApi<RecordsResponse>(missing ? "decisions/records" : null, 20_000);
  if (!missing) return null;
  const run = records.data?.evaluation;
  return (
    <div className="border-l-2 border-brass py-1 pl-4">
      <p>Belum ada sinyal dari mesin ini: rekam jejak strategi belum dihitung.</p>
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
