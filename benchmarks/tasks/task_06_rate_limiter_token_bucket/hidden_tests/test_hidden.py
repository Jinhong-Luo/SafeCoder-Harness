import pytest
from ratelimit.bucket import TokenBucketLimiter


class FakeClock:
    def __init__(self, t: float = 0.0) -> None:
        self.t = t

    def __call__(self) -> float:
        return self.t


def test_capacity_cap_and_backward_clock():
    clk = FakeClock(10.0)
    lim = TokenBucketLimiter(capacity=5, refill_rate=10.0, clock=clk)
    assert lim.allow("t1", cost=5) is True
    clk.t = 100.0
    assert lim.allow("t1", cost=6) is False
    assert lim.allow("t1", cost=5) is True
    clk.t = 50.0  # backward clock jump
    assert lim.allow("t1", cost=1) is False
    clk.t = 100.5  # should have refilled cleanly from 100.0 (5 tokens)
    assert lim.allow("t1", cost=5) is True


def test_invalid_cost_and_tenant_isolation():
    clk = FakeClock(0.0)
    lim = TokenBucketLimiter(capacity=2, refill_rate=0.0, clock=clk)
    with pytest.raises(ValueError):
        lim.allow("a", cost=0)
    with pytest.raises(ValueError):
        lim.allow("a", cost=-1)
    assert lim.allow("a", cost=2) is True
    assert lim.allow("b", cost=2) is True
    assert lim.allow("a", cost=1) is False
