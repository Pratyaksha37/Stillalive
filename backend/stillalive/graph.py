"""Dependency graph helpers: a frontend depends on an API, which depends on a database."""

from collections import deque


class CycleError(ValueError):
    pass


def wake_order(graph: dict[str, list[str]]) -> list[str]:
    """Topological order, dependencies first. `graph` maps node -> nodes it depends on."""
    nodes = set(graph) | {d for deps in graph.values() for d in deps}
    indegree = {n: 0 for n in nodes}
    dependents: dict[str, list[str]] = {n: [] for n in nodes}
    for node, deps in graph.items():
        for dep in set(deps):
            indegree[node] += 1
            dependents[dep].append(node)
    ready = deque(sorted(n for n, d in indegree.items() if d == 0))
    order: list[str] = []
    while ready:
        node = ready.popleft()
        order.append(node)
        for child in sorted(dependents[node]):
            indegree[child] -= 1
            if indegree[child] == 0:
                ready.append(child)
    if len(order) != len(nodes):
        stuck = sorted(n for n, d in indegree.items() if d > 0)
        raise CycleError(f"dependency cycle between: {', '.join(stuck)}")
    return order


def wake_levels(graph: dict[str, list[str]]) -> list[list[str]]:
    """Group nodes into levels that can be woken in parallel, dependencies first."""
    order = wake_order(graph)
    level: dict[str, int] = {}
    for node in order:
        level[node] = 1 + max((level[d] for d in graph.get(node, [])), default=-1)
    levels: list[list[str]] = [[] for _ in range(max(level.values(), default=-1) + 1)]
    for node in order:
        levels[level[node]].append(node)
    return levels
