"""Telegram messages of the decision engine: their wording, and sending each one once.

A message is stored in ``notification_log`` in the same transaction as the change it reports and sent
afterwards. The fingerprint is unique, so a restart or a repeated run cannot send it twice.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from datetime import timedelta
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from valtrixo.ai.crypto import KeyBox, KeyBoxError
from valtrixo.alerts.telegram import TelegramClient, TelegramError, esc
from valtrixo.core.config import Settings
from valtrixo.core.logging import ctx
from valtrixo.core.text import price_text
from valtrixo.core.timeframes import ms_to_datetime, now_ms
from valtrixo.db import decision_repo as drepo
from valtrixo.db.models import AlertSettings, NotificationLog, Signal
from valtrixo.decision.holdings import Advice
from valtrixo.portfolio.ledger import WIB
from valtrixo.signals.exits import ExitPlan

log = logging.getLogger("valtrixo.decision.messages")
LABEL = "PAPER"
LATE = timedelta(hours=1)  # a signal message this old is not sent any more
OLD_ENGINE = ("signal:", "forecast:")  # fingerprints of messages about signals of engine v1.0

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
    return f"{(x / base - 1) * 100:+.2f}%"


def pair(symbol: str) -> str:
    return esc(symbol.removesuffix("USDT") + "/USDT")


def signal_text(symbol: str, strategy: str, record: str, s: Signal) -> str:
    futures = s.market == "futures"
    word = "BUY" if not futures else "LONG" if s.side == "long" else "SHORT"
    price, stop = float(s.current_price), float(s.stop_loss or 0)
    plan = ExitPlan.from_dict(s.exit_plan)
    lines = [
        f"<b>{LABEL} · {word} {pair(symbol)}</b> ({'Futures' if futures else 'Spot'})",
        f"Zona entry: {price_text(float(s.entry_low or 0))} - {price_text(float(s.entry_high or 0))}",
    ]
    if s.entry_until is not None:
        hours = round((s.entry_until - s.data_as_of).total_seconds() / 3600)
        until = f"{s.entry_until.astimezone(WIB):%d/%m %H:%M} WIB"
        lines.append(f"Berlaku {hours} jam, sampai {until}; lewat itu, jangan dikejar")
    lines.append(f"Stop loss: {price_text(stop)} ({pct(stop, price)})")
    for n, tp in enumerate((s.tp1, s.tp2, s.tp3), 1):
        if tp is not None and n <= len(plan.take_profits):
            part = plan.take_profits[n - 1].fraction * 100
            lines.append(f"TP{n}: {price_text(float(tp))} ({pct(float(tp), price)}, tutup {part:g}%)")
    if plan.trails:
        lines.append("Sisanya ikut trailing stop.")
    size: Mapping[str, Any] = s.sizing or {}
    if futures and size.get("leverage"):
        lines.append(
            f"Leverage {size['leverage']}x isolated, margin {size['margin']} USDT, "
            f"likuidasi ≈ {price_text(float(size['liquidation_price']))}"
        )
    if size.get("quantity"):
        sample = " (modal contoh 1.000 USDT)" if size.get("nominal_capital") else ""
        lines.append(
            f"Ukuran: {size['quantity']} ≈ {size['notional']} USDT, risiko {size['risk_amount']} USDT{sample}"
        )
    lines.append(f"Skor {float(s.score):.0f}/100 (bukan peluang menang) · {esc(strategy)}")
    lines.append(esc(record))
    lines.append("Alasan: " + esc(s.explanation)[:500])
    if s.risks:
        lines.append("Risiko: " + esc(" ".join(s.risks))[:400])
    return "\n".join(lines)


def forecast_text(symbol: str, side: str, agreement: str) -> str:
    what = {"with": "sekarang searah", "against": "sekarang berlawanan arah"}.get(
        agreement, "tidak lagi punya arah yang jelas"
    )
    return (
        f"{LABEL} · <b>{pair(symbol)}</b> ({side}): forecast yang arahnya terbukti {what}. "
        "Stop dan target tidak berubah."
    )


def decision_text(
    symbol: str, market: str, previous: str | None, advice: Advice, price: float, extra: str = ""
) -> str:
    where = "portfolio Spot" if market == "spot" else "posisi Futures di Jurnal"
    lines = [
        f"<b>{DECISION_WORDS[advice.decision]} {pair(symbol)}</b> ({where})",
        f"Harga {price_text(price)}{extra}",
        "Alasan: " + esc(" ".join(advice.reasons)),
    ]
    if advice.risks:
        lines.append("Catatan: " + esc(" ".join(advice.risks)))
    if advice.decision.startswith("HOLD"):
        lines.append(f"Saran {DECISION_WORDS[previous or 'HOLD']} sebelumnya tidak berlaku lagi.")
    elif market == "spot":
        lines.append("Valtrixo tidak menjual apa pun. Kalau kamu jual, catat SELL-nya di Portfolio.")
    else:
        lines.append(
            "Valtrixo tidak menutup apa pun. Kalau posisinya sudah ditutup di Binance, tutup juga di Jurnal."
        )
    return "\n".join(lines)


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
        if m.kind == "signal" and ms_to_datetime(now) - m.created_at > LATE:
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
