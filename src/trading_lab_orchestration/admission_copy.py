"""Explicit offline migration. The destination must be a newly created disposable workspace."""

from .agent_store import EXTENSION, SimulationWorkspace
from .processes import coordinator_lock

VERSION = "TLAgents.coordination/1.2"
COLUMNS = "reference,request_id,scope,binding_sha,actor,mode,created"

PERMISSIONS = """
CREATE TABLE next_permissions(
 reference TEXT PRIMARY KEY NOT NULL,request_id TEXT NOT NULL REFERENCES agent_requests,
 scope TEXT NOT NULL,binding_sha TEXT NOT NULL,actor TEXT NOT NULL,mode TEXT NOT NULL,
 created TEXT NOT NULL, permit_kind TEXT,permit_json TEXT,permit_sha TEXT,
 parent_permission_ref TEXT REFERENCES next_permissions(reference),
 CHECK((mode='SIMULATED_ONLY' AND permit_kind IS NULL AND permit_json IS NULL
 AND permit_sha IS NULL AND parent_permission_ref IS NULL)
 OR (mode='OPENAI_REAL_ONCE' AND scope='RESEARCH' AND permit_kind IS NOT NULL
 AND permit_json IS NOT NULL AND permit_sha IS NOT NULL AND
 ((permit_kind='COUNT_ONLY' AND parent_permission_ref IS NULL) OR
 (permit_kind='GENERATE_ONCE' AND parent_permission_ref IS NOT NULL)))))
"""


