"""Keep R-LOW-01 visible: fail closed in pagination; do not weaken catalogue privacy."""

import hashlib

import pytest

from tests.coordinator.conftest import setup as setup
from trading_lab_agents.context import ResearchError
from trading_lab_catalog.pagination import decode_cursor, encode_cursor
from trading_lab_catalog.read_api import CatalogReader
from trading_lab_catalog.read_models import public_data
from trading_lab_catalog.verification import sha
from trading_lab_orchestration import agent_context


def test_c15_c17_known_cursor_redaction_blocks_only_paginated_route(
    setup, monkeypatch, record_property
):
    d = setup
    p = d["catalog"][0].path
    before = sha(p.read_bytes())
    # These are deterministic synthetic HMAC keys, never provider credentials.
    initial = b"Q" * 32
    first = CatalogReader(p, cursor_key=initial).list_strategies(page_size=1)
    assert first["status"] == "OK"
    document = decode_cursor(initial, first["next_cursor"])
    for seed in range(100000):
        key = hashlib.sha256(("coordinator-cursor-fixture:" + str(seed)).encode()).digest()
        token = encode_cursor(key, document)
        if public_data(token) == "[REDACTED]":
            break
    else:
        raise AssertionError("No deterministic defensive cursor case")
    observed = []

    class Reader:
        def __init__(self, path):
            self.reader = CatalogReader(path, cursor_key=key)

        def for_profile(self, name):
            assert name == "coordinator"
            original = self.reader.for_profile(name)

            class Profile:
                def query(self, *args, **kwargs):
                    result = original.query(*args, **kwargs)
                    observed.append(result["status"])
                    return result

            return Profile()

    monkeypatch.setattr(agent_context, "CatalogReader", Reader)
    with pytest.raises(ResearchError, match="COMPOUND_QUERY_REJECTED"):
        d["controller"].read_context(
            d["request_id"], [{"operation": "list_strategies", "arguments": {"page_size": 1}}]
        )
    assert observed == ["OK", "INVALID_CURSOR"]
    # The ordinary nonpaginated context still works; no guessed/repaired cursor.
    result = d["controller"].read_context(
        d["request_id"], [{"operation": "get_catalog_status", "arguments": {}}]
    )
    assert result["context"]["metrics"]["queries"] == 1
    assert (
        sha(p.read_bytes()) == before and d["controller"].budget.attributable(d["request_id"]) == []
    )
    with d["work"].queue.connection() as c:
        assert c.execute("SELECT count(*) FROM agent_operations").fetchone()[0] == 0
    record_property("known_issue", "R-LOW-01; catalogue unchanged; no retry or fabricated cursor")
    record_property("synthetic_key_seed", seed)
