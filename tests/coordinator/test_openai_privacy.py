"""F01: rejected decoded credentials never reach the durable simulated journal."""

import sqlite3
from contextlib import closing

import pytest

from tests.researcher.test_openai_privacy import CANARY, ENCODINGS, adapter, encoded, envelope, safe
from trading_lab_agents import CatalogContext, QuantResearcher, ReceiptBook, SourceDocument
from trading_lab_agents.provider import FakeProvider
from trading_lab_catalog.verification import parse
from trading_lab_orchestration.agent_coordinator import AgentCoordinator
from trading_lab_orchestration.agent_store import SimulationWorkspace

from .test_budget import quote


def fixture_response(data):
    host, req = data["controller"], data["request_id"]
    _, raw, payload = host._request(req)
    documents = tuple(
        SourceDocument(
            reference_id=d["reference_id"], kind=d["kind"], content=bytes.fromhex(d["content_hex"])
        )
        for d in payload["documents"]
    )
    context = CatalogContext(
        host.catalogue,
        fixture_root=host.workspace.root,
        limits=host.limits.model_copy(update={"max_pages": 1}),
    )
    seed = QuantResearcher(context, FakeProvider(), ReceiptBook()).run(raw, documents=documents)
    assert seed["status"] == "COMPLETE"
    return envelope(seed["hypothesis"], "gpt-offline-fixture-2026-11-30")


def persisted(data):
    """Only this test's disposable databases, read-only and query_only."""
    snapshots = []
    for path in (data["work"].queue.path, data["work"].ledger.path):
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as connection:
            connection.execute("PRAGMA query_only=ON")
            tables = connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
            ).fetchall()
            rows = {}
            for (table,) in tables:
                name = '"' + table.replace('"', '""') + '"'
                rows[table] = connection.execute("SELECT * FROM " + name).fetchall()
            snapshots.append(rows)
    for rows in snapshots:
        safe(rows)
    return snapshots


def charges(data):
    with closing(sqlite3.connect(data["work"].ledger.path.as_uri() + "?mode=ro", uri=True)) as c:
        c.execute("PRAGMA query_only=ON")
        return c.execute("SELECT status,reserved_cents,actual_cents FROM api_calls").fetchall()


def rejected_and_replayed(data, response):
    host, req = data["controller"], data["request_id"]
    provider, transport = adapter(response)
    price = quote()
    result = host.research_openai_offline(req, data["permission"], provider, quote=price)
    assert result["result"]["status"] == "BLOCKED"
    assert result["result"]["error_code"] == "CREDENTIAL_CONTENT_FORBIDDEN"
    assert result["result"]["hypothesis"] is None and transport.calls == 1
    op = host.journal.operation(req, "RESEARCH")
    assert op["status"] == "BLOCKED"
    snapshot = parse(op["receipt_json"])["book"]
    assert snapshot["response_hex"] is None
    safe(snapshot)
    safe(result)
    assert charges(data) == [("UNKNOWN", 5, None)]
    before = persisted(data)
    reopened = AgentCoordinator(SimulationWorkspace(data["work"].root), data["catalog"][0].path)
    second, new_transport = adapter(response)
    replay = reopened.research_openai_offline(req, data["permission"], second, quote=price)
    assert replay["result"] == result["result"] and new_transport.calls == 0
    assert charges(data) == [("UNKNOWN", 5, None)] and persisted(data) == before
    safe(replay)
    return replay


@pytest.mark.parametrize("style", ENCODINGS)
def test_f01_a06_journal_and_ledger_replay_are_safe(setup, capsys, style):
    value = fixture_response(setup)
    value["id"] = CANARY
    response = encoded(value, style)
    assert parse(response)["id"] == CANARY
    rejected_and_replayed(setup, response)
    assert CANARY not in str(capsys.readouterr())


@pytest.mark.parametrize("field", ["metadata", "inner_hypothesis"])
def test_f01_other_decoded_values_cannot_reach_sqlite(setup, field):
    value = fixture_response(setup)
    if field == "metadata":
        value["metadata"] = {"details": [CANARY]}
    else:
        text = value["output"][0]["content"][0]
        proposal = parse(text["text"])
        proposal["notes"] = CANARY
        text["text"] = encoded(proposal, "upper").decode()
    rejected_and_replayed(setup, encoded(value, "many"))


@pytest.mark.parametrize("scenario", ["timeout", "interrupted"])
def test_f01_unknown_charge_survives_reopening_without_resend(setup, scenario):
    host, req = setup["controller"], setup["request_id"]
    provider, transport = adapter(scenario=scenario)
    price = quote()
    if scenario == "interrupted":
        with pytest.raises(KeyboardInterrupt):
            host.research_openai_offline(req, setup["permission"], provider, quote=price)
    else:
        host.research_openai_offline(req, setup["permission"], provider, quote=price)
    assert transport.calls == 1
    # KeyboardInterrupt preserves the durable INTENT; a returned timeout result
    # is UNKNOWN. Both require reconciliation, and the financial row is UNKNOWN.
    expected_stage = "INTENT" if scenario == "interrupted" else "UNKNOWN"
    assert host.journal.operation(req, "RESEARCH")["status"] == expected_stage
    assert charges(setup) == [("UNKNOWN", 5, None)]
    before = persisted(setup)
    reopened = AgentCoordinator(SimulationWorkspace(setup["work"].root), setup["catalog"][0].path)
    second, new_transport = adapter(scenario=scenario)
    result = reopened.research_openai_offline(req, setup["permission"], second, quote=price)
    assert result["decision"]["decision"] == "RECONCILE" and new_transport.calls == 0
    assert persisted(setup) == before and charges(setup) == [("UNKNOWN", 5, None)]
    safe(result)


def test_f01_valid_result_keeps_response_id_and_no_false_private_match(setup):
    value = fixture_response(setup)
    value["id"] = "resp_f01_legitimate_coordinator"
    provider, transport = adapter(encoded(value, "literal"))
    result = setup["controller"].research_openai_offline(
        setup["request_id"], setup["permission"], provider, quote=quote()
    )
    assert result["result"]["status"] == "COMPLETE" and transport.calls == 1
    metadata = result["result"]["receipt"]["provider_metadata"]
    assert metadata["observation"]["response_id"] == value["id"]
    assert charges(setup) == [("UNKNOWN", 5, None)]
    persisted(setup)
