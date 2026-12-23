"use client";

import { EquityChart } from "@/components/EquityChart";
import type { Market } from "@/components/MarketSwitch";
import { ErrorNote, Loading } from "@/components/States";
import { Figure, Figures, Notice, Panel } from "@/components/ui";
import { rText, TIER_LABEL, TIER_TONE } from "@/lib/decisions";
import { when } from "@/lib/format";
import type { EngineReport, PaperResults, RecordsResponse, SignalPerformance, StrategyRecord } from "@/lib/types";
import { useApi } from "@/lib/useApi";

const share = (v: number | null | undefined) => (v == null ? "—" : `${(v * 100).toFixed(0)}%`);
const pct = (v: number | null | undefined) => (v == null ? "—" : `${v > 0 ? "+" : ""}${v.toFixed(1)}%`);
const tone = (v: number | null | undefined) => (v == null || v === 0 ? "" : v > 0 ? "text-up" : "text-down");
const day = (v: string | number | null) =>
  v == null ? "—" : new Date(v).toLocaleDateString("id-ID", { day: "numeric", month: "short", year: "numeric" });

/* ------------------------------------------------------------------------------------ paper results */
function Paper({ p, market }: { p: SignalPerformance; market: Market }) {
  const r: PaperResults = p.markets[market];
  const done = p.days != null && p.days >= p.paper_days;
  const strategies = p.strategies.filter((s) => s.market === market);
  return (
    <Panel
      title="Paper trading mesin lama"
      help={
        <p>
          1R = uang yang hilang kalau kena stop loss, biaya sudah termasuk. Paper trading {p.paper_days} hari terlalu pendek untuk membuktikan apa pun; gunanya memastikan mesinnya
          jalan benar dan mirip dengan ujinya di histori.
        </p>
      }
    >
      <p className="max-w-3xl text-muted">
        {p.started_at == null
          ? "Belum mulai. Mulai dihitung setelah mesin nyala dan rekam jejak strategi selesai dihitung."
          : `Mulai ${when(p.started_at)}, ${done ? `sudah lewat ${p.paper_days} hari` : `hari ke-${Math.floor(p.days ?? 0) + 1} dari ${p.paper_days}`}. Aturan mesin versi ${p.engine_version} tidak diubah selama masa ini.`}
      </p>
      <Figures>
        <Figure name="Total hasil" value={rText(r.total_r)} tone={tone(r.total_r)} />
        <Figure name="Penurunan terdalam" value={r.max_drawdown_r ? rText(-r.max_drawdown_r) : "—"} />
        <Figure name="Trade selesai" value={r.trades} />
        <Figure name="Sinyal" value={r.signals} note={`${r.waiting} menunggu, ${r.running} jalan`} />
        <Figure name="Tidak sempat entry" value={r.no_entry} />
        {r.enough ? (
          <>
            <Figure name="Win rate" value={share(r.win_rate)} />
            <Figure name="Profit factor" value={r.profit_factor?.toFixed(2) ?? "—"} />
            <Figure name="Rata-rata per trade" value={rText(r.mean_r)} tone={tone(r.mean_r)} note={`paling buruk ${rText(r.low_r)}`} />
          </>
        ) : null}
      </Figures>
      {!r.enough ? (
        <p className="max-w-3xl text-brass">
          Sampel belum cukup: {r.trades} dari {p.needed} trade. Win rate dan rata-rata baru ditampilkan setelah itu.
        </p>
      ) : null}
      {strategies.length ? <p className="num max-w-3xl text-muted">Per strategi: {strategies.map((s) => `${s.name} ${s.trades} trade ${rText(s.total_r)}`).join(", ")}.</p> : null}
    </Panel>
  );
}

