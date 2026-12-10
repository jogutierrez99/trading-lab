"""Typed offline phase operations on AgentJournal. No transport or credential resolver."""

from datetime import UTC, datetime, timedelta

from pydantic import SecretStr

from trading_lab_agents.openai_researcher import response_schema
from trading_lab_agents.researcher import SYSTEM_INSTRUCTIONS
from trading_lab_catalog.verification import parse, sha

from .admission_copy import VERSION
from .agent_budget import SimulationBudget
from .contracts import canonical
from .offline_billing import FixtureBaseline, FixtureInvoice, attribute_fixture
from .processes import coordinator_lock
from .real_permits import (
    CountOnlyPermit,
    CountProof,
    EvidenceRef,
    GenerateOncePermit,
    RealCostBound,
    RecordRef,
    SlotBinding,
    check_selected_segment,
    timestamp,
)
from .research_budget_guard import PREFIX, copy_binding, reserve_offline, verify_ledger
from .store import utc_now

POLICY = "TLAgents.RealResearchAdmission/1.1"


def check(ok, code):
    if not ok:
        raise ValueError(code)


def now():
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


class OfflineAdmission:
    """Trusted host interface attached to the existing journal on an explicit copy."""

    def __init__(self, journal, *, known_credentials=()):
        from .agent_store import SimulationWorkspace

        if type(journal.workspace) is not SimulationWorkspace:
            raise ValueError("EXPLICIT_SIMULATION_WORKSPACE_REQUIRED")
        self.journal = journal
        self.workspace = journal.workspace
        self.workspace.check()
        with journal.store.connection() as c:
            check(
                [r[0] for r in c.execute("SELECT version FROM agent_extension")] == [VERSION],
                "MIGRATED_COPY_REQUIRED",
            )
        check(
            all(type(k) is SecretStr and k.get_secret_value() for k in known_credentials),
            "INVALID_PRIVATE_VALUE_CONFIGURATION",
        )
        self.secrets = tuple(known_credentials)

    def private(self, value):
        if isinstance(value, dict):
            for k, v in value.items():
                self.private(k)
                self.private(v)
        elif isinstance(value, list):
            for item in value:
                self.private(item)
        elif isinstance(value, str):
            check(
                all(k.get_secret_value() not in value for k in self.secrets),
                "PRIVATE_ADMISSION_VALUE",
            )

    def event(self, c, slot, kind, data, *, permit=None, parent=None):
        self.private(slot.model_dump(mode="json"))
        self.private(permit)
        self.private(data)
        payload = canonical(data)
        check(len(payload.encode()) <= 1048576, "EVENT_TOO_LARGE")
        check(
            c.execute(
                "SELECT count(*) FROM agent_events WHERE slot_key=?", (slot.slot_key,)
            ).fetchone()[0]
            < 64,
            "EVENT_LIMIT",
        )
        key = sha(canonical([slot.slot_key, kind, data]).encode())
        return c.execute(
            """INSERT INTO agent_events(request_id,payload,payload_sha,created,
          protocol,slot_key,phase,event_kind,event_key,permission_ref,parent_event_id)
          VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
            (
                slot.request_id,
                payload,
                sha(payload.encode()),
                utc_now(),
                POLICY,
                slot.slot_key,
                "GENERATE" if kind.startswith(("GENERATE", "LEDGER", "BILLING")) else "COUNT",
                kind,
                key,
                permit,
                parent,
            ),
        ).lastrowid

    def freeze(self, slot, records):
        """Host-supplied offline evidence bytes, addressed by immutable record IDs."""
        slot = SlotBinding.decode(slot.wire())
        check(type(records) is dict and 0 < len(records) <= 128, "RECORD_LIMIT")
        data = {}
        for key, raw in records.items():
            check(type(raw) is bytes and 0 < len(raw) <= 131072, "RECORD_LIMIT")
            value = parse(raw.decode("utf-8"))
            self.private(value)
            # The input of a frozen Responses/count body is itself a JSON context.
            if isinstance(value, dict) and "model" in value and isinstance(value.get("input"), str):
                self.private(parse(value["input"]))
            self.private(raw.decode())
            data[key] = raw.decode()
        with self.journal.store.transaction() as c:
            row = c.execute(
                "SELECT origin_key FROM agent_requests WHERE request_id=?", (slot.request_id,)
            ).fetchone()
            check(row and row[0] == slot.origin_key, "WRONG_ORIGIN")
            check(
                not c.execute(
                    "SELECT 1 FROM agent_operations WHERE request_id=? AND stage='RESEARCH'",
                    (slot.request_id,),
                ).fetchone(),
                "SLOT_ALREADY_RESERVED",
            )
            return self.event(c, slot, "RESEARCH_INPUTS_FROZEN", data)

    def read_event(self, c, slot, kind):
        row = c.execute(
            "SELECT * FROM agent_events WHERE slot_key=? AND event_kind=?", (slot.slot_key, kind)
        ).fetchone()
        check(
            row
            and row["request_id"] == slot.request_id
            and row["protocol"] == POLICY
            and sha(row["payload"].encode()) == row["payload_sha"],
            "PHASE_MISSING_OR_CORRUPT",
        )
        value = parse(row["payload"])
        self.private(value)
        return row, value

    def resolve(self, records, ref):
        raw = records.get(ref.record_id)
        check(type(raw) is str and sha(raw.encode()) == ref.sha256, "EVIDENCE_MISMATCH")
        if isinstance(ref, RecordRef):
            check(len(raw.encode()) == ref.bytes, "EVIDENCE_LENGTH")
        if isinstance(ref, EvidenceRef):
            check(ref.valid_from_utc <= now() < ref.expires_at_utc, "EVIDENCE_EXPIRED")
        value = parse(raw)
        self.private(value)
        return value

    def common(self, c, p):
        existing = c.execute(
            "SELECT payload,payload_sha FROM agent_events WHERE request_id=?",
            (p.slot.request_id,),
        ).fetchall()
        check(
            all(
                sha(r["payload"].encode()) == r["payload_sha"]
                and parse(r["payload"]).get("decision") != "CLOSE"
                for r in existing
            ),
            "EXPEDIENT_CLOSED_OR_CORRUPT",
        )
        freeze, records = self.read_event(c, p.slot, "RESEARCH_INPUTS_FROZEN")
        check(
            p.validity.issued_at_utc <= p.operator_approval.authorized_at_utc <= now()
            and timestamp(now()) + timedelta(seconds=90) <= timestamp(p.validity.expires_at_utc),
            "PERMIT_EXPIRED",
        )
        for field in type(p.scientific).model_fields:
            ref = getattr(p.scientific, field)
            if isinstance(ref, RecordRef):
                self.resolve(records, ref)
        body = self.resolve(records, p.inference.body_ref)
        count = self.resolve(records, p.inference.count_request_ref)
        admitted = self.journal.request(p.slot.request_id)
        request = self.resolve(records, p.scientific.research_request_ref)
        context = self.resolve(records, p.scientific.context_ref)
        sources = self.resolve(records, p.scientific.source_set_ref)
        catalogue = self.resolve(records, p.scientific.catalogue_capture_ref)
        check(
            p.scientific.research_request_ref.sha256 == sha(bytes.fromhex(admitted["request_hex"]))
            and set(context)
            == {
                "request",
                "documents",
                "catalogue",
                "instructions",
                "namespace",
                "mode",
                "tools",
                "agent_id",
                "instructions_version",
            }
            and context["namespace"] == "TLAgents"
            and all(page.get("next_cursor") is None for page in catalogue["responses"])
            and self.resolve(records, p.scientific.checkpoint_ref) == catalogue["checkpoint"]
            and context["agent_id"] == p.slot.agent_id
            and context["tools"] == []
            and context["instructions_version"] == "TLAgents.researcher/1.0"
            and context["mode"] == "SIMULATED"
            and context["request"] == request
            and context["documents"] == sources == admitted["source_projection"]
            and context["catalogue"] == catalogue
            and context["instructions"] == body["instructions"] == SYSTEM_INSTRUCTIONS
            and body["text"]
            == {
                "format": {
                    "type": "json_schema",
                    "name": "research_hypothesis",
                    "strict": True,
                    "schema": response_schema(),
                }
            },
            "SCIENTIFIC_BINDING_MISMATCH",
        )
        projected = {"model", "instructions", "input", "text", "reasoning", "tools"}
        check(
            set(body)
            == projected
            | {"max_output_tokens", "store", "stream", "service_tier", "truncation", "background"}
            and canonical(count) == canonical({k: body[k] for k in projected})
            and body["model"] == p.inference.model_id
            and type(body["max_output_tokens"]) is int
            and 128 <= body["max_output_tokens"] <= 1200
            and body["reasoning"] == {"effort": "none"}
            and body["tools"] == []
            and all(body[k] is False for k in ("store", "stream", "background"))
            and body["truncation"] == "disabled"
            and body["service_tier"] == "default"
            and body["instructions"] == self.resolve(records, p.scientific.instructions_ref)
            and body["input"] == records[p.scientific.context_ref.record_id]
            and body["text"]["format"]["strict"] is True
            and body["text"]["format"]["type"] == "json_schema"
            and canonical(body["text"]["format"]["schema"])
            == canonical(self.resolve(records, p.scientific.schema_ref)),
            "COUNT_PROJECTION_MISMATCH",
        )
        s = p.service
        for profile_id, version, digest, expected_profile in (
            (
                p.inference.model_profile_id,
                p.inference.model_profile_version,
                p.inference.model_profile_sha256,
                {"snapshot": body["model"], "tier": "default", "reasoning": "none"},
            ),
            (
                p.inference.parser_profile_id,
                p.inference.parser_profile_version,
                p.inference.parser_profile_sha256,
                {"adapter": "TLAgents.openai-researcher/1.1", "contract": "ResearchHypothesis/1.0"},
            ),
        ):
            raw_profile = records.get(profile_id)
            check(
                raw_profile
                and sha(raw_profile.encode()) == digest
                and parse(raw_profile)
                == {"mode": "OFFLINE_ONLY", "version": version, **expected_profile},
                "UNACCREDITED_PROFILE",
            )
        service = records.get(s.service_attestation_ref)
        check(
            service
            and sha(service.encode()) == s.service_attestation_sha256
            and parse(service)
            == {
                "mode": "OFFLINE_ONLY",
                **s.model_dump(exclude={"service_attestation_sha256", "service_attestation_ref"}),
            },
            "SERVICE_NOT_ATTESTED",
        )
        consent = self.resolve(records, p.consent.consent_evidence_ref)
        check(
            consent
            == {
                "mode": "OFFLINE_ONLY",
                "purpose": p.consent.purpose,
                "body_sha": p.consent.transmitted_records[0].sha256,
                "service_sha": s.digest(),
            },
            "CONSENT_MISMATCH",
        )
        if isinstance(p, GenerateOncePermit):
            _, additional = self.read_event(c, p.slot, "ECONOMIC_RECORDS")
            check(records.keys().isdisjoint(additional), "RECORD_ID_CONFLICT")
            records = records | additional
        return freeze, records, body

    def economic_records(self, slot, records):
        """Append host fixture evidence after the original count has been validated."""
        check(type(records) is dict and 0 < len(records) <= 32, "RECORD_LIMIT")
        additional = {}
        for key, raw in records.items():
            check(type(raw) is bytes and 0 < len(raw) <= 65536, "RECORD_LIMIT")
            self.private(raw.decode())
            self.private(parse(raw.decode()))
            additional[key] = raw.decode()
        with self.journal.store.transaction() as c:
            parent, _ = self.read_event(c, slot, "COUNT_VALID")
            _, frozen = self.read_event(c, slot, "RESEARCH_INPUTS_FROZEN")
            check(frozen.keys().isdisjoint(additional), "RECORD_ID_CONFLICT")
            return self.event(c, slot, "ECONOMIC_RECORDS", additional, parent=parent["event_id"])

    def approve(self, p, *, actor, bound=None):
        """Explicit host action. Documents alone cannot insert a permission or intent."""
        check(type(p) in (CountOnlyPermit, GenerateOncePermit), "TYPED_PERMIT_REQUIRED")
        p = type(p).decode(p.wire())
        check(actor == p.operator_approval.actor_id, "WRONG_APPROVING_ACTOR")
        with self.journal.store.transaction() as c:
            freeze, records, body = self.common(c, p)
            parent = None
            if type(p) is CountOnlyPermit:
                check(bound is None, "COUNT_HAS_NO_RESERVATION")
                zero = self.resolve(records, p.zero_cost_evidence)
                check(
                    zero
                    == {
                        "mode": "OFFLINE_ONLY",
                        "total_cents": 0,
                        "endpoint": p.endpoint.path,
                        "service_sha": p.service.digest(),
                        "snapshot": body["model"],
                    }
                    and type(zero["total_cents"]) is int,
                    "ZERO_COST_NOT_ATTESTED",
                )
            else:
                proof = self.generate_chain(c, p)
                check(type(bound) is RealCostBound, "EXACT_BOUND_REQUIRED")
                bound = RealCostBound.decode(bound.wire())
                self.check_economics(p, proof, bound, records, body)
                self.permit_in_budget_window(p, bound, proof)
                parent = p.count_parent.count_permit_ref
                freeze, _ = self.read_event(c, p.slot, "COUNT_VALID")
            approval = p.operator_approval
            authorization = {
                "mode": "OFFLINE_ONLY",
                "actor": actor,
                "action": approval.action_id,
                "record": approval.authorization_record_ref,
                "approved_sha": approval.approved_permit_sha256,
            }
            check(
                sha(canonical(authorization).encode()) == approval.authorization_record_sha256,
                "APPROVAL_RECORD_MISMATCH",
            )
            c.execute(
                """INSERT INTO agent_permissions(reference,request_id,scope,
                    binding_sha,actor,mode,created,
              permit_kind,permit_json,permit_sha,parent_permission_ref)
              VALUES(?,?,'RESEARCH',?,?,'OPENAI_REAL_ONCE',?,?,?,?,?)""",
                (
                    p.permit_id,
                    p.slot.request_id,
                    approval.approved_permit_sha256,
                    actor,
                    utc_now(),
                    p.consent.purpose,
                    p.wire().decode(),
                    p.digest(),
                    parent,
                ),
            )
            self.private(p.model_dump())
            return self.event(
                c,
                p.slot,
                "COUNT_AUTHORIZED" if parent is None else "GENERATE_AUTHORIZED",
                authorization,
                permit=p.permit_id,
                parent=freeze["event_id"],
            )

    def permit(self, c, ref, cls, *, request_id=None, historical=False):
        row = c.execute("SELECT * FROM agent_permissions WHERE reference=?", (ref,)).fetchone()
        check(row and row["mode"] == "OPENAI_REAL_ONCE", "HOST_PERMISSION_REQUIRED")
        p = cls.decode(row["permit_json"].encode())
        check(
            row["permit_sha"] == p.digest()
            and p.permit_id == ref
            and row["actor"] == p.operator_approval.actor_id
            and row["request_id"] == p.slot.request_id,
            "CORRUPT_PERMISSION",
        )
        check(request_id is None or request_id == p.slot.request_id, "WRONG_PERMIT_REQUEST")
        self.private(p.model_dump())
        if historical:
            return p
        _, records, _ = self.common(c, p)
        if type(p) is CountOnlyPermit:
            self.resolve(records, p.zero_cost_evidence)
        return p

    def count_intent(self, ref, *, fixture_dispatch=False):
        with self.journal.store.transaction() as c:
            p = self.permit(c, ref, CountOnlyPermit)
            auth, _ = self.read_event(c, p.slot, "COUNT_AUTHORIZED")
            _, records, _ = self.common(c, p)
            self.resolve(records, p.zero_cost_evidence)
            frozen, _ = self.read_event(c, p.slot, "RESEARCH_INPUTS_FROZEN")
            payload = canonical(
                {
                    "protocol": POLICY,
                    "freeze_sha": frozen["payload_sha"],
                    "body": p.inference.body_ref.sha256,
                }
            )
            c.execute(
                """INSERT INTO agent_operations(operation_key,request_id,stage,revision,input_sha,
                input_json,permission,status,created)
                    VALUES(?,?,'RESEARCH',1,?,?,?,'RESERVED',?)""",
                (
                    p.slot.slot_key,
                    p.slot.request_id,
                    sha(payload.encode()),
                    payload,
                    ref,
                    utc_now(),
                ),
            )
            return self.event(
                c,
                p.slot,
                "COUNT_INTENT",
                {
                    "permit_sha": p.digest(),
                    "count_request_sha": p.inference.count_request_ref.sha256,
                    "fixture_dispatch": fixture_dispatch,
                },
                permit=ref,
                parent=auth["event_id"],
            )

    def count_uncertain(self, slot):
        with self.journal.store.transaction() as c:
            intent, _ = self.read_event(c, slot, "COUNT_INTENT")
            return self.event(
                c,
                slot,
                "COUNT_UNCERTAIN",
                {"state": "UNCERTAIN"},
                permit=intent["permission_ref"],
                parent=intent["event_id"],
            )

    def count_valid(self, ref, proof, raw):
        proof = CountProof.decode(proof.wire())
        check(type(raw) is bytes and len(raw) <= 65536, "COUNT_RESPONSE_LIMIT")
        self.private(raw.decode())
        value = parse(raw.decode())
        self.private(value)
        with self.journal.store.transaction() as c:
            p = self.permit(c, ref, CountOnlyPermit)
            intent, _ = self.read_event(c, p.slot, "COUNT_INTENT")
            check(
                type(value) is dict
                and set(value) == {"object", "input_tokens"}
                and type(value["input_tokens"]) is int
                and value == {"object": "response.input_tokens", "input_tokens": proof.input_tokens}
                and intent["permission_ref"] == ref
                and proof.slot_key == p.slot.slot_key
                and proof.count_intent_event_id == intent["event_id"]
                and proof.validated_by_host_record_ref == intent["event_key"]
                and proof.count_intent_sha256 == intent["payload_sha"]
                and proof.count_permit_ref == ref
                and proof.count_permit_sha256 == p.digest()
                and proof.zero_cost_evidence_sha == p.zero_cost_evidence.sha256
                and proof.requested_snapshot == p.inference.model_snapshot
                and proof.service_binding_sha == p.service.digest()
                and proof.generation_body_ref == p.inference.body_ref
                and proof.count_request_ref == p.inference.count_request_ref
                and proof.generation_body_sha256 == p.inference.body_ref.sha256
                and proof.count_request_sha256 == p.inference.count_request_ref.sha256
                and proof.safe_response_ref.bytes == len(raw)
                and proof.safe_response_ref.sha256 == proof.safe_response_sha256 == sha(raw)
                and datetime.fromisoformat(intent["created"]).replace(microsecond=0)
                <= datetime.fromisoformat(proof.received_at_utc)
                and p.operator_approval.authorized_at_utc
                <= proof.received_at_utc
                <= now()
                < proof.proof_expires_utc
                <= p.validity.expires_at_utc
                and timestamp(proof.proof_expires_utc) - timestamp(proof.received_at_utc)
                <= timedelta(minutes=15),
                "COUNT_PROOF_MISMATCH",
            )
            return self.event(
                c,
                p.slot,
                "COUNT_VALID",
                {"proof": proof.model_dump(), "response": raw.decode()},
                permit=ref,
                parent=intent["event_id"],
            )

    def generate_chain(self, c, p):
        cp = self.permit(c, p.count_parent.count_permit_ref, CountOnlyPermit)
        event, data = self.read_event(c, p.slot, "COUNT_VALID")
        proof = CountProof.model_validate(data["proof"])
        parent = p.count_parent
        check(
            all(
                getattr(cp, k) == getattr(p, k)
                for k in ("slot", "service", "scientific", "inference")
            )
            and cp.digest() == parent.count_permit_sha256
            and event["permission_ref"] == cp.permit_id
            and parent.count_intent_event_id
            == event["parent_event_id"]
            == proof.count_intent_event_id
            and parent.count_result_event_id == event["event_id"]
            and parent.count_proof_ref == event["event_key"]
            and proof.digest() == parent.count_proof_sha256
            and proof.input_tokens == parent.input_tokens
            and p.validity.expires_at_utc <= proof.proof_expires_utc
            and proof.received_at_utc <= p.operator_approval.authorized_at_utc,
            "COUNT_PARENT_MISMATCH",
        )
        return proof

    def check_economics(self, p, proof, bound, records, body):
        self.private(bound.model_dump(mode="json"))
        for k, v in bound.economic_evidence.items():
            check(
                v == getattr(p.economic, k) and v.evidence_kind == k, "ECONOMIC_EVIDENCE_MISMATCH"
            )
            evidence = self.resolve(records, v)
            if k == "tariff_profile_ref":
                evidence = dict(evidence)
                profile = evidence.pop("segments", None)
                check_selected_segment(profile, bound)
            if k == "billing_baseline_ref":
                evidence = dict(evidence)
                baseline = FixtureBaseline.model_validate(evidence.pop("billing_baseline", None))
                check(
                    baseline.scope.workspace_binding == copy_binding(self.workspace)
                    and baseline.scope.organization_id == p.service.organization_id
                    and baseline.scope.project_id == p.service.project_id
                    and baseline.scope.service_account_id == p.service.service_account_id
                    and baseline.scope.model_snapshot == p.inference.model_snapshot,
                    "BILLING_BASELINE_SCOPE_MISMATCH",
                )
            check(
                evidence
                == {
                    "mode": "OFFLINE_ONLY",
                    "kind": k,
                    "math_inputs_sha256": bound.calculation["math_inputs_sha256"],
                    "workspace": self.workspace.identity,
                },
                "OFFLINE_EVIDENCE_REQUIRED",
            )
        check(
            bound.digest() == p.economic.exact_costbound_sha256
            and p.economic.exact_costbound_ref == bound.digest()
            and bound.body_sha256 == p.inference.body_ref.sha256
            and bound.service_binding_sha256 == p.service.digest()
            and bound.count_proof_sha256 == proof.digest()
            and bound.inputs["N_in"] == proof.input_tokens
            and bound.inputs["N_out"] == body["max_output_tokens"] == p.limits.max_output_tokens
            and bound.calculation["R_cents"]
            == p.economic.required_reserved_cents
            <= min(
                p.economic.operator_execution_max_cents,
                p.economic.operator_request_max_cents,
            ),
            "BOUND_CONFLICT",
        )

    def reserve(self, ref, bound, *, checkpoint=None):
        bound = RealCostBound.decode(bound.wire())
        with coordinator_lock(self.workspace.root / "agents.lock"):
            with self.journal.store.transaction() as c:
                p = self.permit(c, ref, GenerateOncePermit)
                proof = self.generate_chain(c, p)
                _, records, body = self.common(c, p)
                self.check_economics(p, proof, bound, records, body)
                auth, _ = self.read_event(c, p.slot, "GENERATE_AUTHORIZED")
                plan = self.event(
                    c,
                    p.slot,
                    "GENERATE_RESERVATION_PLAN",
                    {"bound": bound.digest()},
                    permit=ref,
                    parent=auth["event_id"],
                )
            with self.workspace.ledger.transaction() as ledger:
                verify_ledger(ledger, self.workspace)
                # Check the immutable evidence again after obtaining the write lock.
                self.permit_in_budget_window(p, bound, proof)
                SimulationBudget(self.workspace)._raise_overruns(ledger)
                call_id = reserve_offline(ledger, p, bound)
            if checkpoint is not None:
                checkpoint("GENERATE_AFTER_LEDGER_RESERVATION")
            with self.journal.store.transaction() as c:
                self.event(
                    c,
                    p.slot,
                    "LEDGER_BOUND",
                    {"call_id": call_id, "bound": bound.digest()},
                    permit=ref,
                    parent=plan,
                )
            # Only the uninterrupted reservation path can commit the generation intent.
            self._record_generate_intent(ref)
            return call_id

    @staticmethod
    def permit_in_budget_window(p, bound, proof):
        deadline = timestamp(now()) + timedelta(seconds=90)
        if deadline > min(
            timestamp(v)
            for v in (
                p.validity.expires_at_utc,
                proof.proof_expires_utc,
                p.consent.consent_evidence_ref.expires_at_utc,
                *(ref.expires_at_utc for ref in bound.economic_evidence.values()),
            )
        ):
            raise ValueError("BUDGET_EVIDENCE_EXPIRED")

    def _record_generate_intent(self, ref):
        with self.journal.store.transaction() as c:
            p = self.permit(c, ref, GenerateOncePermit)
            proof = self.generate_chain(c, p)
            event, data = self.read_event(c, p.slot, "LEDGER_BOUND")
            with self.workspace.ledger.connection() as ledger:
                verify_ledger(ledger, self.workspace)
                row = ledger.execute(
                    "SELECT * FROM api_calls WHERE call_id=?", (data["call_id"],)
                ).fetchone()
                check(
                    not ledger.execute(
                        """SELECT 1 FROM api_calls WHERE call_id!=? AND
                    (status IN ('UNKNOWN','RESERVED') OR (admission_quote IS NOT NULL
                    AND status='SETTLED' AND actual_cents>reserved_cents))""",
                        (data["call_id"],),
                    ).fetchone(),
                    "OUTSTANDING_BUDGET_INCIDENT",
                )
                SimulationBudget(self.workspace)._raise_overruns(ledger)
                check(
                    row
                    and row["purpose"]
                    == PREFIX + sha(p.slot.origin_key.encode()) + ":" + p.slot.slot_key
                    and row["status"] == "RESERVED"
                    and row["reserved_cents"] == p.economic.required_reserved_cents,
                    "RESERVATION_NOT_VERIFIED",
                )
                quote = parse(row["admission_quote"])
                bound = RealCostBound.model_validate(quote["bound"])
                self.permit_in_budget_window(p, bound, proof)
                check(
                    quote["permit_sha"] == p.digest()
                    and bound.digest() == data["bound"] == p.economic.exact_costbound_sha256,
                    "RESERVATION_NOT_VERIFIED",
                )
                _, records, _ = self.common(c, p)
                for evidence in bound.economic_evidence.values():
                    self.resolve(records, evidence)
            context = records[p.scientific.context_ref.record_id].encode()
            intent = self.event(
                c, p.slot, "GENERATE_INTENT", data, permit=ref, parent=event["event_id"]
            )
            changed = c.execute(
                """UPDATE agent_operations SET status='INTENT',context_hex=?,context_sha=?
                WHERE operation_key=? AND status='RESERVED' AND permission=?""",
                (context.hex(), sha(context), p.slot.slot_key, p.count_parent.count_permit_ref),
            ).rowcount
            check(changed == 1, "ALREADY_STARTED")
            return intent

    def recover_reserved_binding(self, slot):
        """Link the one proven orphan reservation without creating an intent/send."""
        slot = SlotBinding.decode(slot.wire())
        with coordinator_lock(self.workspace.root / "agents.lock"):
            with self.journal.store.transaction() as journal:
                plan, data = self.read_event(journal, slot, "GENERATE_RESERVATION_PLAN")
                p = self.permit(
                    journal,
                    plan["permission_ref"],
                    GenerateOncePermit,
                    request_id=slot.request_id,
                    historical=True,
                )
                if journal.execute(
                    "SELECT 1 FROM agent_events WHERE slot_key=? AND event_kind='LEDGER_BOUND'",
                    (slot.slot_key,),
                ).fetchone():
                    _, linked = self.read_event(journal, slot, "LEDGER_BOUND")
                    return {
                        "status": "RESERVATION_LINKED_NO_DISPATCH",
                        "call_id": linked["call_id"],
                    }
                check(
                    not journal.execute(
                        "SELECT 1 FROM agent_events WHERE slot_key=? "
                        "AND event_kind='GENERATE_INTENT'",
                        (slot.slot_key,),
                    ).fetchone(),
                    "DISPATCH_STATE_CONFLICT",
                )
                purpose = PREFIX + sha(slot.origin_key.encode()) + ":" + slot.slot_key
                with self.workspace.ledger.connection() as ledger:
                    verify_ledger(ledger, self.workspace)
                    rows = ledger.execute(
                        "SELECT * FROM api_calls WHERE purpose=? AND admission_quote IS NOT NULL",
                        (purpose,),
                    ).fetchall()
                    check(len(rows) == 1, "UNRESOLVED_RESERVATION")
                    row = rows[0]
                    quote = parse(row["admission_quote"])
                    bound = RealCostBound.model_validate(quote["bound"])
                    check(
                        row["status"] == "RESERVED"
                        and row["actual_cents"] is None
                        and row["reserved_cents"] == p.economic.required_reserved_cents
                        and quote["permit_sha"] == p.digest()
                        and bound.digest() == data["bound"] == p.economic.exact_costbound_sha256,
                        "RESERVATION_IDENTITY_CONFLICT",
                    )
                self.event(
                    journal,
                    slot,
                    "LEDGER_BOUND",
                    {"call_id": row["call_id"], "bound": bound.digest()},
                    permit=p.permit_id,
                    parent=plan["event_id"],
                )
                return {"status": "RESERVATION_LINKED_NO_DISPATCH", "call_id": row["call_id"]}

    def mark_financial_unknown(self, slot):
        with self.journal.store.connection() as c:
            _, data = self.read_event(c, slot, "GENERATE_INTENT")
        with self.workspace.ledger.transaction() as c:
            verify_ledger(c, self.workspace)
            updated = c.execute(
                """UPDATE api_calls SET status='UNKNOWN' WHERE call_id=?
                AND admission_quote IS NOT NULL AND status='RESERVED'""",
                (data["call_id"],),
            )
            if updated.rowcount != 1:
                row = c.execute(
                    """SELECT status,actual_cents FROM api_calls
                    WHERE call_id=? AND admission_quote IS NOT NULL""",
                    (data["call_id"],),
                ).fetchone()
                check(row and tuple(row) == ("UNKNOWN", None), "UNKNOWN_REQUIRED")

    def record_generation_result(self, slot, ref, result, receipt):
        self.private(result)
        self.private(receipt)
        result_json, receipt_json = canonical(result), canonical(receipt)
        result_sha, receipt_sha = sha(result_json.encode()), sha(receipt_json.encode())
        with self.journal.store.transaction() as conn:
            intent, data = self.read_event(conn, slot, "GENERATE_INTENT")
            check(intent["permission_ref"] == ref, "GENERATE_PERMIT_MISMATCH")
            with self.workspace.ledger.connection() as ledger:
                verify_ledger(ledger, self.workspace)
                charge = ledger.execute(
                    "SELECT status,actual_cents FROM api_calls WHERE call_id=?",
                    (data["call_id"],),
                ).fetchone()
                check(charge and tuple(charge) == ("UNKNOWN", None), "UNKNOWN_REQUIRED")
            self.event(
                conn,
                slot,
                "GENERATE_RESULT",
                {
                    "status": result["status"],
                    "result_sha": result_sha,
                    "receipt_sha": receipt_sha,
                    "call_id": data["call_id"],
                },
                permit=ref,
                parent=intent["event_id"],
            )
            updated = conn.execute(
                """UPDATE agent_operations SET status=?,result_json=?,result_sha=?,
                receipt_json=?,receipt_sha=? WHERE operation_key=? AND status='INTENT'""",
                (
                    result["status"],
                    result_json,
                    result_sha,
                    receipt_json,
                    receipt_sha,
                    slot.slot_key,
                ),
            )
            check(updated.rowcount == 1, "GENERATION_ALREADY_FINALIZED")

    def settle_fixture(self, slot, invoice_bytes, invoice_sha, *, checkpoint=None):
        """Settle a uniquely attributable offline pair; the journal receipt follows commit."""
        check(
            type(invoice_bytes) is bytes
            and 0 < len(invoice_bytes) <= 65536
            and sha(invoice_bytes) == invoice_sha,
            "BILLING_SOURCE_MISMATCH",
        )
        self.private(invoice_bytes.decode())
        self.private(parse(invoice_bytes.decode()))
        invoice = FixtureInvoice.decode(invoice_bytes)
        slot = SlotBinding.decode(slot.wire())
        with coordinator_lock(self.workspace.root / "agents.lock"):
            with self.journal.store.connection() as journal:
                intent, intent_data = self.read_event(journal, slot, "GENERATE_INTENT")
                p = self.permit(
                    journal,
                    intent["permission_ref"],
                    GenerateOncePermit,
                    request_id=slot.request_id,
                    historical=True,
                )
                counted, count_data = self.read_event(journal, slot, "COUNT_VALID")
                check(
                    counted["permission_ref"] == p.count_parent.count_permit_ref,
                    "BILLING_COUNT_MISMATCH",
                )
                count_proof = CountProof.model_validate(count_data["proof"])
                _, economic = self.read_event(journal, slot, "ECONOMIC_RECORDS")
                ref = p.economic.billing_baseline_ref
                raw_baseline = economic.get(ref.record_id)
                check(
                    type(raw_baseline) is str and sha(raw_baseline.encode()) == ref.sha256,
                    "BILLING_BASELINE_MISMATCH",
                )
                wrapper = parse(raw_baseline)
                check(
                    type(wrapper) is dict
                    and wrapper.get("mode") == "OFFLINE_ONLY"
                    and wrapper.get("kind") == "billing_baseline_ref"
                    and wrapper.get("workspace") == self.workspace.identity,
                    "BILLING_BASELINE_MISMATCH",
                )
                baseline = FixtureBaseline.model_validate(wrapper["billing_baseline"])
                operation = self.journal.operation(slot.request_id, "RESEARCH")
                receipt_usage = None
                if operation["result_json"] is not None:
                    result = parse(operation["result_json"])
                    receipt_usage = (
                        result.get("receipt", {})
                        .get("provider_metadata", {})
                        .get("observation", {})
                        .get("usage")
                    )
            with self.workspace.ledger.transaction() as ledger:
                verify_ledger(ledger, self.workspace)
                row = ledger.execute(
                    "SELECT * FROM api_calls WHERE call_id=?", (intent_data["call_id"],)
                ).fetchone()
                check(
                    row and row["admission_quote"] and row["status"] in ("UNKNOWN", "SETTLED"),
                    "UNKNOWN_REQUIRED",
                )
                quote = parse(row["admission_quote"])
                bound = RealCostBound.model_validate(quote["bound"])
                expected_purpose = PREFIX + sha(slot.origin_key.encode()) + ":" + slot.slot_key
                check(
                    invoice.call_id == row["call_id"]
                    and row["purpose"] == expected_purpose
                    and quote["permit_sha"] == p.digest()
                    and bound.digest() == p.economic.exact_costbound_sha256 == invoice.bound_sha
                    and invoice.permit_sha == p.digest()
                    and invoice.count_proof_sha == count_proof.digest()
                    and invoice.baseline_sha == ref.sha256
                    and invoice.scope == baseline.scope
                    and invoice.scope.workspace_binding == copy_binding(self.workspace)
                    and invoice.scope.project_id == p.service.project_id
                    and invoice.scope.service_account_id == p.service.service_account_id
                    and invoice.scope.model_snapshot == p.inference.model_snapshot
                    and baseline.snapshot.captured_at_utc <= row["created_at_utc"][:19] + "Z"
                    and row["created_at_utc"][:19] + "Z" <= invoice.posterior.captured_at_utc,
                    "BILLING_BINDING_MISMATCH",
                )
                try:
                    cents, delta, usd = attribute_fixture(invoice, baseline, bound, receipt_usage)
                except ValueError:
                    # The prior charge remains UNKNOWN with its reservation intact.
                    return "WAITING_BILLING"
                proof = canonical(
                    {
                        "kind": "OFFLINE_BILLING_EVIDENCE",
                        "contract": invoice.contract,
                        "call_id": row["call_id"],
                        "actual_cents": cents,
                        "source_sha": invoice_sha,
                        "original_hex": invoice_bytes.hex(),
                        "baseline_sha": ref.sha256,
                        "bound_sha": bound.digest(),
                        "count_proof_sha": count_proof.digest(),
                        "permit_sha": p.digest(),
                        "billed_usd": usd,
                        "usage_delta": delta,
                    }
                )
                if row["status"] == "SETTLED":
                    if row["provenance"] != proof:
                        ledger.execute(
                            """INSERT OR IGNORE INTO admission_incidents
                            (call_id,evidence_sha,kind,proof,created_at_utc) VALUES
                            (?,?,'LATE_BILLING_ADJUSTMENT',?,?)""",
                            (row["call_id"], invoice_sha, proof, utc_now()),
                        )
                        return "BILLING_ADJUSTMENT_INCIDENT"
                else:
                    ledger.execute(
                        """UPDATE api_calls SET status='SETTLED',actual_cents=?,provenance=?
                        WHERE call_id=?""",
                        (cents, proof, row["call_id"]),
                    )
            if checkpoint is not None:
                checkpoint("BILLING_AFTER_LEDGER_COMMIT")
            self.economic_receipt(slot)
            return "REAL_COST_BOUND_EXCEEDED" if cents > row["reserved_cents"] else "SETTLED"

    def economic_receipt(self, slot):
        """Recover a missing journal receipt solely from the immutable SETTLED row."""
        slot = SlotBinding.decode(slot.wire())
        with self.journal.store.transaction() as journal:
            intent, data = self.read_event(journal, slot, "GENERATE_INTENT")
            with self.workspace.ledger.connection() as ledger:
                verify_ledger(ledger, self.workspace)
                row = ledger.execute(
                    "SELECT * FROM api_calls WHERE call_id=?", (data["call_id"],)
                ).fetchone()
                check(row and row["status"] == "SETTLED", "WAITING_BILLING")
                proof = parse(row["provenance"])
                original = bytes.fromhex(proof["original_hex"])
                self.private(original.decode())
                self.private(parse(original.decode()))
                check(
                    proof["kind"] == "OFFLINE_BILLING_EVIDENCE"
                    and proof["call_id"] == row["call_id"]
                    and proof["actual_cents"] == row["actual_cents"]
                    and sha(original) == proof["source_sha"],
                    "CORRUPT_SETTLEMENT",
                )
                receipt = {
                    "contract": "TLAgents.OfflineBillingReceipt/1.0",
                    "source": "OFFLINE_FIXTURE_NOT_PROVIDER_BILLING",
                    "call_id": row["call_id"],
                    "reserved_cents": row["reserved_cents"],
                    "actual_cents": row["actual_cents"],
                    "source_sha": proof["source_sha"],
                    "provenance_sha": sha(row["provenance"].encode()),
                    "bound_sha": proof["bound_sha"],
                    "status": "REAL_COST_BOUND_EXCEEDED"
                    if row["actual_cents"] > row["reserved_cents"]
                    else "SETTLED",
                }
            old = journal.execute(
                "SELECT 1 FROM agent_events WHERE slot_key=? AND event_kind='BILLING_SETTLED'",
                (slot.slot_key,),
            ).fetchone()
            if old:
                _, saved = self.read_event(journal, slot, "BILLING_SETTLED")
                check(saved == receipt, "BILLING_RECEIPT_CONFLICT")
            else:
                self.event(
                    journal,
                    slot,
                    "BILLING_SETTLED",
                    receipt,
                    permit=intent["permission_ref"],
                    parent=intent["event_id"],
                )
            return receipt
