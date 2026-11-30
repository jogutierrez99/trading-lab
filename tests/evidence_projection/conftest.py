"""Independent coherent fixtures; the original CONSUMED fixture is unchanged."""

from contextlib import ExitStack, contextmanager
from pathlib import Path

import pytest

from tests.coordinator.synthetic_support import primary
from tests.coordinator.test_circuit import executed as executed
from tests.coordinator.test_circuit import implemented as implemented
from tests.protocol_bridge.test_protocol_bridge import bridge as bridge
from trading_lab_catalog.models import Bundle, Case, Experiment, Run, Strategy, Version
from trading_lab_catalog.store import Store
from trading_lab_catalog.verification import parse, sha
from trading_lab_orchestration.agent_coordinator import AgentCoordinator
from trading_lab_orchestration.agent_evidence_projection import build_verified_projection
from trading_lab_orchestration.contracts import canonical


@contextmanager
def coherent_case(tmp_path_factory):
    """Seal under temporary input patches; own the bridge through every exit."""
    with ExitStack() as cases:
        with pytest.MonkeyPatch.context() as patch:
            d = cases.enter_context(
                contextmanager(bridge.__wrapped__)(
                    tmp_path_factory.mktemp("verified-projection"), patch, lambda *args: None
                )
            )
            implemented.__wrapped__(d)
            executed.__wrapped__(d)
            output = primary(d, d["audit_request"])
            assert output["result"]["status"] == "COMPLETE", output
            d["primary_result"] = output
            audit, run = d["audit_request"], d["run_root"]
            store = Store(d["work"].root / "coherent-catalogue/strategy-catalog.sqlite3")
            store.init()
            strategy = Strategy(
                id="sim_s",
                name="SYNTHETIC",
                description="Coherent independent fixture",
                source="fixture",
            )
            version = Version(
                id="sim_v",
                strategy_id="sim_s",
                semantic_version="1.0.0",
                implementation_reference="synthetic",
                code_sha256="a" * 64,
            )
            exp = Experiment(
                id="sim_experiment",
                version_id="sim_v",
                hypothesis="Synthetic only",
                market_type="spot",
                asset="BTCUSDT",
                timeframe="1h",
                direction="LONG_ONLY",
                parameters={"window": 20},
                configuration_sha256=audit.resolved_configuration_sha256,
                dataset_sha256=next(iter(audit.dataset_manifest_sha256.values())),
                experimental_protocol=audit.protocol,
                risk={"risk_per_trade_pct": 0.5},
                execution_assumptions={"entry_timing": "NEXT_OPEN"},
                holdout="UNOBSERVED",
                capital_policy="RESET_PER_SEGMENT",
            )
            row = Run(
                id="sim_run",
                experiment_id="sim_experiment",
                engine="synthetic_fixture",
                engine_version="1",
                job_sha256=sha((run.parents[2] / "request.json").read_bytes()),
                status="COMPLETE",
                kind="SYNTHETIC",
                evidence_reference="private host fixture",
                evidence_sha256=sha(Path(audit.execution_receipt).read_bytes()),
                audit_status="UNVERIFIED",
            )
            cases = []
            for segment in ("train", "validation", "test"):
                m = parse((run / segment / "result.json").read_bytes())["metrics"]
                cases.append(
                    Case.model_validate_json(
                        canonical(
                            {
                                "id": segment,
                                "run_id": "sim_run",
                                "segment": segment,
                                "scenario": "BASE",
                                "period_start_utc": m["start"],
                                "period_end_utc": m["end"],
                                "warmup_bars": d["spec"].manifest.data_requirements.warmup_bars,
                                "trades": 0,
                                "net_return_pct": 0.0,
                                "max_drawdown_pct": 0.0,
                                "win_rate_pct": None,
                                "profit_factor": None,
                                "capital_initial": 10000.0,
                                "costs": m["costs"],
                                "metrics": {"sharpe": None},
                                "audit_status": "UNVERIFIED",
                            }
                        )
                    )
                )
            store.ingest(
                Bundle(
                    strategies=[strategy],
                    versions=[version],
                    experiments=[exp],
                    runs=[row],
                    case_results=cases,
                ),
                source="E2 independent coherent fixture",
            )
            d["controller"] = AgentCoordinator(d["work"], store.path)
            d["coherent_catalogue"] = store.path
        # Consumers use the sealed objects, never a process-global input override.
        # This also makes independent, partially consumed instances order-safe.
        yield d


@pytest.fixture(scope="module")
def coherent(tmp_path_factory):
    with coherent_case(tmp_path_factory) as data:
        yield data


@pytest.fixture(scope="module")
def verified(coherent):
    d = coherent
    return d, build_verified_projection(d["controller"], d["request_id"])
