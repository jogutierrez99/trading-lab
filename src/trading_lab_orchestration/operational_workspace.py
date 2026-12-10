"""Local operational identity only. No permits, budget reservations or transport."""

import os
import re
import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path
from uuid import uuid4

from trading_lab_catalog.verification import parse, sha

from .agent_store import EXTENSION, existing, install, safe_path
from .contracts import canonical
from .store import Store

VERSION = "TLAgents.operational-workspace/1.1"
IDENTITY = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}\Z")


def _verify_obligations(journal, ledger, environment_id, workspace_sha, *, allow_unbound):
    """Check both SQLite files by exact permit, plan, call and quote identities."""
    from .operational_authority import PREFIX
    from .real_permits import GenerateOncePermit

    bindings = {}
    for obligation in ledger.execute("SELECT call_id,purpose,quote FROM operational_obligations"):
        row = ledger.execute(
            "SELECT purpose,operational_quote FROM api_calls WHERE call_id=?",
            (obligation["call_id"],),
        ).fetchone()
        if (
            not row
            or row["purpose"] != obligation["purpose"]
            or row["operational_quote"] != obligation["quote"]
        ):
            raise ValueError("OPERATIONAL_LEDGER_JOURNAL_DIVERGENCE")
    for row in journal.execute(
        "SELECT permit_id,payload FROM operational_phase_events WHERE kind='LEDGER_BOUND'"
    ):
        binding = parse(row["payload"])
        call = ledger.execute(
            "SELECT purpose,operational_quote,status,actual_cents FROM api_calls WHERE call_id=?",
            (binding["call_id"],),
        ).fetchone()
        if (
            not call
            or call["purpose"] != binding["purpose"]
            or not call["operational_quote"]
            or sha(call["operational_quote"].encode()) != binding["quote_sha"]
            or call["status"] not in {"RESERVED", "UNKNOWN"}
            or call["actual_cents"] is not None
            or binding["call_id"] in bindings
        ):
            raise ValueError("OPERATIONAL_LEDGER_JOURNAL_DIVERGENCE")
        bindings[binding["call_id"]] = row["permit_id"]

    orphan = False
    for call in ledger.execute(
        "SELECT call_id,purpose,operational_quote,reserved_cents,status,actual_cents "
        "FROM api_calls WHERE operational_quote IS NOT NULL"
    ):
        obligation = ledger.execute(
            "SELECT purpose,quote FROM operational_obligations WHERE call_id=?",
            (call["call_id"],),
        ).fetchone()
        if (
            not obligation
            or obligation["purpose"] != call["purpose"]
            or obligation["quote"] != call["operational_quote"]
        ):
            raise ValueError("OPERATIONAL_LEDGER_JOURNAL_DIVERGENCE")
        quote = parse(call["operational_quote"])
        if type(quote) is not dict:
            raise ValueError("OPERATIONAL_LEDGER_JOURNAL_DIVERGENCE")
        permits = journal.execute(
            "SELECT reference,permit_json FROM agent_permissions "
            "WHERE mode='OPERATIONAL_PREPARE' AND permit_sha=?",
            (quote.get("permit_sha"),),
        ).fetchall()
        if len(permits) != 1:
            raise ValueError("OPERATIONAL_LEDGER_JOURNAL_DIVERGENCE")
        permit = GenerateOncePermit.decode(permits[0]["permit_json"].encode())
        permit_id = permits[0]["reference"]
        plan = journal.execute(
            "SELECT payload FROM operational_phase_events "
            "WHERE permit_id=? AND kind='GENERATE_PLAN'",
            (permit_id,),
        ).fetchone()
        expected_purpose = (
            PREFIX
            + sha(permit.slot.origin_key.encode())
            + ":"
            + permit.slot.slot_key
            + ":"
            + permit_id
        )
        if (
            not plan
            or parse(plan["payload"]).get("bound_sha") != quote.get("bound_sha")
            or quote.get("mode") != "PREPARED_NO_DISPATCH"
            or quote.get("workspace") != workspace_sha
            or quote.get("environment_id") != environment_id
            or quote.get("reserved_cents") != call["reserved_cents"]
            or call["purpose"] != expected_purpose
            or call["status"] not in {"RESERVED", "UNKNOWN"}
            or call["actual_cents"] is not None
            or (call["call_id"] in bindings and bindings[call["call_id"]] != permit_id)
        ):
            raise ValueError("OPERATIONAL_LEDGER_JOURNAL_DIVERGENCE")
        if call["call_id"] not in bindings:
            orphan = True
    if orphan and not allow_unbound:
        raise ValueError("OPERATIONAL_ORPHAN_RESERVATION")


