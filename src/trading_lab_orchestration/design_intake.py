"""Supervised B4 scientific admission to DESIGN inputs; no dispatch authority.

Uses immutable Journal events in the OperationalWorkspace. Never constructs a
SimulationWorkspace, ReceiptBook, budget, provider or simulation permission.
"""

from dataclasses import dataclass
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Literal

from trading_lab_agents.designer_capabilities import HISTORICAL_MODE, DesignCapabilities
from trading_lab_agents.models import (
    INPUT_LIMIT,
    OUTPUT_LIMIT,
    CatalogRef,
    ResearchHypothesis,
    ResearchRequest,
    decode,
)
from trading_lab_agents.researcher import validate_proposal
from trading_lab_catalog.read_models import public_data
from trading_lab_catalog.verification import parse, sha

from .contracts import canonical
from .operational_workspace import OperationalWorkspace
from .real_permits import ID, SHA, Document, GenerateOncePermit, UTCText

VERSION = "TLAgents.DesignInputAdmission/1.0"
REVIEW = "DESIGN_INPUT_HUMAN_REVIEW"
HANDOFF = "DESIGN_INPUT_ADMITTED"


class DesignInputBinding(Document):
    protocol: Literal["TLAgents.DesignInputAdmission/1.0"] = VERSION
    workspace_sha: SHA
    request_id: ID
    origin_key: ID
    permit_id: ID
    permit_sha: SHA
    candidate_id: ID
    request_sha: SHA
    context_sha: SHA
    response_sha: SHA
    hypothesis_sha: SHA
    capabilities_sha: SHA


class DesignAdmissionDecision(Document):
    binding: DesignInputBinding
    actor: ID
    authorization_ref: ID
    authorization_sha: SHA
    authorized_at_utc: UTCText
    expires_at_utc: UTCText
    scope: Literal["DESIGN_INPUT_ONLY_NO_DISPATCH"] = "DESIGN_INPUT_ONLY_NO_DISPATCH"


@dataclass(frozen=True)
class DesignInput:
    """Inert input for the design domain, never a Designer execution permit."""

    binding: DesignInputBinding
    decision_ref: str
    request_bytes: bytes
    hypothesis_bytes: bytes
    context_bytes: bytes


