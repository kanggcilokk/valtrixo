"use client";

import Link from "next/link";

import { EquityChart } from "@/components/EquityChart";
import type { Market } from "@/components/MarketSwitch";
import { ErrorNote, Loading } from "@/components/States";
import { when } from "@/lib/format";
import type { AccountFigures, HoldResult, ModeCheck, ModeReport, ModesResponse } from "@/lib/types";
import { useApi } from "@/lib/useApi";

const TEXT: Record<string, { title: string; rule: string }> = {
  spot_hours: {
    title: "Spot jangka pendek",
    rule: "Beli di jam saat harga tembus high 20 hari terakhir (dicek tiap candle 1 jam tutup), hanya di 15 koin paling ramai bulan itu, dan hanya saat BTC di atas rata-rata 200 hari. Ditutup lewat stop, target, atau paling lambat 7 hari.",
  },
  spot_days: { title: "Spot jangka pendek, versi harian", rule: "Versi yang dicek tiap jam belum dihitung." },
  futures_days_long: { title: "Futures LONG, versi harian", rule: "Versi yang dicek tiap jam belum dihitung." },
  futures_days_fade: { title: "Futures SHORT, versi harian", rule: "Versi yang dicek tiap jam belum dihitung." },
  spot_weeks: {
    title: "Spot jangka panjang",
    rule: "Beli saat harga lebih tinggi dari 10, 20, 40 dan 80 hari lalu, hanya saat BTC di atas rata-rata 200 hari. Dijual saat trend-nya patah atau kena stop. Dicek sekali sehari.",
  },
  futures_hours_long: {
    title: "Futures jangka pendek, LONG",
    rule: "Aturan yang sama dengan Spot jangka pendek, tanpa pinjaman (leverage 1x), dengan funding.",
  },
  futures_hours_fade: {
    title: "Futures jangka pendek, SHORT",
    rule: "Short koin lemah saat lagi mantul: sudah turun lebih dari 25% dalam 30 hari, lalu naik lebih dari 5% dalam 7 hari. Dicek tiap jam, hanya saat BTC di atas rata-rata 200 hari. Ditutup lewat stop, target, atau paling lambat 7 hari. Leverage 1x, dengan funding.",
  },
};
const DAILY = "Dicek sekali sehari (cadangan)";
const COMPARE: Record<string, string> = {
  spot_hours_any: "Tanpa filter BTC",
  spot_hours_10: "Hanya 10 koin paling ramai",
  spot_hours_20: "20 koin paling ramai",
  spot_hours_all: "Semua koin",
  spot_days: DAILY,
  spot_weeks_any: "Tanpa filter BTC",
  spot_weeks_late: "Telat masuk 1 hari",
  futures_hours_long_any: "Tanpa filter BTC",
  futures_hours_long_10: "Hanya 10 koin paling ramai",
  futures_hours_long_20: "20 koin paling ramai",
  futures_hours_long_all: "Semua koin",
  futures_days_long: DAILY,
  futures_hours_fade_any: "Tanpa filter BTC",
  futures_hours_fade_15: "Hanya 15 koin paling ramai",
  futures_hours_fade_20: "Turun lebih dari 20%",
  futures_hours_fade_30: "Turun lebih dari 30%",
  futures_days_fade: DAILY,
  futures_days_short: "Short saat harga jebol (cara lama)",
};
const VERDICT: Record<ModeReport["verdict"], { label: string; tone: string; text: string }> = {
  proven: { label: "Lolos, buktinya kuat", tone: "text-up", text: "Boleh lanjut ke sinyal PAPER. Ini hasil di histori, belum izin buat uang sungguhan." },
  paper: {
    label: "Lolos, belum terbukti",
    tone: "text-brass",
    text: "Boleh lanjut ke sinyal PAPER, tapi untungnya masih bisa kebetulan: di batas bawah, hasilnya nol atau rugi.",
  },
  failed: { label: "Tidak lolos", tone: "text-down", text: "Tidak boleh mengeluarkan sinyal." },
};

const pct = (v: number | null | undefined, digits = 0) =>
  v == null ? "—" : `${v > 0 ? "+" : ""}${v.toLocaleString("en-US", { minimumFractionDigits: digits, maximumFractionDigits: digits })}%`;
const share = (v: number | null | undefined) => (v == null ? "—" : `${(v * 100).toFixed(0)}%`);
const tone = (v: number | null | undefined) => (v == null || Math.abs(v) < 0.05 ? "" : v > 0 ? "text-up" : "text-down");
const share1 = (v: number) => `${(v * 100).toFixed(1)}%`;
const day = (v: number) => new Date(v).toLocaleDateString("id-ID", { month: "short", year: "numeric" });
const fullDay = (v: number) => new Date(v).toLocaleDateString("id-ID", { day: "numeric", month: "long", year: "numeric" });
const span = ([a, b]: [number, number]) => {
  const [x, y] = [Math.max(1, Math.round(a)), Math.max(1, Math.round(b))];
  return x === y ? `${x} hari` : `${x} sampai ${y} hari`;
};

