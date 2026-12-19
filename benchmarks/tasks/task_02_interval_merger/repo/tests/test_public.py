from scheduler.intervals import find_free_slots, merge_intervals


def test_merge_adjacent_and_overlapping():
    data = [(5, 8), (1, 3), (3, 5), (10, 12)]
    orig = list(data)
    assert merge_intervals(data) == [(1, 8), (10, 12)]
    assert data == orig


def test_free_slots_basic():
    assert find_free_slots([(9, 10), (11, 12)], 8, 13) == [(8, 9), (10, 11), (12, 13)]