def _current(decision):
    start = datetime.strptime(decision.authorized_at_utc, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
    end = datetime.strptime(decision.expires_at_utc, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
    if not start <= datetime.now(UTC) < end:
        raise ValueError("DESIGN_ADMISSION_NOT_CURRENT")


def _events(conn, request_id=None):
    events = []
    for row in conn.execute(
        "SELECT payload,payload_sha FROM agent_events "
        + ("WHERE request_id=? " if request_id is not None else "")
        + "ORDER BY event_id",
        (request_id,) if request_id is not None else (),
    ):
        if sha(row["payload"].encode()) != row["payload_sha"]:
            raise ValueError("DESIGN_ADMISSION_EVENT_CORRUPT")
        events.append(parse(row["payload"]))
    return events


class ResearchDesignIntake:
    """Trusted host API: human review is separate from delivery and execution.

    The embedding host is trusted, as for AgentJournal.approve. Only that host
    may call record_review after a human decision; model JSON is never authority.
    Reopen by constructing this API over the same Journal, without migration.
    """

    def __init__(self, journal):
        from .agent_store import AgentJournal

        if type(journal) is not AgentJournal or type(journal.workspace) is not OperationalWorkspace:
            raise TypeError("DESIGN_INTAKE_OPERATIONAL_JOURNAL_REQUIRED")
        self.journal = journal

    def _snapshot(
        self, conn, request_id, permit_id, candidate_id, request_bytes, context_bytes, cap
    ):
        if type(cap) is not DesignCapabilities:
            raise TypeError("EXPLICIT_DESIGN_CAPABILITIES_REQUIRED")
        if cap.payload()["mode"] == HISTORICAL_MODE:
            raise ValueError("HISTORICAL_CAPABILITIES_REQUIRE_HISTORICAL_DESIGN_ENTRY")
        request = decode(request_bytes, ResearchRequest, INPUT_LIMIT)
        if type(context_bytes) is not bytes or len(context_bytes) > INPUT_LIMIT:
            raise ValueError("DESIGN_CONTEXT_LIMIT")
        context = parse(context_bytes)
        admitted = conn.execute(
            "SELECT * FROM agent_requests WHERE request_id=?", (request_id,)
        ).fetchone()
        row = conn.execute(
            "SELECT * FROM agent_permissions WHERE reference=? AND mode='OPERATIONAL_PREPARE'",
            (permit_id,),
        ).fetchone()
        if not admitted or not row:
            raise ValueError("BIPHASIC_RESEARCH_REVIEW_ONLY")
        permit = GenerateOncePermit.decode(row["permit_json"].encode())
        if (
            sha(admitted["payload"].encode()) != admitted["admission_sha"]
            or row["request_id"] != request_id
            or row["scope"] != "RESEARCH"
            or row["permit_kind"] != "GENERATE_ONCE"
            or permit.permit_id != permit_id
            or permit.digest() != row["permit_sha"]
            or row["binding_sha"]
            != sha(canonical([self.journal.workspace.environment_id, permit.digest()]).encode())
            or permit.slot.request_id != request_id
            or permit.slot.origin_key != admitted["origin_key"]
            or request.request_id != request_id
            or request.status != "PREPARED"
        ):
            raise ValueError("DESIGN_SOURCE_IDENTITY_MISMATCH")
        for raw, ref in (
            (request_bytes, permit.scientific.research_request_ref),
            (context_bytes, permit.scientific.context_ref),
        ):
            if sha(raw) != ref.sha256 or len(raw) != ref.bytes:
                raise ValueError("DESIGN_AUTHORIZED_CONTEXT_MISMATCH")
        if context.get("request") != request.model_dump(mode="json"):
            raise ValueError("DESIGN_AUTHORIZED_CONTEXT_MISMATCH")
        reference = parse(admitted["payload"])
        if reference != {"synthetic": True} and reference != {
            "kind": "OPERATIONAL_RESEARCH_REFERENCE",
            "body_sha": permit.inference.body_ref.sha256,
            "context_sha": permit.scientific.context_ref.sha256,
        }:
            raise ValueError("DESIGN_AUTHORIZED_CONTEXT_MISMATCH")
        evidence = conn.execute(
            "SELECT response_sha,content FROM operational_scientific_evidence WHERE permit_id=?",
            (permit_id,),
        ).fetchone()
        phases = {}
        for event in conn.execute(
            "SELECT kind,payload,payload_sha FROM operational_phase_events WHERE permit_id=?",
            (permit_id,),
        ):
            if sha(event["payload"].encode()) != event["payload_sha"]:
                raise ValueError("DESIGN_SOURCE_EVENT_CORRUPT")
            phases[event["kind"]] = parse(event["payload"])
        if (
            not evidence
            or type(evidence["content"]) is not bytes
            or sha(evidence["content"]) != evidence["response_sha"]
            or len(evidence["content"]) > permit.limits.response_bytes_max
            or phases.get("GENERATE_RESULT", {}).get("response_sha") != evidence["response_sha"]
            or phases.get("SCIENCE_REVIEW")
            != {"response_sha": evidence["response_sha"], "status": "PASS", "code": "VALIDATED"}
            or "GENERATE_UNKNOWN" in phases
        ):
            raise ValueError("DESIGN_VERIFIED_SCIENTIFIC_EVIDENCE_REQUIRED")
        envelope = parse(evidence["content"])
        hypothesis_bytes = envelope["output"][0]["content"][0]["text"].encode()
        hypothesis = decode(hypothesis_bytes, ResearchHypothesis, OUTPUT_LIMIT)
        if hypothesis.status != "HYPOTHESIS_PROPOSED":
            raise ValueError("HYPOTHESIS_NOT_REVIEWABLE")
        catalogue = context["catalogue"]
        validate_proposal(
            hypothesis,
            request,
            SimpleNamespace(
                references=tuple(CatalogRef.model_validate(r) for r in catalogue["references"]),
                limitations=tuple(catalogue["limitations"]),
                warning_provenance=tuple(catalogue["warning_provenance"]),
            ),
        )
        if len([c for c in hypothesis.candidates if c.hypothesis_id == candidate_id]) != 1:
            raise ValueError("CANDIDATE_NOT_FOUND")
        if public_data(context) != context or public_data(hypothesis.model_dump(mode="json")) != (
            hypothesis.model_dump(mode="json")
        ):
            raise ValueError("PRIVATE_DESIGN_INPUT")
        binding = DesignInputBinding(
            workspace_sha=self.journal.workspace.identity,
            request_id=request_id,
            origin_key=admitted["origin_key"],
            permit_id=permit_id,
            permit_sha=permit.digest(),
            candidate_id=candidate_id,
            request_sha=sha(request_bytes),
            context_sha=sha(context_bytes),
            response_sha=evidence["response_sha"],
            hypothesis_sha=sha(hypothesis_bytes),
            capabilities_sha=cap.fingerprint,
        )
        return binding, hypothesis_bytes

    def binding(
        self, request_id, permit_id, candidate_id, request_bytes, context_bytes, capabilities
    ):
        """Read and verify the exact scientific input proposed for human review."""
        self.journal.workspace.check()
        with self.journal.store.connection() as conn:
            return self._snapshot(
                conn,
                request_id,
                permit_id,
                candidate_id,
                request_bytes,
                context_bytes,
                capabilities,
            )[0]

    def record_review(
        self, binding, *, actor, authorization_ref, authorization_sha, expires_at_utc
    ):
        """Record an explicit human admission, not approval of any executable stage."""
        if type(binding) is not DesignInputBinding:
            raise TypeError("DESIGN_INPUT_BINDING_REQUIRED")
        binding = DesignInputBinding.decode(binding.wire())
        self.journal.request(binding.request_id)
        if binding.workspace_sha != self.journal.workspace.identity:
            raise ValueError("DESIGN_ADMISSION_WORKSPACE_MISMATCH")
        decision = DesignAdmissionDecision(
            binding=binding,
            actor=actor,
            authorization_ref=authorization_ref,
            authorization_sha=authorization_sha,
            authorized_at_utc=datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
            expires_at_utc=expires_at_utc,
        )
        _current(decision)
        # Stable across retries: the operator's authorization identifies its one decision.
        ref = "design_review_" + sha(canonical([binding.workspace_sha, authorization_ref]).encode())
        with self.journal.store.transaction() as conn:
            for event in _events(conn):
                if event.get("kind") == REVIEW and event.get("decision_ref") == ref:
                    old = DesignAdmissionDecision.model_validate(event["decision"])
                    if old.model_dump(exclude={"authorized_at_utc"}) != decision.model_dump(
                        exclude={"authorized_at_utc"}
                    ):
                        raise ValueError("DESIGN_ADMISSION_DECISION_CONFLICT")
                    _current(old)
                    return ref
            self.journal.event(
                conn,
                binding.request_id,
                {"kind": REVIEW, "decision_ref": ref, "decision": decision.model_dump(mode="json")},
            )
        return ref

    def handoff(
        self,
        request_id,
        permit_id,
        candidate_id,
        request_bytes,
        context_bytes,
        capabilities,
        *,
        decision_ref=None,
    ):
        """Atomically admit once, or recover the same inert input after revalidation."""
        if decision_ref is None:
            raise ValueError("BIPHASIC_RESEARCH_REVIEW_ONLY")
        self.journal.workspace.check()
        with self.journal.store.transaction() as conn:
            binding, hypothesis = self._snapshot(
                conn,
                request_id,
                permit_id,
                candidate_id,
                request_bytes,
                context_bytes,
                capabilities,
            )
            events = _events(conn, request_id)
            reviews = [
                e
                for e in events
                if e.get("kind") == REVIEW and e.get("decision_ref") == decision_ref
            ]
            if len(reviews) != 1:
                raise ValueError("BIPHASIC_RESEARCH_REVIEW_ONLY")
            decision = DesignAdmissionDecision.model_validate(reviews[0]["decision"])
            if decision.binding != binding:
                raise ValueError("DESIGN_ADMISSION_BINDING_MISMATCH")
            _current(decision)
            payload = {
                "kind": HANDOFF,
                "stage": "DESIGN",
                "state": "INPUT_ADMITTED_NO_DISPATCH",
                "candidate_id": candidate_id,
                "decision_ref": decision_ref,
                "decision_sha": decision.digest(),
                "binding_sha": binding.digest(),
            }
            old = [
                e
                for e in events
                if e.get("kind") == HANDOFF and e.get("candidate_id") == candidate_id
            ]
            if old:
                if old != [payload]:
                    raise ValueError("DESIGN_HANDOFF_ALREADY_BOUND")
            else:
                self.journal.event(conn, request_id, payload)
        return DesignInput(binding, decision_ref, request_bytes, hypothesis, context_bytes)
