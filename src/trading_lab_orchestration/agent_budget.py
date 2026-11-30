"""Simulation-only guard over the canonical Budget tables, not a second ledger."""

from datetime import UTC, datetime
from uuid import uuid4

from trading_lab_agents.coordination_models import SyntheticQuote
from trading_lab_catalog.verification import parse, sha

from .agent_store import SimulationWorkspace
from .audit_model import Budget
from .contracts import canonical
from .store import utc_now

PREFIX = "TLAgents.simulation/1.0:"
ROLES = {"RESEARCH", "DESIGN", "AUDIT"}


class BudgetQuoteOverrun(ValueError):
    """Known settled spend, not an unknown bill or permission to resume."""

    code = "GUARANTEED_QUOTE_EXCEEDED"

    def __init__(self, charges):
        super().__init__(self.code)
        self.diagnostic = {
            "schema_version": "1.0",
            "kind": "SIMULATED_GUARANTEED_QUOTE_OVERRUN",
            "error_code": self.code,
            "currency_unit": "EUR_CENT",
            "bound_semantics": "EXACT_SYNTHETIC_QUOTE_MAXIMUM",
            "known_overrun_count": len(charges),
            "charges": charges[:20],
            "diagnostic_subset": len(charges) > 20,
            "action": "OPERATOR_REVIEW_REQUIRED_NO_RESUMPTION_IMPLEMENTED",
        }


