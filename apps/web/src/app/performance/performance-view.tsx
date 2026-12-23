"use client";

import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { Fragment, useState } from "react";

import { MarketSwitch, type Market } from "@/components/MarketSwitch";
import { PageHeader } from "@/components/PageHeader";
import { Empty, ErrorNote, Loading } from "@/components/States";
import { HORIZONS, HORIZON_LABEL, MODEL_LABEL, REASON_TEXT, REGIME_LABEL, signedPct } from "@/lib/forecast";
import { when } from "@/lib/format";
import type { ForecastModelRow, ForecastPerformance, ForecastPerformanceRow, ModelsStatus } from "@/lib/types";
import { useApi } from "@/lib/useApi";

import { ModesView } from "./modes";
import { SignalPerformanceView } from "./signal-performance";

const PERIODS = [
  { days: 7, label: "7 hari" },
  { days: 30, label: "30 hari" },
  { days: 90, label: "90 hari" },
  { days: 365, label: "1 tahun" },
];

function num(v: number | null, digits = 1, suffix = "%"): string {
  return v == null ? "—" : `${v.toFixed(digits)}${suffix}`;
}

function Row({ r, min, target, regime }: { r: ForecastPerformanceRow; min: number; target: number; regime: boolean }) {
  const off = r.coverage_pct != null && Math.abs(r.coverage_pct - target) > 7;
  const baseline = r.model === "random_walk";
  return (
    <tr>
      <td className="whitespace-nowrap">
        {MODEL_LABEL[r.model] ?? r.model}
        {r.status === "candidate" ? <span className="ml-2 text-xs text-faint">diuji, belum dipakai</span> : null}
        {r.status === "active" ? <span className="ml-2 text-xs text-muted">dipakai</span> : null}
      </td>
      {regime ? <td className="whitespace-nowrap text-muted">{r.regime ? (REGIME_LABEL[r.regime] ?? r.regime) : "—"}</td> : null}
      <td className="r num">{r.scored.toLocaleString("en-US")}</td>
      <td className={`r num ${r.enough ? "" : "text-brass"}`}>{r.times}</td>
      {r.enough ? (
        <>
          <td className={`r num ${off ? "text-brass" : ""}`}>{num(r.coverage_pct)}</td>
          <td className="r num">{num(r.mae_pct, 2)}</td>
          <td className="r num">{num(r.rmse_pct, 2)}</td>
          <td className={`r num ${!baseline && r.skill_pct != null ? (r.skill_pct > 0 ? "text-up" : "text-down") : "text-muted"}`}>
            {baseline ? "patokan" : signedPct(r.skill_pct)}
          </td>
          <td className="r num whitespace-nowrap">
            {r.directional === 0 ? (
              <span className="text-faint">tanpa arah</span>
            ) : r.direction_enough ? (
              <>
                {num(r.direction_accuracy_pct)}
                <span className="block text-xs text-faint">
                  vs {num(r.always_one_way_pct)} · {r.directional.toLocaleString("en-US")} kali
                </span>
              </>
            ) : (
              <span className="text-brass">
                belum cukup ({r.directional_times}/{min})
              </span>
            )}
          </td>
        </>
      ) : (
        <td colSpan={5} className="text-brass">
          sampel belum cukup ({r.times} dari {min} waktu)
          {r.scored === 0 && r.open > 0 ? <span className="text-faint"> · {r.open.toLocaleString("en-US")} forecast masih berjalan</span> : null}
        </td>
      )}
    </tr>
  );
}

const share = (v: number | null) => (v == null ? "—" : `${(v * 100).toFixed(1)}%`);
const day = (iso: string | number | null) =>
  iso == null ? "—" : new Date(iso).toLocaleDateString("id-ID", { day: "numeric", month: "short", year: "numeric" });
const why = (codes: string[]) => codes.map((c) => REASON_TEXT[c] ?? c).join("; ");

function TrainingLine({ status }: { status: ModelsStatus }) {
  const t = status.training;
  if (!status.enabled) {
    return (
      <p className="text-muted">
        Model belum dinyalakan. Set <code>FORECAST_MODEL_ENABLED=true</code> di <code>.env</code> backend, restart worker, lalu jalankan training pertama.
      </p>
    );
  }
  if (!t) return <p className="text-muted">Belum pernah training. Jadwalnya tiap minggu, atau jalankan sendiri di VPS.</p>;
  if (t.state === "running") {
    return (
      <p>
        Training sedang berjalan: <span className="num">{t.stage}</span>
        {t.started_at ? <span className="text-muted"> (mulai {when(t.started_at)})</span> : null}
      </p>
    );
  }
  if (t.state === "done") return <p className="text-muted">Training terakhir selesai {t.finished_at ? when(t.finished_at) : ""}.</p>;
  return (
    <p className="text-brass">
      {t.state === "interrupted" ? `Training terakhir terputus di: ${t.stage}.` : `Training terakhir gagal: ${t.error}`} Model sebelumnya tetap dipakai
      sampai umurnya 30 hari.
    </p>
  );
}

