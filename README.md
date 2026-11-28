# Smart Build-Cache Invalidation

A dependency-free Python implementation of a **smart build cache**: it rebuilds
only the build steps that a change can actually affect, and explains why.

The project demonstrates two ideas that separate a *smart* cache from a naive one:

1. **Content hashing, not timestamps.** Cache validity is derived from the
   bytes of the inputs. `touch`, `git checkout` and CI checkouts change `mtime`
   but not content, so they produce cache **hits** instead of needless rebuilds.
2. **Dependency-graph propagation.** A target's cache key composes the keys of
   its dependencies. Changing a source therefore invalidates exactly that
   target's transitive dependents — sibling branches that don't depend on the
   change stay cached.

---

## Quick start

```bash
# Run the full demonstration (builds a sample pipeline and replays 7 change events)
python -m demo.demo

# Run the test-suite (standard library only, no install required)
python -m unittest discover -s tests -v
```

Requirements: Python 3.9+ (developed and tested on Python 3.14). No third-party
dependencies.

---

## Repository layout

```
smart-build-cache-invalidation/
├── smartcache/
│   ├── __init__.py      # public API surface
│   ├── hashing.py       # content hashing (SHA-256) helpers
│   ├── graph.py         # dependency DAG: topo-sort, transitive descendants
│   └── cache.py         # the engine: keys, content-addressed store, build()
├── demo/
│   └── demo.py          # seven end-to-end invalidation scenarios
├── tests/
│   └── test_smartcache.py
├── learnings.md         # step-by-step write-up of the assignment
└── README.md
```

---

## How it works

Each build target declares four things: source `inputs`, other target `deps`,
the `outputs` it produces, and a `config` dict (flags/env/tool options).

The cache key for a target is a SHA-256 hash of a canonical payload:

```
sha256( schema ‖ tool_version ‖ target.name ‖ config ‖ input_content_hashes ‖ dependency_keys )
```

Because the dependency keys are themselves hashes of *their* inputs and configs,
keys compose recursively down the graph. A change at any node changes that
node's key, which changes the key of every dependent, which changes theirs, and
so on — but never touches a branch that does not depend on the node.

On each build the engine:
1. Topologically sorts the target graph (dependencies first).
2. Computes each target's key from its inputs and its dependencies' keys.
3. If an artifact is stored under that key, **restores** it (a hit).
   Otherwise **runs** the command and stores the outputs under the key.
4. Records a manifest so the next run can explain *what* changed and *why*.

### Example: only the affected branch rebuilds

Editing `src/a.py` (an input of `link_a` only):

```
HIT  parse     | cache hit
HIT  optimize  | cache hit
MISS link_a    | content changed: src/a.py
HIT  link_b    | cache hit
MISS bundle    | dependency changed: link_a
```

`link_b` is a sibling that neither consumes `src/a.py` nor depends on `link_a`,
so it stays cached.

---

## Results at a glance

| # | Change event                        | Targets rebuilt |
|---|-------------------------------------|-----------------|
| 1 | First build                         | 5 / 5           |
| 2 | Rebuild, no changes                 | 0 / 5           |
| 3 | `touch src/a.py` (mtime only)       | 0 / 5           |
| 4 | Edit `src/a.py` (leaf input)        | 2 / 5           |
| 5 | Edit shared `src/grammar.txt`       | 5 / 5           |
| 6 | Bump tool version                   | 5 / 5           |
| 7 | Change one target's config          | 4 / 5           |

Full output and analysis: see [learnings.md](learnings.md).

---

## Design notes and limitations

* The store is content-addressed and write-only in this demo; production caches
  add eviction (LRU/size caps) and remote/store sharing.
* Only file-based inputs and outputs are modelled; real systems also hash
  environment variables, compiler flags and the toolchain binary itself (here
  summarised by `tool_version`).
* Hashes are SHA-256. A faster non-cryptographic hash (BLAKE3, xxHash) is
  preferable at very large scale; correctness of the algorithm is unchanged.
