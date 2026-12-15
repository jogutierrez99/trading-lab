"""Explicit simulation extension of the existing v7 Store. No automatic migration."""

from pathlib import Path
from uuid import uuid4

from trading_lab_catalog.verification import parse, sha

from .contracts import canonical
from .store import APPLICATION_ID, Store, utc_now

EXTENSION = "TLAgents.coordination/1.1"
STAGES = {
    "RESEARCH",
    "DESIGN",
    "IMPLEMENTATION",
    "BACKTEST",
    "AUDIT",
    "AUDIT_PRIMARY",
    "BILLING",
    "NOTICE",
    "CLOSED",
}
SCOPES = {
    "RESEARCH",
    "DESIGN",
    "IMPLEMENTATION",
    "BACKTEST",
    "AUDIT",
    "AUDIT_PRIMARY",
    "BILLING",
    "NOTICE",
    "RECONCILE",
}


def safe_path(root, path):
    root, path = Path(root).absolute(), Path(path).absolute()
    if ".." in root.parts or ".." in path.parts or not path.is_relative_to(root):
        raise ValueError("SIMULATION_PATH_ESCAPE")
    for part in (path, *path.parents):
        if part.exists() or part.is_symlink():
            stat = part.lstat()
            if (
                part.is_symlink()
                or getattr(part, "is_junction", lambda: False)()
                or (getattr(stat, "st_file_attributes", 0) & 0x400)
            ):
                raise ValueError("SIMULATION_LINKED_PATH")
            if part.is_file() and stat.st_nlink != 1:
                raise ValueError("SIMULATION_HARDLINK")
    return path


class SimulationWorkspace:
    """Only an exclusively created disposable directory is initialized here.

    The host is trusted; this is not isolation against malicious Python/OS users.
    Reopen never initializes or migrates an existing database.
    """

    @classmethod
    def create(cls, root):
        return cls._create(root, historical=False)

    @classmethod
    def create_historical_research(cls, root):
        """Create a dedicated historical research workspace with simulated providers."""
        return cls._create(root, historical=True)

    @classmethod
    def _create(cls, root, *, historical):
        root = safe_path(root, root)
        root.mkdir(parents=True, exist_ok=False)
        marker = {"mode": "SIMULATION_ONLY", "identity": uuid4().hex}
        if historical:
            marker["research_scope"] = "DECLARED_RESEARCH_PERIODS"
        marker = canonical(marker)
        (root / "simulation.json").write_text(marker, encoding="utf-8")
        queue = Store(root / "control/coordinator.sqlite3")
        Store(root / "accounting/global-api.sqlite3")
        install(queue)
        return cls(root)

    def __init__(self, root, *, admission_copy=False):
        self.root = safe_path(root, root)
        marker = safe_path(self.root, self.root / "simulation.json")
        data = parse(marker.read_bytes())
        historical_scope = data.get("research_scope")
        allowed = {"mode", "identity"}
        if historical_scope == "DECLARED_RESEARCH_PERIODS" and not admission_copy:
            allowed.add("research_scope")
        if set(data) != allowed or data["mode"] != "SIMULATION_ONLY":
            raise ValueError("SIMULATION_MARKER_REQUIRED")
        self.historical_research = historical_scope == "DECLARED_RESEARCH_PERIODS"
        self.identity = sha(marker.read_bytes())
        self.queue = existing(self.root, self.root / "control/coordinator.sqlite3")
        self.ledger = existing(self.root, self.root / "accounting/global-api.sqlite3")
        with self.queue.connection() as c:
            versions = [r[0] for r in c.execute("SELECT version FROM agent_extension")]
            expected = "TLAgents.coordination/1.2" if admission_copy else EXTENSION
            if versions != [expected]:
                raise ValueError("SIMULATION_EXTENSION_UNKNOWN")
            if admission_copy:
                from .research_budget_guard import copy_binding, verify_ledger

                if c.execute("SELECT copy_binding FROM agent_extension").fetchone()[0] != (
                    copy_binding(self)
                ):
                    raise ValueError("ADMISSION_COPY_IDENTITY_MISMATCH")
        if admission_copy:
            with self.ledger.connection() as c:
                names = {
                    row[0]
                    for row in c.execute("SELECT name FROM sqlite_master WHERE type='trigger'")
                }
                if (
                    not {
                        "admission_global_incident",
                        "admission_quote_required",
                        "admission_immutable",
                        "admission_charge_delete",
                        "admission_settlement",
                    }
                    <= names
                    or not c.execute(
                        "SELECT 1 FROM sqlite_master WHERE type='table' "
                        "AND name='admission_incidents'"
                    ).fetchone()
                ):
                    raise ValueError("ADMISSION_COPY_INCOMPLETE")
                verify_ledger(c, self)

    def check(self):
        for path in (self.queue.path, self.ledger.path):
            safe_path(self.root, path)
        if sha((self.root / "simulation.json").read_bytes()) != self.identity:
            raise ValueError("SIMULATION_IDENTITY_CHANGED")


