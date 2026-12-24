"use client";

import { Explain } from "@/components/Explain";
import { Ladder } from "@/components/Ladder";
import { useLiveData } from "@/components/LiveData";
import { TrendCards } from "@/components/TrendCards";
import { Empty, ErrorNote } from "@/components/States";
import { ActionLink, Chip, Figure, Figures, gainTone, More, Panel, PaperChip } from "@/components/ui";
import { when } from "@/lib/format";
import { priceFromResult } from "@/lib/ladder";
import { EXIT_WORDS, MODE_NAMES, ORDERS_MODE, between, cadence, days, paperMarket, percent0, trialState, waitingNote } from "@/lib/paper";
import { TREND_MODE, trendMode } from "@/lib/trend";
import type { PaperMode, PaperResponse, PaperTrade } from "@/lib/types";
import { useApi } from "@/lib/useApi";

const px = (v: number | null | undefined) => (v == null ? "—" : v.toLocaleString("en-US", { maximumSignificantDigits: 6 }));
const tone = (v: number | null | undefined) => gainTone(v, 0.05);
const pct1 = (v: number | null | undefined) => (v == null ? "—" : `${v > 0 ? "+" : ""}${v.toFixed(1)}%`);

/** One PAPER trade on its own sheet: what it is, how close to its stop and targets, until when. */
function Running({ t, term }: { t: PaperTrade; term: PaperMode["term"] }) {
  const base = t.entry_price ?? t.price;
  const waiting = t.state === "waiting";
  const p = t.potential;
  const futures = t.market === "futures";
  const name = `${t.symbol.replace(/USDT$/, "")} ${futures ? t.side.toUpperCase() : "BUY"}`;
  return (
    <article aria-label={name} className="panel flex flex-col">
      <div className="panel-head">
        <h3 className="flex flex-wrap items-center gap-2">
          <Chip tone={t.side === "short" ? "down" : "up"}>{futures ? t.side.toUpperCase() : "BUY"}</Chip>
          <span className="heading">{t.symbol.replace(/USDT$/, "")}</span>
          <span className="text-muted">
            {futures ? "Futures 1x" : "Spot"}, {term === "days" ? "jangka pendek" : "jangka panjang"}
          </span>
        </h3>
        <span className={`text-xs font-medium ${waiting ? "text-brass" : t.hits.length ? "text-up" : "text-muted"}`}>{waitingNote(t, term)}</span>
      </div>
      <div className="panel-body flex flex-1 flex-col gap-4">
        <Ladder side={t.side} entry={base} stop={t.stop} targets={t.targets} hits={t.hits} price={waiting ? null : priceFromResult(t.entry_price, t.result_pct, t.side)} />
        <Figures>
          <Figure name="Ditutup" value={term === "weeks" ? "Saat trend patah" : t.state === "open" ? when(t.until) : "Maksimal 7 hari"} />
          <Figure name="Ukuran" value={`${t.share_pct.toFixed(0)}% modal PAPER`} />
          {p ? (
            <>
              <Figure name="Kalau berhasil" value={between(p.up_pct[0], p.up_pct[1])} tone="text-up" note={`biasanya ${days(p.up_days)}`} />
              <Figure name="Kalau gagal" value={between(p.down_pct[1], p.down_pct[0])} tone="text-down" note={`biasanya ${days(p.down_days)}`} />
              <Figure name="Untung di histori" value={`${(p.win * 100).toFixed(0)} dari 100`} />
            </>
          ) : null}
        </Figures>
        <div className="mt-auto flex flex-wrap items-center gap-2 pt-1">
          <ActionLink href={futures ? `/journal?sinyal=${t.id}` : `/portfolio?catat=${t.id}`}>
            {t.followed ? (futures ? "Catat posisi lagi" : "Catat pembelian lagi") : futures ? "Catat di Jurnal" : "Catat di Portfolio"}
          </ActionLink>
          <Explain subject={`signal:${t.id}`} />
          {t.followed ? <p className="basis-full text-xs text-muted">Kamu punya posisi yang ikut sinyal ini. Sarannya ada di Ringkasan.</p> : null}
        </div>
      </div>
    </article>
  );
}

