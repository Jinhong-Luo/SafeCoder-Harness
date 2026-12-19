import pytest
from dagsched.planner import plan_waves


def test_unknown_dependency_raises():
    with pytest.raises(ValueError):
        plan_waves({"a": ["missing"]})


def test_disconnected_cycle_raises():
    with pytest.raises(ValueError):
        plan_waves({"root": [], "x": ["y"], "y": ["x"]})


def test_duplicate_prereqs_and_self_cycle():
    assert plan_waves({"a": [], "b": ["a", "a"]}) == [["a"], ["b"]]
    with pytest.raises(ValueError):
        plan_waves({"a": ["a"]})