/** The months of the older test, "Jul 2020 sampai Nov 2023". */
const older = (m: ModeReport) => (m.older ? `${day(m.older.from)} sampai ${day(m.older.to - 86_400_000)}` : "");

function checkText(code: ModeCheck, m: ModeReport): string {
  switch (code) {
    case "enough":
      return `Cukup banyak contoh: ${m.trades.toLocaleString("en-US")} trade`;
    case "double_cost":
      return `Tetap untung kalau biayanya dobel: ${pct(m.double_cost.return_pct)}`;
    case "better_than_btc":
      return `Lebih baik dari simpan BTC, dihitung dari hasil per tahun dibanding penurunan terdalamnya`;
    case "both_halves":
      return `Untung di dua paruh waktu: ${m.halves.map((h) => pct(h.return_pct)).join(" dan ")}`;
    case "potential_right":
      return m.potential_check
        ? `Angka potensinya jujur: bilang ${share(m.potential_check.win_said)} trade untung, kenyataannya ${share(m.potential_check.win_real)}`
        : "Angka potensinya jujur: belum bisa dicek";
    case "better_than_random": {
      if (!m.random) return "Lebih baik dari masuk acak di koin yang sama: belum bisa dicek";
      const both = m.older?.together_beaten;
      const more = both == null || m.random.beaten >= 0.95 ? "" : `, atau digabung dengan ${older(m)} ${share1(both)} (minimal 97.5%)`;
      return `Lebih baik dari masuk acak di koin yang sama: mengalahkan ${share(m.random.beaten)} dari ${m.random.accounts} percobaan (minimal 95%)${more}`;
    }
    case "older_years":
      return m.older
        ? `Juga untung di ${older(m)}, dengan biaya dobel: ${pct(m.older.double_cost.return_pct)} dari ${m.older.trades.toLocaleString("en-US")} trade (minimal 30)`
        : "Juga untung di tahun-tahun sebelumnya: belum dihitung";
  }
}

