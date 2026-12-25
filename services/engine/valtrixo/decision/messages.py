"""Telegram messages of the decision engine: their wording, and sending each one once.

A message is stored in ``notification_log`` in the same transaction as the change it reports and sent
afterwards. The fingerprint is unique, so a restart or a repeated run cannot send it twice.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping, Sequence
from datetime import timedelta
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from valtrixo.ai.crypto import KeyBox, KeyBoxError
from valtrixo.alerts import layout
from valtrixo.alerts.telegram import TelegramClient, TelegramError, esc
from valtrixo.core.config import Settings
from valtrixo.core.logging import ctx
from valtrixo.core.text import price_text
from valtrixo.core.timeframes import ms_to_datetime, now_ms
from valtrixo.db import decision_repo as drepo
from valtrixo.db.models import AlertSettings, NotificationLog, Signal
from valtrixo.decision import longterm as lt
from valtrixo.decision.holdings import Advice
from valtrixo.risk.engine import note as risk_note
from valtrixo.signals.exits import ExitPlan

log = logging.getLogger("valtrixo.decision.messages")
LABEL = "PAPER"
LATE = timedelta(hours=1)  # a signal message this old is not sent any more
OLD_ENGINE = ("signal:", "forecast:")  # fingerprints of messages about signals of engine v1.0
CATEGORIES = (
    "high",
    "chance",
    "watch",
)  # kinds of ``valtrixo.categories``: HIGH CONVICTION, OPPORTUNITY, WATCHLIST

DECISION_WORDS = {
    "BUY": "BUY",
    "LONG": "LONG",
    "SHORT": "SHORT",
    "WAIT": "WAIT",
    "HOLD": "HOLD",
    "PARTIAL_SELL": "JUAL SEBAGIAN",
    "FULL_SELL": "JUAL SEMUA",
    "HOLD_LONG": "HOLD LONG",
    "HOLD_SHORT": "HOLD SHORT",
    "CLOSE_LONG": "TUTUP LONG",
    "CLOSE_SHORT": "TUTUP SHORT",
}


def pct(x: float, base: float) -> str:
    return f"{(x / base - 1) * 100:+.1f}%"


def coin(symbol: str) -> str:
    """The coin's name; every pair is against USDT."""
    return esc(symbol.removesuffix("USDT"))


def shares(plan: ExitPlan, verb: str) -> str:
    """What to do at every target: "Jual 30% di TP1, 20% di TP2, sisanya ikut trailing stop."."""
    parts = [f"{tp.fraction * 100:g}% di TP{n}" for n, tp in enumerate(plan.take_profits, 1)]
    rest = "sisanya ikut trailing stop" if plan.trails else ""
    if not parts:
        return "Tanpa target, ikut trailing stop." if rest else ""
    return f"{verb} {', '.join([*parts, rest] if rest else parts)}."


def signal_text(symbol: str, strategy: str, record: str, s: Signal) -> str:
    """A signal of the older engine."""
    futures = s.market == "futures"
    long = not futures or s.side == "long"
    word = "BUY" if not futures else "LONG" if long else "SHORT"
    price, stop = float(s.current_price), float(s.stop_loss or 0)
    plan = ExitPlan.from_dict(s.exit_plan)
    size: Mapping[str, Any] = s.sizing or {}
    rows = [("Entry", f"{price_text(float(s.entry_low or 0))} - {price_text(float(s.entry_high or 0))}", "")]
    rows.append(("Stop", price_text(stop), pct(stop, price)))
    for n, tp in enumerate((s.tp1, s.tp2, s.tp3), 1):
        if tp is not None and n <= len(plan.take_profits):
            rows.append((f"TP{n}", price_text(float(tp)), pct(float(tp), price)))
    if futures and size.get("leverage"):
        rows.append(("Likuidasi", price_text(float(size["liquidation_price"])), ""))
    how = [shares(plan, "Tutup" if futures else "Jual")]
    if s.entry_until is not None:
        how.insert(0, f"Masuk paling lambat {layout.clock(s.entry_until)}. Lewat itu jangan dikejar.")
    amount = []
    if futures and size.get("leverage"):
        amount.append(f"Leverage {size['leverage']}x isolated, margin {size['margin']} USDT")
    if size.get("quantity"):
        sample = ", dari modal contoh 1.000 USDT" if size.get("nominal_capital") else ""
        amount.append(
            f"{size['quantity']} {coin(symbol)} (sekitar {size['notional']} USDT), "
            f"risiko {size['risk_amount']} USDT{sample}"
        )
    why = [f"Skor {float(s.score):.0f}/100, bukan peluang menang.", esc(record), esc(s.explanation)[:500]]
    if s.risks:
        why.append("Risiko: " + esc(" ".join(s.risks))[:400])
    return layout.message(
        layout.title(
            layout.BUY if long else layout.SHORT,
            f"{word} {coin(symbol)}",
            LABEL,
            f"{'Futures' if futures else 'Spot'}, {esc(strategy)}",
        ),
        "\n".join(x for x in (layout.levels(rows), *how) if x),
        layout.section("Ukuran", *amount),
        layout.section("Risk Engine", *map(esc, risk_note(s))),
        layout.fold("\n".join(why)),
    )


def forecast_text(symbol: str, side: str, agreement: str) -> str:
    what = {"with": "sekarang searah", "against": "sekarang berlawanan arah"}.get(
        agreement, "tidak lagi punya arah yang jelas"
    )
    return layout.message(
        layout.title(layout.NOTED, f"Forecast {coin(symbol)} berubah", LABEL, f"Untuk sinyal {side}"),
        f"Forecast yang arahnya terbukti {what}. Stop dan target tidak berubah.",
    )


