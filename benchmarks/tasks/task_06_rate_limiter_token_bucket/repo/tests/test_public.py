from ratelimit.bucket import TokenBucketLimiter


class FakeClock:
    def __init__(self, t: float = 0.0) -> None:
        self.t = t

    def __call__(self) -> float:
        return self.t


def test_denied_request_does_not_drain_tokens():
    clk = FakeClock(0.0)
    lim = TokenBucketLimiter(capacity=5, refill_rate=1.0, clock=clk)
    assert lim.allow("t1", cost=3) is True
    assert lim.allow("t1", cost=4) is False
    assert lim.allow("t1", cost=2) is True
