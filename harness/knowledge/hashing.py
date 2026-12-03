"""Definition hashes: what an object *is*, not how much data it holds.

``object_hash`` covers everything introspection says about an object's shape (kind,
columns in order with types and nullability, keys, comments) and leaves out the row count,
so new data alone never re-runs ingestion stages. ``schema_hash`` combines the object hashes
of a whole source.
"""

import hashlib
import json

from harness.core import SourceObject

VOLATILE_FIELDS = frozenset({"estimated_rows", "engine"})
"""Not part of the definition stages work from: a change to these refreshes the stored object
but doesn't re-run profiling, grouping or enrichment (``engine`` was added after objects had
been hashed; leaving it out kept their hashes, so nothing was re-proposed)."""


def object_hash(obj: SourceObject) -> str:
    definition = obj.model_dump(mode="json", exclude=set(VOLATILE_FIELDS))
    canonical = json.dumps(definition, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def schema_hash(objects: dict[tuple[str, str], str]) -> str:
    """Hash of {(namespace, name): object_hash}; independent of introspection order."""
    lines = "\n".join(f"{ns}.{name}:{h}" for (ns, name), h in sorted(objects.items()))
    return hashlib.sha256(lines.encode("utf-8")).hexdigest()
