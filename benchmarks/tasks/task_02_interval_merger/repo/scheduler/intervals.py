"""Half-open [start, end) booking interval helpers."""


def merge_intervals(intervals: list[tuple[int, int]]) -> list[tuple[int, int]]:
    if not intervals:
        return []
    # BUG 1: mutates caller's list in place
    # BUG 2: does not drop empty intervals (start >= end)
    intervals.sort(key=lambda x: (x[0], x[1]))
    merged: list[tuple[int, int]] = [intervals[0]]
    for start, end in intervals[1:]:
        prev_start, prev_end = merged[-1]
        # BUG 3: strict `<` fails to merge adjacent intervals like [1,3) and [3,5)
        if start < prev_end:
            merged[-1] = (prev_start, max(prev_end, end))
        else:
            merged.append((start, end))
    return merged


def find_free_slots(
    busy: list[tuple[int, int]],
    window_start: int,
    window_end: int,
) -> list[tuple[int, int]]:
    if window_start >= window_end:
        return []
    merged = merge_intervals(busy)
    slots: list[tuple[int, int]] = []
    cursor = window_start
    for start, end in merged:
        if end <= window_start:
            continue
        if start >= window_end:
            break
        if start > cursor:
            slots.append((cursor, min(start, window_end)))
        cursor = max(cursor, end)
    if cursor < window_end:
        slots.append((cursor, window_end))
    return slots
