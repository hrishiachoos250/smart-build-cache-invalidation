"""Content-based hashing utilities.

The core idea of a *smart* build cache is that cache identity is derived from
the **content** of the inputs, never from file timestamps. Timestamps lie:
``touch``, ``git checkout`` and CI checkouts all rewrite ``mtime`` without
changing a single byte. Content hashing turns those events into free cache hits.
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Any, Iterable

CHUNK_SIZE = 1 << 16  # 64 KiB read blocks, so large files never load fully


def hash_bytes(data: bytes) -> str:
    """Return the hex SHA-256 digest of ``data``."""
    return hashlib.sha256(data).hexdigest()


def hash_file(path: str | os.PathLike[str]) -> str:
    """Stream a file through SHA-256 without reading it all into memory."""
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(CHUNK_SIZE), b""):
            digest.update(chunk)
    return digest.hexdigest()


def hash_text(text: str) -> str:
    """Hash a string using a stable UTF-8 encoding."""
    return hash_bytes(text.encode("utf-8"))


def canonical_json(value: Any) -> str:
    """Deterministic JSON so that dict ordering never changes a hash.

    ``sort_keys=True`` plus compact separators guarantee that two structurally
    equal payloads always serialise to the exact same bytes.
    """
    return json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)


def combine(*parts: str) -> str:
    """Order-sensitive combination of already-hashed parts.

    A NUL delimiter is inserted between parts so that ``("ab", "c")`` and
    ``("a", "bc")`` produce different digests (a classic concatenation bug).
    """
    digest = hashlib.sha256()
    for part in parts:
        digest.update(part.encode("utf-8"))
        digest.update(b"\x00")
    return digest.hexdigest()


def hash_inputs(paths: Iterable[str], root: str | os.PathLike[str]) -> dict[str, str]:
    """Map each relative input path to its content hash.

    Missing files are recorded explicitly (``"__missing__"``) rather than
    skipped, so that *creating* or *deleting* a file is a cache-visible change.
    """
    root_path = Path(root)
    result: dict[str, str] = {}
    for rel in sorted(paths):
        full = root_path / rel
        result[rel] = hash_file(full) if full.is_file() else "__missing__"
    return result
