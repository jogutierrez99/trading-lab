from copy import deepcopy
from io import BytesIO
from types import SimpleNamespace
from urllib.error import HTTPError

import pytest

from trading_lab_orchestration import quantitative_outbox as notices
from trading_lab_orchestration.audit_notifications import Outcome, TelegramTransport, recipient
from trading_lab_orchestration.quantitative_report import render


@pytest.fixture
def draft(tmp_path, monkeypatch):
    final = {
        "study_id": "study_fixture",
        "instrument": "BTCUSDT",
        "timeframe": "1h",
        "execution": {"synthetic": False, "status": "COMPLETE"},
        "audit": {"run_id": "run_fixture"},
        "rules": {
            "long_entry": '{"left":"sma50","operator":"GT","right":"sma200"}',
            "long_exit": '{"left":"sma50","operator":"LT","right":"sma200"}',
        },
        "periods_and_selection": {"holdout_status": "CONSUMED"},
        "assessment": {
            "result_sha256": "a" * 64,
            "result": {
                "assessment": {"status": "NEEDS_REVIEW", "recommendation": "REQUEST_MORE_EVIDENCE"}
            },
        },
        "cases": [
            {
                "metrics": {
                    "symbol": "BTCUSDT",
                    "timeframe": "1h",
                    "mode": "LONG_ONLY",
                    "market_mode": "spot",
                    "parameters": {"warmup_bars": 200},
                    "period": "test",
                    "start": "2022-11-01T00:00:00Z",
                    "end": "2023-02-01T00:00:00Z",
                    "scenario": "adverse",
                    "status": "completed",
                    "return_pct": -3.08,
                    "max_drawdown_pct": 7.49,
                    "sharpe": None,
                    "profit_factor": 0.0,
                    "closed_trades": 10,
                }
            },
        ],
    }
    monkeypatch.setattr(notices, "verified_result", lambda *args: (final, "NO_DECISION"))
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "100")
    monkeypatch.setenv("TRADING_LAB_TELEGRAM_VERIFIED_PRIVATE_CHAT_ID", "100")
    path = tmp_path / "notice.sqlite3"
    args = (path, tmp_path / "original", "study_fixture", "execution_fixture", "a" * 64)
    row = notices.QuantitativeOutbox.prepare(*args, recipient())
    return SimpleNamespace(
        box=notices.QuantitativeOutbox(path),
        row=row,
        args=args,
        final=final,
        identifier=row["notification_id"],
        destination=recipient(),
    )


def _approve(draft):
    return draft.box.authorize(
        draft.identifier,
        message_sha=draft.row["message_sha256"],
        destination=draft.destination,
        approval="operator_fixture",
    )


def test_preview_deduplicates_before_any_send_and_blocks_changed_recipient(draft, monkeypatch):
    monkeypatch.delenv("TELEGRAM_CHAT_ID")
    monkeypatch.delenv("TRADING_LAB_TELEGRAM_VERIFIED_PRIVATE_CHAT_ID")
    repeated = notices.QuantitativeOutbox.prepare(*draft.args, draft.destination)
    assert repeated == draft.row
    assert "Sharpe n/d · PF 0,00" in repeated["message"]
    assert "REQUEST_MORE_EVIDENCE" in repeated["message"]
    assert "Dictamen original: NO_DECISION" in repeated["message"]
    assert "Entrada: sma50 > sma200" in repeated["message"]
    assert "original" not in repeated["message"].split("Informe local:")[1]
    with pytest.raises(ValueError, match="binding changed"):
        notices.QuantitativeOutbox.prepare(*draft.args, "b" * 64)
    with pytest.raises(ValueError, match="operator approval"):
        draft.box.send(draft.identifier)


