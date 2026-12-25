"use client";

import Link from "next/link";
import { useState } from "react";

import { EquityChart } from "@/components/EquityChart";
import { Button } from "@/components/Form";
import type { Market } from "@/components/MarketSwitch";
import { ErrorNote, Loading } from "@/components/States";
import { Chip, Figure, Figures, inlineLink, Mark, More, Notice, Panel, type Tone } from "@/components/ui";
import { when } from "@/lib/format";
import { ORDERS_MODE } from "@/lib/paper";
import type { AccountFigures, HoldResult, ModeCheck, ModeReport, ModesResponse } from "@/lib/types";
import { useApi } from "@/lib/useApi";

const TEXT: Record<string, { title: string; rule: string }> = {
  futures_trend: {
    title: "BTC + ETH, LONG/SHORT",
    rule: "LONG kalau harga tutup harian di atas rata-rata 20, 50 dan 100 harinya, SHORT kalau di bawah ketiganya. Ditutup saat dua dari tiga sudah balik arah, atau kena stop 3 ATR. Di antaranya tunggu. Dicek sekali sehari dan tidak menunggu pasar sehat. Risiko 1.5% per trade, leverage 1x, dengan funding.",
  },
  spot_orders: {
    title: "Spot jangka pendek, order pagi + realtime",
    rule: "Tiap jam 07:00 WIB order beli dipasang di high 20 hari terakhir, untuk koin yang tinggal sedikit lagi sampai ke sana. Berlaku sehari. Koin lain yang tiba-tiba tembus tetap dibeli lewat sinyal per jam. Hanya 15 koin paling ramai bulan itu, dan hanya saat BTC di atas rata-rata 200 hari. Order yang tidak kena tetap dihitung memakai jatah modalnya. Ditutup lewat stop, target, atau paling lambat 7 hari.",
  },
  spot_hours: {
    title: "Spot jangka pendek, realtime saja",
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
  futures_weak_short: {
    title: "Futures SHORT saat BTC lemah",
    rule: "Short koin yang tutup harian di bawah low 20 hari terakhir dan di bawah EMA50 harian, hanya saat BTC di bawah rata-rata 200 hari. Stop 3 ATR harian, tanpa target, dipegang paling lama 20 hari. Dicek sekali sehari. Leverage 1x, dengan funding. Baru diuji di histori, belum dipasang di PAPER.",
  },
  futures_hours_fade: {
    title: "Futures jangka pendek, SHORT",
    rule: "Short koin lemah saat lagi mantul: sudah turun lebih dari 25% dalam 30 hari, lalu naik lebih dari 5% dalam 7 hari. Dicek tiap jam, hanya saat BTC di atas rata-rata 200 hari. Ditutup lewat stop, target, atau paling lambat 7 hari. Leverage 1x, dengan funding.",
  },
};
const DAILY = "Dicek sekali sehari (cadangan)";
const COMPARE: Record<string, string> = {
  futures_trend_long: "LONG saja",
  futures_trend_short: "SHORT saja",
  futures_trend_strict: "Ditutup begitu salah satu balik arah",
  futures_trend_fast: "Rata-rata 10, 30 dan 60 hari",
  futures_trend_slow: "Rata-rata 30, 60 dan 120 hari",
  futures_trend_late: "Telat 1 hari",
  spot_orders_only: "Order pagi saja, tanpa sinyal realtime",
  spot_orders_10: "Hanya 10 koin paling ramai",
  spot_orders_20: "20 koin paling ramai",
  spot_hours_any: "Tanpa filter BTC",
  spot_hours_weak: "Hanya saat BTC lemah (yang ditahan filter)",
  spot_hours_10: "Hanya 10 koin paling ramai",
  spot_hours_20: "20 koin paling ramai",
  spot_hours_all: "Semua koin",
  spot_days: DAILY,
  spot_weeks_any: "Tanpa filter BTC",
  spot_weeks_late: "Telat masuk 1 hari",
  futures_hours_long_any: "Tanpa filter BTC",
  futures_hours_long_weak: "Hanya saat BTC lemah (yang ditahan filter)",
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
  futures_weak_short_any: "Tanpa filter BTC",
  futures_weak_short_15: "Hanya 15 koin paling ramai",
  futures_weak_short_week: "Dipegang paling lama 7 hari",
};
const VERDICT: Record<ModeReport["verdict"], { label: string; tone: Tone; text: string }> = {
  proven: { label: "Lolos, buktinya kuat", tone: "up", text: "Boleh lanjut ke sinyal PAPER. Ini hasil di histori, belum izin buat uang sungguhan." },
  paper: {
    label: "Lolos, belum terbukti",
    tone: "brass",
    text: "Boleh lanjut ke sinyal PAPER, tapi untungnya masih bisa kebetulan: di batas bawah, hasilnya nol atau rugi.",
  },
  failed: { label: "Tidak lolos", tone: "down", text: "Tidak boleh mengeluarkan sinyal." },
};

const UNPROVEN: (typeof VERDICT)["failed"] = {
  label: "Belum lolos, jalan di PAPER",
  tone: "brass",
  text: "Yang belum terpenuhi cuma soal angka perkiraan untung. Jalan di PAPER buat dinilai tanpa angka itu, dan belum boleh dipakai uang asli.",
};
const verdictOf = (m: ModeReport) => (m.unproven ? UNPROVEN : VERDICT[m.verdict]);

const pct = (v: number | null | undefined, digits = 0) =>
  v == null ? "—" : `${v > 0 ? "+" : ""}${v.toLocaleString("en-US", { minimumFractionDigits: digits, maximumFractionDigits: digits }).replace(/^-(?=[0.]+$)/, "")}%`;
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
    case "potential_right": {
      const c = m.potential_check;
      if (!c) return "Angka potensinya jujur: belum bisa dicek";
      return `Angka potensinya jujur: bilang ${share(c.win_said)} trade untung, kenyataannya ${share(c.win_real)}; ${share(c.up_inside)} dari yang untung jatuh di rentang "kalau berhasil" (harus 35% sampai 65%)`;
    }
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

type CompareRow = { name: string; now: Partial<AccountFigures> & HoldResult; taken?: number; then?: Partial<AccountFigures> & HoldResult; main?: boolean };

/** The mode next to its variants, random entries and simply holding. */
function compareRows(m: ModeReport, others: ModeReport[]): CompareRow[] {
  const o = m.older;
  return [
    { name: "Mode ini", now: m.account, taken: m.account.taken, then: o?.account, main: true },
    { name: "Mode ini, biaya dobel", now: m.double_cost, taken: m.account.taken, then: o?.double_cost },
    ...(m.after_tax ? [m.after_tax.local, m.after_tax.abroad].map((x) => ({ name: `Mode ini, setelah pajak jual ${x.tax_pct}%`, now: x, taken: m.account.taken })) : []),
    { name: `Mode ini, tanpa ${m.without_best.left_out} trade terbaik`, now: m.without_best },
    ...(m.unseen ? [{ name: `Mode ini, sejak ${day(m.unseen.from)} saja`, now: { ...m.unseen, yearly_pct: undefined }, taken: m.unseen.taken }] : []),
    ...(m.random ? [{ name: "Masuk acak, hasil tengahnya", now: { return_pct: m.random.return_pct }, then: o?.random ? { return_pct: o.random.return_pct } : undefined }] : []),
    ...others.map((x) => ({ name: COMPARE[x.mode] ?? x.mode, now: x.account, taken: x.account.taken, then: x.older?.account })),
    { name: "Simpan BTC", now: m.hold_btc, then: o?.hold_btc },
    { name: m.term === "trend" ? "Simpan BTC dan ETH, separuh-separuh" : m.largest ? "Beli koin-koin itu rata" : "Beli semua koin rata", now: m.hold_basket, then: o?.hold_basket },
  ];
}
const fall = (x?: Partial<AccountFigures>) => (x?.max_drawdown_pct == null ? "—" : `-${x.max_drawdown_pct.toFixed(0)}%`);

function Compare({ m, others }: { m: ModeReport; others: ModeReport[] }) {
  const o = m.older;
  const rows = compareRows(m, others);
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
            <tr key={name} className={main ? "bg-raised font-semibold" : "text-muted"}>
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
  const longest = m.mode.startsWith("futures_weak_short") && m.mode !== "futures_weak_short_week" ? 20 : 7;
  const until = m.term === "days" ? `paling lambat ${longest} hari` : "saat trend-nya balik, dicek tiap hari";
  return (
    <div className="space-y-3">
      <Figures>
        <Figure name="Stop loss" value={m.side === "both" ? pct(p.stop_pct, 1).replace("-", "±") : pct(m.side === "long" ? p.stop_pct : -p.stop_pct, 1)} note="dari entry" />
        <Figure name="Kalau berhasil" value={between(p.up_pct[0], p.up_pct[1])} tone="text-up" note={`dalam ${span(p.up_days)}`} />
        <Figure name="Kalau gagal" value={between(p.down_pct[1], p.down_pct[0])} tone="text-down" note={`dalam ${span(p.down_days)}`} />
        <Figure name="Yang untung" value={`${Math.round(p.win * 100)} dari 100`} note={`rata-rata semua ${pct(p.average_pct, 1)}`} />
        <Figure name="Ditutup" value={until} />
      </Figures>
      {c ? (
        <p className="max-w-3xl text-xs text-faint">
          Dicek mundur di {c.trades.toLocaleString("en-US")} trade, pakai data sebelum trade-nya saja: {share(c.up_inside)} trade yang untung jatuh di rentang
          &quot;kalau berhasil&quot; (seharusnya sekitar 50%), dan lamanya cocok di {share(c.up_days_inside)}.
        </p>
      ) : null}
    </div>
  );
}

function Mode({ m, others }: { m: ModeReport; others: ModeReport[] }) {
  const t = TEXT[m.mode] ?? { title: m.mode, rule: "" };
  const v = verdictOf(m);
  const spare = others.some((o) => COMPARE[o.mode] === DAILY && o.verdict !== "failed");
  return (
    <Panel
      title={t.title}
      rows
      aside={<Chip tone={v.tone}>{v.label}</Chip>}
      help={
        <>
          <p>{t.rule}</p>
          <p>
            Diuji di {day(m.from)} sampai {day(m.to)}, {m.coins} koin ({m.delisted_coins} sudah delisting).
          </p>
        </>
      }
    >
      <div className="space-y-4">
        <p className="max-w-3xl text-muted">
          {spare && m.verdict === "failed"
            ? `${v.text} Versi yang dicek sekali sehari lolos, jadi itu yang dipakai.`
            : m.mode === ORDERS_MODE && m.verdict === "failed"
              ? "Belum boleh dipakai. Sinyal Spot jangka pendek tetap realtime saja, tanpa daftar order pagi."
              : v.text}
        </p>
        <Figures>
          <Figure name="Hasil" value={pct(m.account.return_pct)} tone={tone(m.account.return_pct)} note={`${day(m.from)} sampai ${day(m.to)}`} />
          <Figure name="Per tahun" value={pct(m.account.yearly_pct)} tone={tone(m.account.yearly_pct)} />
          <Figure name="Penurunan terdalam" value={fall(m.account)} />
          <Figure name="Trade diambil" value={m.account.taken.toLocaleString("en-US")} />
          {m.orders?.per_day ? (
            <Figure
              name="Order pagi"
              value={`${m.orders.per_day.toFixed(1)} per hari`}
              note={`${Math.round((m.orders.hit / m.orders.placed) * 100)} dari 100 kena; ${m.orders.signals.toLocaleString("en-US")} trade lewat sinyal realtime`}
            />
          ) : null}
          {m.older ? <Figure name={older(m)} value={pct(m.older.account.return_pct)} tone={tone(m.older.account.return_pct)} note={`penurunan ${fall(m.older.account)}`} /> : null}
          <Figure name="Kalau simpan BTC saja" value={pct(m.hold_btc.return_pct)} note={`penurunan ${fall(m.hold_btc)}`} />
        </Figures>
      </div>
      <ul className="grid gap-x-8 gap-y-3 lg:grid-cols-2">
        {m.checks.map((c) => (
          <li key={c.code} className="flex items-start gap-2.5">
            <Mark met={c.passed} />
            <span className={c.passed ? "text-muted" : ""}>{checkText(c.code, m)}</span>
          </li>
        ))}
      </ul>
      {m.curve.length > 1 ? (
        <figure>
          <figcaption className="pb-2 font-medium">Saldo mode ini (%)</figcaption>
          <EquityChart points={m.curve} start={0} />
        </figure>
      ) : null}
      <div>
        <More label="Rincian: perbandingan, per tahun, potensi">
          <div className="space-y-6">
            <div className="-mx-4 border-y border-rule md:-mx-5">
              <Compare m={m} others={others} />
            </div>
            {m.unseen ? (
              <p className="max-w-3xl text-xs text-muted">
                Aturan ini dipilih dari data sebelum {fullDay(m.unseen.from)}. Baris &quot;sejak {day(m.unseen.from)}&quot; memakai data sesudahnya saja, jadi paling jujur, tapi
                contohnya masih sedikit.
              </p>
            ) : null}
            <div className="-mx-4 border-y border-rule md:-mx-5">
              <Years m={m} />
            </div>
            <div className="space-y-3">
              <h3 className="font-medium">{m.checks.some((c) => c.code === "potential_right" && !c.passed) ? "Potensi, belum cocok jadi tidak ditulis di sinyalnya" : "Potensi yang akan ditulis di sinyalnya"}</h3>
              <Potential m={m} />
            </div>
            {!m.delisted_known ? <p className="text-xs text-brass">Daftar koin delisting tidak bisa diambil, jadi hasil uji ini bisa terlalu bagus.</p> : null}
          </div>
        </More>
      </div>
    </Panel>
  );
}

/** Everything on this page as plain text, Spot and Futures together: to keep, or to paste somewhere. */
export function reportText(all: ModeReport[], measuredAt: string | null): string {
  const lines = [`Uji mode, dihitung ${measuredAt ? when(measuredAt) : "-"}`];
  for (const m of all.filter((x) => !x.compare_with)) {
    lines.push("", `${TEXT[m.mode]?.title ?? m.mode}: ${verdictOf(m).label}`);
    lines.push(`Diuji ${day(m.from)} sampai ${day(m.to)}, ${m.coins} koin (${m.delisted_coins} delisting)`);
    for (const c of m.checks) lines.push(`${c.passed ? "[lolos]" : "[GAGAL]"} ${checkText(c.code, m)}`);
    for (const r of compareRows(
      m,
      all.filter((o) => o.compare_with === m.mode),
    )) {
      const then = r.then ? `; ${older(m)}: ${pct(r.then.return_pct)}, turun ${fall(r.then)}` : "";
      lines.push(`- ${r.name}: ${pct(r.now.return_pct)}, per tahun ${pct(r.now.yearly_pct)}, turun ${fall(r.now)}, ${r.taken ?? "-"} trade${then}`);
    }
    lines.push(`Per tahun: ${yearsOf(m).map((y) => `${y.year} ${pct(y.return_pct)} (BTC ${pct(y.btc_pct)})`).join(", ")}`);
  }
  return lines.join("\n");
}

/** Copies the whole result. Without permission for the clipboard (http) it shows the text to copy by hand. */
function CopyResult({ text }: { text: () => string }) {
  const [state, setState] = useState<"idle" | "done" | "show">("idle");
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(text());
      setState("done");
      window.setTimeout(() => setState("idle"), 3000);
    } catch {
      setState("show");
    }
  };
  return (
    <>
      <Button variant="quiet" onClick={() => void copy()}>
        {state === "done" ? "Tersalin" : "Salin hasil uji"}
      </Button>
      {state === "show" ? (
        <textarea
          readOnly
          aria-label="Hasil uji sebagai teks"
          value={text()}
          onFocus={(e) => e.target.select()}
          rows={10}
          className="num basis-full rounded-sm border border-rule-strong bg-ground px-3 py-2 text-xs"
        />
      ) : null}
    </>
  );
}

