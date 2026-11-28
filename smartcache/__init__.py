"""smartcache - a smart, content-addressed build cache.

The package exposes a small, dependency-free engine that decides which build
steps must re-run after a change, using *content hashing* and *dependency-graph
propagation* instead of timestamps.
"""

from .cache import (
    BuildCache,
    BuildContext,
    BuildReport,
    Target,
    TargetResult,
)
from .graph import CycleError, DependencyGraph
from .hashing import hash_bytes, hash_file, hash_inputs, hash_text

__all__ = [
    "BuildCache",
    "BuildContext",
    "BuildReport",
    "Target",
    "TargetResult",
    "CycleError",
    "DependencyGraph",
    "hash_bytes",
    "hash_file",
    "hash_inputs",
    "hash_text",
]

__version__ = "1.0.0"