/* -------------------------------------------------------------------------------- test on history */
function Report({ r }: { r: EngineReport }) {
  const rows: [string, { trades?: number; mean_r?: number | null; low_r?: number | null; win_rate?: number | null; return_pct?: number; max_drawdown_pct?: number }][] = [
    ["Mesin keputusan", r.engine],
    ["Ambil semua setup", r.every_setup],
    ["Beli dan simpan BTC", r.hold_btc],
    ["Beli semua koin rata", r.hold_basket],
  ];
  const low = r.engine.low_r;
  return (
    <>
      <p className="max-w-3xl">
        {day(r.from)} sampai {day(r.to)}, {r.coins} koin ({r.delisted_coins} sudah delisting), risiko {r.risk_pct}% per trade, maksimal {r.max_open} posisi
        {r.max_value != null ? ` yang nilainya paling banyak ${+r.max_value.toFixed(2)}x modal` : ""}. Tiap bulan mesin hanya boleh tahu hasil sebelum bulan itu.{" "}
        {low == null ? null : low > 0 ? (
          <span className="text-up">Untung rata-rata di atas 0 bahkan di batas bawah 95%.</span>
        ) : (r.engine.mean_r ?? 0) <= 0 ? (
          <span className="text-down">Tidak ada keunggulan: rata-rata per trade {rText(r.engine.mean_r)}.</span>
        ) : (
          <span className="text-brass">Belum terbukti: di batas bawah 95% rata-ratanya {rText(low)}, jadi hasilnya bisa saja kebetulan.</span>
        )}
      </p>
      <div className="-mx-4 overflow-x-auto border-y border-rule md:-mx-5">
        <table className="grid-table stack">
          <thead>
            <tr>
              <th>Cara</th>
              <th className="r">Hasil</th>
              <th className="r">Penurunan terdalam</th>
              <th className="r">Trade</th>
              <th className="r">Win rate</th>
              <th className="r">Rata-rata per trade</th>
              <th className="r">Batas bawah 95%</th>
            </tr>
          </thead>
          <tbody className="num">
            {rows.map(([name, x]) => (
              <tr key={name}>
                <td>{name}</td>
                <td data-label="Hasil" className={`r ${tone(x.return_pct)}`}>{pct(x.return_pct)}</td>
                <td data-label="Penurunan terdalam" className="r">{x.max_drawdown_pct == null ? "—" : `-${x.max_drawdown_pct.toFixed(1)}%`}</td>
                <td data-label="Trade" className="r">{x.trades ?? "—"}</td>
                <td data-label="Win rate" className="r">{share(x.win_rate)}</td>
                <td data-label="Rata-rata per trade" className="r">{rText(x.mean_r)}</td>
                <td data-label="Batas bawah 95%" className="r">{rText(x.low_r)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {r.curve.length > 1 ? (
        <figure>
          <figcaption className="pb-2 font-medium">Saldo mesin di uji histori (%)</figcaption>
          <EquityChart points={r.curve} start={0} />
        </figure>
      ) : null}
      {!r.delisted_known ? (
        <p className="max-w-3xl text-xs text-brass">Daftar koin delisting tidak bisa diambil, jadi hasil uji ini bisa terlalu bagus.</p>
      ) : null}
    </>
  );
}

/* ------------------------------------------------------------------------------- strategy records */
function Records({ rows, market }: { rows: StrategyRecord[]; market: Market }) {
  return (
    <div className="overflow-x-auto">
      <table className="grid-table stack">
        <thead>
          <tr>
            <th>Strategi</th>
            {market === "futures" ? <th>Arah</th> : null}
            <th>Status</th>
            <th className="r">Trade</th>
            <th className="r">Minggu</th>
            <th className="r">Win rate</th>
            <th className="r">Profit factor</th>
            <th className="r">Rata-rata per trade</th>
            <th className="r">Batas bawah 95%</th>
          </tr>
        </thead>
        <tbody className="num">
          {rows.map((r) => (
            <tr key={r.strategy_key}>
              <td>{r.name}</td>
              {market === "futures" ? <td data-label="Arah" className={r.side === "short" ? "text-down" : "text-up"}>{r.side}</td> : null}
              <td data-label="Status" className={TIER_TONE[r.tier]}>{TIER_LABEL[r.tier]}</td>
              <td data-label="Trade" className="r">{r.trades.toLocaleString("en-US")}</td>
              <td data-label="Minggu" className="r">{r.weeks}</td>
              <td data-label="Win rate" className="r">{share(r.win_rate)}</td>
              <td data-label="Profit factor" className="r">{r.profit_factor?.toFixed(2) ?? "—"}</td>
              <td data-label="Rata-rata per trade" className={`r ${tone(r.mean_r)}`}>{rText(r.mean_r)}</td>
              <td data-label="Batas bawah 95%" className="r text-muted">{rText(r.low_r)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function Evaluation({ e }: { e: RecordsResponse["evaluation"] }) {
  if (!e || e.state === "done") return null;
  return (
    <p className={`${e.state === "running" ? "" : "text-brass"}`}>
      {e.state === "running" ? `Sedang dihitung: ${e.stage}.` : `Perhitungan terakhir gagal: ${e.error ?? e.stage}`}
    </p>
  );
}

export function SignalPerformanceView({ market }: { market: Market }) {
  const perf = useApi<SignalPerformance>("performance/signals", 60_000);
  const records = useApi<RecordsResponse>("decisions/records", 30_000);
  const m = records.data?.markets.find((x) => x.market === market);
  return (
    <div className="space-y-5">
      <Notice>
        <p>Mesin lama v1.0. Di uji histori belum untung setelah biaya, jadi sinyalnya cuma dicatat dan jangan diikuti.</p>
      </Notice>
      {perf.error ? <ErrorNote message={perf.error} /> : null}
      {perf.loading && !perf.data ? <Loading label="Memuat hasil sinyal" /> : null}
      {perf.data ? <Paper p={perf.data} market={market} /> : null}

      <Panel title="Uji mesin di histori">
        {records.error ? <ErrorNote message={records.error} /> : null}
        {records.data ? <Evaluation e={records.data.evaluation} /> : null}
        {m?.report ? (
          <Report r={m.report} />
        ) : records.data ? (
          <p className="max-w-3xl text-muted">
            Belum pernah dihitung. Jadwalnya tiap minggu setelah training forecast, atau jalankan <code>systemctl start --no-block valtrixo-evaluate</code> di VPS.
          </p>
        ) : null}
      </Panel>

      {m?.records.length ? (
        <Panel
          title="Rekam jejak strategi"
          flush
          help={
            <>
              <p>
                Tiap setup 2 tahun terakhir ({day(m.data_from)} sampai {day(m.data_to)}) dihitung dengan aturan exit mesin dan biaya sungguhan. Strategi yang rugi atau datanya kurang
                tidak boleh mengeluarkan sinyal.
              </p>
              <p>
                Lolos: rata-ratanya di atas 0 bahkan di batas bawah 95%. Percobaan: rata-ratanya di atas 0, tapi bisa jadi kebetulan. Dihitung{" "}
                {m.measured_at ? when(m.measured_at) : "—"}, berlaku 30 hari.
              </p>
            </>
          }
        >
          <Records rows={m.records} market={market} />
        </Panel>
      ) : null}
    </div>
  );
}
