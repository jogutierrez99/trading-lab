"""Durable, host-supervised preparation of real research; no dispatch capability.

The host verifier is a trusted Python boundary. Persisted JSON and hashes are
identity evidence, never authority by themselves. This module has no network code.
"""

import json
from datetime import UTC, datetime
from uuid import uuid4

from trading_lab_catalog.verification import parse, sha

from .audit_model import Budget
from .contracts import canonical
from .real_permits import CountOnlyPermit, CountProof, GenerateOncePermit, RealCostBound
from .store import utc_now

PREFIX = "TLAgents.operational-research/1.0:"
PROVIDER = "OPENAI_OPERATIONAL_PREPARED"


def install_authority(queue, ledger):
    """Install only in newly created OperationalWorkspace databases."""
    with queue.transaction() as c:
        c.execute("""CREATE TABLE operational_scientific_evidence(
            permit_id TEXT PRIMARY KEY REFERENCES agent_permissions(reference),
            response_sha TEXT NOT NULL, content BLOB NOT NULL,
            created TEXT NOT NULL)""")
        c.execute("""CREATE TRIGGER operational_evidence_unique
            BEFORE INSERT ON operational_scientific_evidence
            WHEN EXISTS(SELECT 1 FROM operational_scientific_evidence
                        WHERE permit_id=NEW.permit_id)
            BEGIN SELECT RAISE(ABORT,'IMMUTABLE_SCIENTIFIC_EVIDENCE'); END""")
        for action in ("UPDATE", "DELETE"):
            c.execute(f"""CREATE TRIGGER operational_evidence_{action.lower()}
                BEFORE {action} ON operational_scientific_evidence
                BEGIN SELECT RAISE(ABORT,'IMMUTABLE_SCIENTIFIC_EVIDENCE'); END""")
        c.execute("""CREATE UNIQUE INDEX one_operational_phase
            ON agent_permissions(request_id,permit_kind)
            WHERE mode='OPERATIONAL_PREPARE'""")
        c.execute("""CREATE TABLE operational_phase_events(
            event_id INTEGER PRIMARY KEY, permit_id TEXT NOT NULL REFERENCES
            agent_permissions(reference), kind TEXT NOT NULL CHECK(kind IN
            ('COUNT_INTENT','COUNT_PROOF','COUNT_UNKNOWN','COUNT_DISPATCH_PREPARED',
             'GENERATE_PLAN',
             'LEDGER_BOUND','GENERATE_INTENT','GENERATE_UNKNOWN','GENERATE_RESULT',
             'GENERATE_DISPATCH_PREPARED','COUNT_DIAGNOSTIC','GENERATE_DIAGNOSTIC',
             'SCIENCE_REVIEW','WAITING_BILLING')),
            payload TEXT NOT NULL, payload_sha TEXT NOT NULL, created TEXT NOT NULL,
            UNIQUE(permit_id,kind))""")
        for table, trigger in (("operational_phase_events", "operational_event_immutable"),):
            for action in ("UPDATE", "DELETE"):
                c.execute(f"""CREATE TRIGGER {trigger}_{action.lower()} BEFORE {action}
                    ON {table} BEGIN SELECT RAISE(ABORT,'IMMUTABLE_OPERATIONAL_AUTHORITY'); END""")
    with ledger.transaction() as c:
        c.execute("ALTER TABLE api_calls ADD COLUMN operational_quote TEXT")
        c.execute("""CREATE TABLE operational_obligations(
            call_id TEXT PRIMARY KEY REFERENCES api_calls(call_id),
            purpose TEXT NOT NULL, quote TEXT NOT NULL)""")
        c.execute("""CREATE TRIGGER operational_obligation_unique
            BEFORE INSERT ON operational_obligations
            WHEN EXISTS(SELECT 1 FROM operational_obligations WHERE call_id=NEW.call_id)
            BEGIN SELECT RAISE(ABORT,'IMMUTABLE_OPERATIONAL_OBLIGATION'); END""")
        for action in ("UPDATE", "DELETE"):
            c.execute(f"""CREATE TRIGGER operational_obligation_{action.lower()}
                BEFORE {action} ON operational_obligations
                BEGIN SELECT RAISE(ABORT,'IMMUTABLE_OPERATIONAL_OBLIGATION'); END""")
        c.execute("""CREATE TRIGGER operational_obligation_record
            AFTER INSERT ON api_calls WHEN NEW.operational_quote IS NOT NULL
            BEGIN INSERT INTO operational_obligations(call_id,purpose,quote)
                 VALUES(NEW.call_id,NEW.purpose,NEW.operational_quote); END""")
        c.execute("""CREATE TRIGGER operational_conflict_insert BEFORE INSERT ON api_calls
            WHEN EXISTS(SELECT 1 FROM operational_obligations WHERE call_id=NEW.call_id)
              OR EXISTS(SELECT 1 FROM api_calls WHERE call_id=NEW.call_id
                        AND operational_quote IS NOT NULL)
            BEGIN SELECT RAISE(ABORT,'IMMUTABLE_OPERATIONAL_OBLIGATION'); END""")
        c.execute(f"""CREATE TRIGGER operational_conflict_update BEFORE UPDATE ON api_calls
            WHEN OLD.operational_quote IS NULL AND (
                NEW.operational_quote IS NOT NULL
                OR substr(NEW.purpose,1,{len(PREFIX)})='{PREFIX}'
                OR EXISTS(SELECT 1 FROM operational_obligations WHERE call_id=NEW.call_id))
            BEGIN SELECT RAISE(ABORT,'IMMUTABLE_OPERATIONAL_OBLIGATION'); END""")
        c.execute("""CREATE TRIGGER operational_obligation_integrity_insert
            BEFORE INSERT ON api_calls WHEN
            EXISTS(SELECT 1 FROM operational_obligations o
                   LEFT JOIN api_calls a ON a.call_id=o.call_id
                   WHERE a.call_id IS NULL OR a.purpose IS NOT o.purpose
                      OR a.operational_quote IS NOT o.quote)
            OR EXISTS(SELECT 1 FROM api_calls a WHERE a.operational_quote IS NOT NULL
                      AND NOT EXISTS(SELECT 1 FROM operational_obligations o
                                     WHERE o.call_id=a.call_id AND o.purpose IS a.purpose
                                       AND o.quote IS a.operational_quote))
            BEGIN SELECT RAISE(ABORT,'OPERATIONAL_OBLIGATION_DIVERGENCE'); END""")
        c.execute(f"""CREATE TRIGGER operational_quote_required BEFORE INSERT ON api_calls
            WHEN (substr(NEW.purpose,1,{len(PREFIX)})='{PREFIX}') !=
                (NEW.operational_quote IS NOT NULL)
                OR (NEW.operational_quote IS NOT NULL AND
                (NEW.provider!='{PROVIDER}' OR NEW.status!='RESERVED'
                 OR NEW.actual_cents IS NOT NULL OR NEW.reserved_cents NOT BETWEEN 1 AND 5
                 OR json_extract(NEW.operational_quote,'$.reserved_cents')
                    IS NOT NEW.reserved_cents
                 OR json_extract(NEW.operational_quote,'$.mode')
                    IS NOT 'PREPARED_NO_DISPATCH'
                 OR json_extract(NEW.operational_quote,'$.environment_id')
                    IS NOT (SELECT environment_id FROM operational_identity)))
            BEGIN SELECT RAISE(ABORT,'INVALID_OPERATIONAL_QUOTE'); END""")
        c.execute("""CREATE TRIGGER operational_global_incident BEFORE INSERT ON api_calls
            WHEN EXISTS(SELECT 1 FROM api_calls WHERE status='SETTLED'
                AND actual_cents>reserved_cents)
            BEGIN SELECT RAISE(ABORT,'REAL_COST_BOUND_EXCEEDED'); END""")
        c.execute("""CREATE TRIGGER operational_budget_guard BEFORE INSERT ON api_calls
            WHEN NEW.status!='RESERVED' OR (
                NEW.month!=strftime('%Y-%m','now')
                OR NOT EXISTS(SELECT 1 FROM api_months WHERE month=NEW.month)
                OR EXISTS(SELECT 1 FROM api_calls WHERE status IN ('RESERVED','UNKNOWN'))
                OR (SELECT opening_spend_cents FROM api_months WHERE month=NEW.month)
                  + (SELECT COALESCE(SUM(actual_cents),0) FROM api_calls
                     WHERE month=NEW.month AND status='SETTLED')
                  + NEW.reserved_cents > 1600)
            BEGIN SELECT RAISE(ABORT,'OPERATIONAL_BUDGET_GUARD'); END""")
        c.execute("""CREATE UNIQUE INDEX one_operational_reservation ON api_calls(purpose)
            WHERE operational_quote IS NOT NULL""")
        c.execute("""CREATE TRIGGER operational_quote_immutable BEFORE UPDATE OF
            call_id,month,provider,purpose,reserved_cents,created_at_utc,operational_quote
            ON api_calls WHEN OLD.operational_quote IS NOT NULL
            BEGIN SELECT RAISE(ABORT,'IMMUTABLE_OPERATIONAL_QUOTE'); END""")
        c.execute("""CREATE TRIGGER operational_settlement_closed BEFORE UPDATE OF
            status,actual_cents,provenance ON api_calls
            WHEN OLD.operational_quote IS NOT NULL AND NOT (
                OLD.status='RESERVED' AND NEW.status='UNKNOWN'
                AND NEW.actual_cents IS NULL)
            BEGIN SELECT RAISE(ABORT,'OPERATIONAL_BILLING_NOT_ADMITTED'); END""")
        c.execute("""CREATE TRIGGER operational_obligation_no_delete BEFORE DELETE ON api_calls
            WHEN OLD.operational_quote IS NOT NULL
            BEGIN SELECT RAISE(ABORT,'IMMUTABLE_OPERATIONAL_OBLIGATION'); END""")


