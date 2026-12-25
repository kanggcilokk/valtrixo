"use client";

import { ErrorNote, Loading } from "@/components/States";
import { Chip, Figure, Figures, More, Panel } from "@/components/ui";
import { when } from "@/lib/format";
import type { RiskDirection, RiskEngineOverview, RiskPosition, RiskResults } from "@/lib/types";
import { useApi } from "@/lib/useApi";

import { STATE_WORDS } from "../signals/signals-view";

const SOURCE: Record<RiskPosition["source"], string> = { journal: "Jurnal", portfolio: "Portfolio", signal: "Sinyal terkirim" };
const coin = (symbol: string) => symbol.replace(/USDT$/, "");

/** What one direction may still lose: used, limit, and what uses it. */
function Direction({ d, on }: { d: RiskDirection; on: boolean }) {
  const used = Number(d.used_pct);
  const limit = Number(d.limit_pct);
  const full = used >= limit;
  const word = d.side === "short" ? "SHORT" : "LONG";
  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-baseline justify-between gap-x-4 gap-y-1">
        <h3 className="flex items-center gap-2">
          <Chip tone={d.side === "short" ? "down" : "up"}>{word}</Chip>
          {d.side === "long" ? <span className="text-xs text-muted">termasuk Spot</span> : null}
        </h3>
        <p className="num">
          <span className={`text-md font-medium ${full ? "text-brass" : ""}`}>{d.used_pct}%</span>
          <span className="text-muted"> dari batas {d.limit_pct}% modal</span>
        </p>
      </div>
      <div aria-hidden className="h-1.5 overflow-hidden rounded-full bg-rule">
        <div className={`h-full ${full ? "bg-brass" : "bg-paper"}`} style={{ width: `${Math.min(100, limit > 0 ? (used / limit) * 100 : 0)}%` }} />
      </div>
      {d.holds.map((h) => (
        <p key={h.code} className="text-brass">
          Sinyal {word} {on ? "" : "akan "}ditahan. {h.text}
        </p>
      ))}
      {d.positions.length ? (
        <ul className="num space-y-1">
          {d.positions.map((p, i) => (
            <li key={`${p.source}-${p.symbol}-${p.ref ?? i}`} className="flex flex-wrap justify-between gap-x-4">
              <span>
                {coin(p.symbol)} <span className="text-muted">{SOURCE[p.source]}, {p.market === "spot" ? "Spot" : "Futures"}</span>
              </span>
              <span className={p.risk === null ? "text-brass" : ""}>{p.risk === null ? "Risiko belum diketahui" : `${p.risk} USDT (${p.risk_pct}%)`}</span>
            </li>
          ))}
        </ul>
      ) : (
        <p className="text-muted">Belum ada posisi {word}.</p>
      )}
    </div>
  );
}

function results(r: RiskResults): string {
  if (!r.signals) return "belum ada";
  const seen = `${r.signals} sinyal, ${r.finished} selesai`;
  return r.enough && r.average_r !== null ? `${seen}, rata-rata ${r.average_r > 0 ? "+" : ""}${r.average_r}R` : `${seen}, belum cukup untuk dinilai`;
}

export function RiskEnginePanel({ data, error, loading }: { data: RiskEngineOverview | null; error: string | null; loading: boolean }) {
  if (error) return <ErrorNote message={error} />;
  if (!data) return loading ? <Loading /> : null;
  const { daily, exposure } = data;
  const lost = Number(daily.lost);
  return (
    <Panel
      title="Risk Engine"
      aside={<Chip tone={data.enabled ? "up" : "plain"}>{data.enabled ? "Nyala" : "Mati"}</Chip>}
      help={
        <>
          <p>Sebelum sinyal live dikirim, Risk Engine memeriksa batasmu. Yang tidak muat ditahan: tidak dikirim, tapi tetap dicatat dan diikuti sampai selesai. Trade PAPER tidak tersentuh.</p>
          <p>Risiko satu posisi adalah ruginya kalau kena stop loss, termasuk biaya. LONG dan SHORT dihitung terpisah. Koin jangka pendek di Portfolio memakai harga invalidasinya, koin jangka panjang tidak dihitung.</p>
          <p>Rugi hari ini cuma dari trade Jurnal yang sudah ditutup sejak 07.00 WIB. Sinyal yang baru dikirim ikut memakai jatah selama 4 jam, atau sampai kamu catat.</p>
        </>
      }
    >
      {!data.enabled ? <p className="text-muted">Masih mati, jadi belum ada sinyal yang ditahan. Angka di bawah ini yang akan dipakai kalau dinyalakan.</p> : null}
      <div className="grid gap-x-10 gap-y-6 md:grid-cols-2">
        {data.directions.map((d) => (
          <Direction key={d.side} d={d} on={data.enabled} />
        ))}
      </div>
      <Figures>
        <Figure name="Rugi hari ini" value={`${daily.lost} USDT`} note={`batas ${daily.limit} USDT (${daily.limit_pct}%)`} tone={lost > 0 && lost >= Number(daily.limit) ? "text-down" : ""} />
        <Figure name="Rugi berjalan" value={`${daily.open_losses} USDT`} note="cuma peringatan" />
        <Figure name="Eksposur" value={`${exposure.pct}%`} note={`batas ${exposure.limit_pct}%`} />
        {exposure.long_term_coins.length ? <Figure name="Jangka panjang" value={`${exposure.long_term} USDT`} note={`${exposure.long_term_coins.join(", ")}, tidak dihitung`} /> : null}
      </Figures>
      {data.warnings.length ? (
        <ul className="space-y-1 text-brass">
          {data.warnings.map((w) => (
            <li key={w}>{w}</li>
          ))}
        </ul>
      ) : null}
      {data.signals.length ? (
        <More label={`Sinyal yang sudah diperiksa (${data.results.held.signals} ditahan)`}>
          <p className="text-muted">
            Ditahan: {results(data.results.held)}. Lolos: {results(data.results.passed)}.
          </p>
          <ul className="divide-y divide-rule">
            {data.signals.map((s) => (
              <li key={s.id} className="space-y-1 py-2.5">
                <p className="flex flex-wrap items-center gap-x-3 gap-y-1">
                  <Chip tone={s.held ? "brass" : "plain"}>{s.held ? "Ditahan" : "Lolos"}</Chip>
                  <span className="font-medium">
                    {s.market === "spot" ? "BUY" : s.side.toUpperCase()} {coin(s.symbol)}
                  </span>
                  <span className="num text-muted">
                    {s.strategy_name}, {when(s.at)}
                  </span>
                  <span className="num ml-auto text-muted">
                    {STATE_WORDS[s.state]}
                    {s.result_r !== null ? `, ${Number(s.result_r) > 0 ? "+" : ""}${Number(s.result_r).toFixed(2)}R` : ""}
                  </span>
                </p>
                {s.reasons.map((r) => (
                  <p key={r.code} className="max-w-3xl text-muted">
                    {r.text}
                  </p>
                ))}
              </li>
            ))}
          </ul>
        </More>
      ) : null}
    </Panel>
  );
}

export function useRiskEngine() {
  return useApi<RiskEngineOverview>("risk/engine", 60_000);
}