def migrate_disposable_copy(source, destination, *, fault=None):
    if type(source) is not SimulationWorkspace:
        raise ValueError("DISPOSABLE_SOURCE_REQUIRED")
    source.check()
    copy = SimulationWorkspace.create(destination)
    # Legacy budget writers use SQLite directly. Hold both writer locks while
    # separate read connections take the backups. Neither source receives DDL/DML.
    with (
        coordinator_lock(source.root / "agents.lock"),
        source.queue.transaction(),
        source.ledger.transaction(),
    ):
        for original, target in ((source.queue, copy.queue), (source.ledger, copy.ledger)):
            with original.connection() as old, target.connection() as new:
                old.backup(new)
    # Only the private destination is modified. Reopen requires BOTH the journal
    # version and ledger guards, including after a crash between database commits.
    from .research_budget_guard import copy_binding, install_guards

    binding = copy_binding(copy)

    with copy.queue.connection() as c:
        c.execute("PRAGMA foreign_keys=OFF")
        c.execute("BEGIN IMMEDIATE")
        try:
            if [r[0] for r in c.execute("SELECT version FROM agent_extension")] != [EXTENSION]:
                raise ValueError("UNSUPPORTED_SOURCE_EXTENSION")
            if c.execute(
                "SELECT 1 FROM agent_operations WHERE status IN ('RESERVED','INTENT','UNKNOWN')"
            ).fetchone():
                raise ValueError("ACTIVE_SOURCE_OPERATIONS")
            preserved = {}
            for table, columns in (
                ("agent_permissions", COLUMNS),
                ("agent_operations", "*"),
                ("agent_events", "event_id,request_id,payload,payload_sha,created"),
                ("agent_compatibility_attempts", "*"),
                ("agent_requests", "*"),
            ):
                preserved[(table, columns)] = [
                    tuple(r) for r in c.execute(f"SELECT {columns} FROM {table} ORDER BY rowid")
                ]
            triggers = [
                r[0]
                for r in c.execute("""SELECT sql FROM sqlite_master WHERE type='trigger'
                AND (tbl_name='agent_permissions' OR name='agent_extension_UPDATE')""")
            ]
            c.execute(PERMISSIONS)
            c.execute(
                f"INSERT INTO next_permissions({COLUMNS}) SELECT {COLUMNS} FROM agent_permissions"
            )
            c.execute("DROP TABLE agent_permissions")
            c.execute("ALTER TABLE next_permissions RENAME TO agent_permissions")
            c.execute("""CREATE UNIQUE INDEX one_real_permit
                ON agent_permissions(request_id,scope,permit_kind)
                WHERE mode='OPENAI_REAL_ONCE'""")
            c.execute("""CREATE TRIGGER generate_parent BEFORE INSERT ON agent_permissions
                WHEN NEW.permit_kind='GENERATE_ONCE' AND NOT EXISTS(SELECT 1 FROM agent_permissions
                WHERE reference=NEW.parent_permission_ref AND request_id=NEW.request_id
                    AND permit_kind='COUNT_ONLY')
                BEGIN SELECT RAISE(ABORT,'COUNT_PARENT_REQUIRED'); END""")
            for column in (
                "protocol TEXT",
                "slot_key TEXT",
                "phase TEXT",
                "event_kind TEXT",
                "event_key TEXT",
                "permission_ref TEXT REFERENCES agent_permissions(reference)",
                "parent_event_id INTEGER REFERENCES agent_events(event_id)",
            ):
                c.execute(f"ALTER TABLE agent_events ADD COLUMN {column}")
            c.execute("CREATE UNIQUE INDEX real_event_key ON agent_events(event_key)")
            c.execute("""CREATE UNIQUE INDEX one_phase_milestone
                ON agent_events(slot_key,event_kind)
                WHERE event_kind IS NOT NULL AND event_kind!='RECORD'""")
            c.execute("""CREATE UNIQUE INDEX one_count_result ON agent_events(slot_key)
                WHERE event_kind IN ('COUNT_VALID','COUNT_UNCERTAIN','COUNT_REJECTED')""")
            c.execute("""CREATE TRIGGER phase_binding BEFORE INSERT ON agent_events
                WHEN NEW.protocol IS NOT NULL
                    AND (NEW.protocol!='TLAgents.RealResearchAdmission/1.1'
                OR NEW.slot_key IS NULL OR NEW.event_kind IS NULL OR NEW.event_key IS NULL
                OR NEW.phase IS NOT CASE WHEN NEW.event_kind LIKE 'GENERATE_%'
                    OR NEW.event_kind IN ('LEDGER_BOUND','BILLING_SETTLED')
                    THEN 'GENERATE' ELSE 'COUNT' END
                OR (NEW.permission_ref IS NOT NULL AND NOT EXISTS
                (SELECT 1 FROM agent_permissions WHERE reference=NEW.permission_ref
                AND request_id=NEW.request_id AND mode='OPENAI_REAL_ONCE'))
                OR (NEW.parent_event_id IS NOT NULL AND NOT EXISTS
                (SELECT 1 FROM agent_events WHERE event_id=NEW.parent_event_id
                AND slot_key=NEW.slot_key AND request_id=NEW.request_id)))
                BEGIN SELECT RAISE(ABORT,'PHASE_BINDING_INVALID'); END""")
            c.execute("DROP TRIGGER agent_extension_UPDATE")
            c.execute("""CREATE TRIGGER admission_freeze_guard BEFORE INSERT ON agent_events
                WHEN NEW.protocol IS NOT NULL AND (
                NEW.event_kind NOT IN ('RESEARCH_INPUTS_FROZEN','COUNT_AUTHORIZED','COUNT_INTENT',
                  'COUNT_VALID','COUNT_UNCERTAIN','GENERATE_AUTHORIZED','GENERATE_RESERVATION_PLAN',
                  'LEDGER_BOUND','GENERATE_INTENT','GENERATE_RESULT','ECONOMIC_RECORDS',
                  'BILLING_SETTLED')
                OR (NEW.event_kind IN ('COUNT_INTENT','GENERATE_INTENT') AND NOT EXISTS
                  (SELECT 1 FROM agent_operations WHERE operation_key=NEW.slot_key AND
                  stage='RESEARCH' AND revision=1 AND status='RESERVED'
                      AND request_id=NEW.request_id))
                OR (NEW.event_kind NOT IN ('RESEARCH_INPUTS_FROZEN','ECONOMIC_RECORDS') AND
                  NOT EXISTS(SELECT 1 FROM agent_permissions WHERE reference=NEW.permission_ref
                    AND permit_kind=CASE WHEN NEW.phase='COUNT' THEN 'COUNT_ONLY'
                        ELSE 'GENERATE_ONCE' END))
                OR (NEW.event_kind!='RESEARCH_INPUTS_FROZEN' AND NOT EXISTS
                  (SELECT 1 FROM agent_events WHERE event_id=NEW.parent_event_id AND event_kind=
                   CASE NEW.event_kind WHEN 'COUNT_AUTHORIZED' THEN 'RESEARCH_INPUTS_FROZEN'
                   WHEN 'COUNT_INTENT' THEN 'COUNT_AUTHORIZED'
                       WHEN 'COUNT_VALID' THEN 'COUNT_INTENT'
                   WHEN 'COUNT_UNCERTAIN' THEN 'COUNT_INTENT'
                       WHEN 'ECONOMIC_RECORDS' THEN 'COUNT_VALID'
                   WHEN 'GENERATE_AUTHORIZED' THEN 'COUNT_VALID'
                   WHEN 'GENERATE_RESERVATION_PLAN' THEN 'GENERATE_AUTHORIZED'
                   WHEN 'LEDGER_BOUND' THEN 'GENERATE_RESERVATION_PLAN'
                       WHEN 'GENERATE_INTENT' THEN 'LEDGER_BOUND'
                       WHEN 'GENERATE_RESULT' THEN 'GENERATE_INTENT'
                       WHEN 'BILLING_SETTLED' THEN 'GENERATE_INTENT' END)))
                BEGIN SELECT RAISE(ABORT,'INVALID_PHASE_ORDER'); END""")
            c.execute("""CREATE TRIGGER admission_root_status
                BEFORE UPDATE OF status ON agent_operations
                WHEN EXISTS(SELECT 1 FROM agent_permissions WHERE reference=OLD.permission
                AND mode='OPENAI_REAL_ONCE') AND NOT (
                   (OLD.status='RESERVED' AND NEW.status='INTENT' AND EXISTS(
                    SELECT 1 FROM agent_events WHERE slot_key=OLD.operation_key
                    AND event_kind='GENERATE_INTENT'))
                   OR (OLD.status='INTENT' AND NEW.status IN ('COMPLETE','BLOCKED','UNKNOWN')
                    AND EXISTS(SELECT 1 FROM agent_events WHERE slot_key=OLD.operation_key
                    AND event_kind='GENERATE_RESULT'
                    AND json_extract(payload,'$.status') IS NEW.status
                    AND json_extract(payload,'$.result_sha') IS NEW.result_sha
                    AND json_extract(payload,'$.receipt_sha') IS NEW.receipt_sha)))
                BEGIN SELECT RAISE(ABORT,'TYPED_PHASE_REQUIRED'); END""")
            c.execute("ALTER TABLE agent_extension ADD COLUMN copy_binding TEXT")
            c.execute("UPDATE agent_extension SET version=?,copy_binding=?", (VERSION, binding))
            for sql in triggers:
                c.execute(sql)
            if fault:
                fault()
            for (table, columns), rows in preserved.items():
                if rows != [
                    tuple(r) for r in c.execute(f"SELECT {columns} FROM {table} ORDER BY rowid")
                ]:
                    raise ValueError("MIGRATION_DATA_MISMATCH")
            if (
                c.execute("PRAGMA foreign_key_check").fetchall()
                or c.execute("PRAGMA integrity_check").fetchone()[0] != "ok"
            ):
                raise ValueError("INVALID_MIGRATION")
            c.commit()
        except BaseException:
            c.rollback()
            raise
    with copy.ledger.transaction() as c:
        install_guards(c, binding)
    return SimulationWorkspace(destination, admission_copy=True)