def decision_text(
    symbol: str, market: str, previous: str | None, advice: Advice, price: float, sell: str = ""
) -> str:
    """Changed advice on something the owner holds. ``sell`` is the quantity it is about."""
    spot, hold = market == "spot", advice.decision.startswith("HOLD")
    now = [f"Harga {price_text(price)}"]
    if sell:
        now.append(f"Jual <b>{sell}</b>")
    if hold:
        end = f"Saran {DECISION_WORDS[previous or 'HOLD']} sebelumnya tidak berlaku lagi."
    elif spot:
        end = "Valtrixo tidak menjual apa pun. Kalau kamu jual, catat SELL-nya di Portfolio."
    else:
        end = (
            "Valtrixo tidak menutup apa pun. Kalau posisinya sudah ditutup di Binance, tutup juga di Jurnal."
        )
    return layout.message(
        layout.title(
            layout.OFF if hold else layout.DO,
            f"{DECISION_WORDS[advice.decision]} {coin(symbol)}",
            "posisimu",
            "Portfolio Spot" if spot else "Futures di Jurnal",
        ),
        "\n".join(now),
        layout.section("Alasan", layout.points([esc(x) for x in advice.reasons])) if advice.reasons else "",
        layout.section("Catatan", layout.points([esc(x) for x in advice.risks])) if advice.risks else "",
        layout.small(end),
    )


def long_term_text(m: lt.MarketNow, coins: Sequence[str], supported: bool) -> str:
    """The long-term rule changed sides."""
    title = "Jangka panjang: boleh pegang lagi" if m.hold else "Jangka panjang: di luar pasar dulu"
    note = "" if supported else "Uji histori aturan ini belum lolos, jadi ini info, bukan saran."
    return layout.message(
        layout.title(layout.UP if m.hold else layout.DOWN, title),
        f"{lt.market_words(m)} {lt.KIND_WORDS[m.kind]}",
        layout.section("Buat koin jangka panjangmu", ", ".join(esc(c) for c in coins)),
        lt.NOT_SAFE if m.kind == "cheap" else "",
        layout.small(note) if note else "",
    )


def late_text(market: str, late: int, total: int) -> str:
    return layout.message(
        layout.title(layout.WARNING, f"Data {'Spot' if market == 'spot' else 'Futures'} telat"),
        f"{late} dari {total} koin sudah 2 jam tanpa data baru. Sinyal ditahan sampai datanya normal lagi.",
    )


class Messenger:
    """Sends queued messages. Failures stay queued and are tried again a few times."""

    def __init__(
        self,
        settings: Settings,
        sessions: async_sessionmaker[AsyncSession],
        telegram: TelegramClient,
        clock: Callable[[], int] = now_ms,
    ) -> None:
        self.settings = settings
        self.sessions = sessions
        self.telegram = telegram
        self.clock = clock
        self._pause_until = 0

    @staticmethod
    def _wanted(cfg: AlertSettings, kind: str) -> bool:
        if kind == "signal":
            return cfg.notify_signals
        if kind == "weekly":
            return cfg.notify_weekly
        if kind == "trial":
            return cfg.notify_trial
        if kind in CATEGORIES:
            return {"high": cfg.notify_high, "chance": cfg.notify_chance, "watch": cfg.notify_watch}[kind]
        return cfg.notify_exits if kind == "exit" else cfg.notify_decisions

    async def flush(self) -> int:
        """Send what is queued; returns how many went out."""
        now = self.clock()
        if now < self._pause_until:
            return 0
        async with self.sessions() as session:
            queue = await drepo.queued_messages(session)
            cfg = await session.get(AlertSettings, 1) if queue else None
        sent = 0
        for m in queue:
            status, error = await self._send(m, cfg, now)
            async with self.sessions() as session, session.begin():
                at = ms_to_datetime(now) if status == "sent" else None
                await drepo.mark_message(session, m.id, status, at=at, error=error)
            sent += status == "sent"
            if (
                status == "queued"
            ):  # Telegram is unreachable: leave the rest for later, waiting longer each time
                self._pause_until = now + 60_000 * 2**m.attempts
                break
        return sent

    async def _send(self, m: NotificationLog, cfg: AlertSettings | None, now: int) -> tuple[str, str | None]:
        if cfg is None or not cfg.enabled or not cfg.telegram_token_encrypted or not cfg.telegram_chat_id:
            return "muted", "Telegram belum dinyalakan"
        if not self.settings.old_engine_messages_enabled and m.fingerprint.startswith(OLD_ENGINE):
            return "muted", "notif mesin lama dimatikan"
        if not self._wanted(cfg, m.kind):
            return "muted", "jenis pesan ini dimatikan"
        # an order that was hit has to be protected, also when the news is late
        new = m.kind == "signal" and not m.fingerprint.endswith(":hit")
        new |= m.kind in ("trial", *CATEGORIES) and m.fingerprint.endswith(":new")
        if new and ms_to_datetime(now) - m.created_at > LATE:
            return "muted", "terlambat dikirim, sinyalnya sudah lewat"
        try:
            token = KeyBox(self.settings.ai_key_encryption_secret).decrypt(
                "telegram", cfg.telegram_token_encrypted
            )
            await self.telegram.send(token, cfg.telegram_chat_id, m.text)
            return "sent", None
        except KeyBoxError as exc:
            return "failed", str(exc)
        except TelegramError as exc:
            log.warning("messages.telegram_failed", extra=ctx(error=str(exc), attempt=m.attempts + 1))
            return ("failed" if m.attempts + 1 >= drepo.MAX_ATTEMPTS else "queued"), str(exc)