/** What each trained model scored on data it had not seen, and why it is or is not used. */
function ModelCheck({ market }: { market: Market }) {
  const status = useApi<ModelsStatus>("forecasts/training", 15_000);
  const models = useApi<ForecastModelRow[]>("forecasts/models?current=true", 120_000);
  const rows = HORIZONS.flatMap((h) => {
    const m = models.data?.find((x) => x.market === market && x.horizon === h && x.validation);
    return m?.validation ? [{ m, v: m.validation }] : [];
  });
  const blind = rows.some(({ m }) => m.params.delisted_known === false);
  return (
    <section aria-labelledby="model-check" className="mt-12 border-t border-rule pt-6">
      <h2 id="model-check" className="heading pb-2">
        Uji model sebelum dipakai
      </h2>
      {status.error ? <ErrorNote message={status.error} /> : null}
      {models.error ? <ErrorNote message={models.error} /> : null}
      {status.data ? <TrainingLine status={status.data} /> : null}
      {rows.length ? (
        <>
          <div className="overflow-x-auto">
            <table className="grid-table mt-4">
              <thead>
                <tr>
                  <th>Horizon</th>
                  <th>Hasil</th>
                  <th className="r" title="Pinball loss dibanding random walk; di dalam kurung batas bawah 95%">
                    Lebih baik dari patokan
                  </th>
                  <th className="r">Masuk rentang</th>
                  <th>Arah</th>
                  <th className="r">Diuji pada</th>
                </tr>
              </thead>
              <tbody>
                {rows.map(({ m, v }) => (
                  <tr key={m.horizon} className="align-top">
                    <td className="whitespace-nowrap">{HORIZON_LABEL[m.horizon]}</td>
                    <td className="min-w-44">
                      {v.passed ? <span className="text-up">dipakai</span> : <span className="text-brass">tidak dipakai</span>}
                      {v.reasons.length ? <span className="block text-xs text-muted">{why(v.reasons)}</span> : null}
                    </td>
                    <td className="r num whitespace-nowrap">
                      {signedPct(v.skill_pct)}
                      <span className="block text-xs text-faint">paling buruk {signedPct(v.skill_low_pct)}</span>
                    </td>
                    <td className="r num whitespace-nowrap">
                      {share(v.coverage)}
                      <span className="block text-xs text-faint">patokan {share(v.base_coverage)}</span>
                    </td>
                    <td className="min-w-52">
                      {v.direction_passed ? <span className="text-up">terbukti</span> : <span className="text-muted">belum terbukti</span>}
                      {v.claims ? (
                        <span className="num block text-xs text-faint">
                          benar {share(v.direction_accuracy)}, menebak satu arah terus {share(v.always_one_way)}
                        </span>
                      ) : null}
                      {v.direction_reasons.length ? <span className="block text-xs text-muted">{why(v.direction_reasons)}</span> : null}
                    </td>
                    <td className="r num whitespace-nowrap">
                      {v.forecasts.toLocaleString("en-US")} forecast
                      <span className="block text-xs text-faint">
                        {day(v.test_from)} – {day(v.test_to)}
                      </span>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <p className="mt-3 max-w-4xl text-xs text-faint">
            Model dilatih {day(rows[0].m.created_at)} dari {String(rows[0].m.params.coins ?? "—")} koin, termasuk {String(rows[0].m.params.delisted_coins ?? 0)}{" "}
            yang sudah delisting. Hasil uji berasal dari periode yang tidak dipakai untuk melatih model. &quot;Paling buruk&quot; adalah batas bawah 95%;
            kalau di bawah 0, keunggulannya bisa jadi kebetulan. Ini hasil uji di masa lalu, bukan jaminan ke depan.
          </p>
          {blind ? (
            <p className="mt-2 max-w-4xl text-xs text-brass">
              Daftar koin yang sudah delisting tidak bisa diambil saat training, jadi hasil uji ini bisa terlalu bagus.
            </p>
          ) : null}
        </>
      ) : null}
    </section>
  );
}

const VIEWS = [
  { key: "prediksi", label: "Prediksi harga" },
  { key: "sinyal", label: "Sinyal" },
  { key: "mode", label: "Uji dua mode" },
] as const;

/** Forecasts and trading signals are judged apart: a good forecast is not a good trade, and the reverse. */
export function PerformanceView() {
  const params = useSearchParams();
  const router = useRouter();
  const pathname = usePathname();
  const [market, setMarket] = useState<Market>("spot");
  const view = VIEWS.find((v) => v.key === params.get("view"))?.key ?? "prediksi";
  return (
    <div>
      <PageHeader title="Performa">
        <MarketSwitch value={market} onChange={setMarket} />
      </PageHeader>
      <div role="tablist" aria-label="Yang dinilai" className="mb-6 flex gap-6 border-b border-rule">
        {VIEWS.map((v) => (
          <button
            key={v.key}
            type="button"
            role="tab"
            aria-selected={view === v.key}
            onClick={() => router.replace(v.key === "prediksi" ? pathname : `${pathname}?view=${v.key}`, { scroll: false })}
            className={`-mb-px border-b-2 pb-2 ${view === v.key ? "border-paper" : "border-transparent text-muted hover:text-paper"}`}
          >
            {v.label}
          </button>
        ))}
      </div>
      {view === "sinyal" ? <SignalPerformanceView market={market} /> : null}
      {view === "mode" ? <ModesView market={market} /> : null}
      {view === "prediksi" ? <ForecastPerformanceView market={market} /> : null}
    </div>
  );
}

function ForecastPerformanceView({ market }: { market: Market }) {
  const [days, setDays] = useState(30);
  const [byRegime, setByRegime] = useState(false);
  const perf = useApi<ForecastPerformance>(
    `performance/forecasts?market=${market}&days=${days}&by=${byRegime ? "regime" : "none"}`,
    120_000,
  );
  const p = perf.data;
  const columns = byRegime ? 9 : 8;

  return (
    <div>
      <div className="flex flex-wrap items-center gap-x-6 gap-y-3 pb-5">
        <div role="radiogroup" aria-label="Periode" className="flex border border-rule-strong">
          {PERIODS.map((x) => (
            <button
              key={x.days}
              type="button"
              role="radio"
              aria-checked={days === x.days}
              onClick={() => setDays(x.days)}
              className={`px-3 py-1.5 ${days === x.days ? "bg-paper text-ground" : "text-muted hover:text-paper"}`}
            >
              {x.label}
            </button>
          ))}
        </div>
        <label className="flex items-center gap-2">
          <input type="checkbox" checked={byRegime} onChange={(e) => setByRegime(e.target.checked)} />
          <span>Pecah per kondisi pasar</span>
        </label>
      </div>

      {perf.error ? <ErrorNote message={perf.error} /> : null}
      {perf.loading && !p ? <Loading label="Menghitung performa" /> : null}
      {p && p.rows.length === 0 ? (
        <Empty>Belum ada forecast di periode ini. Angka muncul setelah forecast pertama selesai dan dinilai.</Empty>
      ) : null}

      {p && p.rows.length ? (
        <div className="overflow-x-auto">
          <table className="grid-table">
            <thead>
              <tr>
                <th>Model</th>
                {byRegime ? <th>Kondisi</th> : null}
                <th className="r">Dinilai</th>
                <th className="r" title="Jam acuan yang berbeda">
                  Waktu berbeda
                </th>
                <th className="r">Masuk rentang</th>
                <th className="r" title="Mean absolute error">
                  MAE
                </th>
                <th className="r">RMSE</th>
                <th className="r">Skill</th>
                <th className="r">Akurasi arah</th>
              </tr>
            </thead>
            <tbody>
              {HORIZONS.map((h) => {
                const rows = p.rows.filter((r) => r.horizon === h);
                if (!rows.length) return null;
                return (
                  <Fragment key={h}>
                    <tr>
                      <th colSpan={columns} scope="rowgroup" className="pt-5 text-left font-medium text-paper">
                        {HORIZON_LABEL[h]}
                      </th>
                    </tr>
                    {rows.map((r) => (
                      <Row key={`${r.model}-${r.version}-${r.regime}`} r={r} min={p.min_times} target={p.target_coverage_pct} regime={byRegime} />
                    ))}
                  </Fragment>
                );
              })}
            </tbody>
          </table>
        </div>
      ) : null}

      <dl className="mt-8 grid max-w-4xl gap-x-10 gap-y-4 pt-1 sm:grid-cols-2">
        {(
          [
            ["Waktu berbeda", "Koin-koin bergerak bareng di jam yang sama, jadi 50 koin di satu jam bukan 50 bukti. Persentase baru muncul setelah 30 waktu."],
            ["Masuk rentang", "Target 80%. Jauh di bawah berarti rentangnya terlalu sempit, jauh di atas berarti terlalu lebar."],
            ["Skill", "Seberapa jauh lebih baik dari random walk pada forecast yang sama. Model baru dipakai hanya kalau angkanya di atas 0."],
            ["Akurasi arah", "Dibandingkan dengan selalu menebak arah yang paling sering terjadi. Kalau tidak lebih tinggi, tebakannya tidak menambah apa-apa."],
          ] as const
        ).map(([k, v]) => (
          <div key={k}>
            <dt>{k}</dt>
            <dd className="text-muted">{v}</dd>
          </div>
        ))}
      </dl>
      <p className="mt-5 text-xs text-faint">
        Ini hasil prediksi harga saja. Hasil sinyal ada di tab Sinyal, dan trade yang kamu ambil sendiri di Jurnal.
      </p>

      <ModelCheck market={market} />
    </div>
  );
}
