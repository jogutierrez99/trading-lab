"""Simulated pre-admission/handoffs owned by the existing Python coordinator.

No CLI, scheduler, model transport, executor or automatic publication is provided.
"""

from threading import RLock

from trading_lab_agents.context import CatalogContext, ContextLimits, SourceDocument, source_context
from trading_lab_agents.coordination_models import CoordinationDecision
from trading_lab_agents.designer import QuantStrategyDesigner, designer_operation_id
from trading_lab_agents.designer_capabilities import HISTORICAL_MODE, DesignCapabilities
from trading_lab_agents.designer_context import DesignerContext
from trading_lab_agents.designer_host import DesignReviewHost
from trading_lab_agents.designer_models import StrategySpecification, strict_json
from trading_lab_agents.designer_provider import FakeDesignerProvider
from trading_lab_agents.models import ResearchRequest, decode, identity
from trading_lab_agents.provider import FakeProvider
from trading_lab_agents.receipts import ReceiptBook
from trading_lab_agents.researcher import QuantResearcher
from trading_lab_agents.validator import QuantValidator, validator_operation_id
from trading_lab_agents.validator_context import ValidatorContext
from trading_lab_agents.validator_evidence import PreparedAudit
from trading_lab_agents.validator_models import ValidationRequest
from trading_lab_agents.validator_provider import FakeValidatorProvider
from trading_lab_catalog.read_models import public_data
from trading_lab_catalog.verification import parse, sha

from .agent_budget import BudgetQuoteOverrun, SimulationBudget
from .agent_receipts import restore
from .agent_store import AgentJournal, safe_path
from .contracts import canonical
from .processes import coordinator_lock
from .store import utc_now


def binding(payload):
    return sha(canonical(payload).encode())


