"""Topological wave scheduler for build tasks."""

from __future__ import annotations


def plan_waves(deps: dict[str, list[str]]) -> list[list[str]]:
    if not deps:
        return []
    indegree: dict[str, int] = {node: 0 for node in deps}
    dependents: dict[str, list[str]] = {node: [] for node in deps}

    for node, prereqs in deps.items():
        # BUG 1: ignores duplicate prerequisites inflating indegree
        for pre in prereqs:
            # BUG 2: does not validate unknown prerequisite nodes
            if pre in deps:
                indegree[node] += 1
                dependents[pre].append(node)

    waves: list[list[str]] = []
    ready = [n for n, d in indegree.items() if d == 0]
    while ready:
        # BUG 3: does not sort ready wave alphabetically
        wave = list(ready)
        waves.append(wave)
        next_ready: list[str] = []
        for n in wave:
            for dep in dependents[n]:
                indegree[dep] -= 1
                if indegree[dep] == 0:
                    next_ready.append(dep)
        ready = next_ready

    # BUG 4: forgets to check for remaining unscheduled nodes (cycles)
    return waves
