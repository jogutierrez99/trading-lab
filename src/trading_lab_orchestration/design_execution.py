"""MVP-02B: durable, explicitly authorized fake design over admitted B4 input.

No migrations, economic permissions, budget, real providers or downstream dispatch.
Only immutable events in the original Journal are written. The host is trusted.
"""

from datetime import UTC, datetime
from typing import Annotated, Literal

from pydantic import Field

from trading_lab_agents.context import ContextLimits
from trading_lab_agents.designer import (
    SYSTEM_INSTRUCTIONS,
    QuantStrategyDesigner,
    designer_operation_id,
)
from trading_lab_agents.designer_capabilities import DesignCapabilities
from trading_lab_agents.designer_context import DesignerContext
from trading_lab_agents.designer_host import DesignReviewHost
from trading_lab_agents.designer_models import DESIGNER_VERSION, StrategySpecification, strict_json
from trading_lab_agents.designer_provider import FakeDesignerProvider
from trading_lab_agents.models import (
    INPUT_LIMIT,
    OUTPUT_LIMIT,
    ResearchHypothesis,
    ResearchRequest,
    decode,
    identity,
)
from trading_lab_agents.receipts import ReceiptBook
from trading_lab_catalog.verification import parse, sha

from .agent_store import AgentJournal, safe_path
from .contracts import canonical
from .design_intake import DesignInput, DesignInputBinding, ResearchDesignIntake, _events
from .operational_workspace import OperationalWorkspace
from .real_permits import ID, SHA, Document, UTCText

VERSION = "TLAgents.FakeDesignExecution/1.0"
PREFIX = "DESIGN_EXECUTION_"


class DesignExecutionBinding(Document):
    protocol: Literal["TLAgents.FakeDesignExecution/1.0"] = VERSION
    stage: Literal["DESIGN"] = "DESIGN"
    workspace_sha: SHA
    request_id: ID
    candidate_id: ID
    input_binding_sha: SHA
    admission_decision_ref: ID
    source_context_sha: SHA
    designer_catalogue_sha: SHA
    designer_checkpoint: SHA
    capabilities_sha: SHA
    provider_version: Literal["TLAgents.fake_designer/1.0"] = "TLAgents.fake_designer/1.0"
    provider_fixture_sha: SHA
    instructions_version: Literal["TLAgents.designer/1.0"] = DESIGNER_VERSION
    instructions_sha: SHA
    max_invocations: Annotated[int, Field(ge=1, le=1)] = 1
    max_context_bytes: Annotated[int, Field(ge=1024, le=INPUT_LIMIT)]
    max_response_bytes: Annotated[int, Field(ge=65536, le=65536)] = 65536


class DesignExecutionAuthorization(Document):
    binding: DesignExecutionBinding
    actor: ID
    authorization_ref: ID
    authorization_sha: SHA
    authorized_at_utc: UTCText
    expires_at_utc: UTCText
    scope: Literal["FAKE_DESIGN_ONLY_NO_ECONOMIC_AUTHORITY"] = (
        "FAKE_DESIGN_ONLY_NO_ECONOMIC_AUTHORITY"
    )