class BoundStore(Store):
    """Verify the database identity at each connection, including transactions."""

    @contextmanager
    def connection(self):
        safe_path(self._root, self.path)
        safe_path(self._root, self._marker_path)
        if sha(self._marker_path.read_bytes()) != self._marker_sha:
            raise ValueError("OPERATIONAL_MARKER_CHANGED")
        before = self.path.stat()
        if (before.st_dev, before.st_ino) != self._file_identity:
            raise ValueError("OPERATIONAL_DATABASE_REPLACED")
        with super().connection() as conn:
            after = self.path.stat()
            if (after.st_dev, after.st_ino) != self._file_identity:
                raise ValueError("OPERATIONAL_DATABASE_REPLACED")
            row = conn.execute(
                "SELECT version,environment_id,journal_id,ledger_id,project_id,process_id,role "
                "FROM operational_identity"
            ).fetchall()
            if len(row) != 1 or tuple(row[0]) != self._expected:
                raise ValueError("OPERATIONAL_DATABASE_IDENTITY_MISMATCH")
            if self._expected[-1] == "LEDGER":
                uri = self._journal_path.as_uri() + "?mode=ro"
                with closing(sqlite3.connect(uri, uri=True)) as journal:
                    journal.row_factory = sqlite3.Row
                    _verify_obligations(
                        journal, conn, self._expected[1], self._marker_sha, allow_unbound=True
                    )
            yield conn
            if sha(self._marker_path.read_bytes()) != self._marker_sha:
                raise ValueError("OPERATIONAL_MARKER_CHANGED")
            after = self.path.stat()
            if (after.st_dev, after.st_ino) != self._file_identity:
                raise ValueError("OPERATIONAL_DATABASE_REPLACED")


