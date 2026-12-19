from scheduler.intervals import find_free_slots, merge_intervals


def test_empty_and_inverted_intervals_dropped():
    assert merge_intervals([(4, 4), (7, 2), (1, 3), (3, 3)]) == [(1, 3)]
    assert merge_intervals([(5, 5), (9, 1)]) == []


def test_nested_and_negative_intervals():
    assert merge_intervals([(-10, 10), (-5, 2), (3, 9)]) == [(-10, 10)]


def test_free_slots_clip_outside_window():
    assert find_free_slots([(0, 5), (6, 20), (10, 10)], 4, 12) == [(5, 6)]
    assert find_free_slots([(0, 20)], 4, 12) == []
    assert find_free_slots([], 10, 10) == []