class SimulationBudget:
    """No transport, real tariff, model or credentials can be selected here.

    Additional limits execute in the same BEGIN IMMEDIATE as the existing global
    availability check/reservation. Purpose is derived by trusted code only.
    """

    def __init__(self, workspace, *, ledger=None):
        if type(workspace) is not SimulationWorkspace:
            raise TypeError("SIMULATION_WORKSPACE_REQUIRED")
        if ledger is not None and ledger != workspace.ledger.path:
            raise ValueError("ALTERNATIVE_LEDGER_FORBIDDEN")
        self.workspace = workspace
        self.budget = Budget(workspace.ledger)

    @staticmethod
    def prefix(request_id):
        return PREFIX + sha(request_id.encode()) + ":"

    def reserve(self, request_id, stage, operation_key, quote):
        self.workspace.check()
        self._canonical()
        if stage not in ROLES or type(operation_key) is not str or len(operation_key) != 64:
            raise ValueError("BUDGET_PURPOSE_FORBIDDEN")
        quote = SyntheticQuote.model_validate_json(canonical(quote.model_dump(mode="json")))
        if datetime.fromisoformat(quote.expires_utc.replace("Z", "+00:00")) <= datetime.now(UTC):
            raise ValueError("SYNTHETIC_PRICE_EXPIRED")
        prefix = self.prefix(request_id)
        purpose = prefix + stage + ":" + operation_key
        store = self.budget.store
        with store.transaction() as c:
            self._raise_overruns(c)
            old = c.execute("SELECT * FROM api_calls WHERE purpose=?", (purpose,)).fetchall()
            if old:
                if len(old) != 1 or old[0]["reserved_cents"] != quote.maximum_cents:
                    raise ValueError("BUDGET_RESERVATION_CONFLICT")
                return old[0]["call_id"]
            # Includes settled reservations and all months: no reset by role/month.
            rows = c.execute(
                "SELECT * FROM api_calls WHERE substr(purpose,1,?)=?", (len(prefix), prefix)
            ).fetchall()
            if (
                len(rows) >= 3
                or sum(max(row["reserved_cents"], row["actual_cents"] or 0) for row in rows)
                + quote.maximum_cents
                > 15
            ):
                raise ValueError("RESEARCH_BUDGET_EXHAUSTED")
            month = self.budget.month()
            available = Budget._available(c, month)
            if available - quote.maximum_cents < 400:
                raise ValueError("ORDINARY_ADMISSION_1600_CENTS_LIMIT")
            call_id = "call_" + uuid4().hex
            c.execute(
                """INSERT INTO api_calls(call_id,month,provider,purpose,reserved_cents,
                status,created_at_utc) VALUES(?,?,?, ?,?,'RESERVED',?)""",
                (
                    call_id,
                    month,
                    "SIMULATED_ONLY",
                    purpose,
                    quote.maximum_cents,
                    utc_now(),
                ),
            )
        return call_id

    def pending(self, call_id):
        self._canonical()
        self.budget.settle(call_id, None, "SIMULATED_USAGE_PENDING_INDEPENDENT_FIXTURE_BILLING")

    def reconcile(self, call_id, cents, proof, *, invoice_bytes=None):
        """Host attestation, optionally checked against captured synthetic invoice bytes.

        A SHA alone is not authentication. The existing proof remains a trusted
        Python host attestation; supplying bytes additionally verifies its hash,
        strict JSON and financial identity without opening arbitrary locators.
        """
        self._canonical()
        if type(proof) is not dict or set(proof) != {
            "mode",
            "call_id",
            "actual_cents",
            "source_sha256",
        }:
            raise ValueError("SYNTHETIC_BILLING_PROOF_REQUIRED")
        if (
            proof["mode"] != "SIMULATED_INDEPENDENT_BILLING"
            or proof["call_id"] != call_id
            or proof["actual_cents"] != cents
            or type(cents) is not int
            or type(proof["actual_cents"]) is not int
            or cents < 0
        ):
            raise ValueError("SYNTHETIC_BILLING_IDENTITY_MISMATCH")
        from pydantic import TypeAdapter

        from trading_lab_agents.models import SHA

        TypeAdapter(SHA).validate_python(proof["source_sha256"], strict=True)
        if invoice_bytes is not None:
            if type(invoice_bytes) is not bytes or len(invoice_bytes) > 65536:
                raise ValueError("SYNTHETIC_INVOICE_LIMIT")
            if sha(invoice_bytes) != proof["source_sha256"]:
                raise ValueError("BILLING_SOURCE_HASH_MISMATCH")
            invoice = parse(invoice_bytes)
            if (
                type(invoice) is not dict
                or set(invoice) - {"kind", "mode", "call_id", "actual_cents", "not_real_billing"}
                or ("kind" in invoice) == ("mode" in invoice)
                or invoice.get("kind", invoice.get("mode")) != "SYNTHETIC_INDEPENDENT_INVOICE"
                or invoice.get("call_id") != call_id
                or type(invoice.get("actual_cents")) is not int
                or invoice["actual_cents"] != cents
                or ("not_real_billing" in invoice and invoice["not_real_billing"] is not True)
            ):
                raise ValueError("SYNTHETIC_INVOICE_IDENTITY_MISMATCH")
        with self.budget.store.connection() as c:
            row = c.execute("SELECT * FROM api_calls WHERE call_id=?", (call_id,)).fetchone()
        encoded = canonical(proof)
        if (
            row is None
            or not row["purpose"].startswith(PREFIX)
            or row["provider"] != "SIMULATED_ONLY"
        ):
            raise ValueError("FOREIGN_BILLING_CALL")
        self._guaranteed_limit(row)
        if row["status"] == "SETTLED":
            if row["actual_cents"] != cents or row["provenance"] != encoded:
                raise ValueError("BILLING_RECONCILIATION_CONFLICT")
            self._raise_overruns_for([row])
            return False
        if row["status"] != "UNKNOWN":
            raise ValueError("UNCERTAIN_RESERVATION_REQUIRES_REVIEW")
        settled = self.budget.settle(call_id, cents, encoded, expected_unknown=row["provenance"])
        with self.budget.store.connection() as c:
            saved = c.execute("SELECT * FROM api_calls WHERE call_id=?", (call_id,)).fetchone()
        if not settled:
            if saved["actual_cents"] != cents or saved["provenance"] != encoded:
                raise ValueError("BILLING_RECONCILIATION_CONFLICT")
        # The canonical settlement has committed BEFORE this diagnostic. Never
        # roll back, cap or erase the true charge to make the quote look valid.
        self._raise_overruns_for([saved])
        return settled

    def _guaranteed_limit(self, row):
        """Only this namespace reserves the exact guaranteed synthetic quote.

        Other canonical ledger protocols may use different reservation semantics.
        Coordinated calls additionally bind the amount to the immutable journal
        input/quote; standalone host fixtures use their canonical reservation.
        """
        bound = row["reserved_cents"]
        if type(bound) is not int or not 1 <= bound <= 5:
            raise ValueError("BUDGET_GUARANTEED_BOUND_INVALID")
        key = row["purpose"].rsplit(":", 1)[-1]
        with self.workspace.queue.connection() as c:
            op = c.execute(
                "SELECT * FROM agent_operations WHERE operation_key=?", (key,)
            ).fetchone()
        if op is not None:
            if sha(op["input_json"].encode()) != op["input_sha"] or row["purpose"] != (
                self.prefix(op["request_id"]) + op["stage"] + ":" + op["operation_key"]
            ):
                raise ValueError("BUDGET_CANONICAL_BINDING_CHANGED")
            frozen = parse(op["input_json"])["quote"]
            if (
                frozen is None
                or SyntheticQuote.model_validate_json(canonical(frozen)).maximum_cents != bound
            ):
                raise ValueError("BUDGET_GUARANTEED_BOUND_CHANGED")
        return bound

    def _raise_overruns_for(self, rows):
        charges = []
        for row in rows:
            bound = self._guaranteed_limit(row)
            if row["status"] == "SETTLED":
                if type(row["actual_cents"]) is not int:
                    raise ValueError("BUDGET_CANONICAL_CHARGE_INVALID")
                if row["actual_cents"] > bound:
                    charges.append(
                        {
                            "call_id": row["call_id"],
                            "month": row["month"],
                            "guaranteed_maximum_cents": bound,
                            "actual_cents": row["actual_cents"],
                            "status": "SETTLED",
                            "provenance_sha256": sha(row["provenance"].encode()),
                        }
                    )
        if charges:
            raise BudgetQuoteOverrun(charges)

    def _raise_overruns(self, c):
        rows = c.execute(
            """SELECT * FROM api_calls WHERE provider='SIMULATED_ONLY'
            AND substr(purpose,1,?)=? ORDER BY call_id""",
            (len(PREFIX), PREFIX),
        ).fetchall()
        self._raise_overruns_for(rows)

    def check_overruns(self):
        self._canonical()
        with self.budget.store.connection() as c:
            self._raise_overruns(c)

    def _canonical(self):
        expected = self.workspace.root / "accounting/global-api.sqlite3"
        if self.budget.store.path != expected or self.workspace.ledger.path != expected:
            raise ValueError("ALTERNATIVE_LEDGER_FORBIDDEN")

    def attributable(self, request_id):
        self._canonical()
        prefix = self.prefix(request_id)
        with self.budget.store.connection() as c:
            rows = c.execute(
                """SELECT call_id,month,provider,purpose,reserved_cents,status,
                actual_cents,provenance
                FROM api_calls WHERE substr(purpose,1,?)=? ORDER BY call_id""",
                (len(prefix), prefix),
            ).fetchall()
        return [dict(row) for row in rows]

    def clear(self):
        # Unknown spend from any purpose/month blocks even a notification draft.
        self._canonical()
        with self.budget.store.transaction() as c:
            self._raise_overruns(c)
            return Budget._available(c, self.budget.month())
