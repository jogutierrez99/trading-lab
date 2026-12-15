"""MVP-02C: a durable declaration of compatibility, without execution authority."""

import re

from pydantic import ValidationError

from trading_lab_agents.designer_models import StrategySpecification, strict_json
from trading_lab_agents.models import identity

from .contracts import canonical
from .design_execution import DesignExecution
from .design_intake import _events
from .protocol_compatibility import projection

VERSION = "TLAgents.PreBacktestValidation/1.0"
KIND = "PRE_BACKTEST_DECISION"
SCOPE = "DECLARATIVE_PRE_BACKTEST_ADMISSION"
PROFILE_REJECTIONS = frozenset(
    {
        "UNSUPPORTED_IMPLEMENTATION_REQUIRES_NEW_REVIEW",
        "PROTOCOL_INCOMPATIBLE",
        "MARKET_UNSUPPORTED",
        "DIRECTION_UNSUPPORTED",
        "PARAMETERS_NOT_FROZEN",
        "FORMULA_UNSUPPORTED",
        "RISK_OR_CAPITAL_UNSUPPORTED",
        "STOP_UNSUPPORTED",
        "COSTS_UNSUPPORTED",
        "EXECUTION_SEMANTICS_UNSUPPORTED",
    }
)
PROJECTION_INCONSISTENCIES = frozenset(
    {
        "UNVERIFIED_CAPABILITY",
        "CAPABILITY_REFERENCE_CHANGED",
        "FORMULA_BINDING_CHANGED",
        "CAPABILITY_OR_COST_BINDING_CHANGED",
        "COSTS_CHANGED",
        "SEMANTIC_BINDING_REQUIRED",
    }
)


class PreBacktestValidation:
    def __init__(self, design_execution):
        if type(design_execution) is not DesignExecution:
            raise TypeError("PRE_BACKTEST_DESIGN_EXECUTION_REQUIRED")
        self.design = design_execution
        self.journal = design_execution.journal

    def _evaluate(self, conn, execution_id):
        decision = {
            "protocol": VERSION,
            "kind": KIND,
            "scope": SCOPE,
            "execution_id": execution_id,
            "admitted": False,
            "authorizes_execution": False,
            "state": "BLOCKED",
            "projection_fingerprint": None,
        }
        try:
            outcome, (binding, cap) = self.design.inspect(execution_id, admission_connection=conn)
        except (ValueError, KeyError, TypeError) as exc:
            reason = (
                "DESIGN_EXECUTION_NOT_FOUND"
                if type(exc) is ValueError and exc.args == ("DESIGN_EXECUTION_NOT_FOUND",)
                else "DESIGN_EVIDENCE_INCONSISTENT"
            )
            return {**decision, "reason": reason}, False

        decision.update(
            request_id=binding.request_id,
            candidate_id=binding.candidate_id,
            design_binding_sha=binding.digest(),
            input_binding_sha=binding.input_binding_sha,
            admission_decision_ref=binding.admission_decision_ref,
            capabilities_sha=binding.capabilities_sha,
            specification_sha=outcome["specification_sha"],
            manifest_sha=outcome["manifest_sha"],
            design_state=outcome["state"],
        )
        if outcome["state"] == "UNKNOWN":
            return {**decision, "reason": "DESIGN_RECONCILIATION_REQUIRED"}, False
        if outcome["state"] != "SPECIFICATION_PREPARED":
            if outcome["state"] == "NEEDS_REVIEW":
                decision["state"] = "NEEDS_REVIEW"
            return {**decision, "reason": "DESIGN_NOT_PREPARED"}, True

        spec = strict_json(
            canonical(outcome["result"]["specification"]).encode(), StrategySpecification
        )
        decision["manifest_fingerprint"] = spec.manifest.fingerprint()
        try:
            projected = projection(spec, cap)
        except ValidationError:
            return {
                **decision,
                "state": "NEEDS_REVIEW",
                "reason": "MOTOR_SCHEMA_INCOMPATIBLE",
            }, True
        except ValueError as exc:
            code = str(exc)
            if code in PROFILE_REJECTIONS:
                return {**decision, "state": "NEEDS_REVIEW", "reason": code}, True
            if code in PROJECTION_INCONSISTENCIES:
                return {
                    **decision,
                    "reason": "PROJECTION_EVIDENCE_INCONSISTENT",
                    "detail": code,
                }, True
            raise
        return {
            **decision,
            "state": "PREPARED",
            "admitted": True,
            "reason": "DECLARATIVELY_COMPATIBLE",
            "projection_fingerprint": identity("PreBacktestProjection", projected),
        }, True

    @staticmethod
    def _check_execution_id(execution_id):
        if type(execution_id) is not str or re.fullmatch(r"[a-f0-9]{64}", execution_id) is None:
            raise ValueError("PRE_BACKTEST_EXECUTION_ID_INVALID")

    def _decision_in(self, conn, execution_id, *, create):
        self._check_execution_id(execution_id)
        decision, durable = self._evaluate(conn, execution_id)
        if not durable:
            return {**decision, "decision_id": None}
        decision["decision_id"] = identity(
            "PreBacktestDecision", [VERSION, execution_id, decision["design_binding_sha"]]
        )
        saved = [
            event
            for event in _events(conn, decision["request_id"])
            if event.get("protocol") == VERSION
            and event.get("kind") == KIND
            and event.get("execution_id") == execution_id
        ]
        if saved:
            if len(saved) != 1 or saved[0] != decision:
                raise ValueError("PRE_BACKTEST_DECISION_CONTRADICTION")
            return saved[0]
        if not create:
            return None
        self.journal.event(conn, decision["request_id"], decision)
        return decision

    def _decision(self, execution_id, *, create):
        store = self.journal.store
        with store.transaction() if create else store.connection() as conn:
            if not create:
                conn.execute("BEGIN")
            return self._decision_in(conn, execution_id, create=create)

    def admit(self, execution_id):
        """Evaluate explicitly and return favorable evidence only after commit."""
        return self._decision(execution_id, create=True)

    def inspect(self, execution_id):
        """Consult a persisted decision without creating a Journal event."""
        return self._decision(execution_id, create=False)
