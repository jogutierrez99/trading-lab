"""One-shot dispatch authority for verified declarative executions in simulation."""

import sqlite3
from pathlib import Path

from pydantic import TypeAdapter

from trading_lab_catalog.verification import parse, read, sha

from .agent_store import AgentJournal, SimulationWorkspace
from .contracts import Identifier, canonical
from .execution_contracts import DECLARATIVE_ORIGIN, HISTORICAL_SCOPE, ExecutionRequest
from .real_permits import SHA

PROTOCOL = "TLAgents.DeclarativeSyntheticDispatch/1.0"
HISTORICAL_PROTOCOL = "TLAgents.DeclarativeHistoricalDispatch/1.0"


def _protocol(request):
    return HISTORICAL_PROTOCOL if request.plan.scope == HISTORICAL_SCOPE else PROTOCOL


def _journal(workspace, store, request):
    if type(workspace) is not SimulationWorkspace or workspace.queue.path != store.path:
        raise ValueError("DECLARATIVE_DISPATCH_REQUIRES_SYNTHETIC_WORKSPACE")
    workspace.check()
    if workspace.historical_research != (request.plan.scope == HISTORICAL_SCOPE):
        raise ValueError("DECLARATIVE_DISPATCH_WORKSPACE_SCOPE_MISMATCH")
    return AgentJournal(workspace)


def _binding(request, request_sha):
    if (
        type(request) is not ExecutionRequest
        or request.implementation_origin != DECLARATIVE_ORIGIN
        or request.declarative_lineage is None
    ):
        raise ValueError("DECLARATIVE_ORIGIN_REQUIRED")
    return {
        "request_sha256": TypeAdapter(SHA).validate_python(request_sha, strict=True),
        "execution_id": request.execution_id,
        "candidate_id": request.candidate_id,
        "implementation_id": request.implementation_id,
        "implementation_receipt_sha256": request.implementation_receipt_sha256,
        "plan_sha256": sha(canonical(request.plan.model_dump(mode="json")).encode()),
        "lineage": request.declarative_lineage.model_dump(mode="json"),
        "scope": request.plan.scope,
    }


def _events(conn, request_id, execution_id, protocol):
    events = []
    for row in conn.execute(
        "SELECT payload,payload_sha FROM agent_events WHERE request_id=? ORDER BY event_id",
        (request_id,),
    ):
        raw = row["payload"].encode()
        if sha(raw) != row["payload_sha"]:
            raise ValueError("DECLARATIVE_DISPATCH_EVENT_CHANGED")
        event = parse(raw)
        if event.get("protocol") == protocol and event.get("execution_id") == execution_id:
            events.append(event)
    return events


def _prepared(conn, request, request_sha):
    row = conn.execute(
        "SELECT * FROM executions WHERE execution_id=?", (request.execution_id,)
    ).fetchone()
    if row is None or (
        row["status"],
        row["request_sha256"],
        row["attempt_id"],
        row["task_id"],
    ) != ("PREPARED", request_sha, request.implementation_id, request.task_id):
        raise ValueError("DECLARATIVE_DISPATCH_REQUEST_NOT_PREPARED")


def historical_approval_payload(request, request_sha):
    if request.plan.scope != HISTORICAL_SCOPE:
        raise ValueError("HISTORICAL_DISPATCH_SCOPE_REQUIRED")
    return _binding(request, request_sha)


def _approval(request, binding, actor, approval):
    if request.plan.scope != HISTORICAL_SCOPE:
        if approval is not None:
            raise ValueError("HISTORICAL_APPROVAL_INVALID_FOR_SYNTHETIC_DISPATCH")
        return
    if (
        type(approval) is not dict
        or set(approval) != {"authorization_id", "actor", "binding"}
        or approval["actor"] != actor
        or canonical(approval["binding"]) != canonical(binding)
    ):
        raise ValueError("EXACT_HUMAN_HISTORICAL_APPROVAL_REQUIRED")
    TypeAdapter(Identifier).validate_python(approval["authorization_id"], strict=True)


