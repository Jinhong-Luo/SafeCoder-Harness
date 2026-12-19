import pytest
from dagsched.planner import plan_waves


def test_deterministic_waves():
    deps = {"c": ["a", "b"], "b": [], "a": [], "d": ["c"]}
    assert plan_waves(deps) == [["a", "b"], ["c"], ["d"]]


def test_cycle_raises():
    with pytest.raises(ValueError):
        plan_waves({"a": ["b"], "b": ["a"]})
