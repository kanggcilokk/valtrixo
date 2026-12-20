from valtrixo.api.ratelimit import SlidingWindowLimiter
from valtrixo.api.security import Role, issue_ws_ticket, reads_are_open, role_for_token, verify_ws_ticket
from valtrixo.core.config import Settings

S = Settings(API_READ_TOKEN="r" * 32, API_ADMIN_TOKEN="a" * 32, API_WS_TICKET_SECRET="s" * 32)


def test_roles() -> None:
    assert role_for_token("r" * 32, S) is Role.READ
    assert role_for_token("a" * 32, S) is Role.ADMIN
    assert role_for_token("wrong", S) is None
    assert role_for_token(None, S) is None
    assert role_for_token("", Settings()) is None  # empty configured tokens never match
    assert reads_are_open(Settings()) and not reads_are_open(S)


def test_ws_ticket_roundtrip_expiry_and_tampering() -> None:
    ticket, exp = issue_ws_ticket(S, Role.READ, now=1_000.0)
    assert exp == 1_060
    assert verify_ws_ticket(ticket, S, now=1_059.0) is Role.READ
    assert verify_ws_ticket(ticket, S, now=1_061.0) is None  # expired
    payload, sig = ticket.split(".")
    assert (
        verify_ws_ticket(payload + "." + sig[:-1] + ("A" if sig[-1] != "A" else "B"), S, now=1_000.0) is None
    )
    other = Settings(API_WS_TICKET_SECRET="x" * 32)
    assert verify_ws_ticket(ticket, other, now=1_000.0) is None  # different secret
    assert verify_ws_ticket("garbage", S) is None


def test_sliding_window_limiter() -> None:
    t = [0.0]
    lim = SlidingWindowLimiter(2, 60.0, clock=lambda: t[0])
    assert lim.check("ip")[0] and lim.check("ip")[0]
    allowed, retry = lim.check("ip")
    assert not allowed and retry == 60.0
    assert lim.check("other")[0]
    t[0] = 60.01
    assert lim.check("ip")[0]