def authorize(workspace, store, request, request_sha, *, actor, historical_approval=None):
    """Trusted operator entry. Never called by preparation, validation or dispatch."""
    journal = _journal(workspace, store, request)
    TypeAdapter(Identifier).validate_python(actor, strict=True)
    binding = _binding(request, request_sha)
    _approval(request, binding, actor, historical_approval)
    request_id = request.declarative_lineage.source_request_id
    journal.request(request_id)
    authorization = {
        "protocol": _protocol(request),
        "kind": "AUTHORIZED",
        "execution_id": request.execution_id,
        "actor": actor,
        "workspace_sha256": workspace.identity,
        "binding": binding,
    }
    if historical_approval is not None:
        authorization["historical_approval"] = historical_approval
    reference = sha(canonical(authorization).encode())
    grant = authorization | {"authorization_ref": reference}
    with store.transaction() as conn:
        _prepared(conn, request, request_sha)
        existing = _events(conn, request_id, request.execution_id, _protocol(request))
        if not existing:
            if historical_approval is not None:
                used = conn.execute(
                    """SELECT 1 FROM agent_events
                    WHERE json_extract(payload,'$.protocol')=?
                    AND json_extract(payload,'$.historical_approval.authorization_id')=?""",
                    (HISTORICAL_PROTOCOL, historical_approval["authorization_id"]),
                ).fetchone()
                if used:
                    raise ValueError("HISTORICAL_APPROVAL_ALREADY_BOUND")
            journal.event(conn, request_id, grant)
        elif existing != [grant]:
            raise ValueError("DECLARATIVE_DISPATCH_ALREADY_BOUND_OR_CONSUMED")
    return reference


def consume(conn, workspace, store, request, request_sha, reference):
    """Append consumption in the same transaction as the RUNNING transition."""
    journal = _journal(workspace, store, request)
    binding = _binding(request, request_sha)
    request_id = request.declarative_lineage.source_request_id
    _prepared(conn, request, request_sha)
    existing = _events(conn, request_id, request.execution_id, _protocol(request))
    if len(existing) != 1:
        raise ValueError("DECLARATIVE_DISPATCH_AUTHORIZATION_REQUIRED_OR_CONSUMED")
    grant = existing[0]
    _approval(request, binding, grant["actor"], grant.get("historical_approval"))
    original = {key: value for key, value in grant.items() if key != "authorization_ref"}
    if (
        grant.get("kind") != "AUTHORIZED"
        or grant.get("binding") != binding
        or grant.get("workspace_sha256") != workspace.identity
        or reference is None
        or reference != grant.get("authorization_ref")
        or reference != sha(canonical(original).encode())
    ):
        raise ValueError("DECLARATIVE_DISPATCH_AUTHORIZATION_MISMATCH")
    journal.event(
        conn,
        request_id,
        {
            "protocol": _protocol(request),
            "kind": "CONSUMED",
            "execution_id": request.execution_id,
            "authorization_ref": reference,
            "binding": binding,
        },
    )


def verify_consumption(request, request_sha, *, terminal=False):
    """Recheck the sealed request against durable authority without writing to SQLite."""
    database = Path(request.dispatch_journal)
    if not database.is_file():
        raise ValueError("DECLARATIVE_DISPATCH_JOURNAL_MISSING")
    binding = _binding(request, request_sha)
    conn = sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)
    try:
        conn.row_factory = sqlite3.Row
        conn.execute("BEGIN")
        row = conn.execute(
            "SELECT status,request_sha256 FROM executions WHERE execution_id=?",
            (request.execution_id,),
        ).fetchone()
        grant_and_use = _events(
            conn,
            request.declarative_lineage.source_request_id,
            request.execution_id,
            _protocol(request),
        )
    finally:
        conn.close()
    expected_status = "SUCCEEDED" if terminal else "RUNNING"
    if row is None or tuple(row) != (expected_status, request_sha) or len(grant_and_use) != 2:
        raise ValueError("DECLARATIVE_DISPATCH_CONSUMPTION_REQUIRED")
    grant, used = grant_and_use
    _approval(request, binding, grant["actor"], grant.get("historical_approval"))
    marker = read(database.parent.parent / "simulation.json", limit=4096)
    workspace = parse(marker)
    original = {key: value for key, value in grant.items() if key != "authorization_ref"}
    reference = sha(canonical(original).encode())
    if (
        grant.get("kind") != "AUTHORIZED"
        or used.get("kind") != "CONSUMED"
        or grant.get("binding") != binding
        or used.get("binding") != binding
        or workspace.get("mode") != "SIMULATION_ONLY"
        or workspace.get("research_scope")
        != (HISTORICAL_SCOPE if request.plan.scope == HISTORICAL_SCOPE else None)
        or grant.get("workspace_sha256") != sha(marker)
        or grant.get("authorization_ref") != reference
        or used.get("authorization_ref") != reference
    ):
        raise ValueError("DECLARATIVE_DISPATCH_CONSUMPTION_CHANGED")
    return reference