class AgentCoordinator:
    """Same Store, mechanisms and frozen contracts; no second execution engine.

    The embedding host is trusted. Its journal approval API is deliberately
    separate from all untrusted request/response contracts. Approvals are local
    simulation reviews only, never historical, API or trading permits.
    """

    @staticmethod
    def design_intake(journal):
        """B4 input admission only; no coordinator or simulation budget is created."""
        from .design_intake import ResearchDesignIntake

        return ResearchDesignIntake(journal)

    @staticmethod
    def design_execution(journal, catalogue, *, limits=None):
        """Explicit fake-only B4 design stage; no SimulationBudget is constructed."""
        from .design_execution import DesignExecution

        return DesignExecution(journal, catalogue, limits=limits)

    @staticmethod
    def pre_backtest_validation(design_execution):
        """Explicit declarative admission and consultation over the original Journal."""
        from .pre_backtest_validation import PreBacktestValidation

        return PreBacktestValidation(design_execution)

    def __init__(self, workspace, catalogue, *, limits=None):
        self.journal = AgentJournal(workspace)
        self.workspace = workspace
        self.catalogue = safe_path(workspace.root, catalogue)
        if not self.catalogue.is_file():
            raise ValueError("EXISTING_SYNTHETIC_CATALOGUE_REQUIRED")
        self.budget = SimulationBudget(workspace)
        self.limits = ContextLimits.model_validate((limits or ContextLimits()).model_dump())
        self._lock = RLock()

    def fault(self, point):
        """No-op host checkpoint; tests inject interruptions, never providers."""

    def admit(self, request_bytes, documents, *, origin_key):
        request = decode(request_bytes, ResearchRequest, 65536)
        from pydantic import TypeAdapter

        from trading_lab_agents.models import ID

        TypeAdapter(ID).validate_python(origin_key, strict=True)
        if public_data(request.model_dump(mode="json")) != request.model_dump(mode="json"):
            raise ValueError("PRIVATE_REQUEST_CONTEXT")
        sources = source_context(request, documents)
        payload = {
            "request_hex": request_bytes.hex(),
            "documents": [
                {"reference_id": d.reference_id, "kind": d.kind, "content_hex": d.content.hex()}
                for d in documents
            ],
            "source_projection": sources,
            "flow": request.flow,
            "mode": "SIMULATED_ONLY",
            "limits": self.limits.model_dump(),
        }
        return self.journal.admit(request.request_id, origin_key, payload)

    def _request(self, request_id):
        payload = self.journal.request(request_id)
        if payload["limits"] != self.limits.model_dump():
            raise ValueError("FROZEN_POLICY_CHANGED")
        raw = bytes.fromhex(payload["request_hex"])
        return decode(raw, ResearchRequest, 65536), raw, payload

    def _decision(self, request_id, stage, state, code, *, references=(), authorization=None):
        stage = "AUDIT" if stage == "AUDIT_PRIMARY" else stage
        decision = (
            "RECONCILE"
            if state in {"RESERVED", "INTENT", "UNKNOWN"}
            else "BLOCK"
            if state == "BLOCKED"
            else "WAIT_FOR_OPERATOR"
        )
        value = {
            "request_id": request_id,
            "actor": "coordinator_python",
            "decision": decision,
            "stage": stage,
            "resource_state": state,
            "reason_codes": [code],
            "evidence_reference_ids": list(references),
            "authorization_reference_id": authorization,
            "next_action": "REVIEW",
            "created_at_utc": utc_now(),
            "notes": "SIMULATED_ONLY_NO_OPERATIONAL_AUTHORITY",
        }
        value["decision_id"] = "decision_" + binding(value)[:48]
        return CoordinationDecision.model_validate(value).model_dump(mode="json")

    def _local_stage(self, request_id, stage, inputs, permission, invoke, *, probe=None):
        """Persist intent around deterministic local tools; never retry uncertainty."""
        self._request(request_id)
        with self._lock, coordinator_lock(self.workspace.root / "agents.lock"):
            if not self.journal.reserve(request_id, stage, inputs, permission, binding(inputs)):
                return self.inspect(request_id, stage)
            self.fault(stage + "_AFTER_RESERVATION")
            try:
                if probe is not None:
                    probe()
                self.fault(stage + "_BEFORE_INTENT")
                self.journal.intent(
                    request_id,
                    stage,
                    canonical(
                        {"mode": "DETERMINISTIC_SIMULATION_ONLY", "input_sha": binding(inputs)}
                    ).encode(),
                )
                self.fault(stage + "_AFTER_INTENT")
                result = invoke()
                self.fault(stage + "_AFTER_RESULT")
                self.journal.finish(request_id, stage, result, {"book": None})
                self.fault(stage + "_AFTER_COMMIT")
            except Exception as exc:
                row = self.journal.operation(request_id, stage)
                if row["status"] in {"COMPLETE", "BLOCKED"}:
                    raise
                code = str(exc)
                if not code.replace("_", "").isalnum() or code.upper() != code:
                    code = "LOCAL_EVIDENCE_ERROR"
                state = (
                    "BLOCKED"
                    if isinstance(exc, BudgetQuoteOverrun)
                    else "UNKNOWN"
                    if row["status"] == "INTENT" or "UNKNOWN" in code
                    else "BLOCKED"
                )
                self.journal.finish(
                    request_id,
                    stage,
                    {
                        "status": state,
                        "error_code": code,
                        **(
                            {"budget_diagnostic": exc.diagnostic}
                            if isinstance(exc, BudgetQuoteOverrun)
                            else {}
                        ),
                    },
                    {"book": None},
                )
            return self.inspect(request_id, stage)

    def read_context(self, request_id, queries, *, expected_checkpoint=None):
        from .agent_context import capture

        self._request(request_id)
        return capture(self, queries, expected_checkpoint=expected_checkpoint)

    def audit_primary(self, request_id, permission, request, artifacts):
        from .agent_evidence import primary_audit

        return primary_audit(self, request_id, permission, request, artifacts)

    def prepared_audit(self, request_id):
        from .agent_evidence import prepared_audit

        return prepared_audit(self, request_id)

    def declarative_execution_inputs(self, request_id, execution_id):
        from .declarative_results import execution_inputs

        return execution_inputs(self, request_id, execution_id)

    def ingest_declarative_catalogue(self, request_id):
        from .declarative_results import ingest_catalogue

        return ingest_catalogue(self, request_id)

    def declarative_result(self, request_id):
        from .declarative_results import result

        return result(self, request_id)

    def verified_audit_projection(self, request_id, *, limits=None):
        """Explicit read-only verification plus private disposable bundle publication."""
        from .agent_evidence_projection import build_verified_projection

        return build_verified_projection(self, request_id, limits=limits)

    def verified_validation_inputs(self, request_id, validation_bytes, sources, *, provider=None):
        """Freeze every scientific/privacy/context gate BEFORE admission/budget reserve."""
        from trading_lab_agents.verified_audit_runner import prepare_verified
        from trading_lab_agents.verified_audit_source import HostVerifiedAuditProjection

        self._request(request_id)
        request = strict_json(validation_bytes, ValidationRequest)
        if (
            request.request_id != request_id
            or type(sources) is not tuple
            or any(
                type(s) is not HostVerifiedAuditProjection
                or s._owner.workspace.identity != self.workspace.identity
                for s in sources
            )
        ):
            raise ValueError("INVALID_VERIFIED_VALIDATION_HANDOFF")
        primary = self.journal.operation(request_id, "AUDIT_PRIMARY")
        if primary is None or primary["status"] != "COMPLETE":
            raise ValueError("DETERMINISTIC_AUDIT_REQUIRED")
        proof = parse(primary["result_json"])
        if [s.snapshot()["expected_sha256"] for s in sources] != [proof["verdict_sha256"]]:
            raise ValueError("EXECUTION_AUDIT_LINEAGE_MISMATCH")
        provider = provider or FakeValidatorProvider()
        if type(provider) is not FakeValidatorProvider:
            raise TypeError("FAKE_VALIDATOR_REQUIRED")
        agent = QuantValidator(
            ValidatorContext(self.catalogue, fixture_root=self.workspace.root, limits=self.limits),
            provider,
            self._book(request_id),
        )
        _, _, _, context = prepare_verified(agent, validation_bytes, sources)
        return {
            "validation_hex": validation_bytes.hex(),
            "sources": [s.snapshot() for s in sources],
            "frozen_context_sha256": sha(context),
            "fake_scenario": provider._scenario,
            "fake_response": provider._response.hex() if provider._response is not None else None,
        }

    def validate_verified_projection(
        self, request_id, permission, validation_bytes, sources, *, provider=None, quote=None
    ):
        from trading_lab_agents.verified_audit_models import EvidenceRevalidationError
        from trading_lab_agents.verified_audit_runner import run_verified

        provider = provider or FakeValidatorProvider()
        try:
            inputs = self.verified_validation_inputs(
                request_id, validation_bytes, sources, provider=provider
            )
        except EvidenceRevalidationError as exc:
            # Pre-admission read failure: preserve the actual journal result and
            # budget. Never reserve an operation, resend or fabricate an assessment.
            row = self.journal.operation(request_id, "AUDIT")
            request = strict_json(validation_bytes, ValidationRequest)
            if row is not None:
                saved = parse(row["input_json"])
                actual = {
                    "validation_hex": validation_bytes.hex(),
                    "sources": [s.snapshot() for s in sources],
                    "fake_scenario": provider._scenario,
                    "fake_response": provider._response.hex()
                    if provider._response is not None
                    else None,
                }
                if any(saved["inputs"].get(k) != v for k, v in actual.items()) or saved[
                    "quote"
                ] != (quote.model_dump(mode="json") if quote else None):
                    raise ValueError("OPERATION_IDENTITY_CONFLICT") from None
                with self.workspace.queue.connection() as c:
                    self.journal.permission(
                        c, permission, request_id, "AUDIT", binding(saved["inputs"])
                    )
                if row["permission"] != permission:
                    raise ValueError("OPERATION_IDENTITY_CONFLICT") from None
            previous = parse(row["result_json"]) if row and row["result_json"] else None
            result = QuantValidator._result(
                "BLOCKED",
                exc.code,
                request,
                previous.get("receipt", {}).get("admission_sha256") if previous else None,
                sources,
                diagnostic=exc.evidence_diagnostic,
            )
            result["receipt"]["request_json_sha256"] = sha(validation_bytes)
            result["receipt"]["recovery"] = {
                "operation_id": validator_operation_id(request_id),
                "prior_status": row["status"] if row else None,
                "prior_result_sha256": row["result_sha"] if row else None,
                "prior_result_preserved": True,
                "new_invocation": False,
            }
            with self.workspace.queue.transaction() as c:
                self.journal.event(
                    c,
                    request_id,
                    {
                        "stage": "AUDIT",
                        "state": "REVALIDATION_BLOCKED",
                        "error_code": exc.code,
                        "prior_result_sha256": row["result_sha"] if row else None,
                    },
                )
            return {
                "result": result,
                "persisted_operation_state": row["status"] if row else None,
                "decision": self._decision(
                    request_id, "AUDIT", row["status"] if row else None, exc.code
                ),
            }
        book = self._book(request_id)
        agent = QuantValidator(
            ValidatorContext(self.catalogue, fixture_root=self.workspace.root, limits=self.limits),
            provider,
            book,
        )
        return self._run(
            request_id,
            "AUDIT",
            inputs,
            permission,
            binding(inputs),
            provider,
            book,
            validator_operation_id(request_id),
            lambda: run_verified(
                agent,
                validation_bytes,
                sources,
                expected_context_sha256=inputs["frozen_context_sha256"],
            ),
            quote=quote,
        )

    def recheck_validation(self, request_id):
        """Revalidate the recorded source route before draft/close, without a call.

        Recognize the exact frozen V1 input shape. This is not fallback from
        PreparedAudit and never publishes an unregistered projection bundle.
        """
        from trading_lab_agents.validator_models import ValidationAssessment

        self._request(request_id)
        row = self.journal.operation(request_id, "AUDIT")
        if row is None or row["status"] != "COMPLETE":
            raise ValueError("VALIDATION_REQUIRED_BEFORE_NOTICE")
        result = parse(row["result_json"])
        inputs = parse(row["input_json"])["inputs"]
        common = {"validation_hex", "sources", "fake_scenario", "fake_response"}
        raw = bytes.fromhex(inputs["validation_hex"])
        request = strict_json(raw, ValidationRequest)
        if request.request_id != request_id or len(inputs["sources"]) != 1:
            raise ValueError("VALIDATION_SOURCE_IDENTITY_MISMATCH")
        if set(inputs) == common | {"frozen_context_sha256"}:
            saved = inputs["sources"][0]
            with self.workspace.queue.connection() as c:
                events = [
                    parse(r[0])
                    for r in c.execute(
                        "SELECT payload FROM agent_events WHERE request_id=?", (request_id,)
                    )
                ]
            markers = [e for e in events if e.get("kind") == "VERIFIED_AUDIT_BUNDLE"]
            if len(markers) != 1 or (
                markers[0]["audit_verdict_sha256"] != saved["expected_sha256"]
                or markers[0]["projection_sha256"] != saved["projection_sha256"]
            ):
                raise ValueError("REGISTERED_VERIFIED_BUNDLE_REQUIRED")
            source = self.verified_audit_projection(request_id)
            provider = FakeValidatorProvider(
                scenario=inputs["fake_scenario"],
                response=bytes.fromhex(inputs["fake_response"])
                if inputs["fake_response"] is not None
                else None,
            )
            current = self.verified_validation_inputs(request_id, raw, (source,), provider=provider)
            if (
                current != inputs
                or result["receipt"]["context_sha256"] != inputs["frozen_context_sha256"]
            ):
                raise ValueError("FROZEN_VALIDATION_CHANGED")
            mode = "VERIFIED_AUDIT_PROJECTION/1.0"
        elif set(inputs) == common:
            source = self.prepared_audit(request_id)
            if source.snapshot() != inputs["sources"][0]:
                raise ValueError("FROZEN_VALIDATION_CHANGED")
            mode = "PREPARED_AUDIT_LEGACY"
        else:
            raise ValueError("VALIDATION_SOURCE_ROUTE_UNSUPPORTED")
        assessment = strict_json(
            canonical(result["assessment"]).encode(), ValidationAssessment, 32768
        )
        if (
            result["status"] != "COMPLETE"
            or assessment.request_id != request_id
            or assessment.agent_role != "validator"
            or assessment.source_run_ids != request.source_run_ids
            or result["receipt"]["source_verdict_sha256"] != [source.snapshot()["expected_sha256"]]
            or result["receipt"]["assessment_fingerprint"]
            != identity("ValidationAssessment", assessment.model_dump(mode="json"))
        ):
            raise ValueError("VALIDATION_RESULT_IDENTITY_MISMATCH")
        return {
            "mode": mode,
            "source_sha256": source.snapshot()["expected_sha256"],
            "assessment_sha256": row["result_sha"],
        }

    def reconcile_primary(self, request_id, permission):
        from .agent_evidence import reconcile_primary

        return reconcile_primary(self, request_id, permission)

    def reconciliation_binding(self, request_id, stage, outcome):
        row = self.journal.operation(request_id, stage)
        if row is None:
            raise ValueError("NO_UNCERTAIN_OPERATION")
        return binding(
            {"operation": row["operation_key"], "input_sha": row["input_sha"], "outcome": outcome}
        )

    def reconcile_execution(self, request_id, permission):
        from .agent_evidence import verify_execution

        row = self.journal.operation(request_id, "BACKTEST")
        if row is None:
            raise ValueError("NO_UNCERTAIN_OPERATION")
        expected = self.reconciliation_binding(request_id, "BACKTEST", "VERIFY_EXISTING_EVIDENCE")
        with self._lock, coordinator_lock(self.workspace.root / "agents.lock"):
            with self.journal.store.connection() as c:
                self.journal.permission(c, permission, request_id, "RECONCILE", expected)
            result = verify_execution(self, request_id, parse(row["input_json"]))
            self.journal.reconcile(
                request_id,
                "BACKTEST",
                permission,
                expected,
                result,
                {"book": None, "resolution": "EXISTING_EVIDENCE_ONLY"},
            )
        return self.inspect(request_id, "BACKTEST")

    def abandon(self, request_id, stage, permission):
        """Explicit stopped/abandoned simulation; keep all prior evidence and identity."""
        expected = self.reconciliation_binding(request_id, stage, "ABANDON_WITHOUT_RETRY")
        with self._lock, coordinator_lock(self.workspace.root / "agents.lock"):
            self.journal.reconcile(
                request_id,
                stage,
                permission,
                expected,
                {"status": "BLOCKED", "error_code": "HOST_ABANDONED_NO_RETRY"},
                {"book": None, "resolution": "ABANDON_WITHOUT_RETRY"},
            )
        return self.inspect(request_id, stage)

    def reconcile_billing(self, request_id, permission, proofs):
        if type(proofs) is not list or len(proofs) > 3:
            raise ValueError("SYNTHETIC_BILLING_PROOF_REQUIRED")
        inputs = {"proofs": proofs}

        def settle():
            expected = self.budget.attributable(request_id)
            if {p.get("call_id") for p in proofs} != {p["call_id"] for p in expected}:
                raise ValueError("BILLING_ATTRIBUTION_MISMATCH")
            for proof in proofs:
                try:
                    self.budget.reconcile(proof["call_id"], proof["actual_cents"], proof)
                except BudgetQuoteOverrun:
                    # The true bill is settled. Finish recording other already
                    # incurred charges before reporting the global spending block.
                    continue
            self.budget.clear()
            rows = self.budget.attributable(request_id)
            return {
                "status": "COMPLETE",
                "error_code": None,
                "calls": rows,
                "billing_sha256": binding(rows),
            }

        return self._local_stage(request_id, "BILLING", inputs, permission, settle)

    def reconcile_billing_receipt(self, request_id, permission):
        """Resolve already SETTLED rows; never infer or repeat a payment/call."""
        row = self.journal.operation(request_id, "BILLING")
        if row is None:
            raise ValueError("NO_UNCERTAIN_OPERATION")
        expected = self.reconciliation_binding(request_id, "BILLING", "VERIFY_EXISTING_BILLING")
        with self._lock, coordinator_lock(self.workspace.root / "agents.lock"):
            with self.journal.store.connection() as c:
                self.journal.permission(c, permission, request_id, "RECONCILE", expected)
            rows = self.budget.attributable(request_id)
            proofs = parse(row["input_json"])["proofs"]
            if {p["call_id"] for p in proofs} != {r["call_id"] for r in rows}:
                raise ValueError("BILLING_ATTRIBUTION_MISMATCH")
            for saved in rows:
                proof = next(p for p in proofs if p["call_id"] == saved["call_id"])
                if (
                    saved["status"] != "SETTLED"
                    or saved["provenance"] != canonical(proof)
                    or saved["actual_cents"] != proof["actual_cents"]
                ):
                    raise ValueError("BILLING_NOT_SETTLED")
            self.budget.clear()
            self.journal.reconcile(
                request_id,
                "BILLING",
                permission,
                expected,
                {
                    "status": "COMPLETE",
                    "error_code": None,
                    "calls": rows,
                    "billing_sha256": binding(rows),
                },
                {"book": None},
            )
        return self.inspect(request_id, "BILLING")

    def inspect(self, request_id, stage, revision=1):
        self._request(request_id)
        row = self.journal.operation(request_id, stage, revision)
        if row is None:
            return {
                "result": None,
                "decision": self._decision(request_id, stage, None, "STAGE_PENDING"),
            }
        if row["status"] not in {"COMPLETE", "BLOCKED"}:
            return {
                "result": None,
                "decision": self._decision(
                    request_id,
                    stage,
                    row["status"],
                    "RECONCILIATION_REQUIRED",
                    references=[row["operation_key"]],
                ),
            }
        result, snapshot = parse(row["result_json"]), parse(row["receipt_json"])
        if snapshot.get("book") is not None and snapshot["book"]["result"] != result:
            raise ValueError("RECEIPT_RESULT_CONTRADICTION")
        return {
            "result": result,
            "decision": self._decision(
                request_id,
                stage,
                row["status"],
                "REVIEW_NEXT_STAGE" if row["status"] == "COMPLETE" else result["error_code"],
                references=[row["operation_key"]],
                authorization=row["permission"],
            ),
        }

    def _book(self, request_id):
        book = ReceiptBook()
        for stage in ("RESEARCH", "DESIGN", "AUDIT"):
            row = self.journal.operation(request_id, stage)
            if row and row["status"] in {"COMPLETE", "BLOCKED"}:
                snapshot = parse(row["receipt_json"])
                if snapshot.get("book") is not None:
                    if snapshot["book"]["result"] != parse(row["result_json"]):
                        raise ValueError("RECEIPT_RESULT_CONTRADICTION")
                    restore(book, snapshot["book_key"], snapshot["book"])
        return book

    def _run(
        self,
        request_id,
        stage,
        inputs,
        permission,
        expected_binding,
        provider,
        book,
        book_key,
        invoke,
        *,
        quote=None,
    ):
        # Cross-process existing OS lock and SQLite reservations; no busy retry.
        with self._lock, coordinator_lock(self.workspace.root / "agents.lock"):
            self.workspace.check()
            payload = {"inputs": inputs, "quote": quote.model_dump(mode="json") if quote else None}
            if not self.journal.reserve(request_id, stage, payload, permission, expected_binding):
                return self.inspect(request_id, stage)
            self.fault("AFTER_RESERVATION")
            call_id = None
            try:
                self.budget.check_overruns()
                if quote is not None:
                    op = self.journal.operation(request_id, stage)
                    call_id = self.budget.reserve(request_id, stage, op["operation_key"], quote)
                self.fault("BEFORE_CONTEXT")
                original = provider.respond

                def captured(context):
                    self.fault("CONTEXT_PREPARED")
                    self.journal.intent(request_id, stage, context)
                    self.fault("AFTER_INTENT")
                    try:
                        raw = original(context)
                        self.fault("AFTER_RESPONSE")
                        return raw
                    finally:
                        with self.journal.store.transaction() as c:
                            self.journal.event(
                                c,
                                request_id,
                                {"stage": stage, "observed_fake_calls": provider.calls},
                            )

                provider.respond = captured
                try:
                    result = invoke()
                finally:
                    provider.respond = original
                snapshot = {
                    "book_key": book_key,
                    "book": None,
                    "observed_fake_calls": provider.calls,
                    "call_id": call_id,
                }
                try:
                    snapshot["book"] = book.export(book_key)
                except ValueError:
                    if result["status"] == "COMPLETE":
                        raise ValueError("COMPLETE_WITHOUT_RECEIPT") from None
                self.fault("BEFORE_RESULT_COMMIT")
                self.journal.finish(request_id, stage, result, snapshot)
                self.fault("AFTER_RESULT_COMMIT")
            except Exception as exc:
                row = self.journal.operation(request_id, stage)
                if row["status"] in {"COMPLETE", "BLOCKED"}:
                    raise
                # Preserve all ambiguous boundaries; never retry the provider.
                code = (
                    str(exc)
                    if str(exc).replace("_", "").isalnum() and str(exc).upper() == str(exc)
                    else "HOST_STAGE_ERROR"
                )
                state = "UNKNOWN" if row["status"] == "INTENT" else "BLOCKED"
                self.journal.finish(
                    request_id,
                    stage,
                    {
                        "status": state,
                        "error_code": code,
                        "mode": "SIMULATED",
                        **(
                            {"budget_diagnostic": exc.diagnostic}
                            if isinstance(exc, BudgetQuoteOverrun)
                            else {}
                        ),
                    },
                    {"book": None, "observed_fake_calls": provider.calls, "call_id": call_id},
                )
            finally:
                if call_id:
                    # No actual charge is inferred from a successful/failed response.
                    self.budget.pending(call_id)
            return self.inspect(request_id, stage)

    def research(self, request_id, permission, *, scenario="valid", response=None, quote=None):
        if scenario == "historical_technical" and not self.workspace.historical_research:
            raise ValueError("HISTORICAL_RESEARCH_WORKSPACE_REQUIRED")
        request, raw, payload = self._request(request_id)
        documents = tuple(
            SourceDocument(
                reference_id=d["reference_id"],
                kind=d["kind"],
                content=bytes.fromhex(d["content_hex"]),
            )
            for d in payload["documents"]
        )
        inputs = {
            "request_sha": sha(raw),
            "scenario": scenario,
            "response_hex": response.hex() if response is not None else None,
        }
        book, provider = self._book(request_id), FakeProvider(scenario, response=response)
        agent = QuantResearcher(
            CatalogContext(self.catalogue, fixture_root=self.workspace.root, limits=self.limits),
            provider,
            book,
        )
        return self._run(
            request_id,
            "RESEARCH",
            inputs,
            permission,
            binding(payload),
            provider,
            book,
            request.request_id,
            lambda: agent.run(raw, documents=documents),
            quote=quote,
        )

    def research_openai_offline(self, request_id, permission, provider, *, quote=None):
        """5.9C-A explicit adapter route; same RESEARCH operation, no live activation."""
        from .research_openai import research_openai_offline

        return research_openai_offline(self, request_id, permission, provider, quote=quote)

    def prepare_biphasic_research(self, request_id, *, max_output_tokens, known_credentials=()):
        from .research_biphasic import prepare

        return prepare(self, request_id, max_output_tokens, known_credentials)

    def count_research_offline(self, request_id, permission, transport, *, known_credentials=()):
        from .research_biphasic import count

        return count(self, request_id, permission, transport, known_credentials)

    def generate_research_offline(
        self,
        request_id,
        permission,
        bound,
        transport,
        *,
        known_credentials=(),
    ):
        from .research_biphasic import generate

        return generate(self, request_id, permission, bound, transport, known_credentials)

    def reconcile_research_offline(
        self, request_id, invoice_bytes, invoice_sha, *, known_credentials=(), checkpoint=None
    ):
        """Explicit host action using only an independent disposable billing pair."""
        from .real_permits import SlotBinding
        from .research_budget_guard import verify_ledger

        self._request(request_id)
        with self.workspace.queue.connection() as conn:
            row = conn.execute(
                "SELECT origin_key FROM agent_requests WHERE request_id=?", (request_id,)
            ).fetchone()
            if not row:
                raise ValueError("REQUEST_MISSING_OR_CORRUPT")
            slot = SlotBinding(
                request_id=request_id,
                origin_key=row["origin_key"],
                stage="RESEARCH",
                revision=1,
                slot_key=binding(["TLAgents.coordination/1.1", request_id, "RESEARCH", 1]),
                agent_id="quant_researcher_v1",
            )
        with self.workspace.ledger.connection() as ledger:
            verify_ledger(ledger, self.workspace)
        host = self.journal.offline_admission(known_credentials=known_credentials)
        status = host.settle_fixture(slot, invoice_bytes, invoice_sha, checkpoint=checkpoint)
        receipt = (
            host.economic_receipt(slot)
            if status in ("SETTLED", "REAL_COST_BOUND_EXCEEDED")
            else None
        )
        return {"status": status, "receipt": receipt}

    def recover_research_reservation_offline(self, request_id):
        """Explicit reconciliation of an orphan ledger binding; never dispatches."""
        from .real_permits import SlotBinding

        self._request(request_id)
        with self.workspace.queue.connection() as conn:
            origin = conn.execute(
                "SELECT origin_key FROM agent_requests WHERE request_id=?", (request_id,)
            ).fetchone()[0]
        slot = SlotBinding(
            request_id=request_id,
            origin_key=origin,
            stage="RESEARCH",
            revision=1,
            slot_key=binding(["TLAgents.coordination/1.1", request_id, "RESEARCH", 1]),
            agent_id="quant_researcher_v1",
        )
        return self.journal.offline_admission().recover_reserved_binding(slot)

    def design_binding(self, request_id, candidate_id, capabilities):
        row = self.journal.operation(request_id, "RESEARCH")
        if not row or row["status"] != "COMPLETE":
            raise ValueError("RESEARCH_NOT_COMPLETE")
        if parse(row["input_json"]).get("protocol") == "TLAgents.RealResearchAdmission/1.1":
            raise ValueError("BIPHASIC_RESEARCH_REVIEW_ONLY")
        result = parse(row["result_json"])
        if result["hypothesis"]["status"] != "HYPOTHESIS_PROPOSED":
            raise ValueError("HYPOTHESIS_NOT_REVIEWABLE")
        if candidate_id not in [c["hypothesis_id"] for c in result["hypothesis"]["candidates"]]:
            raise ValueError("CANDIDATE_NOT_FOUND")
        return binding(
            {
                "research_result_sha": row["result_sha"],
                "candidate_id": candidate_id,
                "capabilities": capabilities.fingerprint,
            }
        )

    def design(self, request_id, candidate_id, permission, capabilities, proposal, *, quote=None):
        if type(capabilities) is not DesignCapabilities or type(proposal) is not bytes:
            raise TypeError("EXPLICIT_DESIGN_FIXTURE_REQUIRED")
        expected = self.design_binding(request_id, candidate_id, capabilities)
        with self.journal.store.connection() as c:
            self.journal.permission(c, permission, request_id, "DESIGN", expected)
        request, raw, _ = self._request(request_id)
        book, host = self._book(request_id), DesignReviewHost()
        receipt = book.export(request_id)
        hypothesis = bytes.fromhex(receipt["response_hex"])
        cap = capabilities.payload()
        historical = cap["mode"] == HISTORICAL_MODE
        if historical != self.workspace.historical_research:
            raise ValueError("DESIGN_DATASET_WORKSPACE_SCOPE_MISMATCH")
        if historical:
            from .historical_design import require_historical_source

            candidate = next(
                item
                for item in receipt["result"]["hypothesis"]["candidates"]
                if item["hypothesis_id"] == candidate_id
            )
            require_historical_source(request, candidate)
            if identity("DesignCapabilities", cap) != capabilities.fingerprint:
                raise ValueError("HISTORICAL_DESIGN_CAPABILITIES_CHANGED")
        review = host.review(
            raw, hypothesis, candidate_id, researcher_receipts=book, capabilities=capabilities
        )
        provider = FakeDesignerProvider(proposal)
        agent = QuantStrategyDesigner(
            DesignerContext(self.catalogue, fixture_root=self.workspace.root, limits=self.limits),
            provider,
            book,
            host,
            capabilities,
        )
        inputs = {
            "candidate_id": candidate_id,
            "review": review,
            "capabilities": capabilities.fingerprint,
            "proposal_hex": proposal.hex(),
        }
        if historical:
            inputs["historical_capabilities"] = cap
        return self._run(
            request_id,
            "DESIGN",
            inputs,
            permission,
            expected,
            provider,
            book,
            designer_operation_id(request_id, candidate_id),
            lambda: agent.run(raw, hypothesis, candidate_id, review_reference=review),
            quote=quote,
        )

    def historical_pre_backtest_admission(self, request_id):
        from .historical_design import historical_admission

        return historical_admission(self, request_id, create=True)[0]

    def specification(self, request_id):
        row = self.journal.operation(request_id, "DESIGN")
        if not row or row["status"] != "COMPLETE":
            raise ValueError("DESIGN_NOT_COMPLETE")
        result = parse(row["result_json"])
        spec = strict_json(canonical(result["specification"]).encode(), StrategySpecification)
        if spec.status != "SPECIFICATION_PREPARED" or result["receipt"]["mapping"] is None:
            raise ValueError("SPECIFICATION_NOT_PREPARED")
        if spec.manifest.fingerprint() != result["receipt"]["mapping"]["manifest_fingerprint"]:
            raise ValueError("SCIENTIFIC_FINGERPRINT_MISMATCH")
        if (
            identity("StrategySpecification", spec.model_dump(mode="json"))
            != result["receipt"]["specification_fingerprint"]
        ):
            raise ValueError("SPECIFICATION_FINGERPRINT_MISMATCH")
        return spec

    def validate(
        self, request_id, permission, validation_bytes, sources, *, provider=None, quote=None
    ):
        spec = self.specification(request_id)
        request = strict_json(validation_bytes, ValidationRequest)
        if (
            request.request_id != request_id
            or type(sources) is not tuple
            or any(type(s) is not PreparedAudit for s in sources)
        ):
            raise ValueError("INVALID_VALIDATION_HANDOFF")
        # Source audit must actually bind the prepared design; similarity is insufficient.
        manifest_sha = sha(spec.manifest.snapshot().encode())
        for source in sources:
            saved, verdict = source.snapshot(), source.verdict()
            if (
                not saved["manifest_identity_verified"]
                or verdict.observations.get("hypothesis_manifest_sha256") != manifest_sha
            ):
                raise ValueError("AUDIT_NOT_BOUND_TO_DESIGNED_MANIFEST")
        backtest = self.journal.operation(request_id, "BACKTEST")
        if not backtest or backtest["status"] != "COMPLETE":
            raise ValueError("PREPARED_EXECUTION_EVIDENCE_REQUIRED")
        primary = self.journal.operation(request_id, "AUDIT_PRIMARY")
        if primary is None or primary["status"] != "COMPLETE":
            raise ValueError("DETERMINISTIC_AUDIT_REQUIRED")
        proof = parse(primary["result_json"])
        self.prepared_audit(request_id)  # recheck unchanged deterministic source, no new audit
        if [proof["verdict_sha256"]] != [s.snapshot()["expected_sha256"] for s in sources]:
            raise ValueError("EXECUTION_AUDIT_LINEAGE_MISMATCH")
        inputs = {
            "validation_hex": validation_bytes.hex(),
            "sources": [s.snapshot() for s in sources],
        }
        provider = provider or FakeValidatorProvider()
        if type(provider) is not FakeValidatorProvider:
            raise TypeError("FAKE_VALIDATOR_REQUIRED")
        # Provider script/version is part of admission, not a mutable retry option.
        inputs["fake_scenario"] = provider._scenario
        inputs["fake_response"] = (
            provider._response.hex() if provider._response is not None else None
        )
        book = self._book(request_id)
        agent = QuantValidator(
            ValidatorContext(self.catalogue, fixture_root=self.workspace.root, limits=self.limits),
            provider,
            book,
        )
        return self._run(
            request_id,
            "AUDIT",
            inputs,
            permission,
            binding(inputs),
            provider,
            book,
            validator_operation_id(request_id),
            lambda: agent.run(validation_bytes, sources=sources),
            quote=quote,
        )

    def accept_execution(self, request_id, permission, evidence):
        """Admit existing sealed synthetic evidence; never prepare/run an executor."""
        from .agent_evidence import reference, verify_execution

        evidence = reference(evidence).model_dump(mode="json")
        return self._local_stage(
            request_id,
            "BACKTEST",
            evidence,
            permission,
            lambda: verify_execution(self, request_id, evidence),
            probe=lambda: verify_execution(self, request_id, evidence),
        )

    def close(self, request_id):
        self._request(request_id)
        with self.workspace.queue.connection() as conn:
            real = conn.execute(
                "SELECT 1 FROM agent_operations WHERE request_id=? AND input_json LIKE ?",
                (request_id, '%"protocol":"TLAgents.RealResearchAdmission/1.1"%'),
            ).fetchone()
        if real:
            from .research_budget_guard import verify_ledger

            with self.workspace.ledger.connection() as conn:
                verify_ledger(conn, self.workspace)
                if (
                    conn.execute(
                        """SELECT 1 FROM api_calls WHERE admission_quote IS NOT NULL
                    AND (status!='SETTLED' OR actual_cents>reserved_cents)"""
                    ).fetchone()
                    or conn.execute("SELECT 1 FROM admission_incidents").fetchone()
                ):
                    raise ValueError("REAL_RESEARCH_FINANCIAL_INCIDENT")
            raise ValueError("BIPHASIC_RESEARCH_REVIEW_ONLY")
        self.budget.clear()
        research = self.journal.operation(request_id, "RESEARCH")
        audit = self.journal.operation(request_id, "AUDIT")
        notice = self.journal.operation(request_id, "NOTICE")
        no_hypothesis = (
            research
            and research["status"] == "COMPLETE"
            and parse(research["result_json"])["hypothesis"]["status"] == "NO_HYPOTHESIS"
        )
        finished = (
            audit and audit["status"] == "COMPLETE" and notice and notice["status"] == "COMPLETE"
        )
        if finished:
            from .agent_effects import checked_draft

            checked_draft(self, request_id)
            self.recheck_validation(request_id)
        calls = self.budget.attributable(request_id)
        billing = self.journal.operation(request_id, "BILLING")
        if calls and (
            billing is None
            or billing["status"] != "COMPLETE"
            or parse(billing["result_json"])["billing_sha256"] != binding(calls)
        ):
            raise ValueError("EXPEDIENT_NOT_CLOSABLE_BILLING")
        with self.journal.store.transaction() as c:
            if c.execute(
                """SELECT 1 FROM agent_operations WHERE request_id=?
                AND status IN ('RESERVED','INTENT','UNKNOWN')""",
                (request_id,),
            ).fetchone() or not (no_hypothesis or finished):
                raise ValueError("EXPEDIENT_NOT_CLOSABLE")
            old = c.execute(
                "SELECT payload FROM agent_events WHERE request_id=? ORDER BY event_id",
                (request_id,),
            ).fetchall()
            for row in old:
                event = parse(row["payload"])
                if (
                    event.get("contract_kind") == "CoordinationDecision"
                    and event["decision"] == "CLOSE"
                ):
                    return event
            value = self._decision(request_id, "CLOSED", "CLOSED", "REVIEWED_SIMULATION_CLOSED")
            value["decision"] = "CLOSE"
            value["next_action"] = "NONE"
            value["decision_id"] = "decision_" + binding(value)[:48]
            self.journal.event(c, request_id, value)
        return value
