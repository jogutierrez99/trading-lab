"""Recover a candidate's sealed configuration without creating execution authority."""

from pathlib import Path

from quant_lab.strategies import declarative_ohlcv
from trading_lab_agents.designer_models import StrategySpecification, strict_json
from trading_lab_agents.designer_semantics import Predicate, data
from trading_lab_agents.models import identity
from trading_lab_catalog.verification import read, sha

from .contracts import canonical
from .pre_backtest_validation import SCOPE, PreBacktestValidation
from .protocol_compatibility import projection, verify_dataset

SYNTHETIC_SCOPE = "SYNTHETIC_TECHNICAL"


def recover_candidate(
    admission: PreBacktestValidation, execution_id: str, *, dataset_bytes: bytes
) -> dict:
    """Return inert configuration and its evidence. Dataset bytes must match original."""
    if type(admission) is not PreBacktestValidation:
        raise TypeError("PRE_BACKTEST_VALIDATION_REQUIRED")
    with admission.journal.store.connection() as conn:
        conn.execute("BEGIN")
        decision = admission._decision_in(conn, execution_id, create=False)
        if (
            decision is None
            or decision["scope"] != SCOPE
            or decision["admitted"] is not True
            or decision["authorizes_execution"] is not False
            or decision["decision_id"] is None
        ):
            raise ValueError("PERSISTED_DECLARATIVE_ADMISSION_REQUIRED")
        outcome, (_, capabilities) = admission.design.inspect(
            execution_id, admission_connection=conn
        )
        spec = strict_json(
            canonical(outcome["result"]["specification"]).encode(), StrategySpecification
        )
        projected = projection(spec, capabilities)
        if identity("PreBacktestProjection", projected) != decision["projection_fingerprint"]:
            raise ValueError("DECLARATIVE_PROJECTION_CHANGED")
    rows = verify_dataset(dataset_bytes, spec, capabilities)
    return candidate_configuration(
        decision, projected, capabilities["dataset"]["sha256"], rows, scope=SYNTHETIC_SCOPE
    )


def candidate_configuration(decision, projected, dataset_sha256, rows, *, scope):
    """Map a previously verified admission to an inert configuration."""
    market, signals = projected["market"], projected["signals"]
    rules = {
        key: data(signals[key], Predicate).model_dump(mode="json") if signals[key] else None
        for key in ("long_entry", "long_exit", "short_entry", "short_exit")
    }
    parameters = declarative_ohlcv.Parameters.model_validate(
        {
            "profile": "ohlcv_design_subset_v1",
            "timeframe": market["timeframe"],
            "mode": projected["modes"][0],
            "warmup_bars": market["warmup_bars"],
            "expressions": projected["expressions"],
            **rules,
        }
    ).model_dump(mode="json")
    adapter = declarative_ohlcv.DeclarativeOHLCV
    configuration = {
        "name": adapter.name,
        "version": adapter.version,
        "parameters": parameters,
        "risk": projected["risk"],
    }
    evidence = {
        "scope": scope,
        "admission": decision,
        "adapter_sha256": sha(read(Path(declarative_ohlcv.__file__))),
        "configuration": configuration,
        "dataset_sha256": dataset_sha256,
        "dataset_rows": rows,
        "projection": projected,
        "authorizes_execution": False,
    }
    return evidence | {"evidence_id": identity("DeclarativeCandidateConfiguration", evidence)}