def _event(c, permit_id, kind, payload):
    encoded = canonical(payload)
    c.execute(
        "INSERT INTO operational_phase_events(permit_id,kind,payload,payload_sha,created) "
        "VALUES(?,?,?,?,?)",
        (permit_id, kind, encoded, sha(encoded.encode()), utc_now()),
    )


class OperationalAuthority:
    """Host verifier must be provided explicitly; no model/JSON can mint it."""

    def __init__(self, journal, *, host_verifier):
        from .operational_workspace import OperationalWorkspace

        if type(journal.workspace) is not OperationalWorkspace or not callable(host_verifier):
            raise TypeError("OPERATIONAL_HOST_VERIFIER_REQUIRED")
        self.journal = journal
        self.workspace = journal.workspace
        self._verify_host = host_verifier

    @staticmethod
    def _require_live(permit):
        issued = datetime.fromisoformat(permit.validity.issued_at_utc.replace("Z", "+00:00"))
        authorized = datetime.fromisoformat(
            permit.operator_approval.authorized_at_utc.replace("Z", "+00:00")
        )
        expires = datetime.fromisoformat(permit.validity.expires_at_utc.replace("Z", "+00:00"))
        if not issued <= authorized <= datetime.now(UTC) < expires:
            raise ValueError("OPERATIONAL_PERMIT_NOT_CURRENT")

    def _approve(self, permit, phase, parent=None):
        expected = CountOnlyPermit if phase == "COUNT_ONLY" else GenerateOncePermit
        if type(permit) is not expected:
            raise TypeError("TYPED_OPERATIONAL_PERMIT_REQUIRED")
        permit = expected.decode(permit.wire())
        self.workspace.check()
        if permit.service.project_id != self.workspace.project_id:
            raise ValueError("OPERATIONAL_PROJECT_MISMATCH")
        self._require_live(permit)
        decision = self._verify_host(permit, phase)
        if (
            type(decision) is not dict
            or set(decision) != {"source", "operator", "permit_sha", "evidence_sha", "workspace_id"}
            or decision["source"] not in {"HOST_REVIEWED_REAL", "SYNTHETIC_TEST"}
            or (decision["operator"], decision["permit_sha"])
            != (permit.operator_approval.actor_id, permit.digest())
            or decision["evidence_sha"] != permit.operator_approval.authorization_record_sha256
            or decision["workspace_id"] != self.workspace.environment_id
        ):
            raise ValueError("HOST_APPROVAL_REQUIRED")
        if (decision["source"] == "SYNTHETIC_TEST") != self.workspace.synthetic_test_only:
            raise ValueError("OPERATIONAL_EVIDENCE_MODE_MISMATCH")
        if phase == "COUNT_ONLY":
            zero_cost = self._verify_host(permit, "COUNT_ZERO_COST")
            if zero_cost != {
                "source": decision["source"],
                "operator": permit.operator_approval.actor_id,
                "permit_sha": permit.digest(),
                "evidence_sha": permit.zero_cost_evidence.sha256,
                "workspace_id": self.workspace.environment_id,
            }:
                raise ValueError("HOST_COUNT_ZERO_COST_ATTESTATION_REQUIRED")
        with self.journal.store.transaction() as c:
            request = c.execute(
                "SELECT origin_key,payload FROM agent_requests WHERE request_id=?",
                (permit.slot.request_id,),
            ).fetchone()
            if not request or request["origin_key"] != permit.slot.origin_key:
                raise ValueError("OPERATIONAL_REQUEST_MISMATCH")
            request_payload = json.loads(request["payload"])
            if decision["source"] == "SYNTHETIC_TEST":
                if request_payload != {"synthetic": True}:
                    raise ValueError("SYNTHETIC_REQUEST_REQUIRED")
            elif request_payload != {
                "kind": "OPERATIONAL_RESEARCH_REFERENCE",
                "body_sha": permit.inference.body_ref.sha256,
                "context_sha": permit.scientific.context_ref.sha256,
            }:
                raise ValueError("FROZEN_RESEARCH_REFERENCE_MISMATCH")
            if parent:
                prior = c.execute(
                    "SELECT permit_kind,request_id,source FROM agent_permissions "
                    "WHERE reference=? AND mode='OPERATIONAL_PREPARE'",
                    (parent,),
                ).fetchone()
                if not prior or tuple(prior[:2]) != ("COUNT_ONLY", permit.slot.request_id):
                    raise ValueError("COUNT_PARENT_REQUIRED")
                if not c.execute(
                    "SELECT 1 FROM operational_phase_events WHERE permit_id=? "
                    "AND kind='COUNT_PROOF'",
                    (parent,),
                ).fetchone():
                    raise ValueError("COUNT_PROOF_REQUIRED")
                if prior["source"] != decision["source"]:
                    raise ValueError("PROOF_AUTHORITY_MISMATCH")
            c.execute(
                """INSERT INTO agent_permissions(reference,request_id,scope,binding_sha,
                   actor,mode,created,permit_kind,permit_json,permit_sha,
                   parent_permission_ref,source,host_evidence_sha)
                   VALUES(?,?,'RESEARCH',?,?,'OPERATIONAL_PREPARE',?,?,?,?,?,?,?)""",
                (
                    permit.permit_id,
                    permit.slot.request_id,
                    sha(canonical([self.workspace.environment_id, permit.digest()]).encode()),
                    decision["operator"],
                    utc_now(),
                    phase,
                    permit.wire().decode(),
                    permit.digest(),
                    parent,
                    decision["source"],
                    decision["evidence_sha"],
                ),
            )
        return permit.permit_id

    def approve_count(self, permit):
        return self._approve(permit, "COUNT_ONLY")

    def count_intent(self, permit_id):
        with self.journal.store.transaction() as c:
            row = self._permit(c, permit_id, CountOnlyPermit)
            permit = CountOnlyPermit.decode(row["permit_json"].encode())
            self._require_live(permit)
            if self._has(c, permit_id, "COUNT_INTENT"):
                raise ValueError("COUNT_ALREADY_ATTEMPTED_NO_RETRY")
            _event(
                c,
                permit_id,
                "COUNT_INTENT",
                {
                    "permit_sha": row["permit_sha"],
                    "dispatch": "CLOSED",
                },
            )

    def mark_count_unknown(self, permit_id):
        """Preserve an uncertain COUNT without restoring its single-use right."""
        with self.journal.store.transaction() as c:
            self._permit(c, permit_id, CountOnlyPermit)
            if not self._has(c, permit_id, "COUNT_INTENT"):
                raise ValueError("COUNT_INTENT_REQUIRED")
            if self._has(c, permit_id, "COUNT_PROOF"):
                raise ValueError("COUNT_PROOF_ALREADY_RECORDED")
            if not self._has(c, permit_id, "COUNT_UNKNOWN"):
                _event(c, permit_id, "COUNT_UNKNOWN", {"no_retry": True})

    def prepare_transport_attempt(self, permit_id, *, phase, body_sha, client_request_id):
        """Record an attempt identity; no dispatch capability is returned."""
        from .operational_workspace import IDENTITY

        if phase not in {"COUNT_ONLY", "GENERATE_ONCE"} or not (
            type(body_sha) is str
            and len(body_sha) == 64
            and all(ch in "0123456789abcdef" for ch in body_sha)
            and type(client_request_id) is str
            and IDENTITY.fullmatch(client_request_id)
        ):
            raise ValueError("OPERATIONAL_TRANSPORT_IDENTITY_INVALID")
        cls = CountOnlyPermit if phase == "COUNT_ONLY" else GenerateOncePermit
        intent = "COUNT_INTENT" if phase == "COUNT_ONLY" else "GENERATE_INTENT"
        kind = "COUNT_DISPATCH_PREPARED" if phase == "COUNT_ONLY" else "GENERATE_DISPATCH_PREPARED"
        with self.journal.store.transaction() as c:
            row = self._permit(c, permit_id, cls)
            permit = cls.decode(row["permit_json"].encode())
            self._require_live(permit)
            expected = (
                permit.inference.count_request_ref.sha256
                if phase == "COUNT_ONLY"
                else permit.inference.body_ref.sha256
            )
            if body_sha != expected or not self._has(c, permit_id, intent):
                raise ValueError("OPERATIONAL_TRANSPORT_BINDING_MISMATCH")
            if self._has(c, permit_id, kind):
                raise ValueError("OPERATIONAL_TRANSPORT_ATTEMPT_CONSUMED")
            if phase == "GENERATE_ONCE" and not self._has(c, permit_id, "LEDGER_BOUND"):
                raise ValueError("LEDGER_BINDING_REQUIRED")
            _event(
                c,
                permit_id,
                kind,
                {
                    "client_request_id": client_request_id,
                    "body_sha": body_sha,
                    "permit_sha": row["permit_sha"],
                    "workspace_id": self.workspace.environment_id,
                    "project_id": permit.service.project_id,
                    "phase": phase,
                    "dispatch": "CLOSED",
                },
            )

    def record_science_review(self, permit_id, response_sha, *, status, code):
        if status not in {"PASS", "FAIL", "INCOMPLETE_EVIDENCE"} or not (
            type(code) is str and 0 < len(code) <= 80 and code.replace("_", "").isalnum()
        ):
            raise ValueError("SCIENCE_REVIEW_INVALID")
        with self.journal.store.transaction() as c:
            self._permit(c, permit_id, GenerateOncePermit)
            if status == "PASS":
                evidence = c.execute(
                    "SELECT response_sha,content FROM operational_scientific_evidence "
                    "WHERE permit_id=?",
                    (permit_id,),
                ).fetchone()
                if (
                    not evidence
                    or evidence["response_sha"] != response_sha
                    or sha(evidence["content"]) != response_sha
                ):
                    raise ValueError("SCIENTIFIC_EVIDENCE_UNAVAILABLE")
            row = c.execute(
                "SELECT payload FROM operational_phase_events WHERE permit_id=? "
                "AND kind='GENERATE_RESULT'",
                (permit_id,),
            ).fetchone()
            if not row or json.loads(row["payload"])["response_sha"] != response_sha:
                raise ValueError("SCIENCE_RESPONSE_BINDING_MISMATCH")
            old = c.execute(
                "SELECT payload FROM operational_phase_events WHERE permit_id=? "
                "AND kind='SCIENCE_REVIEW'",
                (permit_id,),
            ).fetchone()
            payload = {"response_sha": response_sha, "status": status, "code": code}
            if old:
                if json.loads(old["payload"]) != payload:
                    raise ValueError("SCIENCE_REVIEW_CONFLICT")
            else:
                _event(c, permit_id, "SCIENCE_REVIEW", payload)

    def record_scientific_evidence(self, permit_id, raw):
        """Keep the verified response in the Journal before scientific review."""
        if type(raw) is not bytes:
            raise TypeError("SCIENTIFIC_EVIDENCE_BYTES_REQUIRED")
        digest = sha(raw)
        with self.journal.store.transaction() as c:
            row = self._permit(c, permit_id, GenerateOncePermit)
            permit = GenerateOncePermit.decode(row["permit_json"].encode())
            if not 0 < len(raw) <= permit.limits.response_bytes_max:
                raise ValueError("SCIENTIFIC_EVIDENCE_SIZE_INVALID")
            parse(raw)
            old = c.execute(
                "SELECT response_sha,content FROM operational_scientific_evidence "
                "WHERE permit_id=?",
                (permit_id,),
            ).fetchone()
            if old:
                if old["response_sha"] != digest or old["content"] != raw:
                    raise ValueError("SCIENTIFIC_EVIDENCE_CONFLICT")
            else:
                c.execute(
                    "INSERT INTO operational_scientific_evidence"
                    "(permit_id,response_sha,content,created) VALUES(?,?,?,?)",
                    (permit_id, digest, raw, utc_now()),
                )
        return digest

    def record_transport_diagnostic(
        self,
        permit_id,
        *,
        phase,
        code,
        stage,
        http_status=None,
        provider_request_id=None,
        response_sha=None,
        parser="NOT_RUN",
        schema="NOT_RUN",
        science="NOT_RUN",
        usage_status="NOT_REPORTED",
        usage=None,
        observed_model=None,
        observed_tier=None,
        estimated_cents=None,
    ):
        """Append bounded, non-secret facts after an offline simulated attempt."""
        from .operational_workspace import IDENTITY

        if phase not in {"COUNT_ONLY", "GENERATE_ONCE"} or not all(
            type(value) is str and IDENTITY.fullmatch(value)
            for value in (code, stage, parser, schema, science, usage_status)
        ):
            raise ValueError("TRANSPORT_DIAGNOSTIC_INVALID")
        if http_status is not None and (
            type(http_status) is not int or not 100 <= http_status <= 599
        ):
            raise ValueError("TRANSPORT_HTTP_STATUS_INVALID")
        if provider_request_id is not None and (
            type(provider_request_id) is not str or not IDENTITY.fullmatch(provider_request_id)
        ):
            raise ValueError("TRANSPORT_PROVIDER_ID_INVALID")
        if response_sha is not None and (
            type(response_sha) is not str
            or len(response_sha) != 64
            or any(ch not in "0123456789abcdef" for ch in response_sha)
        ):
            raise ValueError("TRANSPORT_RESPONSE_SHA_INVALID")
        if usage is not None and (
            type(usage) is not dict
            or set(usage) != {"input_tokens", "output_tokens", "reasoning_tokens"}
            or any(type(value) is not int or value < 0 for value in usage.values())
        ):
            raise ValueError("TRANSPORT_USAGE_INVALID")
        if estimated_cents is not None and (
            type(estimated_cents) is not int or estimated_cents < 0
        ):
            raise ValueError("TRANSPORT_ESTIMATE_INVALID")
        if observed_model not in (None, "gpt-5.4-mini-2026-03-17", "MISMATCH") or (
            observed_tier not in (None, "default", "MISMATCH")
        ):
            raise ValueError("TRANSPORT_MODEL_TIER_INVALID")
        cls = CountOnlyPermit if phase == "COUNT_ONLY" else GenerateOncePermit
        prepared_kind = (
            "COUNT_DISPATCH_PREPARED" if phase == "COUNT_ONLY" else "GENERATE_DISPATCH_PREPARED"
        )
        kind = "COUNT_DIAGNOSTIC" if phase == "COUNT_ONLY" else "GENERATE_DIAGNOSTIC"
        with self.journal.store.transaction() as c:
            self._permit(c, permit_id, cls)
            prepared = c.execute(
                "SELECT payload FROM operational_phase_events WHERE permit_id=? AND kind=?",
                (permit_id, prepared_kind),
            ).fetchone()
            if not prepared:
                raise ValueError("TRANSPORT_ATTEMPT_NOT_PREPARED")
            identity = json.loads(prepared["payload"])
            payload = {
                "phase": phase,
                "stage": stage,
                "code": code,
                "client_request_id": identity["client_request_id"],
                "body_sha": identity["body_sha"],
                "workspace_id": self.workspace.environment_id,
                "http_status": http_status,
                "provider_request_id_sha": (
                    sha(provider_request_id.encode()) if provider_request_id else None
                ),
                "response_sha": response_sha,
                "parser": parser,
                "schema": schema,
                "science": science,
                "usage_status": usage_status,
                "usage": usage,
                "observed_model": observed_model,
                "observed_tier": observed_tier,
                "estimated_cents": estimated_cents,
                "billing": "NOT_RECONCILED",
            }
            old = c.execute(
                "SELECT payload FROM operational_phase_events WHERE permit_id=? AND kind=?",
                (permit_id, kind),
            ).fetchone()
            if old:
                if json.loads(old["payload"]) != payload:
                    raise ValueError("TRANSPORT_DIAGNOSTIC_CONFLICT")
            else:
                _event(c, permit_id, kind, payload)

    def record_count_proof(self, permit_id, proof, response_bytes):
        if type(proof) is not CountProof or type(response_bytes) is not bytes:
            raise TypeError("TYPED_COUNT_PROOF_REQUIRED")
        if not 0 < len(response_bytes) <= 65536:
            raise ValueError("COUNT_RESPONSE_LIMIT")
        proof = CountProof.decode(proof.wire())
        try:
            response = parse(response_bytes.decode("utf-8"))
        except (ValueError, UnicodeError) as error:
            raise ValueError("COUNT_RESPONSE_INVALID") from error
        if (
            type(response) is not dict
            or set(response) != {"object", "input_tokens"}
            or response["object"] != "response.input_tokens"
            or type(response["input_tokens"]) is not int
            or response["input_tokens"] != proof.input_tokens
            or proof.safe_response_sha256 != sha(response_bytes)
            or proof.safe_response_ref.sha256 != sha(response_bytes)
            or proof.safe_response_ref.bytes != len(response_bytes)
        ):
            raise ValueError("COUNT_RESPONSE_MISMATCH")
        with self.journal.store.transaction() as c:
            row = self._permit(c, permit_id, CountOnlyPermit)
            permit = CountOnlyPermit.decode(row["permit_json"].encode())
            intent = c.execute(
                "SELECT event_id,payload_sha FROM operational_phase_events "
                "WHERE permit_id=? AND kind='COUNT_INTENT'",
                (permit_id,),
            ).fetchone()
            if (
                not intent
                or self._has(c, permit_id, "COUNT_PROOF")
                or self._has(c, permit_id, "COUNT_UNKNOWN")
            ):
                raise ValueError("COUNT_INTENT_REQUIRED_OR_CONSUMED")
            if (
                proof.count_permit_ref != permit_id
                or proof.count_permit_sha256 != permit.digest()
                or proof.count_intent_event_id != intent["event_id"]
                or proof.count_intent_sha256 != intent["payload_sha"]
                or proof.validated_by_host_record_ref != f"intent_{intent['event_id']}"
                or proof.slot_key != permit.slot.slot_key
                or proof.generation_body_sha256 != permit.inference.body_ref.sha256
                or proof.count_request_sha256 != permit.inference.count_request_ref.sha256
                or proof.service_binding_sha != permit.service.digest()
                or proof.requested_snapshot != permit.inference.model_snapshot
                or proof.zero_cost_evidence_sha != permit.zero_cost_evidence.sha256
                or proof.input_tokens <= 0
            ):
                raise ValueError("COUNT_PROOF_BINDING_MISMATCH")
            decision = self._verify_host(proof, "COUNT_PROOF")
            if type(decision) is not dict or decision != {
                "source": row["source"],
                "operator": permit.operator_approval.actor_id,
                "permit_sha": proof.digest(),
                "evidence_sha": sha(response_bytes),
                "workspace_id": self.workspace.environment_id,
            }:
                raise ValueError("HOST_COUNT_VALIDATION_REQUIRED")
            _event(
                c,
                permit_id,
                "COUNT_PROOF",
                {
                    "proof_sha": proof.digest(),
                    "proof_json": proof.wire().decode(),
                    "source": row["source"],
                },
            )
        return proof.digest()

    def approve_generate(self, permit, bound):
        if type(permit) is not GenerateOncePermit or type(bound) is not RealCostBound:
            raise TypeError("TYPED_GENERATE_AND_BOUND_REQUIRED")
        bound = RealCostBound.decode(bound.wire())
        with self.journal.store.connection() as c:
            parent = self._permit(c, permit.count_parent.count_permit_ref, CountOnlyPermit)
            proof_event = c.execute(
                "SELECT event_id,payload FROM operational_phase_events WHERE permit_id=? "
                "AND kind='COUNT_PROOF'",
                (permit.count_parent.count_permit_ref,),
            ).fetchone()
            if not proof_event:
                raise ValueError("COUNT_PROOF_REQUIRED")
            proof_data = json.loads(proof_event["payload"])
            proof = CountProof.decode(proof_data["proof_json"].encode())
            if datetime.fromisoformat(
                proof.proof_expires_utc.replace("Z", "+00:00")
            ) <= datetime.now(UTC):
                raise ValueError("COUNT_PROOF_EXPIRED")
            if (
                permit.count_parent.count_permit_sha256 != parent["permit_sha"]
                or permit.count_parent.count_proof_sha256 != proof.digest()
                or permit.count_parent.count_intent_event_id != proof.count_intent_event_id
                or permit.count_parent.count_result_event_id != proof_event["event_id"]
                or permit.count_parent.count_proof_ref != f"proof_{proof_event['event_id']}"
                or permit.count_parent.input_tokens != proof.input_tokens
                or permit.count_parent.mapping_rule != proof.mapping_rule
                or permit.slot != CountOnlyPermit.decode(parent["permit_json"].encode()).slot
                or permit.inference
                != CountOnlyPermit.decode(parent["permit_json"].encode()).inference
                or permit.service != CountOnlyPermit.decode(parent["permit_json"].encode()).service
                or bound.count_proof_sha256 != proof.digest()
                or bound.body_sha256 != permit.inference.body_ref.sha256
                or bound.service_binding_sha256 != permit.service.digest()
                or bound.calculation["R_cents"] != permit.economic.required_reserved_cents
                or bound.inputs["N_in"] != proof.input_tokens
                or bound.inputs["N_out"] != permit.limits.max_output_tokens
            ):
                raise ValueError("GENERATE_CHAIN_MISMATCH")
            decision = self._verify_host(bound, "COST_BOUND")
            if type(decision) is not dict or decision != {
                "source": parent["source"],
                "operator": permit.operator_approval.actor_id,
                "permit_sha": bound.digest(),
                "evidence_sha": permit.economic.tariff_profile_ref.sha256,
                "workspace_id": self.workspace.environment_id,
            }:
                raise ValueError("HOST_ECONOMIC_ATTESTATION_REQUIRED")
        return self._approve(permit, "GENERATE_ONCE", permit.count_parent.count_permit_ref)

    @staticmethod
    def _has(c, permit_id, kind):
        return (
            c.execute(
                "SELECT 1 FROM operational_phase_events WHERE permit_id=? AND kind=?",
                (permit_id, kind),
            ).fetchone()
            is not None
        )

    def _permit(self, c, permit_id, cls):
        row = c.execute(
            "SELECT * FROM agent_permissions WHERE reference=? AND mode='OPERATIONAL_PREPARE'",
            (permit_id,),
        ).fetchone()
        if not row:
            raise ValueError("OPERATIONAL_PERMISSION_REQUIRED")
        permit = cls.decode(row["permit_json"].encode())
        if (
            permit.digest() != row["permit_sha"]
            or permit.permit_id != permit_id
            or row["permit_kind"] != permit.consent.purpose
            or row["binding_sha"]
            != sha(canonical([self.workspace.environment_id, permit.digest()]).encode())
        ):
            raise ValueError("OPERATIONAL_PERMISSION_CORRUPT")
        return row

    def reserve_generate(self, permit_id, bound, *, body, fault=None):
        if type(bound) is not RealCostBound:
            raise TypeError("EXACT_BOUND_REQUIRED")
        if type(body) is not bytes or len(body) > 131072:
            raise TypeError("FROZEN_GENERATE_BODY_REQUIRED")
        bound = RealCostBound.decode(bound.wire())
        with self.journal.store.transaction() as c:
            row = self._permit(c, permit_id, GenerateOncePermit)
            permit = GenerateOncePermit.decode(row["permit_json"].encode())
            self._require_live(permit)
            if (
                sha(body) != permit.inference.body_ref.sha256
                or len(body) != permit.inference.body_ref.bytes
            ):
                raise ValueError("FROZEN_GENERATE_BODY_CHANGED")
            parsed_body = parse(body)
            if (
                type(parsed_body) is not dict
                or parsed_body.get("model") != permit.inference.model_snapshot
                or parsed_body.get("service_tier") != "default"
                or type(parsed_body.get("max_output_tokens")) is not int
                or parsed_body["max_output_tokens"] != permit.limits.max_output_tokens
                or bound.inputs["N_out"] != parsed_body["max_output_tokens"]
                or bound.inputs["N_in"] != permit.count_parent.input_tokens
            ):
                raise ValueError("FROZEN_GENERATE_LIMIT_MISMATCH")
            if bound.digest() != permit.economic.exact_costbound_sha256:
                raise ValueError("COST_BOUND_MISMATCH")
            if bound.inputs["N_out"] != permit.limits.max_output_tokens:
                raise ValueError("OUTPUT_LIMIT_BOUND_MISMATCH")
            if not self._has(c, permit_id, "GENERATE_PLAN"):
                _event(
                    c,
                    permit_id,
                    "GENERATE_PLAN",
                    {
                        "permit_sha": row["permit_sha"],
                        "bound_sha": bound.digest(),
                    },
                )
        if fault == "after_plan":
            raise RuntimeError("INJECTED_AFTER_PLAN")
        cents = bound.calculation["R_cents"]
        if (
            not 0
            < cents
            <= min(
                5,
                permit.economic.operator_execution_max_cents,
                permit.economic.operator_request_max_cents,
            )
        ):
            raise ValueError("OPERATOR_COST_LIMIT")
        purpose = (
            PREFIX
            + sha(permit.slot.origin_key.encode())
            + ":"
            + permit.slot.slot_key
            + ":"
            + permit_id
        )
        quote = canonical(
            {
                "mode": "PREPARED_NO_DISPATCH",
                "workspace": self.workspace.identity,
                "environment_id": self.workspace.environment_id,
                "permit_sha": permit.digest(),
                "bound_sha": bound.digest(),
                "reserved_cents": cents,
            }
        )
        with self.workspace.ledger.transaction() as c:
            old = c.execute("SELECT * FROM api_calls WHERE purpose=?", (purpose,)).fetchone()
            if old:
                if old["operational_quote"] != quote or old["reserved_cents"] != cents:
                    raise ValueError("RESERVATION_IDENTITY_CONFLICT")
                call_id = old["call_id"]
            else:
                self._require_live(permit)
                month = Budget.month()
                if Budget._available(c, month) - cents < 400:
                    raise ValueError("INSUFFICIENT_ORDINARY_BUDGET")
                prefix = PREFIX + sha(permit.slot.origin_key.encode()) + ":"
                rows = c.execute(
                    "SELECT reserved_cents,actual_cents FROM api_calls WHERE substr(purpose,1,?)=?",
                    (len(prefix), prefix),
                ).fetchall()
                if len(rows) >= 3 or sum(max(r[0], r[1] or 0) for r in rows) + cents > 15:
                    raise ValueError("RESEARCH_BUDGET_EXHAUSTED")
                call_id = "call_" + uuid4().hex
                c.execute(
                    "INSERT INTO api_calls(call_id,month,provider,purpose,reserved_cents,status,"
                    "created_at_utc,operational_quote) VALUES(?,?,?,?,?,'RESERVED',?,?)",
                    (call_id, month, PROVIDER, purpose, cents, utc_now(), quote),
                )
        if fault == "after_ledger":
            raise RuntimeError("INJECTED_AFTER_LEDGER")
        with self.journal.store.transaction() as c:
            self._permit(c, permit_id, GenerateOncePermit)
            if not self._has(c, permit_id, "LEDGER_BOUND"):
                _event(
                    c,
                    permit_id,
                    "LEDGER_BOUND",
                    {
                        "call_id": call_id,
                        "purpose": purpose,
                        "quote_sha": sha(quote.encode()),
                    },
                )
        return call_id

    def generate_intent(self, permit_id):
        with self.journal.store.connection() as c:
            permit_row = self._permit(c, permit_id, GenerateOncePermit)
            permit = GenerateOncePermit.decode(permit_row["permit_json"].encode())
            self._require_live(permit)
            if not self._has(c, permit_id, "LEDGER_BOUND") or self._has(
                c, permit_id, "GENERATE_INTENT"
            ):
                raise ValueError("LEDGER_BINDING_REQUIRED_OR_CONSUMED")
            bound = c.execute(
                "SELECT payload FROM operational_phase_events WHERE permit_id=? "
                "AND kind='LEDGER_BOUND'",
                (permit_id,),
            ).fetchone()
            binding = json.loads(bound[0])
        with self.workspace.ledger.connection() as ledger:
            row = ledger.execute(
                "SELECT purpose,operational_quote,status FROM api_calls WHERE call_id=?",
                (binding["call_id"],),
            ).fetchone()
            if (
                not row
                or row["purpose"] != binding["purpose"]
                or (sha(row["operational_quote"].encode()) != binding["quote_sha"])
                or row["status"] != "RESERVED"
            ):
                raise ValueError("LEDGER_BINDING_MISMATCH")
        with self.journal.store.transaction() as c:
            self._permit(c, permit_id, GenerateOncePermit)
            if self._has(c, permit_id, "GENERATE_INTENT"):
                raise ValueError("GENERATE_ALREADY_INTENDED_NO_RETRY")
            _event(c, permit_id, "GENERATE_INTENT", {"dispatch": "CLOSED"})

    def mark_unknown(self, permit_id, *, fault=None):
        with self.journal.store.transaction() as c:
            self._permit(c, permit_id, GenerateOncePermit)
            if not self._has(c, permit_id, "GENERATE_INTENT"):
                raise ValueError("GENERATE_INTENT_REQUIRED_OR_UNKNOWN")
            if self._has(c, permit_id, "GENERATE_RESULT"):
                raise ValueError("GENERATE_RESULT_ALREADY_RECORDED")
            if not self._has(c, permit_id, "GENERATE_UNKNOWN"):
                _event(c, permit_id, "GENERATE_UNKNOWN", {"no_retry": True})
        if fault == "after_journal":
            raise RuntimeError("INJECTED_AFTER_UNKNOWN_EVENT")
        self._financial_unknown(permit_id)

    def record_result_reference(self, permit_id, response_sha, *, fault=None):
        """Record only a safe response digest; scientific and billing review remain pending."""
        if (
            type(response_sha) is not str
            or len(response_sha) != 64
            or any(ch not in "0123456789abcdef" for ch in response_sha)
        ):
            raise ValueError("SAFE_RESPONSE_SHA_REQUIRED")
        with self.journal.store.transaction() as c:
            self._permit(c, permit_id, GenerateOncePermit)
            if not self._has(c, permit_id, "GENERATE_INTENT") or self._has(
                c, permit_id, "GENERATE_UNKNOWN"
            ):
                raise ValueError("GENERATE_INTENT_REQUIRED_OR_UNCERTAIN")
            old = c.execute(
                "SELECT payload FROM operational_phase_events WHERE permit_id=? "
                "AND kind='GENERATE_RESULT'",
                (permit_id,),
            ).fetchone()
            payload = {"response_sha": response_sha, "scientific_validation": "PENDING"}
            if old:
                if json.loads(old["payload"]) != payload:
                    raise ValueError("GENERATE_RESULT_IDENTITY_CONFLICT")
            else:
                _event(c, permit_id, "GENERATE_RESULT", payload)
        if fault == "after_journal":
            raise RuntimeError("INJECTED_AFTER_RESULT_EVENT")
        self._financial_unknown(permit_id)
        if fault == "after_ledger":
            raise RuntimeError("INJECTED_AFTER_FINANCIAL_UNKNOWN")
        with self.journal.store.transaction() as c:
            self._permit(c, permit_id, GenerateOncePermit)
            if not self._has(c, permit_id, "WAITING_BILLING"):
                _event(c, permit_id, "WAITING_BILLING", {"response_sha": response_sha})

    def _financial_unknown(self, permit_id):
        with self.journal.store.connection() as c:
            bound = c.execute(
                "SELECT payload FROM operational_phase_events WHERE permit_id=? "
                "AND kind='LEDGER_BOUND'",
                (permit_id,),
            ).fetchone()
            if not bound:
                raise ValueError("LEDGER_BINDING_REQUIRED")
            binding = json.loads(bound[0])
        with self.workspace.ledger.transaction() as c:
            row = c.execute(
                "SELECT call_id,purpose,operational_quote FROM api_calls WHERE call_id=?",
                (binding["call_id"],),
            ).fetchone()
            if (
                not row
                or row["purpose"] != binding["purpose"]
                or (sha(row["operational_quote"].encode()) != binding["quote_sha"])
            ):
                raise ValueError("FINANCIAL_BINDING_MISMATCH")
            changed = c.execute(
                "UPDATE api_calls SET status='UNKNOWN' WHERE call_id=? AND status='RESERVED'",
                (binding["call_id"],),
            ).rowcount
            if (
                not changed
                and c.execute(
                    "SELECT status FROM api_calls WHERE call_id=?", (binding["call_id"],)
                ).fetchone()[0]
                != "UNKNOWN"
            ):
                raise ValueError("FINANCIAL_RECONCILIATION_REQUIRED")