def _current(authorization):
    issued = datetime.strptime(authorization.authorized_at_utc, "%Y-%m-%dT%H:%M:%SZ").replace(
        tzinfo=UTC
    )
    end = datetime.strptime(authorization.expires_at_utc, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
    if not issued <= datetime.now(UTC) < end:
        raise ValueError("DESIGN_EXECUTION_AUTHORIZATION_NOT_CURRENT")


def _provider_sha(provider):
    if type(provider) is not FakeDesignerProvider:
        raise TypeError("EXACT_FAKE_DESIGNER_REQUIRED")
    # Revalidate the bounded fixture, not its mutable call counter.
    FakeDesignerProvider(provider._response, scenario=provider._scenario)
    if provider.version != "TLAgents.fake_designer/1.0":
        raise ValueError("DESIGN_PROVIDER_VERSION_CHANGED")
    return sha(
        canonical(
            {
                "version": provider.version,
                "scenario": provider._scenario,
                "response_hex": provider._response.hex()
                if provider._response is not None
                else None,
            }
        ).encode()
    )


def _execution_id(binding):
    # Context changes or another authorization cannot open a second attempt for this input.
    return sha(canonical([VERSION, binding.workspace_sha, binding.input_binding_sha]).encode())


class DesignExecution:
    """Trusted manual host entry. Only synthetic OperationalWorkspaces are admitted."""

    def __init__(self, journal, catalogue, *, limits=None):
        if type(journal) is not AgentJournal or type(journal.workspace) is not OperationalWorkspace:
            raise TypeError("DESIGN_EXECUTION_OPERATIONAL_JOURNAL_REQUIRED")
        if not journal.workspace.synthetic_test_only:
            raise ValueError("SYNTHETIC_DESIGN_EXECUTION_ONLY")
        self.journal = journal
        self.intake = ResearchDesignIntake(journal)
        self.catalogue = safe_path(journal.workspace.authorized_root, catalogue)
        self.limits = ContextLimits.model_validate((limits or ContextLimits()).model_dump())

    def fault(self, point):
        """No-op host checkpoint for bounded interruption tests."""

    def _verified(self, entry, capabilities):
        if type(entry) is not DesignInput or type(capabilities) is not DesignCapabilities:
            raise TypeError("EXPLICIT_ADMITTED_DESIGN_INPUT_REQUIRED")
        if identity("DesignCapabilities", capabilities.payload()) != capabilities.fingerprint:
            raise ValueError("DESIGN_CAPABILITIES_CHANGED")
        verified = self.intake.handoff(
            entry.binding.request_id,
            entry.binding.permit_id,
            entry.binding.candidate_id,
            entry.request_bytes,
            entry.context_bytes,
            capabilities,
            decision_ref=entry.decision_ref,
        )
        if verified != entry:
            raise ValueError("DESIGN_INPUT_CHANGED")
        return verified

    def _context(self):
        return DesignerContext(
            self.catalogue, fixture_root=self.journal.workspace.authorized_root, limits=self.limits
        )

    def _prepare(self, entry, capabilities, provider):
        self._verified(entry, capabilities)
        request = decode(entry.request_bytes, ResearchRequest, INPUT_LIMIT)
        capture = self._context().capture(request)
        original = parse(entry.context_bytes)["catalogue"]
        if capture["checkpoint"] != original["checkpoint"]:
            raise ValueError("HANDOFF_CHECKPOINT_CHANGED")
        binding = DesignExecutionBinding(
            workspace_sha=self.journal.workspace.identity,
            request_id=entry.binding.request_id,
            candidate_id=entry.binding.candidate_id,
            input_binding_sha=entry.binding.digest(),
            admission_decision_ref=entry.decision_ref,
            source_context_sha=sha(entry.context_bytes),
            designer_catalogue_sha=sha(canonical(capture).encode()),
            designer_checkpoint=capture["checkpoint"],
            capabilities_sha=capabilities.fingerprint,
            provider_fixture_sha=_provider_sha(provider),
            instructions_sha=sha(SYSTEM_INSTRUCTIONS.encode()),
            max_context_bytes=self.limits.max_bytes,
        )
        return binding, capture

    def prepare(self, entry, capabilities, provider):
        """Freeze the exact independent design authority proposed to the operator."""
        return self._prepare(entry, capabilities, provider)[0]

    def _event(self, conn, request_id, kind, **payload):
        value = {"protocol": VERSION, "kind": PREFIX + kind, **payload}
        if len(canonical(value).encode()) > 2 * 1024 * 1024:
            raise ValueError("DESIGN_EXECUTION_EVENT_LIMIT")
        self.journal.event(conn, request_id, value)

    def _authorization(self, conn, reference, binding):
        rows = [
            e
            for e in _events(conn)
            if e.get("protocol") == VERSION
            and e.get("kind") == PREFIX + "AUTHORIZED"
            and e.get("reference") == reference
        ]
        if len(rows) != 1:
            raise ValueError("DESIGN_EXECUTION_AUTHORIZATION_REQUIRED")
        authorization = DesignExecutionAuthorization.model_validate(rows[0]["authorization"])
        if authorization.binding != binding:
            raise ValueError("DESIGN_EXECUTION_AUTHORIZATION_MISMATCH")
        _current(authorization)
        return authorization

    def authorize(self, binding, *, actor, authorization_ref, authorization_sha, expires_at_utc):
        """Trusted host records a human decision; never called from a model response."""
        if type(binding) is not DesignExecutionBinding:
            raise TypeError("DESIGN_EXECUTION_BINDING_REQUIRED")
        binding = DesignExecutionBinding.decode(binding.wire())
        self.journal.request(binding.request_id)
        if binding.workspace_sha != self.journal.workspace.identity:
            raise ValueError("DESIGN_EXECUTION_WORKSPACE_MISMATCH")
        authorization = DesignExecutionAuthorization(
            binding=binding,
            actor=actor,
            authorization_ref=authorization_ref,
            authorization_sha=authorization_sha,
            authorized_at_utc=datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
            expires_at_utc=expires_at_utc,
        )
        _current(authorization)
        reference = "design_execution_review_" + sha(
            canonical([binding.workspace_sha, authorization_ref]).encode()
        )
        with self.journal.store.transaction() as conn:
            prior = [
                e
                for e in _events(conn)
                if e.get("protocol") == VERSION
                and e.get("kind") == PREFIX + "AUTHORIZED"
                and e.get("reference") == reference
            ]
            if prior:
                old = self._authorization(conn, reference, binding)
                if old.model_dump(exclude={"authorized_at_utc"}) != authorization.model_dump(
                    exclude={"authorized_at_utc"}
                ):
                    raise ValueError("DESIGN_EXECUTION_AUTHORIZATION_CONFLICT")
                return reference
            self._event(
                conn,
                binding.request_id,
                "AUTHORIZED",
                reference=reference,
                authorization=authorization.model_dump(mode="json"),
            )
        return reference

    def _records(self, conn, execution_id):
        rows = [
            e
            for e in _events(conn)
            if e.get("protocol") == VERSION and e.get("execution_id") == execution_id
        ]
        result = {}
        for event in rows:
            kind = event["kind"][len(PREFIX) :]
            if kind in result:
                raise ValueError("DESIGN_EXECUTION_DUPLICATE_EVENT")
            result[kind] = event
        return result

    @staticmethod
    def _outcome(execution_id, result):
        spec = result.get("specification")
        specification_sha = manifest_sha = None
        state = result["status"]
        if spec is not None:
            parsed = strict_json(canonical(spec).encode(), StrategySpecification)
            specification_sha = sha(canonical(spec).encode())
            if parsed.manifest is not None:
                manifest_sha = sha(parsed.manifest.snapshot().encode())
            if state == "COMPLETE":
                state = "NEEDS_REVIEW"
                if parsed.status == "SPECIFICATION_PREPARED":
                    receipt = result["receipt"]
                    mapping = receipt.get("mapping")
                    if (
                        not mapping
                        or mapping["manifest_fingerprint"] != parsed.manifest.fingerprint()
                        or receipt["specification_fingerprint"]
                        != identity("StrategySpecification", parsed.model_dump(mode="json"))
                    ):
                        raise ValueError("DESIGN_PREPARED_MAPPING_INVALID")
                    state = "SPECIFICATION_PREPARED"
        if state not in {"SPECIFICATION_PREPARED", "NEEDS_REVIEW", "BLOCKED", "UNKNOWN"}:
            raise ValueError("DESIGN_EXECUTION_RESULT_INVALID")
        return dict(
            execution_id=execution_id,
            state=state,
            result=result,
            specification_sha=specification_sha,
            manifest_sha=manifest_sha,
        )

    def _read(self, execution_id, records):
        if "ATTEMPT" not in records:
            raise ValueError("DESIGN_EXECUTION_NOT_FOUND")
        if "RESULT" in records:
            stored = records["RESULT"]
            if stored["book"]["result"] != stored["result"]:
                raise ValueError("DESIGN_EXECUTION_RECEIPT_CONTRADICTION")
            outcome = self._outcome(execution_id, stored["result"])
            if outcome != stored["outcome"]:
                raise ValueError("DESIGN_EXECUTION_RESULT_CORRUPT")
            return outcome
        return dict(
            execution_id=execution_id,
            state="UNKNOWN",
            result=None,
            specification_sha=None,
            manifest_sha=None,
            last_durable_state="INTENT" if "INTENT" in records else "ATTEMPT",
            reconciliation_required=True,
        )

    def inspect(self, execution_id, *, admission_connection=None):
        """Read historical evidence only. This grants no permission to dispatch."""
        self.journal.workspace.check()
        if admission_connection is not None:
            records = self._records(admission_connection, execution_id)
            outcome = self._read(execution_id, records)
            return outcome, self._admission_context(execution_id, records, outcome)
        with self.journal.store.connection() as conn:
            return self._read(execution_id, self._records(conn, execution_id))

    def _admission_context(self, execution_id, records, outcome):
        attempt = records["ATTEMPT"]
        binding = DesignExecutionBinding.model_validate(attempt["binding"])
        source = DesignInputBinding.model_validate(attempt["source_binding"])
        capabilities = attempt["capabilities"]
        if (
            _execution_id(binding) != execution_id
            or binding.digest() != attempt["binding_sha"]
            or binding.workspace_sha != self.journal.workspace.identity
            or source.digest() != binding.input_binding_sha
            or (source.workspace_sha, source.request_id, source.candidate_id)
            != (binding.workspace_sha, binding.request_id, binding.candidate_id)
            or source.capabilities_sha != binding.capabilities_sha
            or identity("DesignCapabilities", capabilities) != binding.capabilities_sha
            or sha(bytes.fromhex(attempt["request_hex"])) != source.request_sha
            or sha(bytes.fromhex(attempt["hypothesis_hex"])) != source.hypothesis_sha
            or sha(bytes.fromhex(attempt["scientific_context_hex"])) != source.context_sha
            or source.context_sha != binding.source_context_sha
        ):
            raise ValueError("PRE_BACKTEST_DESIGN_BINDING_INVALID")
        if outcome["state"] == "SPECIFICATION_PREPARED":
            intent, saved = records["INTENT"], records["RESULT"]
            packet = parse(bytes.fromhex(intent["context_hex"]))
            review = packet["host_review"]
            spec = outcome["result"]["specification"]
            receipt = outcome["result"]["receipt"]
            if (
                "UNKNOWN" in records
                or saved["observed_fake_calls"] != 1
                or sha(bytes.fromhex(intent["context_hex"])) != intent["context_sha"]
                or saved["book"]["context_hex"] != intent["context_hex"]
                or receipt["context_sha256"] != intent["context_sha"]
                or sha(bytes.fromhex(saved["book"]["response_hex"])) != receipt["response_sha256"]
                or (receipt["request_id"], receipt["candidate_id"])
                != (binding.request_id, binding.candidate_id)
                or packet["capabilities"] != capabilities
                or sha(canonical(packet["catalogue"]).encode()) != binding.designer_catalogue_sha
                or packet["catalogue"]["checkpoint"] != binding.designer_checkpoint
                or review["execution_id"] != execution_id
                or review["authorization_ref"] != attempt["authorization_ref"]
                or review["source_binding_sha"] != binding.input_binding_sha
                or review["capability_fingerprint"] != binding.capabilities_sha
                or review["scientific_response_sha"] != source.response_sha
                or review["request_sha256"] != source.request_sha
                or review["hypothesis_sha256"] != source.hypothesis_sha
                or (review["request_id"], review["candidate_id"])
                != (binding.request_id, binding.candidate_id)
                or (spec["request_id"], spec["research_hypothesis_id"])
                != (binding.request_id, binding.candidate_id)
            ):
                raise ValueError("PRE_BACKTEST_DESIGN_PROVENANCE_INVALID")
        return binding, capabilities

    def execute(self, entry, authorization_ref, capabilities, provider):
        binding, capture = self._prepare(entry, capabilities, provider)
        execution_id = _execution_id(binding)
        with self.journal.store.transaction() as conn:
            self._authorization(conn, authorization_ref, binding)
            records = self._records(conn, execution_id)
            if records:
                attempt = records.get("ATTEMPT", {})
                if (
                    attempt.get("binding_sha") != binding.digest()
                    or attempt.get("authorization_ref") != authorization_ref
                ):
                    raise ValueError("DESIGN_EXECUTION_ALREADY_BOUND")
                return self._read(execution_id, records)
            self._event(
                conn,
                binding.request_id,
                "ATTEMPT",
                execution_id=execution_id,
                authorization_ref=authorization_ref,
                binding_sha=binding.digest(),
                binding=binding.model_dump(mode="json"),
                source_binding=entry.binding.model_dump(),
                request_hex=entry.request_bytes.hex(),
                hypothesis_hex=entry.hypothesis_bytes.hex(),
                scientific_context_hex=entry.context_bytes.hex(),
                designer_catalogue_hex=canonical(capture).encode().hex(),
                capabilities=capabilities.payload(),
            )
        try:
            self.fault("AFTER_ATTEMPT")
            if provider.calls != 0:
                raise ValueError("UNUSED_FAKE_DESIGNER_REQUIRED")
            invocation = _DesignInvocation(
                self, entry, authorization_ref, capabilities, binding, execution_id
            )
            host, book = DesignReviewHost(), ReceiptBook()
            review = host.review_admitted(invocation, capabilities=capabilities)
            agent = QuantStrategyDesigner(self._context(), provider, book, host, capabilities)
            original = provider.respond

            def captured(packet):
                self._verified(entry, capabilities)
                if _provider_sha(provider) != binding.provider_fixture_sha:
                    raise ValueError("DESIGN_PROVIDER_FIXTURE_CHANGED")
                value = parse(packet)
                if (
                    len(packet) > binding.max_context_bytes
                    or sha(canonical(value["catalogue"]).encode()) != binding.designer_catalogue_sha
                    or value["host_review"]["execution_id"] != execution_id
                    or value["capabilities"] != capabilities.payload()
                    or value["instructions"] != SYSTEM_INSTRUCTIONS
                ):
                    raise ValueError("DESIGN_EXECUTION_CONTEXT_CHANGED")
                with self.journal.store.transaction() as conn:
                    self._authorization(conn, authorization_ref, binding)
                    records = self._records(conn, execution_id)
                    if "ATTEMPT" not in records or set(records) != {"ATTEMPT"}:
                        raise ValueError("DESIGN_EXECUTION_DISPATCH_CLOSED")
                    self._event(
                        conn,
                        binding.request_id,
                        "INTENT",
                        execution_id=execution_id,
                        context_hex=packet.hex(),
                        context_sha=sha(packet),
                    )
                self.fault("AFTER_INTENT")
                raw = original(packet)
                self.fault("AFTER_RESPONSE")
                return raw

            provider.respond = captured
            try:
                result = agent.run(
                    entry.request_bytes,
                    entry.hypothesis_bytes,
                    entry.binding.candidate_id,
                    review_reference=review,
                )
            finally:
                provider.respond = original
            outcome = self._outcome(execution_id, result)
            snapshot = book.export(designer_operation_id(binding.request_id, binding.candidate_id))
            self.fault("BEFORE_RESULT_COMMIT")
            with self.journal.store.transaction() as conn:
                records = self._records(conn, execution_id)
                if "RESULT" in records or "UNKNOWN" in records:
                    raise ValueError("DESIGN_EXECUTION_RESULT_ALREADY_CLOSED")
                if outcome["state"] == "SPECIFICATION_PREPARED" and (
                    "INTENT" not in records or provider.calls != 1
                ):
                    raise ValueError("DESIGN_EXECUTION_INVOCATION_EVIDENCE_REQUIRED")
                self._event(
                    conn,
                    binding.request_id,
                    "RESULT",
                    execution_id=execution_id,
                    result=result,
                    outcome=outcome,
                    book=snapshot,
                    observed_fake_calls=provider.calls,
                )
            self.fault("AFTER_RESULT_COMMIT")
            return self.inspect(execution_id)
        except BaseException:
            with self.journal.store.transaction() as conn:
                records = self._records(conn, execution_id)
                if "RESULT" not in records and "UNKNOWN" not in records:
                    self._event(
                        conn,
                        binding.request_id,
                        "UNKNOWN",
                        execution_id=execution_id,
                        reason="INTERRUPTED_NO_AUTOMATIC_REDISPATCH",
                    )
            raise


class _DesignInvocation:
    """Host-owned witness, resolved only after a durable authorized attempt exists."""

    def __init__(self, owner, entry, authorization_ref, capabilities, binding, execution_id):
        self.owner, self.entry, self.authorization_ref = owner, entry, authorization_ref
        self.capabilities, self.binding, self.execution_id = capabilities, binding, execution_id

    def review_payload(self, capabilities):
        owner, entry, binding = self.owner, self.entry, self.binding
        if type(owner) is not DesignExecution or capabilities is not self.capabilities:
            raise ValueError("DESIGN_EXECUTION_WITNESS_INVALID")
        owner._verified(entry, capabilities)
        if (
            binding.input_binding_sha != entry.binding.digest()
            or binding.capabilities_sha != capabilities.fingerprint
            or _execution_id(binding) != self.execution_id
        ):
            raise ValueError("DESIGN_EXECUTION_WITNESS_INVALID")
        with owner.journal.store.connection() as conn:
            owner._authorization(conn, self.authorization_ref, binding)
            records = owner._records(conn, self.execution_id)
            if (
                set(records) != {"ATTEMPT"}
                or records["ATTEMPT"]["binding_sha"] != binding.digest()
                or records["ATTEMPT"]["authorization_ref"] != self.authorization_ref
            ):
                raise ValueError("DESIGN_EXECUTION_DISPATCH_CLOSED")
        request = decode(entry.request_bytes, ResearchRequest, INPUT_LIMIT)
        hypothesis = decode(entry.hypothesis_bytes, ResearchHypothesis, OUTPUT_LIMIT)
        candidate = next(
            c for c in hypothesis.candidates if c.hypothesis_id == binding.candidate_id
        )
        catalogue = parse(entry.context_bytes)["catalogue"]
        return {
            "mode": "ADMITTED_B4_FAKE_DESIGN_REVIEW_ONLY",
            "request_sha256": sha(entry.request_bytes),
            "hypothesis_sha256": sha(entry.hypothesis_bytes),
            "request_id": request.request_id,
            "candidate_id": binding.candidate_id,
            "candidate_fingerprint": identity(
                "HypothesisDraft",
                {"request_id": request.request_id, "candidate": candidate.model_dump(mode="json")},
            ),
            "capability_fingerprint": capabilities.fingerprint,
            "research_checkpoint": catalogue["checkpoint"],
            "warning_provenance": catalogue["warning_provenance"],
            "limitations": list(candidate.limitations),
            "references": [r.model_dump(mode="json") for r in candidate.catalog_refs],
            "reuse": None,
            "authorizes": "FAKE_DESIGN_ONLY_NO_IMPLEMENTATION_OR_EXECUTION",
            "execution_id": self.execution_id,
            "authorization_ref": self.authorization_ref,
            "source_binding_sha": entry.binding.digest(),
            "scientific_response_sha": entry.binding.response_sha,
        }
