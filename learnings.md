# Learnings — Smart Build-Cache Invalidation

This document records every step I took to complete the assignment, what I
built at each step, and what I learned. The repository link is:

**https://github.com/hrishiachoos250/smart-build-cache-invalidation**

---

## 0. Understanding the assignment

**Topic:** Smart Build-Cache Invalidation.

**The problem in plain words.** A build system (a compiler, a bundler, a test
runner) is usually a pipeline of steps. Rebuilding everything on every change is
slow. The obvious fix is a *cache*: remember the output of each step and reuse it
next time. But a cache only helps if it can answer one hard question correctly:

> After this change, **which** cached results are still valid, and which must be
> recomputed?

Answer it too aggressively (rebuild everything) and you lose the speed benefit.
Answer it too lazily (reuse something that is stale) and you ship wrong output —
the worst possible bug, because it is silent. A **smart** cache answers it
*precisely*: rebuild exactly the steps the change can affect, nothing more and
nothing less.

**My goal for the assignment.** Build a working, minimal system that:
1. Decides validity from **content**, not file timestamps.
2. Uses the **dependency graph** to invalidate only the affected part of the build.
3. Explains **why** each step was rebuilt.
4. Has a runnable demo and an automated test-suite to prove the behaviour.

---

## Step 1 — Setting up the project

I chose Python (standard library only) so the project runs anywhere with no
installation step, and structured it as a small package plus a demo plus tests:

```
smartcache/hashing.py   # content hashing
smartcache/graph.py     # dependency graph (DAG)
smartcache/cache.py     # the engine
demo/demo.py            # 7 end-to-end scenarios
tests/test_smartcache.py
```

Verified the environment first: `git 2.56.1`, `Python 3.14.6`, and the target
GitHub repository existed but was empty.

**Learning:** keeping the three concerns (hashing, graph, engine) in separate
modules made each one independently testable — I never had to run the whole
build to test one idea.

---

## Step 2 — Content hashing instead of timestamps

The single most important decision. The naive cache compares file
**modification times**. Timestamps lie:

* `touch file` changes `mtime` but not a single byte.
* `git checkout` / CI checkouts rewrite `mtime` for every file.
* Two machines can produce identical files with different timestamps.

So I compute the **SHA-256 of the file's content** and use that as the identity:

```python
def hash_file(path):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(CHUNK_SIZE), b""):
            digest.update(chunk)
    return digest.hexdigest()
```

Two details I learned to get right:

* **Stream the file** in 64 KiB chunks instead of `read()`. Large artifacts would
  otherwise blow up memory.
* **Canonicalise anything structured** before hashing it. Dict key order must not
  change the hash, so I serialise with `json.dumps(..., sort_keys=True,
  separators=(",", ":"))`.
* **Delimiter when combining hashes.** When I join several hashes into one, I
  insert a `\x00` between them, otherwise `("ab", "c")` and `("a", "bc")`
  collide.

I also record a **missing** file explicitly (`"__missing__"`) rather than
skipping it, so that *creating* or *deleting* a file is itself a visible change.

**Learning:** correctness of a content-addressed cache rests entirely on one
property — *equal content ⇒ equal hash, different content ⇒ different hash*.
Everything else in the system is bookkeeping.

---

## Step 3 — Modelling the build as a dependency graph

A build is a **directed acyclic graph (DAG)**: each target points at the targets
it depends on. I wrote a small `DependencyGraph` with two operations that make
invalidation smart:

| Operation | Purpose |
|---|---|
| `topological_order()` | order targets so dependencies come **first** |
| `descendants(node)` | the node + everything that **transitively depends on it** |

`descendants` is the heart of the idea. When a file changes, the set of targets
that *can* be stale is exactly the descendants of the target that owns that file.
Anything outside that set cannot have been affected and must stay cached.

I also added cycle detection (a cycle means the build is impossible to order
correctly), which was easy to get wrong on the first attempt — I needed a
three-state DFS (unvisited / visiting / done) rather than a simple visited-set,
so that a back-edge to a node still *on the current path* is flagged as a cycle
while a shared node reached twice is not.

**Learning:** "smart" invalidation is really just a graph reachability query.
The cleverness is not in the invalidation code; it is in modelling the build as a
graph in the first place.

---

## Step 4 — Composing the cache key recursively

This is the step that makes precision fall out *automatically*. Each target's key
is a hash of six things:

```python
payload = {
    "schema":   CACHE_SCHEMA,        # bump => global invalidation on format change
    "tool":     tool_version,        # compiler/bundler version
    "target":   target.name,
    "config":   target.config,       # flags, env, options
    "inputs":   input_hashes,        # {path: content_hash} of source files
    "deps":     dep_keys,            # {dep_name: that dependency's cache key}
}
key = hash_text(canonical_json(payload))
```

