from cachelib.lru_ttl import LRUTTLCache


class FakeClock:
    def __init__(self, t: float = 0.0) -> None:
        self.t = t

    def __call__(self) -> float:
        return self.t


def test_get_refreshes_recency():
    clk = FakeClock(0.0)
    c = LRUTTLCache(capacity=2, default_ttl=10.0, clock=clk)
    c.put("a", 1)
    c.put("b", 2)
    assert c.get("a") == 1
    c.put("c", 3)
    assert c.get("a") == 1
    assert c.get("b") is None
    assert c.get("c") == 3
