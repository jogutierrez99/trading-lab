"""Quantitative notices in a fresh store, sharing the coordinator delivery state machine."""

import json
import re
import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path

from .agent_store import safe_path
from .audit_notifications import Outbox
from .contracts import canonical, digest
from .processes import coordinator_lock
from .quantitative_report import FORMAT, render, verified_result
from .store import utc_now

EVENT = "QUANTITATIVE_RESULT"
_SCHEMA = """
CREATE TABLE quantitative_outbox (
    notification_id TEXT PRIMARY KEY,
    event TEXT NOT NULL CHECK(event='QUANTITATIVE_RESULT'),
    format_version TEXT NOT NULL,
    source_root TEXT NOT NULL,
    request_id TEXT NOT NULL,
    execution_id TEXT NOT NULL,
    assessment_sha256 TEXT NOT NULL,
    recipient_sha256 TEXT NOT NULL,
    message TEXT NOT NULL,
    message_sha256 TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN
        ('DRAFT','SENDING','ACCEPTED','RETRYABLE','FAILED','UNKNOWN')),
    attempts INTEGER NOT NULL DEFAULT 0 CHECK(attempts BETWEEN 0 AND 1),
    authorization TEXT UNIQUE,
    message_id INTEGER,
    retry_after_utc REAL,
    outcome TEXT,
    created_at_utc TEXT NOT NULL,
    updated_at_utc TEXT NOT NULL
);
CREATE TRIGGER quantitative_immutable BEFORE UPDATE OF notification_id, event,
    format_version, source_root, request_id, execution_id, assessment_sha256, message,
    message_sha256, created_at_utc ON quantitative_outbox
BEGIN SELECT RAISE(ABORT, 'immutable quantitative notice'); END;
CREATE TRIGGER quantitative_destination BEFORE UPDATE OF recipient_sha256 ON quantitative_outbox
WHEN NEW.recipient_sha256 <> OLD.recipient_sha256
BEGIN SELECT RAISE(ABORT, 'immutable quantitative recipient'); END;
CREATE TRIGGER quantitative_authority BEFORE UPDATE OF authorization ON quantitative_outbox
WHEN OLD.authorization IS NOT NULL
BEGIN SELECT RAISE(ABORT, 'immutable quantitative authorization'); END;
PRAGMA application_id=1414287668;
"""


class _NoticeStore:
    def __init__(self, path, *, create=False):
        path = Path(path).absolute()
        self.path = safe_path(path.parent, path)
        if create:
            with coordinator_lock(self.path.with_suffix(".init.lock")):
                if not self.path.exists():
                    # The schema is initialized exclusively in a new database.
                    with self.path.open("xb"):
                        pass
                    with closing(sqlite3.connect(self.path)) as conn:
                        conn.executescript("BEGIN IMMEDIATE;" + _SCHEMA + "COMMIT;")
        if not self.path.is_file():
            raise ValueError("Existing quantitative outbox required")

    @contextmanager
    def connection(self, *, write=False):
        mode = "rw" if write else "ro"
        with closing(sqlite3.connect(self.path.as_uri() + "?mode=" + mode, uri=True)) as conn:
            conn.row_factory = sqlite3.Row
            if conn.execute("PRAGMA application_id").fetchone()[0] != 1414287668:
                raise ValueError("Not a quantitative notification store")
            yield conn

    @contextmanager
    def transaction(self):
        with self.connection(write=True) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            yield conn


