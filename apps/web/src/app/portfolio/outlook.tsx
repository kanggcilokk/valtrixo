"use client";

import { ErrorNote, Loading } from "@/components/States";
import { Chip, Figure, Figures, More } from "@/components/ui";
import { day } from "@/lib/format";
import { about, big, costNote, count, marketText, marketTitle, place, rangeName, signedPct, SIZE_NAME, wayRows, whyNot } from "@/lib/purpose";
import type { CoinOutlook } from "@/lib/types";
import { useApi } from "@/lib/useApi";

const wide = (v: number, from: number) => signedPct((v / from - 1) * 100);

/** One range: from where to where, with today's price and the owner's average cost on it. */
function Range({ r, now, cost }: { r: CoinOutlook["ranges"][number]; now: number; cost: number | null }) {
  const inside = cost !== null && cost >= r.low && cost <= r.high;
  return (
    <li className="grid gap-x-6 gap-y-1.5 sm:grid-cols-[8rem_minmax(0,1fr)] sm:items-center">
      <span className="font-medium">{rangeName(r.days)}</span>
      <div className="num">
        <div className="relative h-4" aria-hidden>
          <div className="absolute inset-x-0 top-1/2 h-1.5 -translate-y-1/2 rounded-full bg-rule-strong" />
          {inside ? <span className="absolute top-1/2 h-4 w-1 -translate-x-1/2 -translate-y-1/2 rounded-[1px] bg-brass" style={{ left: `${place(r.low, r.high, cost)}%` }} /> : null}
          <span className="absolute top-1/2 h-3 w-3 -translate-x-1/2 -translate-y-1/2 rotate-45 border-2 border-panel bg-paper" style={{ left: `${place(r.low, r.high, now)}%` }} />
        </div>
        <div className="flex justify-between gap-4 text-xs">
          <span>
            {about(r.low)} <span className="text-down">{wide(r.low, now)}</span>
          </span>
          <span>
            {about(r.high)} <span className="text-up">{wide(r.high, now)}</span>
          </span>
        </div>
      </div>
    </li>
  );
}