The crucial line is `deps`. A target's key **contains the keys of its
dependencies**. Those keys contain *their* inputs and *their* dependencies, and
so on. The result is a key that is a fingerprint of the entire sub-graph beneath
a target — computed one node at a time in topological order.

Consequences I verified:
* Change a source file ⇒ its owner's key changes ⇒ every dependent's key changes
  ⇒ precisely the transitive dependents miss.
* A sibling branch that does not depend on the changed node keeps the **same**
  key ⇒ it hits.
* Change `tool_version` or a target's `config` ⇒ key changes ⇒ correct
  invalidation, for free, with no extra code.

**Learning:** by making keys *compose*, I never had to write explicit
"invalidation" logic at all. Deterministic key composition replaced it entirely.
This is the same trick that makes Git commit hashes and modern build systems
(Bazel, Turborepo, Nx) correct.

---

## Step 5 — Content-addressed storage and restore

Instead of a `key → metadata` table plus a separate blob store, I store the
artifacts *under the key itself*:

```
.smartcache/objects/<cache-key>/
    files/            # the target's outputs, path-preserving
    meta.json         # what was produced, when
```

The lookup then becomes beautifully simple:

```python
if (objects_dir / key / "meta.json").is_file():
    restore(key, target)          # HIT: copy outputs back
else:
    run(target.command); store(key, target)   # MISS: build and cache
```

Because the key already encodes every input, config and dependency, **the mere
existence of the entry proves it is valid**. There is no separate validity check
and no chance of the classic bug where the cache entry exists but its inputs
changed underneath it.

I made restore *path-preserving* (an output `build/a.bin` is stored at
`files/build/a.bin`) so nested output directories round-trip correctly, and I
tested the case where someone deletes the working-tree output — the next build
restores it from cache without rebuilding.

**Learning:** content-addressed storage turns "is this cached result still
valid?" from a question into a lookup. Getting the key right *is* the whole
problem; the storage layer can then be trivial.

---

## Step 6 — Assembling the engine (`build()`)

The main loop ties the previous steps together:

```
1. Build the graph from the target list; validate deps; topologically sort.
2. For each target in order:
     a. hash its source inputs            -> input_hashes
     b. collect its dependencies' keys    -> dep_keys
     c. compute the key                   -> key
     d. store hit?  restore.  else: run the command and store.
     e. remember key + hashes for dependents and for the manifest.
3. Write the manifest.
```

Working in topological order is what makes step (b) possible — a dependency's key
is always already computed by the time a dependent needs it.

**Learning:** ordering is not an optimisation detail; it is a correctness
requirement. Without topological order, a target might compute its key before its
dependency has one.

---

## Step 7 — Explaining *why* (the "smart" part humans care about)

A cache that says "rebuilt" is fine; a cache that says *why* is a tool people
trust. I keep a `manifest.json` from the last build recording each target's key,
input hashes, config and dependency keys. On the next build, when a target
misses, I diff the current values against the manifest and produce a reason:

```
content changed: src/a.py
dependency changed: link_a
config changed: {'opt_level': 1} -> {'opt_level': 2}
tool version changed: 1.0.0 -> 1.1.0
```

Crucially the manifest is **only** for explanation. Correctness still comes from
the content-addressed keys; if the manifest is deleted or corrupt, the build is
still correct, it just cannot narrate itself.

**Learning:** separating *correctness* (keys) from *diagnostics* (manifest) is
important. Mixing them creates a system where a corrupted metadata file can
silently cause stale results. Here it cannot.

---

## Step 8 — Building the demo

The demo (`python -m demo.demo`) creates a five-target pipeline:

```
parse ──> optimize ──> link_a ──┐
              └──────> link_b ──┴─> bundle
```

and replays seven realistic change events.

### The actual output

```
=== Scenario 1: initial build ===
  MISS parse     | first build (no previous record)
  MISS optimize  | first build (no previous record)
  MISS link_a    | first build (no previous record)
  MISS link_b    | first build (no previous record)
  MISS bundle    | first build (no previous record)
  -> rebuilt 5/5 targets (0 cache hits)

=== Scenario 2: rebuild with no changes ===
  HIT  parse | HIT optimize | HIT link_a | HIT link_b | HIT bundle
  -> rebuilt 0/5 targets (5 cache hits)

=== Scenario 3: touch src/a.py (mtime only) ===
  HIT  parse | HIT optimize | HIT link_a | HIT link_b | HIT bundle
  -> rebuilt 0/5 targets (5 cache hits)

=== Scenario 4: edit src/a.py (local change) ===
  HIT  parse     | cache hit
  HIT  optimize  | cache hit
  MISS link_a    | content changed: src/a.py
  HIT  link_b    | cache hit
  MISS bundle    | dependency changed: link_a
  -> rebuilt 2/5 targets (3 cache hits)

=== Scenario 5: edit shared src/grammar.txt ===
  MISS parse     | content changed: src/grammar.txt
  MISS optimize  | dependency changed: parse
  MISS link_a    | dependency changed: optimize
  MISS link_b    | dependency changed: optimize
  MISS bundle    | dependency changed: link_a; dependency changed: link_b
  -> rebuilt 5/5 targets (0 cache hits)

=== Scenario 6: bump tool version to 1.1.0 ===
  MISS (every target)  | tool version changed: 1.0.0 -> 1.1.0  (+ downstream)
  -> rebuilt 5/5 targets (0 cache hits)

=== Scenario 7: change optimize opt_level 1 -> 2 ===
  HIT  parse     | cache hit
  MISS optimize  | config changed: {'opt_level': 1} -> {'opt_level': 2}
  MISS link_a    | dependency changed: optimize
  MISS link_b    | dependency changed: optimize
  MISS bundle    | dependency changed: link_a; dependency changed: link_b
  -> rebuilt 4/5 targets (1 cache hits)
```

