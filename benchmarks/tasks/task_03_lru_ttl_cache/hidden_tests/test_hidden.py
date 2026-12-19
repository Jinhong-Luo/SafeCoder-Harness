from cachelib.lru_ttl import LRUTTLCache


class FakeClock:
    def __init__(self, t: float = 0.0) -> None:
        self.t = t

    def __call__(self) -> float:
        return self.t


def test_exact_expiry_boundary_and_purge_before_evict():
    clk = FakeClock(0.0)
    c = LRUTTLCache(capacity=2, default_ttl=10.0, clock=clk)
    c.put("short", 1, ttl=5.0)
    c.put("long", 2, ttl=20.0)
    clk.t = 5.0
    assert len(c) == 1
    c.put("new", 3, ttl=20.0)
    assert c.get("long") == 2
    assert c.get("new") == 3


def test_update_refreshes_recency_and_ttl():
    clk = FakeClock(0.0)
    c = LRUTTLCache(capacity=2, default_ttl=5.0, clock=clk)
    c.put("a", 1)
    c.put("b", 2)
    clk.t = 3.0
    c.put("a", 10)
    c.put("c", 30)
    assert c.get("b") is None
    assert c.get("a") == 10
    clk.t = 7.9
    assert c.get("a") == 10
    clk.t = 8.0
    assert c.get("a") is None