/** Why there may be no buys at all for months. */
function MarketNow({ now }: { now: NonNullable<ModeReport["market"]> }) {
  const far = Math.abs(now.distance_pct).toFixed(0);
  return (
    <p className="max-w-3xl">
      Saat dihitung, BTC {far}% di {now.strong ? "atas" : "bawah"} rata-rata 200 harinya, sejak {fullDay(now.since)}.{" "}
      <span className="text-muted">{now.strong ? "Semua mode boleh membuka trade baru." : "Selama itu mode yang cuma beli tidak membuka trade baru."}</span>
    </p>
  );
}

export function ModesView({ market }: { market: Market }) {
  const res = useApi<ModesResponse>("decisions/modes", 30_000);
  const d = res.data;
  const run = d?.evaluation;
  const shown = (d?.modes ?? []).filter((m) => (market === "futures") === m.mode.startsWith("futures"));
  const candidates = shown.filter((m) => !m.compare_with);
  const failed = candidates.filter((m) => m.verdict === "failed" && !m.unproven);
  const sheet = (m: ModeReport) => <Mode key={m.mode} m={m} others={shown.filter((o) => o.compare_with === m.mode)} />;
  return (
    <div className="space-y-5">
      {shown[0]?.market ? <MarketNow now={shown[0].market} /> : null}
      {res.error ? <ErrorNote message={res.error} /> : null}
      {res.loading && !d ? <Loading label="Memuat hasil uji" /> : null}
      {run && run.state !== "done" ? (
        <Notice tone={run.state === "running" ? "plain" : "brass"}>
          <p>{run.state === "running" ? `Sedang dihitung: ${run.stage}.` : `Perhitungan terakhir gagal: ${run.error ?? run.stage}`}</p>
        </Notice>
      ) : null}
      {d && !d.modes.length && run?.state !== "running" ? (
        <Notice tone="plain">
          <p className="text-muted">
            Belum pernah dihitung. Jalankan <code>systemctl start --no-block valtrixo-evaluate</code> di VPS.
          </p>
        </Notice>
      ) : null}
      {d?.modes.length ? (
        <div className="flex flex-wrap items-center gap-3">
          <CopyResult text={() => reportText(d.modes, d.measured_at)} />
          <span className="text-xs text-muted">Spot dan Futures sekaligus, jadi teks. Dihitung {d.measured_at ? when(d.measured_at) : "—"}.</span>
        </div>
      ) : null}
      {candidates.filter((m) => !failed.includes(m)).map(sheet)}
      {failed.length && failed.length === candidates.length ? <p className="text-muted">Belum ada mode yang lolos di sini, jadi tidak ada sinyalnya.</p> : null}
      {failed.length ? <More label={`Yang tidak lolos (${failed.length})`}>{failed.map(sheet)}</More> : null}
      {shown.length ? (
        <More label="Cara ujinya">
          <p className="max-w-3xl text-muted">
            Ukurannya sama untuk semua mode dan tidak memakai pengaturanmu: risiko 1% per trade (1.5% untuk BTC + ETH), maksimal 10 posisi, maksimal 20% modal per koin, tanpa pinjaman. Syarat lolosnya
            ditulis sebelum hasil ini ada.
          </p>
          <p className="max-w-3xl text-muted">
            Di data acak yang tidak bisa menghasilkan untung, bisa sampai 1 dari 11 uji tetap lolos karena kebetulan. Karena itu mode yang lolos masih harus dibuktikan di paper
            trading; hasilnya di halaman{" "}
            <Link href="/signals" className={inlineLink}>
              Sinyal
            </Link>
            .
          </p>
        </More>
      ) : null}
    </div>
  );
}
