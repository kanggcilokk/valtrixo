import { Explain } from "@/components/Explain";
import { Ladder } from "@/components/Ladder";
import { ActionLink, Chip, Figure, Figures, gainTone, PaperChip } from "@/components/ui";
import { when } from "@/lib/format";
import { priceFromResult } from "@/lib/ladder";
import { lossAtStop, trendCards, type TrendCard } from "@/lib/trend";
import type { PaperMode, PaperResponse } from "@/lib/types";

const px = (v: number) => v.toLocaleString("en-US", { maximumSignificantDigits: 6 });
const pct = (v: number) => `${v > 0 ? "+" : ""}${v.toFixed(1)}%`;

/** The three averages side by side: green when the price is above, red when it is below. */
function Averages({ c }: { c: TrendCard }) {
  return (
    <dl className="num grid grid-cols-3 gap-2">
      {c.now.averages.map((a) => (
        <div key={a.days} className={`border-t-2 pt-2 ${a.side === "long" ? "border-up" : "border-down"}`}>
          <dt className="text-xs text-muted">Rata-rata {a.days} hari</dt>
          <dd className="font-medium">{px(a.value)}</dd>
          <dd className={`text-xs ${a.side === "long" ? "text-up" : "text-down"}`}>
            {a.side === "long" ? "Harga di atas" : "Harga di bawah"}
          </dd>
        </div>
      ))}
    </dl>
  );
}

function Card({ c, passed }: { c: TrendCard; passed: boolean }) {
  const t = c.trade;
  const loss = t ? lossAtStop(t) : null;
  return (
    <article aria-label={`${c.coin} ${c.word}`} className="panel flex flex-col">
      <div className="panel-head">
        <h3 className="flex flex-wrap items-center gap-2.5">
          <span className="heading">{c.coin}</span>
          <Chip tone={c.word === "LONG" ? "up" : c.word === "SHORT" ? "down" : "plain"}>{c.word}</Chip>
          <PaperChip />
          {passed ? null : <Chip tone="brass">Belum lolos uji</Chip>}
        </h3>
        {t?.result_pct != null ? (
          <span className={`num text-md font-semibold ${gainTone(t.result_pct)}`}>{pct(t.result_pct)}</span>
        ) : (
          <span className="num text-muted">{px(c.now.close)}</span>
        )}
      </div>
      <div className="panel-body flex flex-1 flex-col gap-4">
        {t ? <Ladder side={t.side} entry={t.entry_price ?? t.price} stop={t.stop} targets={[]} hits={[]} price={priceFromResult(t.entry_price, t.result_pct, t.side)} /> : null}
        <Averages c={c} />
        {c.note ? <p className="text-muted">{c.note}</p> : null}
        <Figures>
          {c.turns.map((x) => (
            <Figure key={x.what} name={x.what} value={px(x.price)} note={`${pct((x.price / c.now.close - 1) * 100)} dari harga tutup terakhir`} />
          ))}
          {t ? (
            <>
              <Figure name="Ukuran" value={`${t.share_pct.toFixed(0)}% modal, tanpa leverage`} />
              {loss !== null ? <Figure name="Kalau kena stop" value={`-${loss.toFixed(1)}% modal`} tone="text-down" /> : null}
            </>
          ) : null}
        </Figures>
        <div className="mt-auto flex flex-wrap items-center gap-2 pt-1">
          {t ? (
            <>
              <ActionLink href={`/journal?sinyal=${t.id}`}>{t.followed ? "Catat posisi lagi" : "Catat di Jurnal"}</ActionLink>
              <Explain subject={`signal:${t.id}`} />
            </>
          ) : null}
          <p className="text-xs text-faint">
            {t ? `Sejak ${when(t.signal_at)}. ` : ""}Dicek {when(c.now.at)}, tiap hari jam 07:00 WIB.
          </p>
        </div>
      </div>
    </article>
  );
}

/** BTC and ETH futures: be long, be short, or wait. The main signal of the app. */
export function TrendCards({ paper, mode }: { paper: PaperResponse; mode: PaperMode }) {
  const cards = trendCards(paper, mode);
  if (!cards.length) return null;
  return (
    <section aria-label="BTC dan ETH Futures" className="space-y-3">
      <div className="grid gap-5 lg:grid-cols-2">
        {cards.map((c) => (
          <Card key={c.coin} c={c} passed={mode.passed} />
        ))}
      </div>
      {mode.passed ? null : (
        <p className="max-w-3xl text-xs text-brass">
          Di histori arahnya untung, tapi perkiraan untung per trade-nya belum cocok dengan kenyataan. Jadi ini jalan buat dinilai dulu, jangan diikuti pakai uang asli.
        </p>
      )}
    </section>
  );
}