/** The buy orders of this morning, for one day. Nothing while the market is weak: the line above the page says why. */
function Orders({ m }: { m: PaperMode }) {
  const { tickers } = useLiveData();
  if (!m.orders.length && !m.strong) return null;
  const now = (symbol: string) => Number(tickers.data?.tickers.find((t) => t.symbol === symbol)?.last_price) || null;
  const away = (t: PaperTrade) => {
    const p = now(t.symbol);
    return p ? (t.price / p - 1) * 100 : null;
  };
  const from = (v: number | null | undefined, price: number) => (v == null ? "" : pct1((v / price - 1) * 100));
  const rows = [...m.orders].sort((a, b) => (away(a) ?? 0) - (away(b) ?? 0));
  return (
    <Panel
      title="Order pagi"
      flush={rows.length > 0}
      aside={rows[0]?.until ? <span className="text-xs text-muted">Berlaku sampai {when(rows[0].until)}</span> : null}
      help={
        <>
          <p>
            Di Binance Spot pilih Beli, jenis Stop Limit, lalu isi pemicu dan limit. Ordernya baru terbeli kalau harga naik sampai pemicu, jadi kamu tidak perlu menunggu di depan
            layar.
          </p>
          <p>Begitu ada yang kena kamu dikabari di Telegram, juga kalau belum sempat pasang. Stop dan TP dipasang setelah itu.</p>
          <p>Daftarnya diganti tiap jam 07:00 WIB. Order lama yang tidak ada lagi di daftar baru perlu kamu batalkan di Binance.</p>
        </>
      }
    >
      {rows.length ? (
        <div className="overflow-x-auto">
          <table className="grid-table stack">
            <thead>
              <tr>
                <th>Koin</th>
                <th className="r">Pemicu</th>
                <th className="r">Limit</th>
                <th className="r">Harga sekarang</th>
                <th className="r">Stop</th>
                <th className="r">TP1</th>
                <th className="r">TP2</th>
                <th className="r">Ukuran</th>
              </tr>
            </thead>
            <tbody className="num">
              {rows.map((t) => {
                const gap = away(t);
                return (
                  <tr key={t.id}>
                    <td className="font-semibold">{t.symbol.replace(/USDT$/, "")}</td>
                    <td className="r font-medium" data-label="Pemicu">
                      {px(t.price)}
                    </td>
                    <td className="r" data-label="Limit">
                      {px(t.limit)}
                    </td>
                    <td className="r" data-label="Harga sekarang">
                      <span>
                        {px(now(t.symbol))}
                        <span className={`block text-xs ${gap != null && gap <= 0 ? "text-up" : "text-faint"}`}>
                          {gap == null ? " " : gap > 0 ? `naik ${gap.toFixed(1)}% lagi` : "sudah lewat pemicu"}
                        </span>
                      </span>
                    </td>
                    <td className="r" data-label="Stop">
                      <span>
                        {px(t.stop)}
                        <span className="block text-xs text-down">{from(t.stop, t.price)}</span>
                      </span>
                    </td>
                    {[0, 1].map((n) => (
                      <td key={n} className="r" data-label={`TP${n + 1}`}>
                        <span>
                          {px(t.targets[n])}
                          <span className="block text-xs text-up">{from(t.targets[n], t.price)}</span>
                        </span>
                      </td>
                    ))}
                    <td className="r" data-label="Ukuran">
                      {t.share_pct.toFixed(0)}% modal
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      ) : (
        <Empty>{m.listed_at ? "Tidak ada koin yang dekat level tembusnya. Kalau ada yang tiba-tiba tembus, sinyalnya tetap datang." : "Daftar pertamanya datang jam 07:00 WIB."}</Empty>
      )}
    </Panel>
  );
}

/** PAPER so far, with what the history test said next to it: the comparison this test is for. */
function Results({ modes, trial = false }: { modes: PaperMode[]; trial?: boolean }) {
  return (
    <div className="overflow-x-auto">
      <table className="grid-table stack">
        <thead>
          <tr>
            <th>Mode</th>
            <th className="r !whitespace-normal">Trade selesai</th>
            <th className="r !whitespace-normal">Yang untung</th>
            <th className="r !whitespace-normal">Rata-rata per trade</th>
            <th className="r !whitespace-normal">Hasil akun</th>
            <th className="r !whitespace-normal">Penurunan terdalam</th>
          </tr>
        </thead>
        <tbody className="num">
          {modes.map((m) => {
            const { results: r, expected: e } = m;
            const said = (v: string | null) => <span className="block text-xs text-faint">{v ? `histori ${v}` : " "}</span>;
            return (
              <tr key={m.mode} className="align-top">
                <td className="min-w-44 !whitespace-normal">
                  <span className="font-medium">{MODE_NAMES[m.mode] ?? m.mode}</span>
                  <span className="block text-xs text-muted">
                    {m.active ? `${cadence(m)}${m.passed || trial ? "" : ", belum lolos uji histori"}` : m.passed ? "versi lama, tidak membuka trade baru" : trial ? "belum diukur di histori" : "belum lolos uji histori"}
                    {m.active ? (m.started_at ? `, sejak ${when(m.started_at)}` : ", belum mulai") : null}
                  </span>
                </td>
                <td className="r" data-label="Trade selesai">{r.closed}</td>
                <td className="r" data-label="Yang untung">
                  <span>
                    {r.win_rate == null ? "—" : `${(r.win_rate * 100).toFixed(0)}%`}
                    {said(e?.win_rate != null ? `${(e.win_rate * 100).toFixed(0)}%` : null)}
                  </span>
                </td>
                <td className={`r ${tone(r.average_pct)}`} data-label="Rata-rata per trade">
                  <span>
                    {pct1(r.average_pct)}
                    {said(e?.average_pct != null ? pct1(e.average_pct) : null)}
                  </span>
                </td>
                <td className={`r ${tone(r.return_pct)}`} data-label="Hasil akun">
                  <span>
                    {pct1(r.return_pct)}
                    {said(e?.yearly_pct != null ? `${percent0(e.yearly_pct)} per tahun` : null)}
                  </span>
                </td>
                <td className="r" data-label="Penurunan terdalam">
                  <span>
                    {r.max_drawdown_pct > 0.05 ? `-${r.max_drawdown_pct.toFixed(1)}%` : "0%"}
                    {said(e?.max_drawdown_pct != null ? `-${e.max_drawdown_pct.toFixed(0)}%` : null)}
                  </span>
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

/** The newest finished trades, folded away. */
function Finished({ modes, label = "" }: { modes: PaperMode[]; label?: string }) {
  const rows = modes
    .flatMap((m) => m.finished.map((t) => ({ t, m })))
    .sort((a, b) => (b.t.exit_at ?? b.t.signal_at).localeCompare(a.t.exit_at ?? a.t.signal_at));
  if (!rows.length) return null;
  return (
    <More label={`Lihat ${rows.length} trade ${label ? `${label} ` : ""}terakhir yang selesai`}>
      <Panel flush>
        <div className="max-h-[32rem] overflow-auto">
          <table className="grid-table stack">
            <thead>
              <tr>
                <th>Koin</th>
                <th>Mode</th>
                <th>Sinyal</th>
                <th>Berakhir karena</th>
                <th className="r">Entry</th>
                <th className="r">Keluar</th>
                <th className="r">Hasil</th>
              </tr>
            </thead>
            <tbody className="num">
              {rows.map(({ t, m }) => (
                <tr key={t.id}>
                  <td className="font-medium">{t.symbol.replace(/USDT$/, "")}</td>
                  <td className="text-muted" data-label="Mode">
                    {MODE_NAMES[m.mode] ?? m.mode}
                  </td>
                  <td data-label="Sinyal">{when(t.signal_at)}</td>
                  <td data-label="Berakhir karena">{t.state === "missed" ? "Batal sebelum entry" : (EXIT_WORDS[t.exit_reason ?? ""] ?? "Target tercapai")}</td>
                  <td className="r" data-label="Entry">
                    {px(t.entry_price)}
                  </td>
                  <td className="r" data-label="Keluar">
                    {px(t.exit_price)}
                  </td>
                  <td className={`r font-medium ${tone(t.result_pct)}`} data-label="Hasil">
                    {pct1(t.state === "missed" ? null : t.result_pct)}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </Panel>
    </More>
  );
}

/** What the trial holds now, one line each: it is there to look at, so without the sheet and buttons of a signal. */
function Holding({ modes }: { modes: PaperMode[] }) {
  const rows = modes.flatMap((m) => m.running.map((t) => ({ t, m })));
  if (!rows.length) return null;
  return (
    <Panel title="Trade uji yang jalan" flush>
      <div className="overflow-x-auto">
        <table className="grid-table stack">
          <thead>
            <tr>
              <th>Koin</th>
              <th>Mode</th>
              <th>Sinyal</th>
              <th>Status</th>
              <th className="r">Harga</th>
              <th className="r">Stop</th>
              <th className="r">Hasil sejauh ini</th>
            </tr>
          </thead>
          <tbody className="num">
            {rows.map(({ t, m }) => (
              <tr key={t.id}>
                <td className="font-medium">{t.symbol.replace(/USDT$/, "")}</td>
                <td className="text-muted" data-label="Mode">
                  {MODE_NAMES[m.mode] ?? m.mode}
                </td>
                <td data-label="Sinyal">{when(t.signal_at)}</td>
                <td data-label="Status">{t.state === "waiting" ? "Menunggu harga" : waitingNote(t, m.term)}</td>
                <td className="r" data-label="Harga">
                  {px(t.entry_price ?? t.price)}
                </td>
                <td className="r" data-label="Stop">
                  {px(t.stop)}
                </td>
                <td className={`r font-medium ${tone(t.result_pct)}`} data-label="Hasil sejauh ini">
                  {pct1(t.result_pct)}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </Panel>
  );
}

/** The buys that the BTC filter holds back, on an account of their own. */
function Trial({ modes }: { modes: PaperMode[] }) {
  if (!modes.length) return null;
  return (
    <>
      <Panel
        title="Uji tanpa filter BTC"
        aside={<Chip tone="brass">Buat dilihat saja</Chip>}
        flush
        help={
          <p>
            Selama BTC di bawah rata-rata 200 harinya, mode utama tidak membuka trade. Di sini trade yang ditahan itu tetap dicatat, supaya kelihatan apakah filternya
            memang berguna. Hasilnya tidak dihitung ke syarat uang asli.
          </p>
        }
      >
        <p className="max-w-3xl px-4 py-3 text-muted md:px-5">{trialState(modes)} Jangan ikuti pakai uang asli.</p>
        <Results modes={modes} trial />
      </Panel>
      <Holding modes={modes} />
      <Finished modes={modes} label="uji tanpa filter" />
    </>
  );
}

/** The trial, for the fold of what is only recorded. */
export function PaperTrial() {
  const res = useApi<PaperResponse>("decisions/paper", 30_000);
  return res.data?.enabled ? <Trial modes={res.data.trials} /> : null;
}

/** The modes that passed their history test, tried on live prices without money. */
export function PaperModes() {
  const res = useApi<PaperResponse>("decisions/paper", 30_000);
  const d = res.data;
  if (res.error) return <ErrorNote message={res.error} />;
  if (!d?.enabled) return null;
  const trend = trendMode(d);
  const others = d.modes.filter((m) => m.mode !== TREND_MODE);
  const running = others.flatMap((m) => m.running.map((t) => ({ t, m })));
  // a mode that failed its test and never traded has nothing to compare; it is on Riset › Performa
  const measured = [...d.modes.filter((m) => m.mode === TREND_MODE), ...others].filter((m) => m.active || m.results.closed > 0);
  const market = paperMarket(d.modes);
  const orders = d.modes.find((m) => m.mode === ORDERS_MODE && m.active);
  const notes = [...new Set(d.modes.map((m) => m.note).filter(Boolean))];
  return (
    <>
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
        <PaperChip />
        <p className="max-w-3xl">
          {market.text} <span className="text-muted">{market.then}</span>
        </p>
        {notes.map((n) => (
          <p key={n} className="basis-full text-xs text-brass">
            {n}
          </p>
        ))}
      </div>
      {trend ? <TrendCards paper={d} mode={trend} /> : null}
      {orders ? <Orders m={orders} /> : null}
      {running.length ? (
        <div className="grid gap-5 xl:grid-cols-2">
          {running.map(({ t, m }) => (
            <Running key={t.id} t={t} term={m.term} />
          ))}
        </div>
      ) : (
        <Panel title={trend ? "Koin lain" : "Trade yang jalan"}>
          <Empty>Belum ada. Kalau tidak ada setup yang memenuhi syarat, tidak ada sinyal.</Empty>
        </Panel>
      )}
      {measured.length ? (
        <Panel
          title="Hasil PAPER dibanding histori"
          flush
          help={
            <p>
              Tidak ada yang dibeli atau dijual. Trade-nya diikuti dengan aturan dan biaya yang sama dengan uji histori, supaya hasilnya bisa dibandingkan. Jangan pakai
              uang asli sebelum syarat di Ringkasan terpenuhi.
            </p>
          }
        >
          <Results modes={measured} />
        </Panel>
      ) : null}
      <Finished modes={d.modes} />
    </>
  );
}