def existing(root, path):
    from .readonly import ReadOnlyStore

    path = safe_path(root, path)
    reader = ReadOnlyStore(path)
    with reader.connection() as c:
        if c.execute("PRAGMA user_version").fetchone()[0] != 7:
            raise ValueError("EXISTING_V7_REQUIRED")
        if c.execute("PRAGMA application_id").fetchone()[0] != APPLICATION_ID:
            raise ValueError("ORCHESTRATION_IDENTITY_REQUIRED")
        if c.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise ValueError("CORRUPT_SIMULATION_STORE")
        if c.execute("PRAGMA foreign_key_check").fetchall():
            raise ValueError("INVALID_SIMULATION_RELATIONS")
    # Deliberately bypass the initializing constructor after read-only verification.
    store = object.__new__(Store)
    store.path = path
    return store


def install(store, *, operational=False):
    """Add pre-admission tables transactionally; preserve core schema version 7."""
    with store.transaction() as c:
        if c.execute("PRAGMA user_version").fetchone()[0] != 7:
            raise ValueError("EXISTING_V7_REQUIRED")
        if c.execute("SELECT 1 FROM sqlite_master WHERE name='agent_extension'").fetchone():
            raise ValueError("EXTENSION_ALREADY_INSTALLED")
        for sql in (
            "CREATE TABLE agent_extension(version TEXT PRIMARY KEY)",
            """CREATE TABLE agent_requests(
                request_id TEXT PRIMARY KEY, origin_key TEXT NOT NULL UNIQUE,
                admission_sha TEXT NOT NULL, payload TEXT NOT NULL, created TEXT NOT NULL)""",
            (
                """CREATE TABLE agent_permissions(
                reference TEXT PRIMARY KEY, request_id TEXT NOT NULL REFERENCES agent_requests,
                scope TEXT NOT NULL, binding_sha TEXT NOT NULL, actor TEXT NOT NULL,
                mode TEXT NOT NULL CHECK(mode IN ('SIMULATED_ONLY','OPERATIONAL_PREPARE')),
                created TEXT NOT NULL, permit_kind TEXT, permit_json TEXT, permit_sha TEXT,
                parent_permission_ref TEXT REFERENCES agent_permissions(reference),
                source TEXT, host_evidence_sha TEXT,
                CHECK((mode='SIMULATED_ONLY' AND permit_kind IS NULL AND permit_json IS NULL
                    AND permit_sha IS NULL AND parent_permission_ref IS NULL AND source IS NULL
                    AND host_evidence_sha IS NULL)
                 OR (mode='OPERATIONAL_PREPARE' AND scope='RESEARCH'
                    AND permit_kind IN ('COUNT_ONLY','GENERATE_ONCE')
                    AND permit_json IS NOT NULL AND permit_sha IS NOT NULL
                    AND source IN ('HOST_REVIEWED_REAL','SYNTHETIC_TEST')
                    AND host_evidence_sha IS NOT NULL
                    AND ((permit_kind='COUNT_ONLY' AND parent_permission_ref IS NULL)
                     OR (permit_kind='GENERATE_ONCE' AND parent_permission_ref IS NOT NULL)))))"""
                if operational
                else """CREATE TABLE agent_permissions(
                reference TEXT PRIMARY KEY, request_id TEXT NOT NULL REFERENCES agent_requests,
                scope TEXT NOT NULL, binding_sha TEXT NOT NULL, actor TEXT NOT NULL,
                mode TEXT NOT NULL CHECK(mode='SIMULATED_ONLY'), created TEXT NOT NULL)"""
            ),
            """CREATE TABLE agent_operations(
                operation_key TEXT PRIMARY KEY, request_id TEXT NOT NULL REFERENCES agent_requests,
                stage TEXT NOT NULL, revision INTEGER NOT NULL CHECK(revision BETWEEN 1 AND 3),
                input_sha TEXT NOT NULL, input_json TEXT NOT NULL,
                permission TEXT NOT NULL REFERENCES agent_permissions,
                status TEXT NOT NULL CHECK(status IN
                    ('RESERVED','INTENT','COMPLETE','BLOCKED','UNKNOWN')),
                context_hex TEXT, context_sha TEXT, result_json TEXT, result_sha TEXT,
                receipt_json TEXT, receipt_sha TEXT, created TEXT NOT NULL,
                UNIQUE(request_id,stage,revision))""",
            """CREATE TABLE agent_events(
                event_id INTEGER PRIMARY KEY, request_id TEXT NOT NULL REFERENCES agent_requests,
                payload TEXT NOT NULL, payload_sha TEXT NOT NULL, created TEXT NOT NULL)""",
            """CREATE TRIGGER agent_operation_identity BEFORE UPDATE OF
                operation_key,request_id,stage,revision,input_sha,input_json,permission,created
                ON agent_operations BEGIN SELECT RAISE(ABORT,'immutable agent operation'); END""",
            """CREATE TRIGGER agent_operation_final BEFORE UPDATE ON agent_operations
                WHEN OLD.status IN ('COMPLETE','BLOCKED')
                BEGIN SELECT RAISE(ABORT,'immutable agent result'); END""",
            """CREATE TRIGGER agent_operation_delete BEFORE DELETE ON agent_operations
                BEGIN SELECT RAISE(ABORT,'immutable operation history'); END""",
        ):
            c.execute(sql)
        for sql in (
            """CREATE TABLE agent_compatibility(
                reference TEXT PRIMARY KEY, request_id TEXT NOT NULL REFERENCES agent_requests,
                payload TEXT NOT NULL, evidence TEXT NOT NULL, evidence_sha TEXT NOT NULL)""",
            """CREATE TABLE agent_compatibility_attempts(
                attempt_id TEXT PRIMARY KEY REFERENCES attempts,
                reference TEXT NOT NULL REFERENCES agent_compatibility,
                permission TEXT NOT NULL UNIQUE REFERENCES agent_permissions)""",
        ):
            c.execute(sql)
        for table in ("agent_compatibility", "agent_compatibility_attempts"):
            for operation in ("UPDATE", "DELETE"):
                c.execute(
                    f"CREATE TRIGGER {table}_{operation} BEFORE {operation} ON {table} "
                    "BEGIN SELECT RAISE(ABORT,'immutable compatibility record'); END"
                )
        c.execute("INSERT INTO agent_extension VALUES(?)", (EXTENSION,))
        for table in ("agent_extension", "agent_requests", "agent_permissions", "agent_events"):
            for operation in ("UPDATE", "DELETE"):
                c.execute(
                    f"CREATE TRIGGER {table}_{operation} BEFORE {operation} ON {table} "
                    "BEGIN SELECT RAISE(ABORT,'immutable agent record'); END"
                )