### What each scenario proves

| Scenario | Proves |
|---|---|
| 1 | Cold cache: everything builds. |
| 2 | Warm cache: zero work. |
| 3 | **Content, not time**: `touch` is a hit. |
| 4 | **Precision**: editing a leaf rebuilds only its branch; the sibling `link_b` is spared. |
| 5 | **Propagation**: a shared root edit correctly cascades to everything downstream. |
| 6 | Tool-version change globally invalidates. |
| 7 | Config change invalidates exactly that node and its dependents. |

Scenario 3 and Scenario 4 together are the whole assignment in miniature: the
same file was "touched" (no rebuild) and later *edited* (targeted rebuild).

---

## Step 9 — Automated tests

I wrote 13 unit tests with the standard `unittest` module — no third-party
install needed:

```bash
python -m unittest discover -s tests -v
# Ran 13 tests in 0.557s
# OK
```

Coverage:
* **Graph:** topological order respects dependencies; transitive descendants;
  cycle detection.
* **Hashing:** determinism; missing files recorded.
* **Cache:** cold build all-misses; warm build all-hits; `touch` is a hit;
  a local edit invalidates only the owner (sibling spared); a shared-root edit
  invalidates the whole subtree; tool-version bump invalidates everything; a hit
  restores a deleted output; the explanation names the changed file.

Writing the "sibling is spared" test was the moment the design felt verified: it
asserts the exact property — `{"a": "hit", "b": "miss", "c": "hit"}` — that
separates a smart cache from a blunt one.

**Learning:** the test that matters for a cache is not "does it compute the right
answer" but "does it recompute *exactly* the right set of things" — a negative
assertion (what must **not** run) is as important as the positive one.

---

## Step 10 — Committing the work

Everything was committed to the assignment repository with a `.gitignore` that
excludes the generated cache (`.smartcache/`) and the demo sandbox, so only
source, docs and tests are tracked.

---

## Summary of key learnings

1. **Content, not time.** Hashing file bytes makes `touch`/checkout events free
   and eliminates an entire class of stale-cache bugs.
2. **The dependency graph does the thinking.** "What is now stale?" is exactly
   the transitive-descendants query. Modelling the build as a DAG is the design.
3. **Compose the keys.** Folding dependency keys into a target's key means
   correct, precise invalidation emerges from key composition — no imperative
   invalidation rules required.
4. **Content-addressed storage makes validity a lookup.** If the entry's key is
   present, it is valid by construction; there is no separate check to get wrong.
5. **Canonicalisation is essential.** Sorted JSON keys, chunked reads and
   delimited concatenation are the small details that keep hashes stable and
   collision-free.
6. **Separate correctness from diagnostics.** The manifest explains *why*; it is
   never required to be *right*. A missing manifest costs you explanation, not
   correctness.
7. **Test the negative space.** For a cache, the crucial assertions are about
   what is *not* rebuilt.

---

## Limitations and future work

* **Eviction.** This store is write-only; a real cache needs LRU/size-based
  eviction and garbage collection of unreachable objects.
* **Richer inputs.** Only files are hashed here. Real builds also hash
  environment variables, raw compiler flags and the toolchain binary itself
  (this demo summarises those as `tool_version` and `config`).
* **Remote/shared cache.** Content-addressed keys are ideal for a shared remote
  cache (upload on miss, download on hit) — a natural next step.
* **Hash speed.** SHA-256 is a safe default; BLAKE3 or xxHash scale better on
  very large inputs without changing the algorithm's shape.

---

## References / prior art that shaped the design

* Git — content-addressed object store; commit hashes compose parent hashes.
* Bazel / Buck — action keys built from input digests; hermetic, content-based.
* Turborepo / Nx — task keys that fold in dependency task hashes.
* Nix — "input-addressed" derivations hash all inputs, including the toolchain.
