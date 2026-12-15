"""Verify an existing declarative dossier and render a public Telegram message."""

import math
import re
from datetime import datetime
from pathlib import Path

from trading_lab_agents.models import identity
from trading_lab_agents.validator_models import ValidationAssessment, ValidationRequest
from trading_lab_agents.validator_policy import validate_assessment
from trading_lab_catalog.read_models import public_data
from trading_lab_catalog.verification import parse, read, sha

from .agent_coordinator import AgentCoordinator
from .agent_store import SimulationWorkspace, safe_path
from .contracts import canonical
from .readonly import ReadOnlyStore

FORMAT = "TLQuantitativeNotice/1.0"
_PERIODS = {"test": "TEST", "validation": "VALIDATION", "train": "TRAIN"}
_OPERATORS = {"GT": ">", "GE": "≥", "LT": "<", "LE": "≤"}


def verified_result(root, request_id, execution_id, assessment_sha):
    root = Path(root).absolute()
    workspace = SimulationWorkspace(root)
    workspace.queue = ReadOnlyStore(workspace.queue.path)
    owner = AgentCoordinator(workspace, root / "catalogue/strategy-catalog.sqlite3")
    # All coordinator reads share this existing read-only SQLite snapshot.
    with workspace.queue.snapshot(), workspace.queue.connection() as conn:
        final = owner.declarative_result(request_id)
        row = owner.journal.operation(request_id, "AUDIT")
        proof = final["audit"]
        if (
            final["study_id"] != request_id
            or final["execution"]["execution_id"] != execution_id
            or final["authorizes_execution"] is not False
            or row is None
            or row["status"] != "COMPLETE"
            or row["result_sha"] != assessment_sha
            or final["assessment"]["result_sha256"] != assessment_sha
        ):
            raise ValueError("Exact completed quantitative assessment required")
        markers = []
        for value, digest in conn.execute(
            "SELECT payload,payload_sha FROM agent_events WHERE request_id=?", (request_id,)
        ):
            data = parse(value)
            if sha(value.encode()) != digest:
                raise ValueError("Notice source journal changed")
            if data.get("kind") == "VERIFIED_AUDIT_BUNDLE":
                markers.append(data)
        if len(markers) != 1 or markers[0]["audit_verdict_sha256"] != proof["verdict_sha256"]:
            raise ValueError("Sealed quantitative evidence required")
        (marker,) = markers
        path = safe_path(root, root / "verified-audits" / (proof["verdict_sha256"] + ".json"))
        raw_bundle = read(path, limit=36 * 1024 * 1024)
        if sha(raw_bundle) != marker["bundle_sha256"]:
            raise ValueError("Quantitative evidence bundle changed")
        bundle = parse(raw_bundle)
        projection = bundle["projection"]
        body = projection["body"]
        inputs = parse(row["input_json"])["inputs"]
        (source,) = inputs["sources"]
        packet = parse(bytes.fromhex(row["context_hex"]))
        result = final["assessment"]["result"]
        assessment = ValidationAssessment.model_validate_json(canonical(result["assessment"]))
        validation = ValidationRequest.model_validate_json(bytes.fromhex(inputs["validation_hex"]))
        if (
            sha(canonical(projection).encode()) != marker["projection_sha256"]
            or marker["projection_sha256"] != source["projection_sha256"]
            or projection["projection_id"] != source["projection_id"]
            or sha(canonical(body).encode()) != projection["content_sha256"]
            or [item["projection_id"] for item in packet["verified_projections"]]
            != [projection["projection_id"]]
            or body["original_verdict_sha256"] != proof["verdict_sha256"]
            or sha(bytes.fromhex(bundle["verdict_hex"])) != proof["verdict_sha256"]
            or body["request_id"] != request_id
            or body["run_id"] != proof["run_id"]
            or validation.request_id != request_id
            or validation.source_run_ids != [proof["run_id"]]
            or packet["request"] != validation.model_dump(mode="json")
            or packet["mode"] != "SIMULATED"
            or packet["tools"] != []
            or public_data(packet) != packet
            or row["context_sha"] != inputs["frozen_context_sha256"]
            or row["context_sha"] != result["receipt"]["context_sha256"]
            or identity("ValidationAssessment", assessment.model_dump(mode="json"))
            != result["receipt"]["assessment_fingerprint"]
        ):
            raise ValueError("Quantitative validation identity changed")
        validate_assessment(assessment, validation, packet["catalogue"], packet["policy"])
        return final, body["primary"]["verdict"]


def _label(value, pattern=r"[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,79}"):
    if type(value) is not str or re.fullmatch(pattern, value) is None:
        raise ValueError("Unsupported public report identifier")
    return value


