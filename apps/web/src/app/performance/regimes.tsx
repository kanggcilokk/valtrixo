"use client";

import { Fragment, useState } from "react";

import type { Market } from "@/components/MarketSwitch";
import { Empty, ErrorNote, Loading } from "@/components/States";
import { Chip, Figure, Figures, Mark, Notice, Panel, type Tone } from "@/components/ui";
import { day, when } from "@/lib/format";
import { CELLS, CHECKS, earnedNow, regimeWord, signedR, table, VERDICT_WORD, type StrategyRow } from "@/lib/regimes";
import type { Permit, PermitsResponse, PermitVerdict } from "@/lib/types";
import { useApi } from "@/lib/useApi";

const TONE: Record<PermitVerdict, Tone> = { passed: "up", candidate: "brass", failed: "plain", few: "plain" };
const good = (v: PermitVerdict) => v === "passed" || v === "candidate";

/** One cell opened: what it earned, and every condition. */
function Detail({ p }: { p: Permit }) {
  const older = p.details.older;
  return (
    <div className="space-y-4">
      <p className="flex flex-wrap items-center gap-2">
        <span className="font-medium">
          {p.strategy_name}, pasar {regimeWord(p.regime).toLowerCase()}
        </span>
        <Chip tone={TONE[p.verdict]}>{VERDICT_WORD[p.verdict]}</Chip>
      </p>
      <Figures>
        <Figure name="Rata-rata per trade" value={signedR(p.mean_r)} note={`batas bawah ${signedR(p.low_r)}`} />
        <Figure name="Masuk acak" value={signedR(p.random_r)} note="koin, stop, dan kondisi sama" />
        <Figure name="Trade" value={p.trades.toLocaleString("en-US")} note={`${p.weeks} minggu, ${p.details.periods} masa pasar`} />
        <Figure name="Menang" value={p.win_rate === null ? "—" : `${(p.win_rate * 100).toFixed(0)}%`} />
        <Figure name="2020 sampai 2023" value={signedR(older?.mean_r)} note={older ? `${older.trades.toLocaleString("en-US")} trade` : "belum dihitung"} />
      </Figures>
      <ul className="space-y-1.5">
        {CHECKS.map(([code, text]) => (
          <li key={code} className="flex items-start gap-2">
            <Mark met={p.checks[code]} />
            <span className={p.checks[code] ? "" : "text-muted"}>{text}</span>
          </li>
        ))}
      </ul>
    </div>
  );
}

/** The average of one cell, coloured only when it earned; pressing it shows why. */
function CellButton({ p, name, open, toggle, left = false }: { p: Permit; name: string; open: boolean; toggle: () => void; left?: boolean }) {
  const look = p.verdict === "passed" ? "bg-up/15 font-semibold text-up" : p.verdict === "candidate" ? "bg-brass/15 font-semibold text-brass" : p.verdict === "few" ? "text-faint" : "text-muted";
  return (
    <button
      type="button"
      aria-expanded={open}
      aria-label={`${name}, pasar ${regimeWord(p.regime)}: ${VERDICT_WORD[p.verdict]}`}
      onClick={toggle}
      className={`num rounded-sm py-1 hover:text-paper ${left ? (good(p.verdict) || open ? "px-2 text-left" : "text-left") : "px-2 text-right"} ${look} ${open ? "ring-1 ring-rule-strong" : ""}`}
    >
      {p.verdict === "few" ? "—" : signedR(p.mean_r)}
      <span className="block text-xs font-normal text-faint">{p.trades.toLocaleString("en-US")}</span>
    </button>
  );
}

const kindOf = (r: StrategyRow) => `${r.mode ? "Mode" : "Strategi"}${r.side === "short" ? ", SHORT" : r.side === "both" ? ", LONG dan SHORT" : ""}`;