function Proof({ o }: { o: CoinOutlook }) {
  const rows = wayRows(o.test);
  if (!o.test || !rows.length) return null;
  return (
    <More label="Seberapa terbukti aturan jangka panjangnya?">
      <div className="space-y-3">
        <p className="max-w-3xl text-muted">
          {o.test.buys} pembelian di {o.test.coins} koin besar, tiap awal bulan {day(o.test.from)} sampai {day(o.test.to)}, dilihat setahun kemudian. Koin yang sudah mati ikut dihitung.
        </p>
        <div className="overflow-x-auto">
          <table className="grid-table stack">
            <thead>
              <tr>
                <th>Cara</th>
                <th className="r">Rata-rata</th>
                <th className="r">Hasil tengah</th>
                <th className="r">10% terburuk</th>
              </tr>
            </thead>
            <tbody className="num">
              {rows.map((x) => (
                <tr key={x.name}>
                  <td>{x.name}</td>
                  <td className="r" data-label="Rata-rata">{x.average}</td>
                  <td className="r" data-label="Hasil tengah">{x.middle}</td>
                  <td className="r" data-label="10% terburuk">{x.worst}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        {whyNot(o.test) ? <p className="max-w-3xl text-muted">{whyNot(o.test)}</p> : null}
        {o.test.spells.length ? (
          <div className="space-y-1.5">
            <p className="max-w-3xl text-muted">BTC jarang semurah itu, jadi buktinya cuma segini:</p>
            <ul className="num space-y-1 text-xs">
              {o.test.spells.map((s) => (
                <li key={s.at}>
                  {day(s.at)}: {s.after_pct["365"] !== undefined ? `setahun kemudian ${signedPct(s.after_pct["365"])}` : "belum setahun"}
                  {s.deepest_pct !== null ? `, sempat turun ${signedPct(s.deepest_pct)}` : ""}
                </li>
              ))}
            </ul>
          </div>
        ) : null}
      </div>
    </More>
  );
}

/** A coin over months: the market, a range for the price, and its fundamentals. ``said``: the advice above gave the market already. */
export function Outlook({ asset, cost, said }: { asset: string; cost: number | null; said: boolean }) {
  const res = useApi<CoinOutlook>(`portfolio/assets/${asset}/outlook`, 600_000);
  const o = res.data;
  if (res.error) return <ErrorNote message={res.error} />;
  if (!o) return <Loading label="Memuat gambaran jangka panjang" />;
  const m = o.market;
  const f = o.fundamentals;
  const note = costNote(o.ranges.at(-1), cost);
  return (
    <>
      <section aria-label="Pasar jangka panjang" className="space-y-2">
        <h3 className="flex flex-wrap items-center gap-2 font-semibold">
          Pasar jangka panjang
          {m ? <Chip tone={marketTitle(m).tone}>{marketTitle(m).word}</Chip> : null}
        </h3>
        {said ? null : m ? (
          <p className="max-w-3xl text-muted">
            {marketText(m)}
            {m.kind === "cheap" ? " Di titik begini pemilik BTC rata-rata lagi rugi. Pegang bukan berarti aman: harga masih bisa turun jauh dulu." : ""}
          </p>
        ) : (
          <p className="text-muted">Histori BTC belum cukup buat menilai pasarnya.</p>
        )}
        {o.test?.verdict === "passed" ? null : (
          <p className="max-w-3xl text-brass">
            {o.test ? "Aturan ini belum lolos uji histori di server ini, jadi cuma info, bukan saran jual." : "Aturan ini belum diuji di server ini. Ujinya jalan sendiri tiap Senin dini hari."}
          </p>
        )}
        <Proof o={o} />
      </section>

      <section aria-label="Perkiraan harga" className="space-y-3">
        <h3 className="font-semibold">Perkiraan rentang harga</h3>
        {o.ranges.length && o.price !== null ? (
          <>
            <ul className="space-y-3">
              {o.ranges.map((r) => (
                <Range key={r.days} r={r} now={o.price as number} cost={cost} />
              ))}
            </ul>
            <p className="max-w-3xl text-xs text-muted">
              Di histori, {Math.round(Math.min(...o.ranges.map((r) => r.inside)) * 100)} sampai {Math.round(Math.max(...o.ranges.map((r) => r.inside)) * 100)} dari 100 harga berakhir di dalam rentang
              seperti ini. Kotak putih = harga sekarang{cost ? ", garis kuning = harga rata-ratamu" : ""}. {note}
            </p>
            <p className="max-w-3xl text-xs text-muted">Naik atau turunnya tidak ditebak. Semua cara yang dites, termasuk fundamental, kalah dari sekadar bilang &ldquo;harganya tetap&rdquo;.</p>
          </>
        ) : (
          <p className="text-muted">{o.test ? "Histori harga koin ini belum cukup." : "Muncul setelah uji histori berikutnya, karena ketepatannya diukur dulu."}</p>
        )}
      </section>

      <section aria-label="Fundamental" className="space-y-3">
        <h3 className="font-semibold">Fundamental</h3>
        {f ? (
          <>
            <Figures>
              {f.market_cap !== null ? <Figure name="Kapitalisasi" value={big(f.market_cap)} note={f.size ? SIZE_NAME[f.size] : undefined} /> : null}
              {f.supply_change_pct !== null ? <Figure name="Jumlah koin beredar" value={signedPct(f.supply_change_pct, 1)} note="dalam setahun" /> : null}
              {f.active_addresses !== null ? (
                <Figure name="Alamat aktif per hari" value={count(f.active_addresses)} note={f.active_change_pct !== null ? `${signedPct(f.active_change_pct)} dari tahun lalu` : undefined} />
              ) : null}
              {f.mvrv !== null ? <Figure name="Harga dibanding modal pemiliknya" value={`${f.mvrv.toFixed(2).replace(".", ",")}x`} note={f.mvrv < 1 ? "rata-rata lagi rugi" : "rata-rata lagi untung"} /> : null}
            </Figures>
            <p className="max-w-3xl text-xs text-muted">
              Buat info, bukan dasar saran: di histori, angka per koin ini tidak konsisten memprediksi harga. Sumber: Coin Metrics, {day(f.as_of)}.
            </p>
          </>
        ) : (
          <p className="text-muted">Coin Metrics tidak punya data terbaru buat {asset}, atau datanya belum diambil.</p>
        )}
      </section>
    </>
  );
}