function Compare({ m, others }: { m: ModeReport; others: ModeReport[] }) {
  type Row = { name: string; now: Partial<AccountFigures> & HoldResult; taken?: number; then?: Partial<AccountFigures> & HoldResult; main?: boolean };
  const o = m.older;
  const rows: Row[] = [
    { name: "Mode ini", now: m.account, taken: m.account.taken, then: o?.account, main: true },
    { name: "Mode ini, biaya dobel", now: m.double_cost, taken: m.account.taken, then: o?.double_cost },
    { name: `Mode ini, tanpa ${m.without_best.left_out} trade terbaik`, now: m.without_best },
    ...(m.unseen ? [{ name: `Mode ini, sejak ${day(m.unseen.from)} saja`, now: { ...m.unseen, yearly_pct: undefined }, taken: m.unseen.taken }] : []),
    ...(m.random ? [{ name: "Masuk acak, hasil tengahnya", now: { return_pct: m.random.return_pct }, then: o?.random ? { return_pct: o.random.return_pct } : undefined }] : []),
    ...others.map((x) => ({ name: COMPARE[x.mode] ?? x.mode, now: x.account, taken: x.account.taken, then: x.older?.account })),
    { name: "Simpan BTC", now: m.hold_btc, then: o?.hold_btc },
    { name: m.largest ? "Beli koin-koin itu rata" : "Beli semua koin rata", now: m.hold_basket, then: o?.hold_basket },
  ];
  const fall = (x?: Partial<AccountFigures>) => (x?.max_drawdown_pct == null ? "—" : `-${x.max_drawdown_pct.toFixed(0)}%`);
  return (
    <div className="overflow-x-auto">
      <table className="grid-table">
        <thead>
          {o ? (
            <tr>
              <th aria-hidden />
              <th className="r" colSpan={4} scope="colgroup">
                {day(m.from)} sampai {day(m.to)}
              </th>
              <th className="r border-l border-rule" colSpan={2} scope="colgroup">
                {older(m)}
              </th>
            </tr>
          ) : null}
          <tr>
            <th>Cara</th>
            <th className="r">Hasil</th>
            <th className="r">Per tahun</th>
            <th className="r">Penurunan terdalam</th>
            <th className="r">Trade diambil</th>
            {o ? (
              <>
                <th className="r border-l border-rule">Hasil</th>
                <th className="r">Penurunan terdalam</th>
              </>
            ) : null}
          </tr>
        </thead>
        <tbody className="num">
          {rows.map(({ name, now, taken, then, main }) => (
            <tr key={name} className={main ? "font-medium" : "text-muted"}>
              <td>{name}</td>
              <td className={`r ${tone(now.return_pct)}`}>{pct(now.return_pct)}</td>
              <td className="r">{pct(now.yearly_pct)}</td>
              <td className="r">{fall(now)}</td>
              <td className="r">{taken?.toLocaleString("en-US") ?? "—"}</td>
              {o ? (
                <>
                  <td className={`r border-l border-rule ${tone(then?.return_pct)}`}>{pct(then?.return_pct)}</td>
                  <td className="r">{fall(then)}</td>
                </>
              ) : null}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

/** Years of both tests. December 2023 is all the weekly test has of 2023, so the older test's row stands for it. */
function yearsOf(m: ModeReport): ModeReport["years"] {
  const then = m.older?.years ?? [];
  return [...then, ...m.years.filter((y) => !then.some((x) => x.year === y.year))];
}

function Years({ m }: { m: ModeReport }) {
  const years = yearsOf(m);
  return (
    <div className="overflow-x-auto">
      <table className="grid-table w-auto">
        <thead>
          <tr>
            <th>Tahun</th>
            {years.map((y) => (
              <th key={y.year} className="r">
                {y.year}
              </th>
            ))}
          </tr>
        </thead>
        <tbody className="num">
          <tr>
            <td>Mode ini</td>
            {years.map((y) => (
              <td key={y.year} className={`r ${tone(y.return_pct)}`}>
                {pct(y.return_pct)}
              </td>
            ))}
          </tr>
          <tr className="text-muted">
            <td>BTC</td>
            {years.map((y) => (
              <td key={y.year} className="r">
                {pct(y.btc_pct)}
              </td>
            ))}
          </tr>
        </tbody>
      </table>
    </div>
  );
}

/** "+3% sampai +45%", or one figure when both ends round to the same. */
const between = (a: number, b: number) => (pct(a) === pct(b) ? `sekitar ${pct(a)}` : `${pct(a)} sampai ${pct(b)}`);

/** What a signal would say about its potential, and whether such figures were right before. */
function Potential({ m }: { m: ModeReport }) {
  const p = m.potential;
  if (!p) return <p className="text-muted">Trade yang selesai belum cukup buat menghitung potensi.</p>;
  const c = m.potential_check;
  const until = m.term === "days" ? "paling lambat 7 hari" : "saat trend-nya patah, dicek tiap hari";
  return (
    <div className="max-w-prose space-y-2">
      <dl className="num grid grid-cols-[auto_1fr] gap-x-6 gap-y-1">
        <dt className="text-muted">Stop loss</dt>
        <dd>{pct(m.side === "long" ? p.stop_pct : -p.stop_pct, 1)} dari entry</dd>
        <dt className="text-muted">Kalau berhasil</dt>
        <dd>
          <span className="text-up">{between(p.up_pct[0], p.up_pct[1])}</span>
          , dalam {span(p.up_days)}
        </dd>
        <dt className="text-muted">Kalau gagal</dt>
        <dd>
          <span className="text-down">{between(p.down_pct[1], p.down_pct[0])}</span>
          , dalam {span(p.down_days)}
        </dd>
        <dt className="text-muted">Yang untung</dt>
        <dd>
          {Math.round(p.win * 100)} dari 100 trade; rata-rata semua trade {pct(p.average_pct, 1)}
        </dd>
        <dt className="text-muted">Ditutup</dt>
        <dd>{until}</dd>
      </dl>
      {c ? (
        <p className="text-xs text-muted">
          Dicek mundur di {c.trades.toLocaleString("en-US")} trade, pakai data sebelum trade-nya saja: {share(c.up_inside)} trade yang untung jatuh di rentang
          &quot;kalau berhasil&quot; (seharusnya sekitar 50%), dan lamanya cocok di {share(c.up_days_inside)}.
        </p>
      ) : null}
    </div>
  );
}

function Mode({ m, others }: { m: ModeReport; others: ModeReport[] }) {
  const t = TEXT[m.mode] ?? { title: m.mode, rule: "" };
  const v = VERDICT[m.verdict];
  const spare = others.some((o) => COMPARE[o.mode] === DAILY && o.verdict !== "failed");
  return (
    <section aria-labelledby={`mode-${m.mode}`} className="space-y-6">
      <div>
        <div className="flex flex-wrap items-baseline justify-between gap-x-6 gap-y-1 border-b border-rule pb-2">
          <h2 id={`mode-${m.mode}`} className="heading">
            {t.title}
          </h2>
          <span className={`font-medium ${v.tone}`}>{v.label}</span>
        </div>
        <p className="mt-3 max-w-prose">{t.rule}</p>
        <p className="mt-2 max-w-prose text-muted">
          {spare && m.verdict === "failed" ? `${v.text} Versi yang dicek sekali sehari lolos, jadi itu yang dipakai.` : v.text} Diuji di {day(m.from)} sampai {day(m.to)}, {m.coins} koin ({m.delisted_coins} sudah delisting).
        </p>
      </div>
      <ul className="space-y-1.5">
        {m.checks.map((c) => (
          <li key={c.code} className="grid grid-cols-[5.5rem_1fr] gap-3">
            <span className={c.passed ? "text-up" : "text-down"}>{c.passed ? "Lolos" : "Tidak lolos"}</span>
            <span className={c.passed ? "text-muted" : ""}>{checkText(c.code, m)}</span>
          </li>
        ))}
      </ul>
      <div className="space-y-3">
        <Compare m={m} others={others} />
        {m.unseen ? (
          <p className="max-w-prose text-xs text-muted">
            Aturan ini dipilih dari data sebelum {fullDay(m.unseen.from)}. Baris &quot;sejak {day(m.unseen.from)}&quot; memakai data sesudahnya saja, jadi paling
            jujur, tapi contohnya masih sedikit.
          </p>
        ) : null}
      </div>
      <Years m={m} />
      {m.curve.length > 1 ? (
        <figure>
          <figcaption className="pb-2 text-muted">Saldo mode ini (%)</figcaption>
          <EquityChart points={m.curve} start={0} />
        </figure>
      ) : null}
      <div>
        <h3 className="pb-2 font-medium">Potensi yang akan ditulis di sinyalnya</h3>
        <Potential m={m} />
      </div>
      {!m.delisted_known ? <p className="text-xs text-brass">Daftar koin delisting tidak bisa diambil, jadi hasil uji ini bisa terlalu bagus.</p> : null}
    </section>
  );
}

/** Why there may be no buys at all for months. */
function MarketNow({ now }: { now: NonNullable<ModeReport["market"]> }) {
  const far = Math.abs(now.distance_pct).toFixed(0);
  return (
    <p className="max-w-4xl">
      Saat dihitung, BTC {far}% di {now.strong ? "atas" : "bawah"} rata-rata 200 harinya, sejak {fullDay(now.since)}.{" "}
      <span className="text-muted">{now.strong ? "Mode-nya boleh membuka trade baru." : "Selama itu tidak ada trade baru dan uangnya tetap USDT."}</span>
    </p>
  );
}

export function ModesView({ market }: { market: Market }) {
  const res = useApi<ModesResponse>("decisions/modes", 30_000);
  const d = res.data;
  const run = d?.evaluation;
  const shown = (d?.modes ?? []).filter((m) => (market === "futures") === m.mode.startsWith("futures"));
  return (
    <div className="space-y-14">
      <div className="space-y-2">
        <p className="max-w-4xl">
          Uji dua mode di histori.{" "}
          <span className="text-muted">
            Mode yang lolos dicoba di harga live tanpa uang: hasilnya di halaman{" "}
            <Link href="/signals" className="text-paper underline decoration-faint underline-offset-4">
              Sinyal
            </Link>
            .
          </span>
        </p>
        {shown[0]?.market ? <MarketNow now={shown[0].market} /> : null}
        {res.error ? <ErrorNote message={res.error} /> : null}
        {res.loading && !d ? <Loading label="Memuat hasil uji" /> : null}
        {run && run.state !== "done" ? (
          <p className={run.state === "running" ? "" : "text-brass"}>
            {run.state === "running" ? `Sedang dihitung: ${run.stage}.` : `Perhitungan terakhir gagal: ${run.error ?? run.stage}`}
          </p>
        ) : null}
        {d && !d.modes.length && run?.state !== "running" ? (
          <p className="text-muted">
            Belum pernah dihitung. Jalankan <code>systemctl start --no-block valtrixo-evaluate</code> di VPS.
          </p>
        ) : null}
      </div>
      {shown
        .filter((m) => !m.compare_with)
        .map((m) => (
          <Mode key={m.mode} m={m} others={shown.filter((o) => o.compare_with === m.mode)} />
        ))}
      {shown.length ? (
        <p className="max-w-4xl text-xs text-faint">
          Ukurannya sama untuk semua mode dan tidak memakai pengaturanmu: risiko 1% per trade, maksimal 10 posisi, maksimal 20% modal per koin, tanpa pinjaman.
          Syarat lolosnya ditulis sebelum hasil ini ada. Di data acak yang tidak bisa menghasilkan untung, bisa sampai 1 dari 11 uji tetap lolos karena kebetulan,
          jadi mode yang lolos masih harus dibuktikan di paper trading. Dihitung {d?.measured_at ? when(d.measured_at) : "—"}.
        </p>
      ) : null}
    </div>
  );
}
