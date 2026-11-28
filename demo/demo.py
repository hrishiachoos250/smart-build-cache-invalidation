"""End-to-end demonstration of *smart* build-cache invalidation.

Run from the repository root::

    python -m demo.demo

The demo creates a small five-target build pipeline, then replays a series of
realistic change events (no-op rebuild, ``touch``, a source edit, a shared
dependency edit, a tool-version bump and a config change) and prints, for each
event, exactly which targets were rebuilt and *why*.
"""

from __future__ import annotations

import shutil
from pathlib import Path

from smartcache import BuildCache, Target

SANDBOX = Path(__file__).resolve().parent / "sandbox"

SOURCES = {
    "src/grammar.txt": "expr := term ('+' term)*\n",
    "src/opt.py": "OPT = 'constant-folding'\n",
    "src/a.py": "def a(): return 1\n",
    "src/b.py": "def b(): return 2\n",
    "src/bundle.py": "BUNDLE_ORDER = ['a', 'b']\n",
}


# ---------------------------------------------------------------------------
# Target commands. Each one reads its declared inputs / dependency outputs and
# writes its declared outputs, mimicking a real compile pipeline.
# ---------------------------------------------------------------------------
def cmd_parse(ctx) -> None:
    grammar = ctx.read("src/grammar.txt").strip()
    ctx.write("build/ast.json", f'{{"ast":"{grammar}"}}')


def cmd_optimize(ctx) -> None:
    ast = ctx.read("build/ast.json")
    strategy = ctx.read("src/opt.py").strip()
    level = ctx.target.config.get("opt_level", 0)
    ctx.write("build/opt.json", f'{{"from":{ast},"strategy":"{strategy}","level":{level}}}')


def cmd_link_a(ctx) -> None:
    opt = ctx.read("build/opt.json")
    src = ctx.read("src/a.py").strip().replace("\n", " ")
    ctx.write("build/a.bin", f"A[{opt}]+{src}")


def cmd_link_b(ctx) -> None:
    opt = ctx.read("build/opt.json")
    src = ctx.read("src/b.py").strip().replace("\n", " ")
    ctx.write("build/b.bin", f"B[{opt}]+{src}")


def cmd_bundle(ctx) -> None:
    a = ctx.read("build/a.bin")
    b = ctx.read("build/b.bin")
    order = ctx.read("src/bundle.py").strip().replace("\n", " ")
    ctx.write("build/app.bundle", f"{a}|{b}|{order}")


def make_targets(opt_level: int = 1) -> list[Target]:
    return [
        Target(
            "parse",
            cmd_parse,
            inputs=("src/grammar.txt",),
            outputs=("build/ast.json",),
        ),
        Target(
            "optimize",
            cmd_optimize,
            deps=("parse",),
            inputs=("src/opt.py",),
            outputs=("build/opt.json",),
            config={"opt_level": opt_level},
        ),
        Target(
            "link_a",
            cmd_link_a,
            deps=("optimize",),
            inputs=("src/a.py",),
            outputs=("build/a.bin",),
        ),
        Target(
            "link_b",
            cmd_link_b,
            deps=("optimize",),
            inputs=("src/b.py",),
            outputs=("build/b.bin",),
        ),
        Target(
            "bundle",
            cmd_bundle,
            deps=("link_a", "link_b"),
            inputs=("src/bundle.py",),
            outputs=("build/app.bundle",),
        ),
    ]


# ---------------------------------------------------------------------------
# Pretty printing.
# ---------------------------------------------------------------------------
def _row(name: str, status: str, reason: str) -> str:
    mark = "HIT " if status == "hit" else "MISS"
    return f"  {mark} {name:<9} | {reason}"


def run_scenario(title: str, cache: BuildCache, targets: list[Target]) -> None:
    report = cache.build(targets)
    summary = report.summary
    print(f"\n=== {title} ===")
    for result in report.results:
        print(_row(result.name, result.status, result.reason))
    print(
        f"  -> rebuilt {summary['misses']}/{summary['total']} targets "
        f"({summary['hits']} cache hits)"
    )


def setup_project() -> Path:
    if SANDBOX.exists():
        shutil.rmtree(SANDBOX)
    for rel, content in SOURCES.items():
        path = SANDBOX / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    return SANDBOX


def main() -> None:
    root = setup_project()
    print(f"Demo project created at: {root}")

    # 1. Fresh build: nothing is cached yet.
    cache = BuildCache(root)
    run_scenario("Scenario 1: initial build", cache, make_targets())

    # 2. Immediate rebuild: nothing changed at all.
    run_scenario("Scenario 2: rebuild with no changes", cache, make_targets())

    # 3. touch: mtime changes, content identical -> still a full hit.
    (root / "src/a.py").touch()
    run_scenario("Scenario 3: touch src/a.py (mtime only)", cache, make_targets())

    # 4. Edit a leaf input: only its owner and its dependents rebuild.
    (root / "src/a.py").write_text("def a(): return 42\n", encoding="utf-8")
    run_scenario("Scenario 4: edit src/a.py (local change)", cache, make_targets())

    # 5. Edit the shared root input: everything downstream rebuilds.
    (root / "src/grammar.txt").write_text(
        "expr := term ('+' term)* | 'literal'\n", encoding="utf-8"
    )
    run_scenario("Scenario 5: edit shared src/grammar.txt", cache, make_targets())

    # 6. Bump the tool version: the whole cache is invalidated.
    bumped = BuildCache(root, tool_version="1.1.0")
    run_scenario("Scenario 6: bump tool version to 1.1.0", bumped, make_targets())

    # 7. Change one target's config: only that target and its dependents rebuild.
    reconfigured = BuildCache(root, tool_version="1.1.0")
    run_scenario(
        "Scenario 7: change optimize opt_level 1 -> 2",
        reconfigured,
        make_targets(opt_level=2),
    )

    print("\nAll scenarios complete.")


if __name__ == "__main__":
    main()