@pytest.mark.parametrize("chat", [b'{"id":100,"type":"group"}', b'{"id":101,"type":"private"}'])
def test_unverified_remote_chat_is_never_sent_to(draft, monkeypatch, chat):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:SIMULATED")
    requests = []

    def open_request(request, *, timeout):
        requests.append(request.full_url.rsplit("/", 1)[-1])
        return BytesIO(b'{"ok":true,"result":' + chat + b"}")

    transport = TelegramTransport(SimpleNamespace(open=open_request))
    assert transport.send(draft.row["message"]).status == "FAILED"
    assert requests == ["getChat"]


def test_http_server_error_is_unknown_even_with_an_acceptance_body(draft, monkeypatch):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:SIMULATED")

    def open_request(request, *, timeout):
        if request.full_url.endswith("/getChat"):
            return BytesIO(b'{"ok":true,"result":{"id":100,"type":"private"}}')
        body = BytesIO(b'{"ok":true,"result":{"chat":{"id":100},"message_id":10}}')
        raise HTTPError(request.full_url, 503, "Simulated", None, body)

    transport = TelegramTransport(SimpleNamespace(open=open_request))
    assert transport.send(draft.row["message"]).status == "UNKNOWN"


def test_synthetic_format_and_size_boundary(draft):
    draft.final["execution"]["synthetic"] = True
    assert "Datos sintéticos" in render(draft.final, "NO_DECISION")
    draft.final["cases"] = [deepcopy(draft.final["cases"][0]) for _ in range(40)]
    with pytest.raises(ValueError, match="size or privacy"):
        render(draft.final, "NO_DECISION")


@pytest.mark.parametrize(
    "outcome",
    [
        Outcome("ACCEPTED", "TELEGRAM_SERVICE_ACCEPTED", 401),
        Outcome("RETRYABLE", "TELEGRAM_RATE_LIMIT", retry_after=60),
        Outcome("FAILED", "DESTINATION_NOT_VERIFIED_PRIVATE_CHAT"),
        Outcome("UNKNOWN", "SERVER_OR_INVALID_SEND_RESPONSE"),
    ],
)
def test_simulated_delivery_persists_one_attempt_and_refuses_replay(draft, outcome):
    _approve(draft)
    calls = []

    def send(text):
        calls.append(text)
        assert draft.box.get(draft.identifier)["status"] == "SENDING"
        # A concurrent command must never transmit.
        concurrent = notices.QuantitativeOutbox(draft.box.store.path)
        assert concurrent.send(draft.identifier, transport=transport).get("busy") is True
        return outcome

    transport = SimpleNamespace(send=send)
    row = draft.box.send(draft.identifier, transport=transport)
    assert row["status"] == outcome.status and row["message_id"] == outcome.message_id
    assert row["attempts"] == 1
    reopened = notices.QuantitativeOutbox(draft.box.store.path)
    assert reopened.send(draft.identifier, transport=transport) == row
    assert calls == [draft.row["message"]]


def test_changed_source_stops_before_transport(draft):
    with pytest.raises(ValueError, match="exact message"):
        draft.box.authorize(
            draft.identifier,
            message_sha="c" * 64,
            destination=draft.destination,
            approval="incorrect_fixture",
        )
    _approve(draft)
    draft.final["cases"][0]["metrics"]["return_pct"] = -5
    with pytest.raises(ValueError, match="source changed"):
        draft.box.send(draft.identifier, transport=object())
    assert draft.box.get(draft.identifier)["attempts"] == 0


def test_interrupted_send_reopens_sending_and_reconciles_without_resending(draft):
    _approve(draft)

    def interrupted(_):
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        draft.box.send(draft.identifier, transport=SimpleNamespace(send=interrupted))
    reopened = notices.QuantitativeOutbox(draft.box.store.path)
    assert reopened.send(draft.identifier, transport=object())["status"] == "SENDING"
    row = reopened.reconcile(
        draft.identifier,
        outcome="accepted",
        reason="Fixture service receipt",
        message_id=403,
        confirm_stopped=True,
    )
    assert (row["status"], row["message_id"], row["attempts"]) == ("ACCEPTED", 403, 1)
