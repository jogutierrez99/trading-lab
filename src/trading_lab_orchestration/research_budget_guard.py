"""Canonical api_calls protection for the offline real-admission protocol exercise."""

from pathlib import Path
from uuid import uuid4

from trading_lab_catalog.verification import sha

from .audit_model import Budget
from .contracts import canonical
from .store import utc_now

PREFIX = "TLAgents.real-research/1.0:"
PROVIDER = "OPENAI_OFFLINE_ADMISSION"


def copy_binding(workspace):
    files = []
    for store in (workspace.queue, workspace.ledger):
        path = store.path.resolve(strict=True)
        stat = path.stat()
        if not stat.st_ino:
            raise ValueError("UNVERIFIABLE_COPY_IDENTITY")
        files.append([str(path), stat.st_dev, stat.st_ino])
    return sha(canonical([workspace.identity, files]).encode())


def verify_ledger(c, workspace):
    path = Path(c.execute("PRAGMA database_list").fetchone()[2])
    if not path.samefile(workspace.ledger.path) or [
        r[0] for r in c.execute("SELECT binding FROM admission_copy_identity")
    ] != [copy_binding(workspace)]:
        raise ValueError("ADMISSION_COPY_IDENTITY_MISMATCH")


def install_guards(c, binding):
    # Versioned columns are NULL on all historic rows. All canonical writers,
    # including old clients, encounter the same insertion guard after an overrun.
    c.execute("ALTER TABLE api_calls ADD COLUMN admission_quote TEXT")
    c.execute("CREATE TABLE admission_copy_identity(binding TEXT PRIMARY KEY NOT NULL)")
    c.execute("""CREATE TABLE admission_incidents(
        call_id TEXT NOT NULL REFERENCES api_calls(call_id),
        evidence_sha TEXT NOT NULL, kind TEXT NOT NULL,
        proof TEXT NOT NULL, created_at_utc TEXT NOT NULL,
        PRIMARY KEY(call_id,evidence_sha))""")
    for action in ("UPDATE", "DELETE"):
        c.execute(f"""CREATE TRIGGER admission_incidents_{action} BEFORE {action}
            ON admission_incidents BEGIN SELECT RAISE(ABORT,'IMMUTABLE_BILLING_INCIDENT'); END""")
    c.execute("INSERT INTO admission_copy_identity VALUES(?)", (binding,))
    for action in ("INSERT", "UPDATE", "DELETE"):
        c.execute(f"""CREATE TRIGGER immutable_binding_{action} BEFORE {action}
            ON admission_copy_identity BEGIN SELECT RAISE(ABORT,'IMMUTABLE_LEDGER_BINDING'); END""")
    c.execute("""CREATE UNIQUE INDEX one_admission_charge ON api_calls(purpose)
        WHERE admission_quote IS NOT NULL""")
    c.execute("""CREATE TRIGGER admission_global_incident BEFORE INSERT ON api_calls
        WHEN EXISTS(SELECT 1 FROM api_calls WHERE admission_quote IS NOT NULL
        AND status='SETTLED' AND actual_cents>reserved_cents)
        OR EXISTS(SELECT 1 FROM admission_incidents)
        BEGIN SELECT RAISE(ABORT,'REAL_COST_BOUND_EXCEEDED'); END""")
    c.execute(f"""CREATE TRIGGER admission_quote_required BEFORE INSERT ON api_calls
        WHEN (substr(NEW.purpose,1,{len(PREFIX)})='{PREFIX}') != (NEW.admission_quote IS NOT NULL)
        OR (NEW.admission_quote IS NOT NULL AND (NEW.provider!='{PROVIDER}' OR
        NEW.status!='RESERVED' OR NEW.actual_cents IS NOT NULL
            OR NEW.reserved_cents NOT BETWEEN 1 AND 5
        OR json_extract(NEW.admission_quote,'$.bound.calculation.R_cents')
            IS NOT NEW.reserved_cents))
        BEGIN SELECT RAISE(ABORT,'INVALID_ADMISSION_QUOTE'); END""")
    c.execute("""CREATE TRIGGER admission_immutable BEFORE UPDATE OF
        call_id,month,provider,purpose,reserved_cents,created_at_utc,admission_quote ON api_calls
        WHEN OLD.admission_quote IS NOT NULL OR NEW.admission_quote IS NOT NULL
        BEGIN SELECT RAISE(ABORT,'IMMUTABLE_ADMISSION_QUOTE'); END""")
    c.execute("""CREATE TRIGGER admission_charge_delete BEFORE DELETE ON api_calls
        WHEN OLD.admission_quote IS NOT NULL BEGIN SELECT RAISE(ABORT,'IMMUTABLE_CHARGE'); END""")
    c.execute("""CREATE TRIGGER admission_settlement
        BEFORE UPDATE OF status,actual_cents,provenance ON api_calls
        WHEN OLD.admission_quote IS NOT NULL AND NOT (
          (OLD.status='RESERVED' AND NEW.status='UNKNOWN' AND NEW.actual_cents IS NULL)
          OR (OLD.status='UNKNOWN' AND NEW.status='SETTLED' AND typeof(NEW.actual_cents)='integer'
          AND NEW.provenance IS NOT NULL
              AND json_extract(NEW.provenance,'$.kind') IS 'OFFLINE_BILLING_EVIDENCE'
          AND json_extract(NEW.provenance,'$.call_id') IS NEW.call_id
          AND json_extract(NEW.provenance,'$.actual_cents') IS NEW.actual_cents))
        BEGIN SELECT RAISE(ABORT,'INVALID_ADMISSION_SETTLEMENT'); END""")


def reserve_offline(c, permit, bound):
    cents = bound.calculation["R_cents"]
    prefix = PREFIX + sha(permit.slot.origin_key.encode()) + ":"
    purpose = prefix + permit.slot.slot_key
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
    month = Budget.month()
    if Budget._available(c, month) - cents < 400:
        raise ValueError("INSUFFICIENT_ORDINARY_BUDGET")
    rows = c.execute(
        "SELECT reserved_cents,actual_cents FROM api_calls WHERE substr(purpose,1,?)=?",
        (len(prefix), prefix),
    ).fetchall()
    if len(rows) >= 3 or sum(max(r[0], r[1] or 0) for r in rows) + cents > 15:
        raise ValueError("RESEARCH_BUDGET_EXHAUSTED")
    call_id = "call_" + uuid4().hex
    quote = canonical(
        {"permit_sha": permit.digest(), "bound": bound.model_dump(), "mode": "OFFLINE_ONLY"}
    )
    c.execute(
        """INSERT INTO api_calls(call_id,month,provider,purpose,reserved_cents,status,
        created_at_utc,admission_quote) VALUES(?,?,?,?,?,'RESERVED',?,?)""",
        (call_id, month, PROVIDER, purpose, cents, utc_now(), quote),
    )
    return call_id
