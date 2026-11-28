"""Dependency-graph utilities.

A build is a directed acyclic graph (DAG) of targets. Two queries make
invalidation *smart*:

* :meth:`DependencyGraph.topological_order` - build in an order where every
  target comes after the things it depends on.
* :meth:`DependencyGraph.descendants` - when a node changes, only that node
  and the things that (transitively) depend on it can be stale. Sibling
  branches that share no path to the change stay valid.
"""

from __future__ import annotations

from collections import defaultdict


class CycleError(ValueError):
    """Raised when the dependency graph contains a cycle."""


class DependencyGraph:
    """A small adjacency-list DAG with forward and reverse edges."""

    def __init__(self) -> None:
        self._deps: dict[str, set[str]] = defaultdict(set)  # node -> direct deps
        self._dependents: dict[str, set[str]] = defaultdict(set)  # dep -> who needs it

    def add_node(self, name: str) -> None:
        self._deps.setdefault(name, set())

    def add_edge(self, node: str, depends_on: str) -> None:
        """Record that ``node`` depends on ``depends_on``."""
        self.add_node(node)
        self.add_node(depends_on)
        self._deps[node].add(depends_on)
        self._dependents[depends_on].add(node)

    @property
    def nodes(self) -> list[str]:
        return sorted(self._deps)

    def direct_deps(self, node: str) -> set[str]:
        return set(self._deps.get(node, ()))

    def topological_order(self) -> list[str]:
        """Return nodes ordered so dependencies always precede dependents."""
        order: list[str] = []
        state: dict[str, int] = {}  # 0 = visiting, 1 = done

        def visit(node: str) -> None:
            current = state.get(node)
            if current == 1:
                return
            if current == 0:
                raise CycleError(f"cycle detected at {node!r}")
            state[node] = 0
            for dep in sorted(self._deps.get(node, ())):
                visit(dep)
            state[node] = 1
            order.append(node)

        for node in self.nodes:
            visit(node)
        return order

    def descendants(self, node: str) -> set[str]:
        """Return ``node`` plus everything that transitively depends on it."""
        seen: set[str] = set()
        stack = [node]
        while stack:
            current = stack.pop()
            if current in seen:
                continue
            seen.add(current)
            stack.extend(self._dependents.get(current, ()))
        return seen
