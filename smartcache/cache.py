"""The build-cache engine.

One sentence of design: a target's cache key is a content hash of
(schema, tool version, target name, target config, content hashes of its source
inputs, cache keys of its dependencies). An artifact is stored under that key.
Two useful properties fall out for free:

1. **Content, not time, decides validity.** ``touch`` and re-checkouts are
   hits because the content hash is unchanged.
2. **Keys compose recursively through the DAG.** Changing a source changes the
   key of the target that owns it; that new key propagates to every dependent,
   so exactly the transitive dependents of the change miss - and nothing else.
"""

from __future__ import annotations

import json
import shutil
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Sequence

from .graph import DependencyGraph
from .hashing import canonical_json, hash_inputs, hash_text

CACHE_SCHEMA = "smartcache/1"
MISSING = "__missing__"


@dataclass
class Target:
    """A single build step.

    Attributes:
        name:    Unique identifier used in ``deps``.
        command: Callable that performs the build through a :class:`BuildContext`.
        inputs:  Source files (relative to the project root) whose content matters.
        deps:    Names of other targets this one depends on.
        outputs: Files produced by ``command`` (relative to the project root).
        config:  Extra knobs (flags, env, tool options) that change the output.
    """

    name: str
    command: Callable[["BuildContext"], None]
    inputs: tuple[str, ...] = ()
    deps: tuple[str, ...] = ()
    outputs: tuple[str, ...] = ()
    config: dict = field(default_factory=dict)


@dataclass
class BuildContext:
    """The sandbox handed to a target's ``command``."""

    target: Target
    root: Path

    def read(self, rel: str) -> str:
        return (self.root / rel).read_text(encoding="utf-8")

    def write(self, rel: str, content: str) -> None:
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")


@dataclass
class TargetResult:
    name: str
    status: str  # "hit" or "miss"
    key: str
    reason: str
    duration: float


@dataclass
class BuildReport:
    results: list[TargetResult]

    @property
    def hits(self) -> list[TargetResult]:
        return [r for r in self.results if r.status == "hit"]

    @property
    def misses(self) -> list[TargetResult]:
        return [r for r in self.results if r.status == "miss"]

    @property
    def summary(self) -> dict[str, int]:
        return {"total": len(self.results), "hits": len(self.hits), "misses": len(self.misses)}


