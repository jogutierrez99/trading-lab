"""Bounded read-only compound queries for the deterministic host."""

from trading_lab_agents.context import ResearchError
from trading_lab_catalog.read_api import PROFILES, CatalogReader
from trading_lab_catalog.read_models import public_data
from trading_lab_catalog.verification import sha

from .contracts import canonical


def capture(owner, queries, *, expected_checkpoint=None):
    if type(queries) is not list or not 1 <= len(queries) <= 20:
        raise ValueError("INVALID_COMPOUND_QUERIES")
    if len(canonical(queries).encode()) > owner.limits.max_bytes:
        raise ResearchError("CONTEXT_LIMIT_EXCEEDED")
    profile = CatalogReader(owner.catalogue).for_profile("coordinator")
    limits, count = owner.limits, 0
    for attempt in range(1, 4):
        checkpoint, results, size = None, [], 0
        try:
            for query in queries:
                if type(query) is not dict or set(query) != {"operation", "arguments"}:
                    raise ResearchError("INVALID_COMPOUND_QUERY")
                operation, arguments = query["operation"], query["arguments"]
                if type(operation) is not str or operation not in PROFILES["coordinator"]:
                    raise ResearchError("COMPOUND_QUERY_REJECTED")
                if type(arguments) is not dict or "cursor" in arguments:
                    raise ResearchError("INVALID_COMPOUND_QUERY")
                pages, items, cursor = 0, [], None
                while True:
                    if count >= limits.max_queries:
                        raise ResearchError("CONTEXT_QUERY_LIMIT")
                    count += 1
                    args = {**arguments, **({"cursor": cursor} if cursor else {})}
                    response = profile.query(operation, **args)
                    if response.get("status") != "OK":
                        code = response.get("status")
                        raise ResearchError(
                            "CURSOR_INVALIDATED"
                            if code == "CURSOR_INVALIDATED"
                            else "COMPOUND_QUERY_REJECTED"
                        )
                    current = response.get("checkpoint")
                    if type(current) is not str or len(current) != 64:
                        raise ResearchError("CATALOGUE_INVALID")
                    if expected_checkpoint is not None and current != expected_checkpoint:
                        raise ResearchError("REVIEW_CHECKPOINT_CHANGED")
                    if checkpoint is not None and current != checkpoint:
                        raise ResearchError("CURSOR_INVALIDATED")
                    checkpoint = current
                    safe = public_data(response)
                    size += len(canonical(safe).encode())
                    if size > limits.max_bytes:
                        raise ResearchError("CONTEXT_LIMIT_EXCEEDED")
                    items.extend(safe["items"])
                    pages += 1
                    cursor = response.get("next_cursor")
                    if not cursor:
                        break
                    if pages >= limits.max_pages:
                        raise ResearchError("CONTEXT_PAGE_LIMIT")
                results.append({"operation": operation, "items": items, "pages": pages})
            packet = {
                "checkpoint": checkpoint,
                "results": results,
                "metrics": {"queries": count, "captures": attempt, "bytes": size},
            }
            raw = canonical(packet).encode()
            if len(raw) > limits.max_bytes:
                raise ResearchError("CONTEXT_LIMIT_EXCEEDED")
            return {"context": packet, "sha256": sha(raw)}
        except ResearchError as exc:
            if exc.code != "CURSOR_INVALIDATED" or attempt == 3:
                raise
    raise AssertionError("Unreachable")