class OperationalWorkspace:
    """Explicit new workspace; reopening never initializes or migrates SQLite.

    The trusted host and filesystem remain the trust boundary. Hashes and IDs
    detect accidental substitution, not an attacker controlling every file.
    """

    @classmethod
    def create(
        cls,
        authorized_root,
        root,
        *,
        project_id,
        process_id,
        synthetic_test_only=False,
        fault=None,
    ):
        authorized_root = Path(authorized_root).absolute()
        root = safe_path(authorized_root, root)
        if not authorized_root.is_dir():
            raise ValueError("OPERATIONAL_AUTHORIZED_ROOT_REQUIRED")
        if root == authorized_root or root.exists() or root.is_symlink():
            raise ValueError("OPERATIONAL_ROOT_MUST_BE_NEW")
        if not all(type(v) is str and IDENTITY.fullmatch(v) for v in (project_id, process_id)):
            raise ValueError("OPERATIONAL_IDENTITY_INVALID")
        if type(synthetic_test_only) is not bool:
            raise ValueError("OPERATIONAL_MODE_INVALID")
        root.mkdir(parents=True, exist_ok=False)
        data = {
            "version": VERSION,
            "state": "PREPARING",
            "environment_id": uuid4().hex,
            "journal_id": uuid4().hex,
            "ledger_id": uuid4().hex,
            "project_id": project_id,
            "process_id": process_id,
            "authorized_root": str(authorized_root),
            "root_path": str(root),
            "synthetic_test_only": synthetic_test_only,
        }
        cls._write_marker(root, data, exclusive=True)
        if fault == "after_marker":
            raise RuntimeError("INJECTED_INITIALIZATION_FAILURE")
        queue = Store(root / "control/coordinator.sqlite3")
        install(queue, operational=True)
        cls._install_identity(queue, data, "JOURNAL")
        if fault == "after_journal":
            raise RuntimeError("INJECTED_INITIALIZATION_FAILURE")
        ledger = Store(root / "accounting/global-api.sqlite3")
        cls._install_identity(ledger, data, "LEDGER")
        from .operational_authority import install_authority

        install_authority(queue, ledger)
        if fault == "after_ledger":
            raise RuntimeError("INJECTED_INITIALIZATION_FAILURE")
        cls._verify_database(root, queue.path, data, "JOURNAL")
        cls._verify_database(root, ledger.path, data, "LEDGER")
        data["state"] = "READY"
        cls._write_marker(root, data, exclusive=False)
        return cls(authorized_root, root)

    @staticmethod
    def _write_marker(root, data, *, exclusive):
        raw = canonical(data).encode("utf-8")
        path = root / "operational.json"
        if exclusive:
            with path.open("xb") as stream:
                stream.write(raw)
                stream.flush()
                os.fsync(stream.fileno())
        else:
            temporary = root / ("operational." + uuid4().hex + ".tmp")
            with temporary.open("xb") as stream:
                stream.write(raw)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, path)

    @staticmethod
    def _expected(data, role):
        return (
            VERSION,
            data["environment_id"],
            data["journal_id"],
            data["ledger_id"],
            data["project_id"],
            data["process_id"],
            role,
        )

    @classmethod
    def _install_identity(cls, store, data, role):
        with store.transaction() as conn:
            conn.execute(
                "CREATE TABLE operational_identity(version TEXT NOT NULL, "
                "environment_id TEXT NOT NULL, journal_id TEXT NOT NULL, "
                "ledger_id TEXT NOT NULL, project_id TEXT NOT NULL, "
                "process_id TEXT NOT NULL, role TEXT NOT NULL)"
            )
            conn.execute(
                "INSERT INTO operational_identity VALUES(?,?,?,?,?,?,?)",
                cls._expected(data, role),
            )
            conn.execute(
                "CREATE TRIGGER operational_identity_insert BEFORE INSERT ON "
                "operational_identity BEGIN SELECT RAISE(ABORT,"
                "'immutable operational identity'); END"
            )
            for operation in ("UPDATE", "DELETE"):
                conn.execute(
                    f"CREATE TRIGGER operational_identity_{operation.lower()} "
                    f"BEFORE {operation} ON operational_identity "
                    "BEGIN SELECT RAISE(ABORT,'immutable operational identity'); END"
                )
            if role == "JOURNAL":
                conn.execute(
                    "CREATE TABLE operational_intents(attempt_id TEXT PRIMARY KEY, "
                    "request_id TEXT NOT NULL REFERENCES agent_requests(request_id), "
                    "payload TEXT NOT NULL, payload_sha TEXT NOT NULL, "
                    "state TEXT NOT NULL CHECK(state='INTENT'), "
                    "created TEXT NOT NULL)"
                )
                for operation in ("UPDATE", "DELETE"):
                    conn.execute(
                        f"CREATE TRIGGER operational_intents_{operation.lower()} "
                        f"BEFORE {operation} ON operational_intents "
                        "BEGIN SELECT RAISE(ABORT,'immutable operational intent'); END"
                    )

    @classmethod
    def _verify_database(cls, root, path, data, role):
        store = existing(root, path)
        with store.connection() as conn:
            rows = conn.execute("SELECT * FROM operational_identity").fetchall()
            if len(rows) != 1 or tuple(rows[0]) != cls._expected(data, role):
                raise ValueError("OPERATIONAL_DATABASE_IDENTITY_MISMATCH")
            triggers = {
                row[0]
                for row in conn.execute("SELECT name FROM sqlite_master WHERE type='trigger'")
            }
            required = {
                "operational_identity_insert",
                "operational_identity_update",
                "operational_identity_delete",
            }
            if role == "JOURNAL":
                required |= {
                    "operational_intents_update",
                    "operational_intents_delete",
                    "operational_event_immutable_update",
                    "operational_event_immutable_delete",
                    "agent_permissions_UPDATE",
                    "agent_permissions_DELETE",
                    "operational_evidence_unique",
                    "operational_evidence_update",
                    "operational_evidence_delete",
                }
                versions = [row[0] for row in conn.execute("SELECT version FROM agent_extension")]
                if versions != [EXTENSION]:
                    raise ValueError("OPERATIONAL_JOURNAL_VERSION_MISMATCH")
                if not conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='operational_intents'"
                ).fetchone():
                    raise ValueError("OPERATIONAL_INTENTS_MISSING")
                if not conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' "
                    "AND name='operational_scientific_evidence'"
                ).fetchone():
                    raise ValueError("OPERATIONAL_EVIDENCE_STORE_MISSING")
                columns = {row[1] for row in conn.execute("PRAGMA table_info(agent_permissions)")}
                if not {"permit_kind", "permit_json", "permit_sha", "source"} <= columns:
                    raise ValueError("OPERATIONAL_AUTHORITY_MISSING")
            else:
                required |= {
                    "operational_quote_required",
                    "operational_global_incident",
                    "operational_budget_guard",
                    "operational_settlement_closed",
                    "operational_obligation_no_delete",
                    "operational_obligation_unique",
                    "operational_obligation_update",
                    "operational_obligation_delete",
                    "operational_obligation_record",
                    "operational_conflict_insert",
                    "operational_conflict_update",
                    "operational_obligation_integrity_insert",
                }
                if not conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' "
                    "AND name='operational_obligations'"
                ).fetchone():
                    raise ValueError("OPERATIONAL_OBLIGATIONS_MISSING")
            if not required <= triggers:
                raise ValueError("OPERATIONAL_IDENTITY_GUARDS_MISSING")
            if conn.execute("PRAGMA foreign_key_check").fetchall():
                raise ValueError("OPERATIONAL_FOREIGN_KEY_ERROR")

    def __init__(self, authorized_root, root):
        self.authorized_root = Path(authorized_root).absolute()
        self.root = safe_path(self.authorized_root, root)
        marker = safe_path(self.root, self.root / "operational.json")
        data = parse(marker.read_bytes())
        if (
            set(data)
            != {
                "version",
                "state",
                "environment_id",
                "journal_id",
                "ledger_id",
                "project_id",
                "process_id",
                "authorized_root",
                "root_path",
                "synthetic_test_only",
            }
            or data["version"] != VERSION
            or data["state"] != "READY"
            or data["authorized_root"] != str(self.authorized_root)
            or data["root_path"] != str(self.root)
            or type(data["synthetic_test_only"]) is not bool
            or not all(
                type(data[k]) is str and IDENTITY.fullmatch(data[k])
                for k in ("environment_id", "journal_id", "ledger_id", "project_id", "process_id")
            )
        ):
            raise ValueError("OPERATIONAL_NOT_READY")
        self.identity = sha(marker.read_bytes())
        self.environment_id = data["environment_id"]
        self.project_id = data["project_id"]
        self.process_id = data["process_id"]
        self.synthetic_test_only = data["synthetic_test_only"]
        self.queue = self._bound_store("control/coordinator.sqlite3", data, "JOURNAL")
        self.ledger = self._bound_store("accounting/global-api.sqlite3", data, "LEDGER")
        self.check(allow_unbound=True)

    def _bound_store(self, relative, data, role):
        path = safe_path(self.root, self.root / relative)
        self._verify_database(self.root, path, data, role)
        store = object.__new__(BoundStore)
        store.path = path
        store._root = self.root
        store._marker_path = self.root / "operational.json"
        store._marker_sha = self.identity
        stat = path.stat()
        store._file_identity = (stat.st_dev, stat.st_ino)
        store._expected = self._expected(data, role)
        if role == "LEDGER":
            store._journal_path = self.root / "control/coordinator.sqlite3"
        return store

    def check(self, *, allow_unbound=False):
        marker = safe_path(self.root, self.root / "operational.json")
        if sha(marker.read_bytes()) != self.identity:
            raise ValueError("OPERATIONAL_MARKER_CHANGED")
        for store in (self.queue, self.ledger):
            with store.connection():
                pass
        with self.queue.connection() as journal, self.ledger.connection() as ledger:
            _verify_obligations(
                journal, ledger, self.environment_id, self.identity, allow_unbound=allow_unbound
            )