class QuantitativeOutbox(Outbox):
    table = "quantitative_outbox"
    max_attempts = 1

    def __init__(self, path, *, create=False):
        super().__init__(_NoticeStore(path, create=create))

    @classmethod
    def prepare(cls, path, source, request, execution, assessment_sha, destination):
        source, path = Path(source).absolute(), Path(path).absolute()
        if path.is_relative_to(source) or not re.fullmatch(r"[a-f0-9]{64}", destination):
            raise ValueError("Separate outbox and verified destination fingerprint required")
        final, verdict = verified_result(source, request, execution, assessment_sha)
        text = render(final, verdict)
        box = cls(path, create=True)
        identifier = "quant_" + digest(canonical([EVENT, request, execution, assessment_sha]))
        frozen = (
            EVENT,
            FORMAT,
            str(source),
            request,
            execution,
            assessment_sha,
            destination,
            text,
            digest(text),
        )
        with box.store.transaction() as conn:
            row = conn.execute(
                "SELECT event,format_version,source_root,request_id,execution_id,"
                "assessment_sha256,recipient_sha256,message,message_sha256 "
                "FROM quantitative_outbox WHERE notification_id=?",
                (identifier,),
            ).fetchone()
            if row is not None:
                if tuple(row) != frozen:
                    raise ValueError("Quantitative notice binding changed")
            else:
                now = utc_now()
                conn.execute(
                    "INSERT INTO quantitative_outbox(notification_id,event,format_version,"
                    "source_root,request_id,execution_id,assessment_sha256,recipient_sha256,"
                    "message,message_sha256,status,created_at_utc,updated_at_utc) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?,'DRAFT',?,?)",
                    (identifier, *frozen, now, now),
                )
        return box.get(identifier)

    def authorize(self, identifier, *, message_sha, destination, approval):
        if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}", approval):
            raise ValueError("Explicit operator approval reference required")
        with self.store.transaction() as conn:
            row = conn.execute(
                "SELECT * FROM quantitative_outbox WHERE notification_id=?", (identifier,)
            ).fetchone()
            if row is None or row["status"] != "DRAFT" or row["attempts"] != 0:
                raise ValueError("Only a new quantitative draft may be authorized")
            if (message_sha, destination) != (row["message_sha256"], row["recipient_sha256"]):
                raise ValueError("Approval must match the exact message and recipient")
            reference = digest(canonical([identifier, message_sha, destination, approval]))
            if row["authorization"] is None:
                conn.execute(
                    "UPDATE quantitative_outbox SET authorization=?,updated_at_utc=? "
                    "WHERE notification_id=?",
                    (reference, utc_now(), identifier),
                )
            elif row["authorization"] != reference:
                raise ValueError("Quantitative authorization already bound")
        return self.get(identifier)

    def require_authorized(self, identifier):
        row = self.get(identifier)
        if row["authorization"] is None:
            raise ValueError("Quantitative operator approval required before reading configuration")
        return row

    def _validate_source(self, row):
        if row["authorization"] is None:
            raise ValueError("Quantitative operator approval required")
        final, verdict = verified_result(
            row["source_root"], row["request_id"], row["execution_id"], row["assessment_sha256"]
        )
        if row["format_version"] != FORMAT or render(final, verdict) != row["message"]:
            raise ValueError("Quantitative notification source changed")

    def send(self, identifier, *, transport=None):
        self.require_authorized(identifier)
        return super().send(identifier, transport=transport)


def add_commands(commands):
    prepare = commands.add_parser("quant-notice-preview", help="Prepare one verified durable draft")
    prepare.add_argument("--outbox", type=Path, required=True)
    prepare.add_argument("--source", type=Path, required=True)
    for argument in ("request", "execution", "assessment-sha", "recipient-sha"):
        prepare.add_argument("--" + argument, required=True)
    for command in ("approve", "send", "show", "reconcile"):
        parser = commands.add_parser("quant-notice-" + command)
        parser.add_argument("--outbox", type=Path, required=True)
        parser.add_argument("notification_id")
        if command == "approve":
            for argument in ("message-sha", "recipient-sha", "approval"):
                parser.add_argument("--" + argument, required=True)
        elif command == "send":
            parser.add_argument("--telegram-env", type=Path, required=True)
        elif command == "reconcile":
            parser.add_argument(
                "--outcome", choices=("accepted", "not-sent", "uncertain"), required=True
            )
            parser.add_argument("--reason", required=True)
            parser.add_argument("--message-id", type=int)
            parser.add_argument("--confirm-stopped", action="store_true")


def run_command(args):
    if args.command == "quant-notice-preview":
        row = QuantitativeOutbox.prepare(
            args.outbox,
            args.source,
            args.request,
            args.execution,
            args.assessment_sha,
            args.recipient_sha,
        )
    else:
        box = QuantitativeOutbox(args.outbox)
        notification = args.notification_id
        if args.command == "quant-notice-approve":
            row = box.authorize(
                notification,
                message_sha=args.message_sha,
                destination=args.recipient_sha,
                approval=args.approval,
            )
        elif args.command == "quant-notice-send":
            row = box.require_authorized(notification)
            if row["status"] == "DRAFT" and row["attempts"] == 0:
                from quant_lab.notifications.forward_watcher import load_telegram_env

                load_telegram_env(args.telegram_env)
                row = box.send(notification)
        elif args.command == "quant-notice-reconcile":
            row = box.reconcile(
                notification,
                outcome=args.outcome,
                reason=args.reason,
                message_id=args.message_id,
                confirm_stopped=args.confirm_stopped,
            )
        else:
            row = box.get(notification)
    print(json.dumps({k: v for k, v in row.items() if k != "source_root"}, ensure_ascii=True))
    return 2 if args.command == "quant-notice-send" and row["status"] != "ACCEPTED" else 0
