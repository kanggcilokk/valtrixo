import pytest

from valtrixo.market.rate_limit import WeightLimiter


class FakeClock:
    def __init__(self, t: float) -> None:
        self.t = t
        self.sleeps: list[float] = []

    def __call__(self) -> float:
        return self.t

    async def sleep(self, s: float) -> None:
        self.sleeps.append(s)
        self.t += s


async def test_within_budget_does_not_wait() -> None:
    clock = FakeClock(1_000_040.0)  # 20 s into the window that opens at 1_000_020
    lim = WeightLimiter(10, clock=clock, sleep=clock.sleep)
    await lim.acquire(6)
    await lim.acquire(4)
    assert clock.sleeps == [] and lim.used == 10


async def test_over_budget_waits_for_next_window() -> None:
    clock = FakeClock(1_000_040.0)  # window opens at 1_000_020 (= 16_667 * 60)
    lim = WeightLimiter(10, clock=clock, sleep=clock.sleep)
    await lim.acquire(10)
    await lim.acquire(1)
    assert len(clock.sleeps) == 1
    assert clock.sleeps[0] == pytest.approx(40.05)  # 1_000_020 + 60 - 1_000_040 + 0.05 safety margin
    assert lim.used == 1


async def test_server_usage_is_adopted_when_higher() -> None:
    clock = FakeClock(1_000_020.0)
    lim = WeightLimiter(10, clock=clock, sleep=clock.sleep)
    lim.observe_server_usage(9)
    assert lim.used == 9
    await lim.acquire(2)
    assert clock.sleeps  # had to wait for a new window
    lim.observe_server_usage(0)
    assert lim.used == 2  # lower server count never reduces the local estimate


async def test_retry_after_blocks_requests() -> None:
    clock = FakeClock(1_000_020.0)
    lim = WeightLimiter(100, clock=clock, sleep=clock.sleep)
    lim.block_for(5)
    await lim.acquire(1)
    assert clock.sleeps[0] == pytest.approx(5.0)


async def test_weight_larger_than_budget_is_rejected() -> None:
    lim = WeightLimiter(10)
    with pytest.raises(ValueError, match="exceeds"):
        await lim.acquire(11)