export function RegimesView({ market }: { market: Market }) {
  const res = useApi<PermitsResponse>("regime/permits", 60_000);
  const [open, setOpen] = useState<string | null>(null);
  const d = res.data;
  if (res.error) return <ErrorNote message={res.error} />;
  if (!d) return res.loading ? <Loading label="Memuat hasil uji" /> : null;
  const rows = table(d.permits, market);
  const now = d.now.find((n) => n.market === market);
  const today = now ? earnedNow(rows, now.trend, now.volatility) : [];
  const toggle = (r: StrategyRow, p: Permit) => {
    const id = `${r.key}:${p.regime}`;
    setOpen((was) => (was === id ? null : id));
  };
  const isNow = (regime: string) => now !== undefined && (now.trend === regime || now.volatility === regime);
  return (
    <div className="space-y-5">
      {now ? (
        <p className="max-w-3xl">
          Pasar {market === "spot" ? "Spot" : "Futures"} sekarang <span className="font-semibold">{regimeWord(now.trend).toLowerCase()}</span> dan{" "}
          <span className="font-semibold">{regimeWord(now.volatility).toLowerCase()}</span>.{" "}
          {rows.length ? (
            <span className="text-muted">
              {today.length ? `Yang pernah untung di kondisi seperti ini: ${today.map((r) => r.name).join("; ")}.` : "Belum ada strategi yang terbukti untung di kondisi seperti ini."}
            </span>
          ) : null}
        </p>
      ) : null}
      {!rows.length ? (
        <Notice tone="plain">
          <p className="text-muted">
            {d.run?.state === "running" ? (
              <>
                Sedang dihitung ({d.run.stage}). Hasil {market === "spot" ? "Spot" : "Futures"} muncul di sini setelah selesai.
              </>
            ) : d.run?.state === "failed" ? (
              <>
                Hitungan terakhir gagal, {when(d.run.updated_at)}: {d.run.error ?? "sebabnya tidak tercatat"}.
              </>
            ) : d.enabled ? (
              <>
                Belum pernah dihitung. Mulai sendiri setelah uji mingguan, atau jalankan <code>regime-tests.sh run</code> di VPS.
              </>
            ) : (
              <>
                Uji ini belum dinyalakan. Jalankan <code>bash /root/valtrixo/deploy/vps/regime-tests.sh on</code> di VPS.
              </>
            )}
          </p>
        </Notice>
      ) : (
        <Panel
          title="Strategi per kondisi pasar"
          flush
          aside={<span className="text-xs text-muted">{d.measured_at ? `Dihitung ${when(d.measured_at)}` : null}</span>}
          help={
            <>
              <p>Rata-rata hasil per trade setelah biaya, dalam R. 1R sama dengan rugi kalau kena stop. Klik angkanya untuk lihat semua syarat.</p>
              <p>Kondisi dilihat dari harga harian BTC. Naik atau turun: posisi harga terhadap EMA 20 dan 50. Bergejolak atau tenang: naik turunnya 14 hari terakhir dibanding biasanya.</p>
              <p>
                Dari sekian banyak kombinasi, beberapa pasti kelihatan untung karena kebetulan. Karena itu &ldquo;Lolos&rdquo; butuh bukti jauh lebih kuat daripada &ldquo;Untung, belum terbukti&rdquo;. Hasil ini belum
                dipakai untuk menyaring sinyal.
              </p>
            </>
          }
        >
          <table className="grid-table hidden md:table">
            <thead>
              <tr>
                <th>Strategi</th>
                {CELLS.map((c) => (
                  <th key={c.regime} className="r">
                    <span className={isNow(c.regime) ? "text-paper" : ""}>{regimeWord(c.regime)}</span>
                    {isNow(c.regime) ? <span className="block text-xs font-normal text-brass">sekarang</span> : null}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {rows.map((r) => {
                const shown = r.cells.find((c) => c && open === `${r.key}:${c.regime}`);
                return (
                  <Fragment key={r.key}>
                    <tr>
                      <td>
                        <span className="font-medium">{r.name}</span>
                        <span className="block text-xs text-faint">{kindOf(r)}</span>
                      </td>
                      {r.cells.map((p, i) => (
                        <td key={CELLS[i].regime} className="r whitespace-nowrap">
                          {p ? <CellButton p={p} name={r.name} open={shown === p} toggle={() => toggle(r, p)} /> : "—"}
                        </td>
                      ))}
                    </tr>
                    {shown ? (
                      <tr>
                        <td colSpan={CELLS.length + 1} className="bg-ground">
                          <Detail p={shown} />
                        </td>
                      </tr>
                    ) : null}
                  </Fragment>
                );
              })}
            </tbody>
          </table>
          {/* on a phone seven columns do not fit: one block per strategy instead */}
          <ul className="divide-y divide-rule md:hidden">
            {rows.map((r) => {
              const shown = r.cells.find((c) => c && open === `${r.key}:${c.regime}`);
              return (
                <li key={r.key} className="space-y-2 px-4 py-3.5">
                  <p>
                    <span className="font-medium">{r.name}</span>
                    <span className="block text-xs text-faint">{kindOf(r)}</span>
                  </p>
                  <div className="grid grid-cols-3 gap-x-2 gap-y-1.5">
                    {r.cells.map((p, i) => (
                      <div key={CELLS[i].regime} className="flex flex-col items-start">
                        <span className={`text-xs ${isNow(CELLS[i].regime) ? "font-semibold text-paper" : "text-muted"}`}>{regimeWord(CELLS[i].regime)}</span>
                        {p ? <CellButton p={p} name={r.name} open={shown === p} toggle={() => toggle(r, p)} left /> : null}
                      </div>
                    ))}
                  </div>
                  {shown ? (
                    <div className="rounded-sm bg-ground p-3">
                      <Detail p={shown} />
                    </div>
                  ) : null}
                </li>
              );
            })}
          </ul>
          <div className="flex flex-wrap gap-x-5 gap-y-2 border-t border-rule px-4 py-3 text-xs text-muted md:px-5">
            <span>
              <Chip tone="up">hijau</Chip> lolos semua syarat
            </span>
            <span>
              <Chip tone="brass">kuning</Chip> untung, belum terbukti
            </span>
            <span>Angka kecil: jumlah trade. Garis: contohnya kurang.</span>
            {d.data_from && d.data_to ? (
              <span>
                Data {day(d.data_from)} sampai {day(d.data_to)}.
              </span>
            ) : null}
          </div>
        </Panel>
      )}
      {rows.length && !rows.some((r) => r.cells.some((c) => c && good(c.verdict))) ? <Empty>Belum ada kombinasi yang untung di semua syarat awal.</Empty> : null}
    </div>
  );
}
