"use client";

import { useState } from "react";

import { MarketSwitch, type Market } from "@/components/MarketSwitch";
import { Notice, Panel } from "@/components/ui";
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
    <Notice>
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
    </Notice>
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
        <td className="font-medium">{d.symbol.replace(/USDT$/, "")}</td>
        <td data-label="Keputusan" className={decisionTone(d.decision)}>{DECISION_LABEL[d.decision]}</td>
        <td className="r num" data-label="Skor">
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
        <td className="min-w-72 !whitespace-normal text-muted" data-label="Alasan">
          <span>
          {best ? (
            <span className="text-paper">
              {best.strategy_name}
              {d.market === "futures" ? ` (${best.side})` : ""}.{" "}
            </span>
          ) : null}
          {d.reasons.join(" ")}
          </span>
        </td>
        <td data-label="Data" className={`num ${d.late ? "text-brass" : "text-muted"}`}>{when(d.data_as_of)}</td>
      </tr>
      {open && best ? (
        <tr>
          <td colSpan={5} className="bg-ground !whitespace-normal">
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
    <Panel title="Pair yang dicek" flush aside={<MarketSwitch value={market} onChange={setMarket} />}>
      <div className="flex flex-wrap items-center justify-between gap-x-6 gap-y-2 px-4 py-3 md:px-5">
        <p className="text-muted">
          {pairs.length ? (
            <>
              {withSetup.length} dari {pairs.length} pair punya setup. Skor minimal {data.min_score.toFixed(0)}, dicek tiap jam.
            </>
          ) : (
            <>Belum ada pengecekan. Semua pair dicek setiap candle 1 jam tutup.</>
          )}
        </p>
        {pairs.length > withSetup.length ? (
          <button type="button" onClick={() => setAll((x) => !x)} className="text-muted underline decoration-faint underline-offset-4 hover:text-paper">
            {all ? "Yang punya setup saja" : `Tampilkan semua ${pairs.length} pair`}
          </button>
        ) : null}
      </div>
      {rows.length ? (
        <div className="max-h-[32rem] overflow-auto border-t border-rule">
          <table className="grid-table stack">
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
    </Panel>
  );
}
