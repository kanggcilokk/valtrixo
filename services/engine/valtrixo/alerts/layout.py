"""How the Telegram messages look: a title with a sign, then short blocks with an empty line between them.

A phone shows the first line in the notification, so that line alone says what happened. Prices stand under
each other in a box (``levels``), which has to stay narrow: past about 30 characters a phone breaks the lines.
Everything here returns Telegram's HTML; text that comes from elsewhere goes through ``esc`` first.
"""

from __future__ import annotations

import html
import re
from collections.abc import Iterable, Sequence
from datetime import UTC, datetime

from valtrixo.portfolio.ledger import WIB

# one meaning per sign, in every message
BUY, SHORT = "🟢", "🔴"  # a new trade: the price should rise, or fall
DO = "🔔"  # something for you to do
GOOD, BAD, OFF = "✅", "❌", "⚪"  # it worked, it did not, nothing came of it
UP, DOWN = "📈", "📉"  # the market as a whole
NOTED, TRIAL, WEEK = "📌", "🧪", "📊"
WARNING, BROKEN = "⚠️", "🚨"

LIMIT = 4000  # Telegram takes 4096 characters
WIDTH = 30
MONTHS = ("Jan", "Feb", "Mar", "Apr", "Mei", "Jun", "Jul", "Agu", "Sep", "Okt", "Nov", "Des")
_TOKEN = re.compile(r"<(/?)([a-z-]+)[^>]*>|&[#a-z0-9]+;|[^<&]+|[<&]")


def esc(value: object) -> str:
    return html.escape(str(value), quote=False)


def day(at: datetime) -> str:
    """The owner's date: "29 Des"."""
    at = at.astimezone(WIB)
    return f"{at.day} {MONTHS[at.month - 1]}"


def clock(at: datetime | int) -> str:
    """The owner's date and time: "29 Des 16:11 WIB". A number is in milliseconds."""
    if isinstance(at, int):
        at = datetime.fromtimestamp(at / 1000, UTC)
    return f"{day(at)} {at.astimezone(WIB):%H:%M} WIB"


# ---------------------------------------------------------------------------------------------- blocks
def title(sign: str, what: str, tag: str = "", under: str = "") -> str:
    """The first line, and a second one that says which trade or position it is about."""
    head = f"{sign} <b>{what}</b>" + (f" ({tag})" if tag else "")
    return f"{head}\n{under}" if under else head


def section(name: str, *lines: str) -> str:
    return "\n".join([f"<b>{name}</b>", *lines]) if lines else ""


def small(text: str) -> str:
    """What is the same in every message of a kind."""
    return f"<i>{text}</i>"


def fold(text: str) -> str:
    """Longer text that Telegram shows folded, with a tap to open it."""
    return f"<blockquote expandable>{text}</blockquote>" if text else ""


def points(lines: Sequence[str]) -> str:
    return "\n".join(lines) if len(lines) < 2 else "\n".join(f"• {x}" for x in lines)


def table(rows: Iterable[Sequence[str]], left: int = 1) -> str:
    """Columns under each other. The first ``left`` ones start at the left, the others end at the right. A row
    with fewer cells than the widest one ends in free text."""
    rows = [list(r) for r in rows]
    if not rows:
        return ""
    n = max(len(r) for r in rows)
    whole = [r for r in rows if len(r) == n]
    widths = [max(len(r[i]) for r in whole) for i in range(n)]
    widths[0] = max(len(r[0]) for r in rows)
    lines = []
    for r in rows:
        cells = [
            x if len(r) < n and i == len(r) - 1 else x.ljust(widths[i]) if i < left else x.rjust(widths[i])
            for i, x in enumerate(r)
        ]
        lines.append("  ".join(cells).rstrip())
    return f"<pre>{esc(chr(10).join(lines))}</pre>"


def levels(rows: Iterable[Sequence[str]]) -> str:
    """Entry, stop and targets: a name, a price and how far away it is (or nothing)."""
    return table([r if r[-1] else r[:-1] for r in rows], left=2)


def message(*blocks: str) -> str:
    return "\n\n".join(b for b in blocks if b)


# --------------------------------------------------------------------------------------------- sending
def plain(text: str) -> str:
    """The message without its markup."""
    return html.unescape(re.sub(r"<[^>]*>", "", text))


def clip(text: str, limit: int = LIMIT) -> str:
    """At most ``limit`` characters, never cut inside a tag or with one left open: Telegram refuses that."""
    if len(text) <= limit:
        return text
    if "<" not in text and "&" not in text:
        return text[: limit - 1] + "…"
    out: list[str] = []
    still: list[str] = []  # tags to close
    room = limit - 1  # for the ellipsis; closing tags are taken off when they are opened
    for m in _TOKEN.finditer(text):
        part, closes, name = m.group(), m.group(1), m.group(2)
        if name and closes:
            if still and still[-1] == name:
                still.pop()
                out.append(part)
            continue
        need = len(part) + (len(name) + 3 if name else 0)
        if need > room:
            if not name and not part.startswith(("&", "<")):
                out.append(part[:room])
            break
        room -= need
        out.append(part)
        if name:
            still.append(name)
    return "".join(out) + "…" + "".join(f"</{x}>" for x in reversed(still))