class AgentJournal:
    def admit_operational_request(self, request_id, origin_key, *, body_sha, context_sha):
        from .operational_workspace import OperationalWorkspace

        if type(self.workspace) is not OperationalWorkspace:
            raise ValueError("OPERATIONAL_WORKSPACE_REQUIRED")
        if not all(
            type(value) is str and len(value) == 64 and all(c in "0123456789abcdef" for c in value)
            for value in (body_sha, context_sha)
        ):
            raise ValueError("OPERATIONAL_REFERENCE_INVALID")
        return self.admit(
            request_id,
            origin_key,
            {
                "kind": "OPERATIONAL_RESEARCH_REFERENCE",
                "body_sha": body_sha,
                "context_sha": context_sha,
            },
        )

    def operational_authority(self, *, host_verifier):
        from .operational_authority import OperationalAuthority

        return OperationalAuthority(self, host_verifier=host_verifier)

    def offline_admission(self, *, known_credentials=()):
        self._simulation_only()
        from .admission_phases import OfflineAdmission

        return OfflineAdmission(self, known_credentials=known_credentials)

    def __init__(self, workspace):
        from .operational_workspace import OperationalWorkspace

        if type(workspace) not in (SimulationWorkspace, OperationalWorkspace):
            raise TypeError("EXPLICIT_AGENT_WORKSPACE_REQUIRED")
        workspace.check()
        self.workspace, self.store = workspace, workspace.queue

    def _simulation_only(self):
        if type(self.workspace) is not SimulationWorkspace:
            raise ValueError("OPERATIONAL_DISPATCH_AND_PERMITS_CLOSED")

    def record_local_intent(self, request_id, attempt_id, payload):
        """Durable local-only intent. No capability, permission or transport."""
        from .operational_workspace import IDENTITY, OperationalWorkspace

        if type(self.workspace) is not OperationalWorkspace:
            raise ValueError("OPERATIONAL_WORKSPACE_REQUIRED")
        self.workspace.check()
        if type(attempt_id) is not str or not IDENTITY.fullmatch(attempt_id):
            raise ValueError("OPERATIONAL_ATTEMPT_ID_INVALID")
        if payload != {"kind": "SYNTHETIC_LOCAL_INTENT"}:
            raise ValueError("OPERATIONAL_LOCAL_INTENT_ONLY")
        encoded = canonical(payload)
        if len(encoded.encode()) > 65536:
            raise ValueError("OPERATIONAL_INTENT_LIMIT")
        digest = sha(encoded.encode())
        with self.store.transaction() as conn:
            if not conn.execute(
                "SELECT 1 FROM agent_requests WHERE request_id=?", (request_id,)
            ).fetchone():
                raise ValueError("OPERATIONAL_REQUEST_REQUIRED")
            old = conn.execute(
                "SELECT request_id,payload,payload_sha FROM operational_intents WHERE attempt_id=?",
                (attempt_id,),
            ).fetchone()
            if old:
                if tuple(old) != (request_id, encoded, digest):
                    raise ValueError("OPERATIONAL_ATTEMPT_CONFLICT")
                return False
            conn.execute(
                "INSERT INTO operational_intents VALUES(?,?,?,?,'INTENT',?)",
                (attempt_id, request_id, encoded, digest, utc_now()),
            )
            self.event(
                conn,
                request_id,
                {
                    "kind": "OPERATIONAL_LOCAL_INTENT",
                    "attempt_id": attempt_id,
                    "payload_sha": digest,
                    "dispatch": "CLOSED",
                },
            )
        return True

    def local_intent(self, attempt_id):
        from .operational_workspace import OperationalWorkspace

        if type(self.workspace) is not OperationalWorkspace:
            raise ValueError("OPERATIONAL_WORKSPACE_REQUIRED")
        self.workspace.check()
        with self.store.connection() as conn:
            row = conn.execute(
                "SELECT * FROM operational_intents WHERE attempt_id=?", (attempt_id,)
            ).fetchone()
        if row and sha(row["payload"].encode()) != row["payload_sha"]:
            raise ValueError("OPERATIONAL_INTENT_CORRUPT")
        return dict(row) if row else None

    def admit(self, request_id, origin_key, payload):
        from .operational_workspace import OperationalWorkspace

        if type(self.workspace) is OperationalWorkspace and not (
            payload == {"synthetic": True}
            or (
                type(payload) is dict
                and set(payload) == {"kind", "body_sha", "context_sha"}
                and payload["kind"] == "OPERATIONAL_RESEARCH_REFERENCE"
                and all(
                    type(payload[key]) is str
                    and len(payload[key]) == 64
                    and all(c in "0123456789abcdef" for c in payload[key])
                    for key in ("body_sha", "context_sha")
                )
            )
        ):
            raise ValueError("OPERATIONAL_SYNTHETIC_PREPARATION_ONLY")
        self.workspace.check()
        encoded = canonical(payload)
        if len(encoded.encode()) > 256 * 1024:
            raise ValueError("ADMISSION_LIMIT")
        fingerprint = sha(encoded.encode())
        with self.store.transaction() as c:
            old = c.execute(
                "SELECT * FROM agent_requests WHERE request_id=? OR origin_key=?",
                (request_id, origin_key),
            ).fetchall()
            if old:
                if len(old) != 1 or (
                    old[0]["request_id"],
                    old[0]["origin_key"],
                    old[0]["admission_sha"],
                ) != (request_id, origin_key, fingerprint):
                    raise ValueError("ADMISSION_IDENTITY_CONFLICT")
            else:
                c.execute(
                    "INSERT INTO agent_requests VALUES(?,?,?,?,?)",
                    (request_id, origin_key, fingerprint, encoded, utc_now()),
                )
        return fingerprint

    def request(self, request_id):
        self.workspace.check()
        with self.store.connection() as c:
            row = c.execute(
                "SELECT * FROM agent_requests WHERE request_id=?", (request_id,)
            ).fetchone()
        if row is None or sha(row["payload"].encode()) != row["admission_sha"]:
            raise ValueError("REQUEST_MISSING_OR_CORRUPT")
        return parse(row["payload"])

    def approve(self, request_id, scope, binding_sha, *, actor):
        """Trusted host entry, never invoked from an agent response or JSON dispatch.

        Records design/implementation/etc SIMULATION review separately. No real permit.
        """
        self._simulation_only()
        from pydantic import TypeAdapter

        from trading_lab_agents.models import ID, SHA

        TypeAdapter(ID).validate_python(actor, strict=True)
        TypeAdapter(SHA).validate_python(binding_sha, strict=True)
        self.request(request_id)
        if scope not in SCOPES:
            raise ValueError("UNSUPPORTED_PERMISSION_SCOPE")
        ref = "review_" + uuid4().hex
        with self.store.transaction() as c:
            c.execute(
                """INSERT INTO agent_permissions(reference,request_id,scope,binding_sha,actor,
                mode,created) VALUES(?,?,?,?,?,'SIMULATED_ONLY',?)""",
                (ref, request_id, scope, binding_sha, actor, utc_now()),
            )
        return ref

    def permission(self, c, ref, request_id, stage, binding):
        self._simulation_only()
        row = c.execute("SELECT * FROM agent_permissions WHERE reference=?", (ref,)).fetchone()
        if row is None or (row["request_id"], row["scope"], row["binding_sha"], row["mode"]) != (
            request_id,
            stage,
            binding,
            "SIMULATED_ONLY",
        ):
            raise ValueError("EXTERNAL_REVIEW_REQUIRED")

    def operation(self, request_id, stage, revision=1):
        self.workspace.check()
        with self.store.connection() as c:
            row = c.execute(
                "SELECT * FROM agent_operations WHERE request_id=? AND stage=? AND revision=?",
                (request_id, stage, revision),
            ).fetchone()
        if row is None:
            return None
        row = dict(row)
        for data, digest in (
            ("input_json", "input_sha"),
            ("result_json", "result_sha"),
            ("receipt_json", "receipt_sha"),
        ):
            if row[data] is not None and sha(row[data].encode()) != row[digest]:
                raise ValueError("STAGE_EVIDENCE_CORRUPT")
        if (
            row["context_hex"] is not None
            and sha(bytes.fromhex(row["context_hex"])) != row["context_sha"]
        ):
            raise ValueError("STAGE_CONTEXT_CORRUPT")
        return row

    @staticmethod
    def event(c, request_id, payload):
        encoded = canonical(payload)
        c.execute(
            "INSERT INTO agent_events(request_id,payload,payload_sha,created) VALUES(?,?,?,?)",
            (request_id, encoded, sha(encoded.encode()), utc_now()),
        )

    def reserve(self, request_id, stage, payload, permission, binding, revision=1):
        self._simulation_only()
        if stage not in STAGES or stage == "CLOSED":
            raise ValueError("INVALID_OPERATION_STAGE")
        if type(revision) is not int or not 1 <= revision <= (
            3 if stage == "IMPLEMENTATION" else 1
        ):
            raise ValueError("INVALID_OPERATION_REVISION")
        encoded = canonical(payload)
        if len(encoded.encode()) > 2 * 1024 * 1024:
            raise ValueError("STAGE_INPUT_LIMIT")
        digest = sha(encoded.encode())
        key = sha(canonical([EXTENSION, request_id, stage, revision]).encode())
        with self.store.transaction() as c:
            if c.execute(
                """SELECT 1 FROM agent_operations AS root JOIN agent_permissions AS permission
                ON permission.reference=root.permission
                WHERE root.request_id=? AND root.stage='RESEARCH' AND root.revision=1
                AND permission.mode='OPENAI_REAL_ONCE'""",
                (request_id,),
            ).fetchone():
                raise ValueError("BIPHASIC_RESEARCH_REVIEW_ONLY")
            old = c.execute(
                "SELECT * FROM agent_operations WHERE operation_key=?", (key,)
            ).fetchone()
            if old:
                if old["input_sha"] != digest or old["permission"] != permission:
                    raise ValueError("OPERATION_IDENTITY_CONFLICT")
                return False
            self.permission(c, permission, request_id, stage, binding)
            if c.execute(
                """SELECT 1 FROM agent_operations
                WHERE permission=? AND operation_key!=?""",
                (permission, key),
            ).fetchone():
                raise ValueError("PERMISSION_ALREADY_CONSUMED")
            events = c.execute(
                "SELECT payload,payload_sha FROM agent_events WHERE request_id=?", (request_id,)
            ).fetchall()
            for event in events:
                if sha(event["payload"].encode()) != event["payload_sha"]:
                    raise ValueError("STAGE_EVIDENCE_CORRUPT")
                if parse(event["payload"]).get("decision") == "CLOSE":
                    raise ValueError("EXPEDIENT_CLOSED")
            c.execute(
                """INSERT INTO agent_operations(operation_key,request_id,stage,revision,input_sha,
                input_json,permission,status,created) VALUES(?,?,?,?,?,?,?,'RESERVED',?)""",
                (key, request_id, stage, revision, digest, encoded, permission, utc_now()),
            )
            self.event(c, request_id, {"stage": stage, "state": "RESERVED", "operation_key": key})
        return True

    def intent(self, request_id, stage, context, revision=1):
        self._simulation_only()
        if type(context) is not bytes or len(context) > 65536:
            raise ValueError("STAGE_CONTEXT_LIMIT")
        with self.store.transaction() as c:
            changed = c.execute(
                """UPDATE agent_operations SET status='INTENT',context_hex=?,context_sha=?
                WHERE request_id=? AND stage=? AND revision=? AND status='RESERVED'""",
                (context.hex(), sha(context), request_id, stage, revision),
            ).rowcount
            if changed != 1:
                raise ValueError("OPERATION_ALREADY_STARTED")
            self.event(
                c, request_id, {"stage": stage, "state": "INTENT", "context_sha": sha(context)}
            )

    def finish(self, request_id, stage, result, receipt, revision=1):
        self._simulation_only()
        encoded, snapshot = canonical(result), canonical(receipt)
        if len(encoded.encode()) + len(snapshot.encode()) > 4 * 1024 * 1024:
            raise ValueError("STAGE_RESULT_LIMIT")
        state = result.get("status")
        if state not in {"COMPLETE", "BLOCKED", "UNKNOWN"}:
            raise ValueError("INVALID_STAGE_RESULT")
        with self.store.transaction() as c:
            changed = c.execute(
                """UPDATE agent_operations SET status=?,result_json=?,result_sha=?,receipt_json=?,
                receipt_sha=? WHERE request_id=? AND stage=? AND revision=?
                AND status IN ('RESERVED','INTENT')""",
                (
                    state,
                    encoded,
                    sha(encoded.encode()),
                    snapshot,
                    sha(snapshot.encode()),
                    request_id,
                    stage,
                    revision,
                ),
            ).rowcount
            if changed != 1:
                raise ValueError("STAGE_ALREADY_FINAL_OR_UNCERTAIN")
            self.event(
                c, request_id, {"stage": stage, "state": state, "result_sha": sha(encoded.encode())}
            )

    def reconcile(self, request_id, stage, permission, expected_binding, result, receipt):
        """Explicit host resolution of existing evidence, never a retry."""
        self._simulation_only()
        encoded, snapshot = canonical(result), canonical(receipt)
        if result.get("status") not in {"COMPLETE", "BLOCKED"}:
            raise ValueError("INVALID_RECONCILIATION_RESULT")
        if len(encoded.encode()) + len(snapshot.encode()) > 4 * 1024 * 1024:
            raise ValueError("STAGE_RESULT_LIMIT")
        with self.store.transaction() as c:
            self.permission(c, permission, request_id, "RECONCILE", expected_binding)
            row = c.execute(
                "SELECT * FROM agent_operations WHERE request_id=? AND stage=? AND revision=1",
                (request_id, stage),
            ).fetchone()
            if row is None or row["status"] not in {"RESERVED", "INTENT", "UNKNOWN"}:
                raise ValueError("NO_UNCERTAIN_OPERATION")
            c.execute(
                """UPDATE agent_operations SET status=?,result_json=?,result_sha=?,
                receipt_json=?,receipt_sha=? WHERE operation_key=?""",
                (
                    result["status"],
                    encoded,
                    sha(encoded.encode()),
                    snapshot,
                    sha(snapshot.encode()),
                    row["operation_key"],
                ),
            )
            self.event(
                c,
                request_id,
                {
                    "stage": stage,
                    "state": result["status"],
                    "resolution": "EXISTING_EVIDENCE_ONLY",
                    "authorization": permission,
                    "operation_key": row["operation_key"],
                    "result_sha": sha(encoded.encode()),
                },
            )
