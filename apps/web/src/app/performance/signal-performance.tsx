"use client";

import { EquityChart } from "@/components/EquityChart";
import type { Market } from "@/components/MarketSwitch";
import { ErrorNote, Loading } from "@/components/States";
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
  const cells: [string, string, string?][] = [
    ["Sinyal", String(r.signals)],
    ["Menunggu / jalan", `${r.waiting} / ${r.running}`],
    ["Tidak sempat entry", String(r.no_entry)],
    ["Trade selesai", String(r.trades)],
    ["Total hasil", rText(r.total_r), tone(r.total_r)],
    ["Penurunan terdalam", r.max_drawdown_r ? rText(-r.max_drawdown_r) : "—"],
  ];
  if (r.enough) {
    cells.push(
      ["Win rate", share(r.win_rate)],
      ["Profit factor", r.profit_factor?.toFixed(2) ?? "—"],
      ["Rata-rata per trade", `${rText(r.mean_r)} (paling buruk ${rText(r.low_r)})`, tone(r.mean_r)],
    );
  }
  return (
    <section aria-labelledby="paper-heading">
      <h2 id="paper-heading" className="heading border-b border-rule pb-2">
        Paper trading
      </h2>
      <p className="mt-3 max-w-4xl">
        {p.started_at == null ? (
          <span className="text-muted">Belum mulai. Mulai dihitung setelah mesin nyala dan rekam jejak strategi selesai dihitung.</span>
        ) : (
          <>
            Mulai {when(p.started_at)}, {done ? `sudah lewat ${p.paper_days} hari` : `hari ke-${Math.floor(p.days ?? 0) + 1} dari ${p.paper_days}`}. Aturan mesin versi{" "}
            {p.engine_version} tidak diubah selama masa ini.
          </>
        )}
      </p>
      <dl className="num mt-4 grid grid-cols-2 gap-x-8 gap-y-4 sm:grid-cols-3 lg:grid-cols-6">
        {cells.map(([k, v, t]) => (
          <div key={k}>
            <dt className="text-muted">{k}</dt>
            <dd className={`text-md ${t ?? ""}`}>{v}</dd>
          </div>
        ))}
      </dl>
      {!r.enough ? (
        <p className="mt-3 text-brass">
          Sampel belum cukup: {r.trades} dari {p.needed} trade. Win rate dan rata-rata baru ditampilkan setelah itu.
        </p>
      ) : null}
      {strategies.length ? (
        <p className="num mt-3 text-muted">
          Per strategi: {strategies.map((s) => `${s.name} ${s.trades} trade ${rText(s.total_r)}`).join(", ")}.
        </p>
      ) : null}
      <p className="mt-3 max-w-4xl text-xs text-faint">
        1R = uang yang hilang kalau kena stop loss, biaya sudah termasuk. Paper trading {p.paper_days} hari terlalu pendek untuk membuktikan apa pun; gunanya
        memastikan mesinnya jalan benar dan mirip dengan ujinya di histori.
      </p>
    </section>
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
      <p className="mt-3 max-w-4xl">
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
      <div className="overflow-x-auto">
        <table className="grid-table mt-3">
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
                <td className={`r ${tone(x.return_pct)}`}>{pct(x.return_pct)}</td>
                <td className="r">{x.max_drawdown_pct == null ? "—" : `-${x.max_drawdown_pct.toFixed(1)}%`}</td>
                <td className="r">{x.trades ?? "—"}</td>
                <td className="r">{share(x.win_rate)}</td>
                <td className="r">{rText(x.mean_r)}</td>
                <td className="r">{rText(x.low_r)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {r.curve.length > 1 ? (
        <figure className="mt-5">
          <figcaption className="pb-2 text-muted">Saldo mesin di uji histori (%)</figcaption>
          <EquityChart points={r.curve} start={0} />
        </figure>
      ) : null}
      {!r.delisted_known ? (
        <p className="mt-2 max-w-4xl text-xs text-brass">Daftar koin delisting tidak bisa diambil, jadi hasil uji ini bisa terlalu bagus.</p>
      ) : null}
    </>
  );
}

/* ------------------------------------------------------------------------------- strategy records */
function Records({ rows, market }: { rows: StrategyRecord[]; market: Market }) {
  return (
    <div className="overflow-x-auto">
      <table className="grid-table mt-3">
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
              {market === "futures" ? <td className={r.side === "short" ? "text-down" : "text-up"}>{r.side}</td> : null}
              <td className={TIER_TONE[r.tier]}>{TIER_LABEL[r.tier]}</td>
              <td className="r">{r.trades.toLocaleString("en-US")}</td>
              <td className="r">{r.weeks}</td>
              <td className="r">{share(r.win_rate)}</td>
              <td className="r">{r.profit_factor?.toFixed(2) ?? "—"}</td>
              <td className={`r ${tone(r.mean_r)}`}>{rText(r.mean_r)}</td>
              <td className="r text-muted">{rText(r.low_r)}</td>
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
    <p className={`mt-3 ${e.state === "running" ? "" : "text-brass"}`}>
      {e.state === "running" ? `Sedang dihitung: ${e.stage}.` : `Perhitungan terakhir gagal: ${e.error ?? e.stage}`}
    </p>
  );
}

export function SignalPerformanceView({ market }: { market: Market }) {
  const perf = useApi<SignalPerformance>("performance/signals", 60_000);
  const records = useApi<RecordsResponse>("decisions/records", 30_000);
  const m = records.data?.markets.find((x) => x.market === market);
  return (
    <div className="space-y-12">
      {perf.error ? <ErrorNote message={perf.error} /> : null}
      {perf.loading && !perf.data ? <Loading label="Memuat hasil sinyal" /> : null}
      {perf.data ? <Paper p={perf.data} market={market} /> : null}

      <section aria-labelledby="report-heading">
        <h2 id="report-heading" className="heading border-b border-rule pb-2">
          Uji mesin di histori
        </h2>
        {records.error ? <ErrorNote message={records.error} /> : null}
        {records.data ? <Evaluation e={records.data.evaluation} /> : null}
        {m?.report ? (
          <Report r={m.report} />
        ) : records.data ? (
          <p className="mt-3 text-muted">
            Belum pernah dihitung. Jadwalnya tiap minggu setelah training forecast, atau jalankan <code>systemctl start --no-block valtrixo-evaluate</code> di VPS.
          </p>
        ) : null}
      </section>

      {m?.records.length ? (
        <section aria-labelledby="records-heading">
          <h2 id="records-heading" className="heading border-b border-rule pb-2">
            Rekam jejak strategi
          </h2>
          <p className="mt-3 max-w-4xl text-muted">
            Tiap setup 2 tahun terakhir ({day(m.data_from)} sampai {day(m.data_to)}) dihitung dengan aturan exit mesin dan biaya sungguhan. Strategi yang rugi
            atau datanya kurang tidak boleh mengeluarkan sinyal.
          </p>
          <Records rows={m.records} market={market} />
          <p className="mt-3 max-w-4xl text-xs text-faint">
            Lolos: rata-ratanya di atas 0 bahkan di batas bawah 95%. Percobaan: rata-ratanya di atas 0, tapi bisa jadi kebetulan. Dihitung{" "}
            {m.measured_at ? when(m.measured_at) : "—"}, berlaku 30 hari.
          </p>
        </section>
      ) : null}
    </div>
  );
}