def _date(value):
    date = datetime.fromisoformat(value)
    if date.utcoffset() is None or date.utcoffset().total_seconds() != 0:
        raise ValueError("Quantitative period must be UTC")
    return date.strftime("%Y-%m-%d %H:%M")


def _number(value, digits=2):
    if value is None:
        return "n/d"
    if type(value) not in (int, float) or not math.isfinite(value):
        raise ValueError("Unsupported quantitative metric")
    return f"{value:.{digits}f}".replace(".", ",")


def _signal(raw):
    fields = parse(raw)
    return f"{_label(fields['left'])} {_OPERATORS[fields['operator']]} {_label(fields['right'])}"


def render(final, verdict):
    cases = [row["metrics"] for row in final["cases"]]
    if not cases or len(cases) > 40:
        raise ValueError("Unsupported case inventory for one notice")
    first = cases[0]
    mode = {"LONG_ONLY": "solo largos", "SHORT_ONLY": "solo cortos"}[first["mode"]]
    market = {"spot": "spot", "synthetic": "simulado"}[first["market_mode"]]
    parameters, rules = first["parameters"], final["rules"]
    warmup = parameters["warmup_bars"]
    data_type = {True: "sintéticos", False: "históricos"}[final["execution"]["synthetic"]]
    assessment = final["assessment"]["result"]["assessment"]
    study = _label(final["study_id"])
    run = _label(final["audit"]["run_id"])
    ref = final["assessment"]["result_sha256"]
    if (
        type(warmup) is not int
        or warmup < 0
        or not re.fullmatch(r"[a-f0-9]{64}", ref)
        or any(
            (x["symbol"], x["timeframe"], x["market_mode"], x["mode"], x["parameters"])
            != (
                final["instrument"],
                final["timeframe"],
                first["market_mode"],
                first["mode"],
                parameters,
            )
            for x in cases
        )
    ):
        raise ValueError("Notice requires one consistent case configuration")
    entry, exit_ = (
        ("long_entry", "long_exit")
        if first["mode"] == "LONG_ONLY"
        else ("short_entry", "short_exit")
    )
    lines = [
        "Trading Lab · Informe cuantitativo",
        f"Estudio {study[:24]} · {_label(final['instrument'])} · {market} · "
        f"{_label(final['timeframe'])} · {mode}",
        f"Datos {data_type} · {_date(min(x['start'] for x in cases))} a "
        f"{_date(max(x['end'] for x in cases))} UTC · warmup {warmup} velas",
        f"Reglas al cierre, ejecución en la apertura siguiente. "
        f"Entrada: {_signal(rules[entry])}. Salida: {_signal(rules[exit_])}.",
        f"Estado del backtest: {_label(final['execution']['status'])} · {len(cases)} casos.",
        "Neto y drawdown en % · Sharpe / PF · operaciones. Fin de periodo exclusivo.",
        "",
    ]
    for case in sorted(
        cases,
        key=lambda x: (list(_PERIODS).index(x["period"]), {"adverse": 0, "base": 1}[x["scenario"]]),
    ):
        status = case["status"]
        fields = (
            f"Neto {_number(case.get('return_pct'))} · DD "
            f"{_number(case.get('max_drawdown_pct'))} · Sharpe {_number(case.get('sharpe'))} "
            f"· PF {_number(case.get('profit_factor'))} "
            f"· Op. {_number(case.get('closed_trades'), 0)}"
            if status == "completed"
            else f"Estado {_label(status)} · resultados no disponibles"
        )
        lines += [
            f"{_PERIODS[case['period']]} {case['scenario'].upper()} · "
            f"{_date(case['start'])} a {_date(case['end'])} UTC",
            fields,
        ]
    holdout = final["periods_and_selection"]["holdout_status"]
    lines += [
        "",
        f"Validador simulado: {_label(assessment['status'])}. "
        f"Recomendación: {_label(assessment['recommendation'])}.",
        f"Dictamen original: {_label(verdict)}. Capital simulado.",
        "Revisión: evidencia cuantitativa limitada; BASE y ADVERSE son escenarios alternativos.",
        {
            "CONSUMED": "TEST retrospectivo, sin independencia acreditada.",
            "UNOBSERVED_DECLARED": "Independencia de TEST declarada, sin certificación.",
            "UNKNOWN": "Independencia de TEST desconocida.",
        }[holdout],
        "Sin autorización operativa ni señal de trading.",
        f"Informe local: run {run} · evaluación {ref[:16]}",
    ]
    text = "\n".join(lines)
    if len(text.encode("utf-16-le")) // 2 > 4096 or public_data(text) != text:
        raise ValueError("Quantitative Telegram text exceeds size or privacy boundary")
    return text
