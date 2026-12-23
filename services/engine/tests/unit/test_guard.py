"""The guard's judgement: what is a problem, when it is told, and when it is over."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

from valtrixo.core.timeframes import DAY_MS, HOUR_MS, MINUTE_MS
from valtrixo.ops import guard as g

NOW = 1_798_000_000_000
FINE = g.Facts(
    heartbeat_ms=NOW - 5_000,
    deciding=True,
    bar_closed_ms=NOW - 10 * MINUTE_MS,
    disk_free=2e10,
    backup={"at": NOW - 20 * HOUR_MS},
    guarding_since=NOW - 30 * DAY_MS,
)


def codes(**kw: Any) -> set[str]:
    return set(g.problems(replace(FINE, **kw), NOW))


def test_what_counts_as_a_problem() -> None:
    assert codes() == set()
    assert codes(heartbeat_ms=NOW - 200_000) == {"worker"} == codes(heartbeat_ms=None)
    assert codes(observed="error", scanner_error="HTTP 451") == {"scanner"}
    assert codes(bar_closed_ms=NOW - 61 * MINUTE_MS) == {"signals"}
    assert codes(signals_error="ValueError: x") == {"signals_error"}
    assert codes(mode_errors=["spot_hours: boom"]) == {"modes"}
    assert codes(api=False) == {"api"} and codes(web=False) == {"web"}
    assert codes(disk_free=1e9) == {"disk"}
    assert codes(backup={"at": NOW - 49 * HOUR_MS}) == {"backup"}
    assert codes(backup={"at": NOW - HOUR_MS, "copy_error": "chat not found"}) == {"backup_copy"}
    assert codes(weekly_error="hanya 3 koin") == {"weekly"}


def test_one_cause_is_one_problem() -> None:
    # without a database nothing about the worker is known, and the API cannot answer either
    assert codes(database="ConnectionRefusedError", heartbeat_ms=None, api=False) == {"database"}
    # a dead worker also has old candles and perhaps an old error
    assert codes(heartbeat_ms=None, bar_closed_ms=NOW - DAY_MS, signals_error="x") == {"worker"}


def test_the_dashboard_alone_does_not_stop_the_signals() -> None:
    alone = g.problems(replace(FINE, web=False), NOW)["web"].text
    both = g.problems(replace(FINE, web=False, heartbeat_ms=None), NOW)["web"].text
    assert "Sinyal di Telegram tetap jalan" in alone and "Sinyal" not in both


def test_what_you_switched_off_yourself_is_no_problem() -> None:
    assert codes(desired="stopped", observed="stopped", bar_closed_ms=NOW - DAY_MS) == set()
    assert codes(deciding=False, bar_closed_ms=None) == set()
    # the first two days there is no backup to miss yet
    assert codes(backup={}, guarding_since=NOW - HOUR_MS) == set() == codes(backup={}, guarding_since=None)
    assert codes(backup={}) == {"backup"}


class Log:
    """Checks five minutes apart, with what would have been sent."""

    def __init__(self) -> None:
        self.state: dict[str, Any] = {}
        self.now = NOW
        self.sent: list[str] = []

    def check(self, *found: str, telegram: bool = True, after: int = 5 * MINUTE_MS) -> str | None:
        self.now += after
        self.state = g.follow(self.state, {c: g.Problem(f"rusak {c}", f"cek {c}") for c in found}, self.now)
        text, about, over = g.message(self.state, self.now)
        if text is None or not telegram:
            return None
        for c in about:
            self.state[c]["told"] = self.now
        for c in over:
            del self.state[c]
        return text


def test_a_restart_says_nothing() -> None:
    log = Log()
    assert log.check("worker") is None and log.check() is None and log.state == {}


def test_a_problem_is_told_once_and_again_when_it_is_over() -> None:
    log = Log()
    log.check("worker")
    told = log.check("worker")
    assert told is not None and "bermasalah" in told and "rusak worker" in told and "cek worker" in told
    assert [log.check("worker") for _ in range(20)] == [None] * 20
    assert log.check() is None  # one good check may be luck
    over = log.check()
    assert over is not None and "normal lagi" in over and "Selesai setelah 1 jam 50 menit" in over
    assert "mungkin terlewat" in over and log.state == {} and log.check() is None


def test_it_does_not_flicker() -> None:
    log = Log()
    log.check("worker")
    assert log.check("worker") is not None
    for _ in range(5):
        assert log.check() is None and log.check("worker") is None


def test_a_lasting_problem_is_repeated_once_a_day_except_the_small_ones() -> None:
    log = Log()
    log.check("disk", "weekly")
    assert log.check("disk", "weekly") is not None
    assert log.check("disk", "weekly", after=23 * HOUR_MS) is None
    again = log.check("disk", "weekly", after=HOUR_MS)
    assert again is not None and "masih bermasalah" in again
    small = Log()
    small.check("weekly")
    assert small.check("weekly") is not None and small.check("weekly", after=3 * DAY_MS) is None


def test_something_new_is_told_with_what_still_lasts() -> None:
    log = Log()
    log.check("disk")
    log.check("disk")
    log.check("disk", "worker")
    both = log.check("disk", "worker")
    assert both is not None and "rusak disk" in both and "rusak worker" in both
    log.check("disk")
    part = log.check("disk")
    assert part is not None and "Sebagian sudah normal" in part and "rusak worker" in part


def test_what_telegram_did_not_take_is_tried_again() -> None:
    log = Log()
    log.check("worker")
    assert log.check("worker", telegram=False) is None
    assert log.check("worker") is not None
    log.check()
    assert log.check(telegram=False) is None and log.check() is not None


def test_durations_read_well() -> None:
    assert [g.lasted(m * MINUTE_MS) for m in (0, 35, 60, 95, 47 * 60, 72 * 60)] == [
        "1 menit",
        "35 menit",
        "1 jam",
        "1 jam 35 menit",
        "47 jam",
        "3 hari",
    ]
    assert g.clock(NOW) == "23/12 11:26 WIB"
