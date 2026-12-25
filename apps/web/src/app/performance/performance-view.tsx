"use client";

import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { Fragment, useState } from "react";

import { MarketSwitch, type Market } from "@/components/MarketSwitch";
import { PageHeader } from "@/components/PageHeader";
import { Panel, Segments } from "@/components/ui";
import { Empty, ErrorNote, Loading } from "@/components/States";
import { HORIZONS, HORIZON_LABEL, MODEL_LABEL, RANGE_MODEL, REASON_TEXT, REGIME_LABEL, SIDE_MODEL, signedPct } from "@/lib/forecast";
import { when } from "@/lib/format";
import type { ForecastModelRow, ForecastPerformance, ForecastPerformanceRow, ModelsStatus, ModelValidation, SideValidation } from "@/lib/types";
import { useApi } from "@/lib/useApi";

import { ModesView } from "./modes";
import { RegimesView } from "./regimes";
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
      {regime ? <td data-label="Kondisi" className="whitespace-nowrap text-muted">{r.regime ? (REGIME_LABEL[r.regime] ?? r.regime) : "—"}</td> : null}
      <td data-label="Dinilai" className="r num">{r.scored.toLocaleString("en-US")}</td>
      <td data-label="Waktu berbeda" className={`r num ${r.enough ? "" : "text-brass"}`}>{r.times}</td>
      {r.enough ? (
        <>
          <td data-label="Masuk rentang" className={`r num ${off ? "text-brass" : ""}`}>{num(r.coverage_pct)}</td>
          <td data-label="MAE" className="r num">{num(r.mae_pct, 2)}</td>
          <td data-label="RMSE" className="r num">{num(r.rmse_pct, 2)}</td>
          <td data-label="Skill" className={`r num ${!baseline && r.skill_pct != null ? (r.skill_pct > 0 ? "text-up" : "text-down") : "text-muted"}`}>
            {baseline ? "patokan" : signedPct(r.skill_pct)}
          </td>
          <td data-label="Akurasi arah" className="r num whitespace-nowrap">
            {r.directional === 0 ? (
              <span className="text-faint">tanpa arah</span>
            ) : r.direction_enough ? (
              <>
                {num(r.direction_accuracy_pct)}
                <span className="block text-xs text-faint">
                  vs {num(r.always_one_way_pct)}, {r.directional.toLocaleString("en-US")} kali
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
          {r.scored === 0 && r.open > 0 ? <span className="text-faint">, {r.open.toLocaleString("en-US")} masih berjalan</span> : null}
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
    const m = models.data?.find((x) => x.market === market && x.horizon === h && x.key === RANGE_MODEL && x.validation);
    return m?.validation ? [{ m, v: m.validation as ModelValidation }] : [];
  });
  const blind = rows.some(({ m }) => m.params.delisted_known === false);
  return (
    <Panel
      title="Uji model rentang sebelum dipakai"
      help={
        rows.length ? (
          <p>
            Model dilatih {day(rows[0].m.created_at)} dari {String(rows[0].m.params.coins ?? "—")} koin, termasuk {String(rows[0].m.params.delisted_coins ?? 0)} yang sudah
            delisting. Hasil uji berasal dari periode yang tidak dipakai untuk melatih model. &quot;Paling buruk&quot; adalah batas bawah 95%; kalau di bawah 0, keunggulannya bisa
            jadi kebetulan.
          </p>
        ) : null
      }
    >
      {status.error ? <ErrorNote message={status.error} /> : null}
      {models.error ? <ErrorNote message={models.error} /> : null}
      {status.data ? <TrainingLine status={status.data} /> : null}
      {rows.length ? (
        <>
          <div className="-mx-4 overflow-x-auto border-t border-rule md:-mx-5">
            <table className="grid-table stack">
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
                    <td data-label="Hasil" className="min-w-44 !whitespace-normal">
                      {v.passed ? <span className="text-up">dipakai</span> : <span className="text-brass">tidak dipakai</span>}
                      {v.reasons.length ? <span className="block text-xs text-muted">{why(v.reasons)}</span> : null}
                    </td>
                    <td data-label="Lebih baik dari patokan" className="r num whitespace-nowrap">
                      {signedPct(v.skill_pct)}
                      <span className="block text-xs text-faint">paling buruk {signedPct(v.skill_low_pct)}</span>
                    </td>
                    <td data-label="Masuk rentang" className="r num whitespace-nowrap">
                      {share(v.coverage)}
                      <span className="block text-xs text-faint">patokan {share(v.base_coverage)}</span>
                    </td>
                    <td data-label="Arah" className="min-w-52 !whitespace-normal">
                      {v.direction_passed ? <span className="text-up">terbukti</span> : <span className="text-muted">belum terbukti</span>}
                      {v.claims ? (
                        <span className="num block text-xs text-faint">
                          benar {share(v.direction_accuracy)}, menebak satu arah terus {share(v.always_one_way)}
                        </span>
                      ) : null}
                      {v.direction_reasons.length ? <span className="block text-xs text-muted">{why(v.direction_reasons)}</span> : null}
                    </td>
                    <td data-label="Diuji pada" className="r num whitespace-nowrap">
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
          {blind ? (
            <p className="max-w-3xl text-xs text-brass">
              Daftar koin yang sudah delisting tidak bisa diambil saat training, jadi hasil uji ini bisa terlalu bagus.
            </p>
          ) : null}
        </>
      ) : null}
    </Panel>
  );
}

/** The answers "higher or lower": right how often on unseen history, and since they went live. */
function SideCheck({ market }: { market: Market }) {
  const models = useApi<ForecastModelRow[]>("forecasts/models?current=true", 120_000);
  const perf = useApi<ForecastPerformance>(`performance/forecasts?market=${market}&days=90&by=none`, 120_000);
  const rows = HORIZONS.flatMap((h) => {
    const m = models.data?.find((x) => x.market === market && x.horizon === h && x.key === SIDE_MODEL && x.validation);
    if (!m?.validation) return [];
    const v = m.validation as SideValidation;
    return [{ h, v, strongest: v.bands.at(-1), live: perf.data?.rows.find((r) => r.horizon === h && r.model === SIDE_MODEL) }];
  });
  if (models.loading && !models.data) return null;
  return (
    <Panel
      title="Naik atau turun"
      flush={rows.length > 0}
      help={
        rows.length ? (
          <>
            <p>
              Asal tebak benar 50%. Terbukti kalau batas bawahnya di atas 50%, lebih sering benar daripada menebak satu arah terus, dan benar di kedua paruh masa uji.
            </p>
            <p>
              <span className="text-paper">Benar di harga live.</span> Dari 90 hari terakhir. Muncul setelah 30 waktu yang berbeda, karena koin-koin bergerak bareng.
            </p>
            <p>
              <span className="text-paper">Gerak rata-rata.</span> Untung kotor kalau tebakannya diikuti. Selama di bawah biaya beli lalu jual, menebak arah saja tidak menghasilkan
              profit.
            </p>
          </>
        ) : null
      }
    >
      {models.error ? <ErrorNote message={models.error} /> : null}
      {!rows.length ? <p className="text-muted">Belum ada. Muncul setelah training mingguan berikutnya di server.</p> : null}
      {rows.length ? (
        <div className="overflow-x-auto">
          <table className="grid-table stack">
            <thead>
              <tr>
                <th>Horizon</th>
                <th>Hasil</th>
                <th className="r">Benar di data uji</th>
                <th className="r">Tebakan paling yakin</th>
                <th className="r">Benar di harga live</th>
                <th className="r">Gerak rata-rata</th>
              </tr>
            </thead>
            <tbody>
              {rows.map(({ h, v, strongest, live }) => (
                <tr key={h} className="align-top">
                  <td className="whitespace-nowrap">{HORIZON_LABEL[h]}</td>
                  <td data-label="Hasil" className="min-w-48 !whitespace-normal">
                    {v.passed ? <span className="text-up">terbukti</span> : <span className="text-muted">belum ada edge</span>}
                    {v.reasons.length ? <span className="block text-xs text-muted">{why(v.reasons)}</span> : null}
                  </td>
                  <td data-label="Benar di data uji" className="r num whitespace-nowrap">
                    {share(v.right)}
                    <span className="block text-xs text-faint">paling buruk {share(v.right_low)}</span>
                    <span className="block text-xs text-faint">satu arah terus {share(v.always_one_way)}</span>
                  </td>
                  <td data-label="Tebakan paling yakin" className="r num whitespace-nowrap">
                    {strongest ? (
                      <>
                        {share(strongest.right)}
                        <span className="block text-xs text-faint">yakin {Math.round(strongest.low * 100)}% ke atas</span>
                        <span className="block text-xs text-faint">{strongest.cases.toLocaleString("en-US")} kali</span>
                      </>
                    ) : (
                      "—"
                    )}
                  </td>
                  <td data-label="Benar di harga live" className="r num whitespace-nowrap">
                    {live?.direction_enough ? (
                      <>
                        {num(live.direction_accuracy_pct)}
                        <span className="block text-xs text-faint">satu arah terus {num(live.always_one_way_pct)}</span>
                        <span className="block text-xs text-faint">{live.directional.toLocaleString("en-US")} kali</span>
                      </>
                    ) : (
                      <span className="text-brass">
                        belum cukup ({live?.directional_times ?? 0}/{perf.data?.min_times ?? 30})
                      </span>
                    )}
                  </td>
                  <td data-label="Gerak rata-rata" className="r num whitespace-nowrap">
                    {signedPct(v.gain_pct)}
                    <span className="block text-xs text-faint">biaya {v.cost_pct.toFixed(2)}%</span>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : null}
    </Panel>
  );
}

const VIEWS = [
  { key: "mode", label: "Uji mode" },
  { key: "pasar", label: "Kondisi pasar" },
  { key: "prediksi", label: "Prediksi harga" },
  { key: "sinyal", label: "Mesin lama" },
] as const;

/** Forecasts and trading signals are judged apart: a good forecast is not a good trade, and the reverse. */
export function PerformanceView() {
  const params = useSearchParams();
  const router = useRouter();
  const pathname = usePathname();
  const [market, setMarket] = useState<Market>("spot");
  const view = VIEWS.find((v) => v.key === params.get("view"))?.key ?? "mode";
  return (
    <div className="space-y-5">
      <PageHeader title="Performa" lead="Rapor semua yang dihitung Valtrixo, di histori dan di harga live.">
        <MarketSwitch value={market} onChange={setMarket} />
      </PageHeader>
      <div role="tablist" aria-label="Yang dinilai" className="flex gap-1 overflow-x-auto overflow-y-hidden border-b border-rule-strong">
        {VIEWS.map((v) => (
          <button
            key={v.key}
            type="button"
            role="tab"
            aria-selected={view === v.key}
            onClick={() => router.replace(v.key === "mode" ? pathname : `${pathname}?view=${v.key}`, { scroll: false })}
            className={`-mb-px whitespace-nowrap border-b-2 px-3 py-2.5 ${view === v.key ? "border-paper font-semibold" : "border-transparent text-muted hover:text-paper"}`}
          >
            {v.label}
          </button>
        ))}
      </div>
      {view === "sinyal" ? <SignalPerformanceView market={market} /> : null}
      {view === "mode" ? <ModesView market={market} /> : null}
      {view === "pasar" ? <RegimesView market={market} /> : null}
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
    <div className="space-y-5">
      <SideCheck market={market} />
      <Panel
        title="Forecast yang sudah selesai"
        flush={Boolean(p?.rows.length)}
        aside={
          <>
            <label className="flex items-center gap-2 text-xs">
              <input type="checkbox" checked={byRegime} onChange={(e) => setByRegime(e.target.checked)} />
              Pecah per kondisi pasar
            </label>
            <Segments label="Periode" options={PERIODS.map((x) => [String(x.days), x.label] as const)} value={String(days)} onChange={(v) => setDays(Number(v))} />
          </>
        }
        help={
          <>
            <p>
              <span className="text-paper">Waktu berbeda.</span> Koin-koin bergerak bareng di jam yang sama, jadi 50 koin di satu jam bukan 50 bukti. Persentase baru muncul setelah 30
              waktu.
            </p>
            <p>
              <span className="text-paper">Masuk rentang.</span> Target 80%. Jauh di bawah berarti rentangnya terlalu sempit, jauh di atas berarti terlalu lebar.
            </p>
            <p>
              <span className="text-paper">Skill.</span> Seberapa jauh lebih baik dari random walk pada forecast yang sama. Model baru dipakai hanya kalau angkanya di atas 0.
            </p>
            <p>
              <span className="text-paper">Akurasi arah.</span> Dibandingkan dengan selalu menebak arah yang paling sering terjadi. Kalau tidak lebih tinggi, tebakannya tidak menambah
              apa-apa.
            </p>
          </>
        }
      >
      {perf.error ? <ErrorNote message={perf.error} /> : null}
      {perf.loading && !p ? <Loading label="Menghitung performa" /> : null}
      {p && p.rows.length === 0 ? <Empty>Belum ada forecast di periode ini. Angka muncul setelah forecast pertama selesai dan dinilai.</Empty> : null}

      {p && p.rows.length ? (
        <div className="overflow-x-auto">
          <table className="grid-table stack">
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
                const rows = p.rows.filter((r) => r.horizon === h && r.model !== SIDE_MODEL);
                if (!rows.length) return null;
                return (
                  <Fragment key={h}>
                    <tr>
                      <th colSpan={columns} scope="rowgroup" className="!static !bg-ground text-left !font-semibold !text-paper">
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

      </Panel>

      <ModelCheck market={market} />
    </div>
  );
}