class BuildCache:
    """Content-addressed cache that rebuilds only what a change affects."""

    def __init__(
        self,
        root: str | Path,
        tool_version: str = "1.0.0",
        cache_dir: str | Path | None = None,
    ) -> None:
        self.root = Path(root)
        self.tool_version = tool_version
        self.cache_dir = Path(cache_dir) if cache_dir else self.root / ".smartcache"
        self.objects_dir = self.cache_dir / "objects"
        self.manifest_path = self.cache_dir / "manifest.json"
        self.objects_dir.mkdir(parents=True, exist_ok=True)
        self._previous: dict = self._load_manifest()

    # ------------------------------------------------------------------ #
    # Manifest: the record of the *last* build, used only to explain why. #
    # Correctness never depends on it - it is purely for human-readable   #
    # invalidation reasons.                                               #
    # ------------------------------------------------------------------ #
    def _load_manifest(self) -> dict:
        if self.manifest_path.is_file():
            try:
                return json.loads(self.manifest_path.read_text(encoding="utf-8"))
            except (ValueError, OSError):
                return {}
        return {}

    def _save_manifest(self, records: dict[str, dict]) -> None:
        payload = {
            "schema": CACHE_SCHEMA,
            "tool_version": self.tool_version,
            "targets": records,
        }
        self.manifest_path.write_text(
            json.dumps(payload, indent=2, sort_keys=True), encoding="utf-8"
        )

    # ------------------------------------------------------------------ #
    # Key computation and content-addressed storage.                      #
    # ------------------------------------------------------------------ #
    @staticmethod
    def compute_key(
        tool_version: str,
        target: Target,
        input_hashes: dict[str, str],
        dep_keys: dict[str, str],
    ) -> str:
        payload = {
            "schema": CACHE_SCHEMA,
            "tool": tool_version,
            "target": target.name,
            "config": target.config,
            "inputs": input_hashes,
            "deps": dep_keys,
        }
        return hash_text(canonical_json(payload))

    def _object_path(self, key: str) -> Path:
        return self.objects_dir / key

    def _store(self, key: str, target: Target) -> None:
        """Copy a target's outputs into the content-addressed store."""
        destination = self._object_path(key)
        files = destination / "files"
        files.mkdir(parents=True, exist_ok=True)
        stored: list[str] = []
        for out in target.outputs:
            source = self.root / out
            if not source.is_file():
                raise FileNotFoundError(
                    f"target {target.name!r} declared output {out!r} but did not produce it"
                )
            target_file = files / Path(out)
            target_file.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target_file)
            stored.append(out)
        meta = {"target": target.name, "outputs": stored, "created": time.time()}
        (destination / "meta.json").write_text(
            json.dumps(meta, indent=2), encoding="utf-8"
        )

    def _restore(self, key: str, target: Target) -> None:
        """Copy cached outputs back into the working tree (a cache hit)."""
        files = self._object_path(key) / "files"
        for out in target.outputs:
            source = files / Path(out)
            destination = self.root / out
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, destination)

    # ------------------------------------------------------------------ #
    # Human-readable explanation of *why* a target was invalidated.       #
    # ------------------------------------------------------------------ #
    def _explain(
        self,
        target: Target,
        previous: dict | None,
        previous_tool: str | None,
        input_hashes: dict[str, str],
        dep_keys: dict[str, str],
    ) -> str:
        if previous is None:
            return "first build (no previous record)"

        reasons: list[str] = []

        old_inputs: dict[str, str] = previous.get("input_hashes", {})
        for path in sorted(set(input_hashes) | set(old_inputs)):
            old, new = old_inputs.get(path), input_hashes.get(path)
            if old == new:
                continue
            if old is None:
                reasons.append(f"input added: {path}")
            elif new is None:
                reasons.append(f"input removed: {path}")
            elif old == MISSING:
                reasons.append(f"input appeared: {path}")
            elif new == MISSING:
                reasons.append(f"input deleted: {path}")
            else:
                reasons.append(f"content changed: {path}")

        if previous.get("config") != target.config:
            reasons.append(
                f"config changed: {previous.get('config')} -> {target.config}"
            )

        if previous_tool != self.tool_version:
            reasons.append(
                f"tool version changed: {previous_tool} -> {self.tool_version}"
            )

        old_deps: dict[str, str] = previous.get("dep_keys", {})
        for dep in sorted(target.deps):
            if old_deps.get(dep) != dep_keys.get(dep):
                reasons.append(f"dependency changed: {dep}")

        if not reasons:
            reasons.append("cache entry missing (was the store cleared?)")
        return "; ".join(reasons)

    # ------------------------------------------------------------------ #
    # The main entry point.                                               #
    # ------------------------------------------------------------------ #
    def build(self, targets: Sequence[Target]) -> BuildReport:
        graph = DependencyGraph()
        by_name: dict[str, Target] = {}
        for target in targets:
            if target.name in by_name:
                raise ValueError(f"duplicate target name {target.name!r}")
            by_name[target.name] = target
            graph.add_node(target.name)
        for target in targets:
            for dep in target.deps:
                if dep not in by_name:
                    raise ValueError(
                        f"target {target.name!r} depends on unknown target {dep!r}"
                    )
                graph.add_edge(target.name, dep)

        order = graph.topological_order()

        # Refresh from disk so explanations always reflect the truly-last build.
        self._previous = self._load_manifest()
        previous_targets: dict = self._previous.get("targets", {})
        previous_tool: str | None = self._previous.get("tool_version")

        keys: dict[str, str] = {}
        records: dict[str, dict] = {}
        results: list[TargetResult] = []

        for name in order:
            target = by_name[name]
            input_hashes = hash_inputs(target.inputs, self.root)
            dep_keys = {dep: keys[dep] for dep in target.deps}
            key = self.compute_key(self.tool_version, target, input_hashes, dep_keys)

            started = time.perf_counter()
            if (self._object_path(key) / "meta.json").is_file():
                self._restore(key, target)
                status, reason = "hit", "cache hit"
            else:
                status = "miss"
                reason = self._explain(
                    target,
                    previous_targets.get(name),
                    previous_tool,
                    input_hashes,
                    dep_keys,
                )
                target.command(BuildContext(target=target, root=self.root))
                self._store(key, target)
            duration = time.perf_counter() - started

            keys[name] = key
            records[name] = {
                "key": key,
                "input_hashes": input_hashes,
                "dep_keys": dep_keys,
                "config": target.config,
            }
            results.append(TargetResult(name, status, key, reason, duration))

        self._save_manifest(records)
        return BuildReport(results)
