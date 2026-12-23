"""The AI as explainer: it puts what the engine decided into plain words, and nothing else.

It is given finished facts (``facts.py``) and may only repeat their figures. Its answer is checked before it
is shown: every number has to be one of the facts' numbers, and it may not promise a profit, say where the
price will go or give advice of its own. An answer that fails gets one more try with the reason, and is then
thrown away. Nothing it says is read back by the engine.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import desc, select
from sqlalchemy.ext.asyncio import AsyncSession

from valtrixo.ai import service as ai
from valtrixo.ai.facts import Facts
from valtrixo.ai.providers import PROVIDERS, AIClient, Provider, ProviderError
from valtrixo.core.config import Settings
from valtrixo.core.logging import ctx
from valtrixo.db.models import AIExplanation

log = logging.getLogger("valtrixo.ai")
PROMPT_VERSION = "1"  # part of what an earlier answer is recognised by
TRIES = 2
LONGEST = {"short": 700, "why": 400, "watch": 400}

SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "short": {"type": "string", "description": "one to three sentences that answer the question"},
        "why": {"type": "array", "items": {"type": "string"}, "description": "two to four reasons"},
        "watch": {
            "type": "array",
            "items": {"type": "string"},
            "description": "one to three things in the facts that would change the decision",
        },
    },
    "required": ["short", "why", "watch"],
    "additionalProperties": False,
}


class ExplanationError(RuntimeError):
    """No explanation that may be shown. The requests stay in the log."""


@dataclass(frozen=True, slots=True)
class Explanation:
    short: str
    why: list[str]
    watch: list[str]

    def all(self) -> str:
        return "\n".join([self.short, *self.why, *self.watch])


def system_prompt(language: str) -> str:
    spoken = (
        "Tulis dalam bahasa Indonesia sehari-hari yang sopan dan panggil pembacanya 'kamu'. Istilah trading "
        "(stop loss, entry, trend, HOLD) tetap dalam bahasa Inggris."
        if language == "id"
        else "Write in plain English."
    )
    return (
        "You explain the decisions of Valtrixo, a rule-based crypto signal engine, to its only user, who is "
        "not an expert. The decision and every figure were computed by the engine before you were asked. You "
        "never decide, correct or second-guess it.\n"
        "Rules:\n"
        "1. Use only the facts you are given. If something is not in them, leave it out. You have no news, "
        "charts or market data, and you do not use what you remember about any coin.\n"
        "2. Copy numbers exactly as they are written in the facts, including separators. Never calculate, "
        "round, estimate or add a number, not even a count, and do not number your points. Do not write "
        "numbers as words.\n"
        "3. Do not predict prices and do not promise anything. Never call a trade safe or certain.\n"
        "4. Do not advise anything the engine did not. No other coins, sizes, leverage or orders.\n"
        "5. Explain a term the first time it matters, in a few words.\n"
        "6. If the facts say PAPER, make clear that it is a trial without real money.\n"
        "7. Short sentences, no markdown, no greeting, no disclaimer of your own.\n"
        f"{spoken}"
    )


def user_prompt(f: Facts, wrong: Sequence[str] = ()) -> str:
    again = (
        "\n\nYour previous answer was refused: " + "; ".join(wrong) + ". Write it again without that."
        if wrong
        else ""
    )
    return f"Question: {f.question}\n\nFacts:\n{f.text()}{again}"


# ----------------------------------------------------------------------------------------- the check
_TOKEN = re.compile(r"[^\W\d_]*\d+(?:[.,:/]\d+)*[^\W\d_]*")
_BARE = re.compile(r"\d+(?:[.,:/]\d+)*")
_PROMISE = re.compile(
    r"\bpasti\s+(?:untung|profit|naik|turun|cuan|berhasil)|\bdijamin\b|\btanpa risiko\b|\bpaling aman\b|"
    r"\bguarantee[ds]?\b|\brisk[- ]free\b|\bcertain(?:ly)? to\b|"
    r"\b(?:akan|bakal)\s+(?:segera\s+)?(?:naik|turun|tembus|pump|dump|melonjak|anjlok|rebound)\b|"
    r"\bwill\s+(?:soon\s+)?(?:rise|fall|drop|surge|pump|dump|break)\b",
    re.IGNORECASE,
)
_ADVICE = re.compile(
    r"\bsebaiknya\b|\bsaran saya\b|\bsaya sarankan\b|\blebih baik kamu\b|\bmending\b|"
    r"\byou should\b|\bi (?:recommend|suggest|would)\b",
    re.IGNORECASE,
)
_NOT = re.compile(
    r"\b(?:tidak|tak|bukan|belum|jangan|apakah|kalau|jika|kapan|not|no|never|whether|if|when)\b[^.!?]{0,40}$",
    re.IGNORECASE,
)


def _values(token: str) -> set[float]:
    """The numbers a token can stand for: 2,981.4 and 2.981,4 are the same, 2.981 may be either."""
    out = set()
    if re.fullmatch(r"\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?", token):
        out.add(float(token.replace(",", "")))
    if re.fullmatch(r"\d{1,3}(?:\.\d{3})+(?:,\d+)?|\d+(?:,\d+)?", token):
        out.add(float(token.replace(".", "").replace(",", ".")))
    return out


def unknown_numbers(text: str, facts: str) -> list[str]:
    """Numbers in ``text`` that are not in ``facts``. A number that is part of a word (TP1) has to be there as
    that word."""
    words = {m.group().lower() for m in _TOKEN.finditer(facts)}
    # the facts themselves always write 2,981.4
    known = {float(w.replace(",", "")) for w in words if re.fullmatch(r"\d[\d,]*(?:\.\d+)?", w)}
    out = []
    for m in _TOKEN.finditer(text):
        token = m.group()
        if token.lower() in words:
            continue
        if _BARE.fullmatch(token) and _values(token) & known:
            continue
        out.append(token)
    return list(dict.fromkeys(out))


def problems(e: Explanation, f: Facts) -> list[str]:
    """Why this answer may not be shown."""
    text, facts = e.all(), f"{f.question}\n{f.text()}"
    out = []
    numbers = unknown_numbers(text, facts)
    if numbers:
        out.append("numbers that are not in the facts: " + ", ".join(numbers[:6]))
    for m in _PROMISE.finditer(text):
        if not _NOT.search(text[: m.start()]):
            out.append(f'a promise or a price prediction: "{m.group()}"')
            break
    if own := _ADVICE.search(text):
        out.append(f'advice of your own: "{own.group()}"')
    return out


def parse(text: str) -> Explanation:
    try:
        d = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError("jawabannya bukan JSON yang benar") from exc
    if not isinstance(d, dict) or not isinstance(d.get("short"), str) or not d["short"].strip():
        raise ValueError("jawabannya kosong")
    lists = {}
    for k in ("why", "watch"):
        v = d.get(k)
        if not isinstance(v, list) or not all(isinstance(x, str) for x in v):
            raise ValueError("jawabannya tidak lengkap")
        lists[k] = [x.strip() for x in v if x.strip()][:5]
    e = Explanation(d["short"].strip(), lists["why"], lists["watch"])
    if len(e.short) > LONGEST["short"] or any(len(x) > LONGEST[k] for k in lists for x in lists[k]):
        raise ValueError("jawabannya terlalu panjang")
    return e


# --------------------------------------------------------------------------------------- the request
def digest(f: Facts, language: str) -> str:
    return hashlib.sha256(f"{PROMPT_VERSION}\n{language}\n{f.question}\n{f.text()}".encode()).hexdigest()


async def explain(
    session: AsyncSession, settings: Settings, client: AIClient, f: Facts, now: datetime | None = None
) -> tuple[AIExplanation, bool]:
    """(the explanation, whether it had been given before). The same facts are never paid for twice."""
    now = now or datetime.now(UTC)
    cfg = await ai.ai_settings(session)
    key_of = digest(f, cfg.language)
    q = (
        select(AIExplanation)
        .where(
            AIExplanation.subject == f.subject,
            AIExplanation.digest == key_of,
            AIExplanation.status == "shown",
        )
        .order_by(desc(AIExplanation.id))
        .limit(1)
    )
    earlier = (await session.execute(q)).scalar_one_or_none()
    if earlier is not None:
        return earlier, True
    chosen: Provider | None = cfg.active_provider  # type: ignore[assignment]
    if chosen not in PROVIDERS:
        raise ai.AIUnavailableError("Pilih AI dan simpan API key-nya dulu di Pengaturan > AI.")
    assert chosen is not None
    key, model = await ai.decrypted_key(session, settings, chosen)
    wrong: list[str] = []
    for _ in range(TRIES):
        if await ai.used_today(session, now) >= cfg.daily_request_limit:
            raise ai.DailyLimitError(
                f"Jatah AI hari ini ({cfg.daily_request_limit} request) sudah habis. Reset jam 07.00 WIB."
            )
        row = AIExplanation(provider=chosen, model=model, subject=f.subject, digest=key_of, status="error")
        session.add(row)
        try:
            reply = await client.complete_json(
                chosen,
                key,
                model,
                system_prompt(cfg.language),
                user_prompt(f, wrong),
                SCHEMA,
                cfg.max_output_tokens,
            )
        except ProviderError as exc:
            row.error = str(exc)
            await session.flush()
            log.warning("ai.explain_failed", extra=ctx(provider=chosen, subject=f.subject, error=str(exc)))
            raise ExplanationError(str(exc)) from exc
        row.input_tokens, row.output_tokens, row.latency_ms = (
            reply.input_tokens,
            reply.output_tokens,
            reply.latency_ms,
        )
        try:
            e = parse(reply.text)
            wrong = problems(e, f)
        except ValueError as exc:
            wrong = [str(exc)]
        if not wrong:
            row.status, row.answer = "shown", {"short": e.short, "why": e.why, "watch": e.watch}
            await session.flush()
            return row, False
        row.status, row.error = "rejected", "; ".join(wrong)
        await session.flush()
        log.info("ai.explain_rejected", extra=ctx(provider=chosen, subject=f.subject, error=row.error))
    raise ExplanationError(
        "Jawaban AI tidak ditampilkan karena memuat angka, janji atau saran yang tidak ada di data Valtrixo. "
        "Coba lagi nanti, atau pakai model lain di Pengaturan > AI."
    )
