"""Unit tests for the smartcache engine.

Run with::

    python -m unittest discover -s tests -v

The suite uses only the standard library so it runs anywhere Python does.
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from smartcache import BuildCache, Target
from smartcache.graph import CycleError, DependencyGraph
from smartcache.hashing import hash_inputs, hash_text


# --------------------------------------------------------------------------- #
# A tiny three-target pipeline used by the cache tests.                        #
#   a  ->  b   (b depends on a)                                                #
#   a  ->  c   (c depends on a)                                                #
# b and c are siblings: neither should invalidate the other.                   #
# --------------------------------------------------------------------------- #
def _cmd(ctx) -> None:
    payload = ctx.read(ctx.target.inputs[0])
    for dep_out in ctx.target.config.get("dep_outputs", ()):
        payload += "|" + ctx.read(dep_out)
    ctx.write(ctx.target.outputs[0], payload.upper())


def _pipeline() -> list[Target]:
    return [
        Target("a", _cmd, inputs=("f1.txt",), outputs=("out_a.txt",)),
        Target(
            "b",
            _cmd,
            deps=("a",),
            inputs=("f2.txt",),
            outputs=("out_b.txt",),
            config={"dep_outputs": ("out_a.txt",)},
        ),
        Target(
            "c",
            _cmd,
            deps=("a",),
            inputs=("f3.txt",),
            outputs=("out_c.txt",),
            config={"dep_outputs": ("out_a.txt",)},
        ),
    ]


class GraphTests(unittest.TestCase):
    def test_topological_order_respects_dependencies(self) -> None:
        graph = DependencyGraph()
        graph.add_edge("b", "a")
        graph.add_edge("c", "b")
        order = graph.topological_order()
        self.assertLess(order.index("a"), order.index("b"))
        self.assertLess(order.index("b"), order.index("c"))

    def test_descendants_are_transitive(self) -> None:
        graph = DependencyGraph()
        graph.add_edge("b", "a")
        graph.add_edge("c", "b")
        graph.add_edge("d", "a")  # sibling branch
        self.assertEqual(graph.descendants("a"), {"a", "b", "c", "d"})
        self.assertEqual(graph.descendants("b"), {"b", "c"})

    def test_cycle_is_detected(self) -> None:
        graph = DependencyGraph()
        graph.add_edge("a", "b")
        graph.add_edge("b", "a")
        with self.assertRaises(CycleError):
            graph.topological_order()


class HashingTests(unittest.TestCase):
    def test_hashes_are_deterministic(self) -> None:
        self.assertEqual(hash_text("hello"), hash_text("hello"))
        self.assertNotEqual(hash_text("hello"), hash_text("hello!"))

    def test_missing_inputs_are_recorded(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            result = hash_inputs(["nope.txt"], tmp)
            self.assertEqual(result, {"nope.txt": "__missing__"})


class CacheTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self._write("f1.txt", "one")
        self._write("f2.txt", "two")
        self._write("f3.txt", "three")

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _write(self, rel: str, content: str) -> None:
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")

    def _status(self, report) -> dict[str, str]:
        return {r.name: r.status for r in report.results}

    def test_first_build_is_all_misses(self) -> None:
        report = BuildCache(self.root).build(_pipeline())
        self.assertEqual(self._status(report), {"a": "miss", "b": "miss", "c": "miss"})

    def test_second_build_is_all_hits(self) -> None:
        cache = BuildCache(self.root)
        cache.build(_pipeline())
        report = BuildCache(self.root).build(_pipeline())
        self.assertEqual(self._status(report), {"a": "hit", "b": "hit", "c": "hit"})

    def test_touch_does_not_invalidate(self) -> None:
        BuildCache(self.root).build(_pipeline())
        (self.root / "f1.txt").touch()  # mtime changes, content does not
        report = BuildCache(self.root).build(_pipeline())
        self.assertEqual(self._status(report), {"a": "hit", "b": "hit", "c": "hit"})

    def test_local_edit_invalidates_only_owner_and_siblings_are_spared(self) -> None:
        BuildCache(self.root).build(_pipeline())
        self._write("f2.txt", "two-changed")  # feeds only target b
        report = BuildCache(self.root).build(_pipeline())
        self.assertEqual(self._status(report), {"a": "hit", "b": "miss", "c": "hit"})

    def test_shared_root_edit_invalidates_whole_subtree(self) -> None:
        BuildCache(self.root).build(_pipeline())
        self._write("f1.txt", "one-changed")  # feeds a, which b and c depend on
        report = BuildCache(self.root).build(_pipeline())
        self.assertEqual(self._status(report), {"a": "miss", "b": "miss", "c": "miss"})

    def test_tool_version_bump_invalidates_everything(self) -> None:
        BuildCache(self.root, tool_version="1.0.0").build(_pipeline())
        report = BuildCache(self.root, tool_version="2.0.0").build(_pipeline())
        self.assertEqual(self._status(report), {"a": "miss", "b": "miss", "c": "miss"})

    def test_hit_restores_outputs_after_deletion(self) -> None:
        BuildCache(self.root).build(_pipeline())
        (self.root / "out_a.txt").unlink()  # simulate a cleaned output dir
        BuildCache(self.root).build(_pipeline())
        self.assertTrue((self.root / "out_a.txt").is_file())

    def test_explanation_names_the_changed_file(self) -> None:
        BuildCache(self.root).build(_pipeline())
        self._write("f2.txt", "two-changed")
        report = BuildCache(self.root).build(_pipeline())
        reason = next(r.reason for r in report.results if r.name == "b")
        self.assertIn("f2.txt", reason)


if __name__ == "__main__":
    unittest.main()
