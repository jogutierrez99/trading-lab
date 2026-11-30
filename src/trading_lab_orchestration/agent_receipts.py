"""Rehydrate captured in-process receipts without rerunning an agent/provider."""

from trading_lab_agents.receipts import ReceiptBook
from trading_lab_catalog.verification import parse


def restore(book: ReceiptBook, operation_id: str, snapshot: dict):
    if (
        type(book) is not ReceiptBook
        or snapshot.get("scope") != "DISPOSABLE_SIMULATION_MEMORY_ONLY"
    ):
        raise ValueError("INVALID_RECEIPT_SNAPSHOT")
    request = bytes.fromhex(snapshot["request_hex"])
    with book.claim(operation_id, snapshot["admission_sha256"], request) as (entry, new):
        if not new:
            if entry.result_bytes is None or parse(entry.result_bytes) != snapshot["result"]:
                raise ValueError("RECEIPT_RESTORE_CONFLICT")
            return
        from .contracts import canonical

        entry.context_bytes = (
            bytes.fromhex(snapshot["context_hex"]) if snapshot["context_hex"] else None
        )
        entry.response_bytes = (
            bytes.fromhex(snapshot["response_hex"]) if snapshot["response_hex"] else None
        )
        entry.result_bytes = canonical(snapshot["result"]).encode() if snapshot["result"] else None
        entry.history = parse(canonical(snapshot["history"]))
