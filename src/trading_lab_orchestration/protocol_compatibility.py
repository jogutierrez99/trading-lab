"""Explicit host compatibility evidence. No protocol alias, runner or permission.

Only the marked disposable coordination workspace can issue/resolve records.
The Python host and its SQLite are trusted, just as DesignReviewHost is trusted.
"""

from datetime import datetime, timedelta
from importlib.metadata import version
from io import BytesIO
from pathlib import Path
from platform import python_version
from typing import Annotated, Literal

from pydantic import Field

from trading_lab_agents.designer_capabilities import (
    HISTORICAL_MODE,
    PROTOCOL,
    SOURCES,
    DesignCapabilities,
)
from trading_lab_agents.designer_models import StrategySpecification, strict_json
from trading_lab_agents.designer_semantics import (
    Expression,
    FeatureDefinition,
    Sizing,
    Stop,
    Target,
    data,
)
from trading_lab_agents.models import ID, SHA, Contract, Text, Texts, identity
from trading_lab_catalog.verification import parse, sha

from .agent_store import AgentJournal, SimulationWorkspace, safe_path
from .contracts import canonical
from .implementation_contracts import ImplementationPlan
from .workspaces import git

VERSION = "TLAgents.ohlcv-to-study/1.0"
DESTINATION = "StudyBackend v1 / lab_experiment_v1"
EXTRA_SOURCES = (
    "src/quant_lab/lab_schema.py",
    "src/quant_lab/lab_data.py",
    "src/quant_lab/strategies/base.py",
    "src/quant_lab/strategies/registry.py",
)
# These are reviewed Git blobs, not an assertion inferred from a version label.
EXTRA_PINS = {
    "src/quant_lab/lab_schema.py": (
        "1d3d42349197099e461bb123a7bb91ce4788342d4e1c17289193c757c743f78e"
    ),
    "src/quant_lab/lab_data.py": "124cc982c5167916ce24afe422e3dde65c1f2fd53837d8ca5fa20ba481656ac6",
    "src/quant_lab/strategies/base.py": (
        "96feba6411822f119ed735b78b2222dc7ac232e0f62f8ef9d0f767d1a3248daf"
    ),
    "src/quant_lab/strategies/registry.py": (
        "601fd930eba3aa54fbcb80396c799644f59610a75cbcd2e0697d7b2fecd1c521"
    ),
}


class Mapping(Contract):
    source: Text
    target: Text
    rule: Text
    relation: Literal["LOSSLESS_DECLARATIVE"]


class Facts(Contract):
    mapping_version: Literal["TLAgents.ohlcv-to-study/1.0"]
    request_id: ID
    admission_sha256: SHA
    revision: int = Field(ge=1, le=3)
    candidate_id: ID
    design_review_reference: ID
    design_result_sha256: SHA
    raw_proposal_sha256: SHA
    manifest_bytes_sha256: SHA
    manifest_sha256: SHA
    scientific_fingerprint: SHA
    specification_sha256: SHA
    specification_fingerprint: SHA
    source_protocol: Literal["ohlcv_design_subset_v1"]
    source_protocol_version: Literal["1.0"]
    capability_fingerprint: SHA
    protocol_sha256: SHA
    inspected_revision: Text
    instructions_version: Literal["TLAgents.designer/1.0"]
    checker_sha256_lf: SHA
    dependency_versions: dict[Text, Text]
    target_protocol: Literal["StudyBackend v1 / lab_experiment_v1"]
    backend: Literal["StudyBackend.v1"]
    target_base: Annotated[str, Field(pattern=r"^[a-f0-9]{40}$")]
    provenance: Literal["DISPOSABLE_GIT_FIXTURE"]
    source_hashes_lf: dict[Text, SHA]
    plan_sha256: SHA
    dataset_file_sha256: SHA
    dataset_format: Literal["SYNTHETIC_PARQUET_OHLCV"]
    dataset_rows: int = Field(ge=1, le=20000)
    checkpoint: SHA
    projection_sha256: SHA
    mapping: Annotated[list[Mapping], Field(min_length=1, max_length=40)]
    limitations: Texts


class ProtocolCompatibility(Contract):
    namespace: Literal["TLAgents"]
    schema_version: Literal["1.0"]
    contract_kind: Literal["ProtocolCompatibility"]
    scope: Literal["IMPLEMENTATION_PREPARATION_ONLY"]
    mode: Literal["SIMULATED_ONLY"]
    status: Literal["PREPARATION_COMPATIBLE"]
    reference: ID
    facts_sha256: SHA
    facts: Facts

    def verify(self):
        encoded = self.facts.model_dump(mode="json")
        if self.facts_sha256 != sha(canonical(encoded).encode()) or self.reference != identity(
            "ProtocolCompatibility", encoded
        ):
            raise ValueError("COMPATIBILITY_IDENTITY_CHANGED")


def _require(condition, code):
    if not condition:
        raise ValueError(code)


def _source_hashes(repo, commit=None):
    observed = {}
    commit = commit or git(repo, "rev-parse", "HEAD")
    for name, expected in sorted(({**SOURCES, **EXTRA_PINS}).items()):
        path = safe_path(repo, Path(repo) / name)
        observed[name] = sha(path.read_bytes().replace(b"\r\n", b"\n"))
        _require(observed[name] == expected, "EXECUTOR_SOURCE_CHANGED")
        committed = git(repo, "show", commit + ":" + name).replace("\r\n", "\n")
        # git() strips terminal whitespace, compare the same normalized content.
        _require(path.read_text(encoding="utf-8").strip() == committed, "EXECUTOR_UNCOMMITTED")
    return observed


def _dependencies():
    return {"python": python_version()} | {
        name: version(name) for name in ("pandas", "numpy", "pyarrow", "pydantic")
    }


def _checkpoint(root, path):
    from trading_lab_catalog.read_api import CatalogReader

    result = (
        CatalogReader(safe_path(root, path))
        .for_profile("designer")
        .query("list_strategies", page_size=1)
    )
    _require(result["status"] == "OK", "CATALOGUE_UNAVAILABLE")
    return result["checkpoint"]


def _envelope(text):
    value = parse(text)
    _require(
        set(value) == {"semantic_version", "declared", "scientific_data"}
        and value["semantic_version"] == "TLAgents.semantic/1.0",
        "SEMANTIC_BINDING_REQUIRED",
    )
    return value


def projection(spec, cap):
    """Typed faithful projection; never a replacement HypothesisManifest."""
    from quant_lab.config import CostsConfig, RiskConfig
    from quant_lab.execution_config import ExecutionConfig
    from quant_lab.lab_schema import Market

    m, p = spec.manifest, cap["protocol"]
    _require(p == PROTOCOL, "UNVERIFIED_CAPABILITY")
    _require(
        spec.status == "SPECIFICATION_PREPARED"
        and m is not None
        and spec.implementation_operation == "NEW_STRATEGY"
        and m.requires_new_strategy_code,
        "UNSUPPORTED_IMPLEMENTATION_REQUIRES_NEW_REVIEW",
    )
    _require(m.execution_assumptions.runner_protocol == p["reference_id"], "PROTOCOL_INCOMPATIBLE")
    _require(spec.capability_reference_ids == [p["reference_id"]], "CAPABILITY_REFERENCE_CHANGED")
    _require(
        m.execution_assumptions.market_mode in p["market_modes"]
        and m.data_requirements.timeframe in p["timeframes"]
        and len(m.data_requirements.assets) == 1,
        "MARKET_UNSUPPORTED",
    )
    _require(
        set(m.signal_spec.unsupported_modes) in ({"SHORT_ONLY"}, {"LONG_ONLY"}),
        "DIRECTION_UNSUPPORTED",
    )
    mode = next(iter(set(("LONG_ONLY", "SHORT_ONLY")) - set(m.signal_spec.unsupported_modes)))
    _require(
        set(m.signal_spec.unsupported_modes) in ({"SHORT_ONLY"}, {"LONG_ONLY"})
        and mode in p["directions"][m.execution_assumptions.market_mode],
        "DIRECTION_UNSUPPORTED",
    )
    market = Market(
        symbol=m.data_requirements.assets[0],
        timeframe=m.data_requirements.timeframe,
        dataset="sealed-synthetic-input",
        warmup_bars=m.data_requirements.warmup_bars,
    )
    features, sizes, robustness = (
        _envelope(m.signal_spec.feature_definitions),
        _envelope(m.execution_assumptions.sizing),
        _envelope(m.evaluation_plan.robustness_plan),
    )
    f = data(features["declared"], FeatureDefinition)
    _require(
        features["scientific_data"]
        == {"formulas": [v.model_dump(mode="json") for v in spec.formulas]}
        and f.formulas == [v.name for v in spec.formulas]
        and f.warmup.bars == market.warmup_bars,
        "FORMULA_BINDING_CHANGED",
    )
    params = m.parameter_space.parameters
    _require(all(len(v.values) == 1 for v in params.values()), "PARAMETERS_NOT_FROZEN")
    expressions = {}
    for formula in spec.formulas:
        e = data(formula.expression, Expression)
        window = params[e.window].values[0] if isinstance(e.window, str) else e.window
        _require(
            type(window) is int
            and 1 <= window <= 10000
            and formula.lookback_bars == window
            and formula.shift_bars == e.shift
            and e.timeframe == market.timeframe
            and formula.availability == "CANDLE_CLOSE"
            and formula.units == "PRICE"
            and e.shift >= 0
            and f.warmup.bars >= window + e.shift + int(e.operator == "ATR_SMA"),
            "FORMULA_UNSUPPORTED",
        )
        expressions[formula.name] = e.model_dump(mode="json") | {"window": window}
    stop, target, sizing = (
        data(m.execution_assumptions.stop, Stop),
        data(m.execution_assumptions.target, Target),
        data(sizes["declared"], Sizing),
    )
    risk = spec.risk_constraints.model_dump(mode="json")
    _require(
        sizes["scientific_data"]
        == {"capital_policy": spec.capital_policy, "risk_constraints": risk}
        and all(getattr(sizing, k) == v for k, v in risk.items())
        and sizing.method == "stop_risk"
        and sizing.position_pct is None
        and sizing.max_open_positions == 1
        and sizing.capital_policy == spec.capital_policy == "RESET_PER_SEGMENT",
        "RISK_OR_CAPITAL_UNSUPPORTED",
    )
    _require(stop.formula in expressions, "STOP_UNSUPPORTED")
    atr = expressions[stop.formula]
    _require(atr["operator"] == "ATR_SMA" and atr["shift"] == 0, "STOP_UNSUPPORTED")
    scenarios = sorted(
        [c.model_dump(mode="json") for c in spec.cost_scenarios], key=lambda c: c["name"]
    )
    _require(
        robustness["scientific_data"]
        == {
            "cost_scenarios": scenarios,
            "capability_fingerprint": identity("DesignCapabilities", cap),
            "protocol_sha256": cap["protocol_sha256"],
            "dataset_sha256": cap["dataset"]["sha256"],
        },
        "CAPABILITY_OR_COST_BINDING_CHANGED",
    )
    costs = {
        c["name"]: CostsConfig(**{k: v for k, v in c.items() if k != "name"}) for c in scenarios
    }
    _require(set(costs) == {"BASE", "ADVERSE"}, "COSTS_UNSUPPORTED")
    for key in ("trading_fee_pct", "slippage_pct", "spread_pct"):
        _require(
            getattr(costs["BASE"], key) == getattr(m.execution_assumptions, key)
            and getattr(costs["ADVERSE"], key) >= getattr(costs["BASE"], key),
            "COSTS_CHANGED",
        )
    _require(
        m.execution_assumptions.entry_timing == "NEXT_OPEN"
        and m.signal_spec.availability == "CANDLE_CLOSE"
        and m.execution_assumptions.intrabar_policy == p["intrabar"]
        and m.data_requirements.gap_policy == f.gaps == p["gap_policy"]
        and m.data_requirements.funding_policy == p["funding"][m.execution_assumptions.market_mode],
        "EXECUTION_SEMANTICS_UNSUPPORTED",
    )
    r = RiskConfig(
        **{k: v for k, v in risk.items() if k != "max_open_positions"},
        stop_method="atr",
        atr_period=atr["window"],
        atr_multiplier=stop.multiple,
        risk_reward=target.multiple,
        sizing_method="stop_risk",
        stop_enabled=True,
        take_profit_enabled=True,
        max_holding_bars=target.time_stop_bars,
    )
    execution = ExecutionConfig(
        market_mode=m.execution_assumptions.market_mode,
        direction="long",
        **{k: v for k, v in p["execution_filters"].items() if k != "rounding"},
    )
    return {
        "market": market.model_dump(mode="json"),
        "modes": [mode],
        "risk": r.model_dump(mode="json"),
        "execution": execution.model_dump(mode="json"),
        "initial_cash": sizing.capital_initial,
        "capital_policy": spec.capital_policy,
        "costs": {k: v.model_dump(mode="json") for k, v in costs.items()},
        "parameters": {k: v.values for k, v in params.items()},
        "periods": {
            k: getattr(m.evaluation_plan, k).model_dump(mode="json")
            for k in ("train", "validation", "test")
        },
        "expressions": expressions,
        "signals": m.signal_spec.model_dump(mode="json"),
        "fill_rule": "STOP_GAP_OPEN_TARGET_GAP_TARGET_STOP_FIRST",
        "selection": "TRAIN_ONLY_NO_WF",
        "gaps": f.gaps,
        "readiness": "PROPOSED_NEW_IMPLEMENTATION_NOT_FIDELITY_CERTIFIED",
    }


def verify_dataset(raw, spec, cap):
    """Bounded synthetic Parquet; reject before decompression beyond metadata limit."""
    import numpy as np
    import pandas as pd
    import pyarrow.parquet as pq

    _require(type(raw) is bytes and 1 <= len(raw) <= 65536, "SYNTHETIC_DATA_REQUIRED")
    _require(sha(raw) == cap["dataset"]["sha256"], "DATASET_BYTES_CHANGED")
    file = pq.ParquetFile(BytesIO(raw))
    _require(file.metadata.num_rows <= 20000 and file.metadata.num_columns == 6, "DATASET_LIMIT")
    import pyarrow as pa

    schema = file.schema_arrow
    _require(
        set(schema.names) == {"open", "high", "low", "close", "volume", "__index_level_0__"}
        and all(
            pa.types.is_floating(schema.field(k).type)
            for k in ("open", "high", "low", "close", "volume")
        )
        and pa.types.is_timestamp(schema.field("__index_level_0__").type)
        and schema.field("__index_level_0__").type.tz == "UTC"
        and sum(
            file.metadata.row_group(i).total_byte_size for i in range(file.metadata.num_row_groups)
        )
        <= 8 * 1024 * 1024,
        "DATASET_SCHEMA_OR_DECOMPRESSION_LIMIT",
    )
    frame = file.read().to_pandas()
    _require(list(frame.columns) == ["open", "high", "low", "close", "volume"], "DATASET_SCHEMA")
    _require(
        isinstance(frame.index, pd.DatetimeIndex)
        and str(frame.index.tz) == "UTC"
        and frame.index.is_unique
        and frame.index.is_monotonic_increasing,
        "DATASET_TIMESTAMPS",
    )
    market, m = cap["dataset"]["market"], spec.manifest
    _require(
        (market["asset"], market["market_type"], market["timeframe"])
        == (
            m.data_requirements.assets[0],
            m.execution_assumptions.market_mode,
            m.data_requirements.timeframe,
        ),
        "DATASET_MARKET_CHANGED",
    )
    start, end = (
        datetime.fromisoformat(market[k]) for k in ("coverage_start_utc", "coverage_end_utc")
    )
    delta = timedelta(hours={"1h": 1, "4h": 4, "1d": 24}[market["timeframe"]])
    expected = pd.date_range(start, end, freq=delta, inclusive="left")
    _require(frame.index.equals(expected), "DATASET_COVERAGE_OR_GAPS")
    values = frame.to_numpy(dtype=float)
    _require(
        np.isfinite(values).all()
        and (frame[["open", "high", "low", "close"]] > 0).all().all()
        and (frame.volume >= 0).all()
        and (frame.low <= frame[["open", "close", "high"]].min(axis=1)).all()
        and (frame.high >= frame[["open", "close", "low"]].max(axis=1)).all(),
        "DATASET_OHLCV",
    )
    _require(
        start <= m.evaluation_plan.train.start - delta * m.data_requirements.warmup_bars
        and end >= m.evaluation_plan.test.end,
        "DATASET_PERIOD_COVERAGE",
    )
    return len(frame)


def issue(owner, request_id, plan, repo, capabilities, dataset_bytes, *, revision=1):
    """Trusted host issues immutable facts; no implementation permission is issued."""
    _require(type(capabilities) is DesignCapabilities, "HOST_CAPABILITY_REQUIRED")
    _require(capabilities.payload()["mode"] != HISTORICAL_MODE, "SYNTHETIC_COMPATIBILITY_ONLY")
    owner.workspace.check()
    repo = safe_path(owner.workspace.root, repo)
    spec = owner.specification(request_id)
    cap = capabilities.payload()
    _require(cap["source_hashes_lf"] == SOURCES, "CAPABILITY_SOURCE_CHANGED")
    proj = projection(spec, cap)
    rows = verify_dataset(dataset_bytes, spec, cap)
    hashes = _source_hashes(repo)
    plan = ImplementationPlan.model_validate_json(plan.model_dump_json())
    _require(plan.operation == spec.implementation_operation, "PLAN_OPERATION_CHANGED")
    row = owner.journal.operation(request_id, "DESIGN")
    inputs = parse(row["input_json"])["inputs"]
    _require(inputs["capabilities"] == capabilities.fingerprint, "DESIGN_CAPABILITY_CHANGED")
    with owner.workspace.queue.connection() as c:
        owner.journal.permission(
            c,
            row["permission"],
            request_id,
            "DESIGN",
            owner.design_binding(request_id, spec.research_hypothesis_id, capabilities),
        )
    receipt = parse(row["receipt_json"])["book"]
    raw_proposal = bytes.fromhex(receipt["response_hex"])
    manifest_bytes = spec.manifest.snapshot().encode()
    cp = parse(receipt["context_hex"] and bytes.fromhex(receipt["context_hex"]))
    facts = Facts(
        mapping_version=VERSION,
        request_id=request_id,
        admission_sha256=sha(canonical(owner.journal.request(request_id)).encode()),
        revision=revision,
        candidate_id=spec.research_hypothesis_id,
        design_review_reference=inputs["review"],
        design_result_sha256=row["result_sha"],
        raw_proposal_sha256=sha(raw_proposal),
        manifest_bytes_sha256=sha(manifest_bytes),
        manifest_sha256=sha(manifest_bytes),
        scientific_fingerprint=spec.manifest.fingerprint(),
        specification_sha256=sha(spec.model_dump_json().encode()),
        specification_fingerprint=identity("StrategySpecification", spec.model_dump(mode="json")),
        source_protocol="ohlcv_design_subset_v1",
        source_protocol_version="1.0",
        capability_fingerprint=capabilities.fingerprint,
        protocol_sha256=cap["protocol_sha256"],
        inspected_revision=cap["source_revision"],
        instructions_version="TLAgents.designer/1.0",
        checker_sha256_lf=sha(Path(__file__).read_bytes().replace(b"\r\n", b"\n")),
        dependency_versions=_dependencies(),
        target_protocol=DESTINATION,
        backend="StudyBackend.v1",
        target_base=git(repo, "rev-parse", "HEAD"),
        provenance="DISPOSABLE_GIT_FIXTURE",
        source_hashes_lf=hashes,
        plan_sha256=sha(plan.model_dump_json().encode()),
        dataset_file_sha256=sha(dataset_bytes),
        dataset_format="SYNTHETIC_PARQUET_OHLCV",
        dataset_rows=rows,
        checkpoint=cp["catalogue"]["checkpoint"],
        projection_sha256=sha(canonical(proj).encode()),
        mapping=[
            Mapping(source=a, target=b, rule=r, relation="LOSSLESS_DECLARATIVE")
            for a, b, r in (
                ("formulas", "strategy_features", "CAUSAL_DECLARED_NOT_CODE_CERTIFIED"),
                ("execution_assumptions", "risk/execution", "ATR_STOP_RISK_NEXT_OPEN"),
                ("cost_scenarios", "costs/ADVERSE", "PERCENT_BOTH_SIDES_HALF_SPREAD"),
                ("evaluation_plan", "periods", "RESET_PER_SEGMENT_TRAIN_SELECTION"),
            )
        ],
        limitations=[
            "SIMULATED_ONLY_NO_EXECUTION_AUTHORITY",
            "NEW_CODE_FIDELITY_AND_PREFIX_INVARIANCE_NOT_CERTIFIED",
            "SYNTHETIC_DATA_ONLY_NOT_A_LAB_BUNDLE_OR_MARKET_AVAILABILITY",
            "EXPOSURE_CAPPED_AT_ENTRY_NOT_A_LIFETIME_GUARANTEE",
        ],
    )
    _require(
        _checkpoint(owner.workspace.root, owner.catalogue) == facts.checkpoint,
        "REVIEW_CHECKPOINT_CHANGED",
    )
    payload = facts.model_dump(mode="json")
    record = ProtocolCompatibility(
        namespace="TLAgents",
        schema_version="1.0",
        contract_kind="ProtocolCompatibility",
        scope="IMPLEMENTATION_PREPARATION_ONLY",
        mode="SIMULATED_ONLY",
        status="PREPARATION_COMPATIBLE",
        reference=identity("ProtocolCompatibility", payload),
        facts_sha256=sha(canonical(payload).encode()),
        facts=facts,
    )
    raw = record.model_dump_json().encode()
    _require(len(raw) <= 65536, "COMPATIBILITY_LIMIT")
    evidence = canonical(
        {
            "manifest_hex": manifest_bytes.hex(),
            "specification_hex": spec.model_dump_json().encode().hex(),
            "proposal_hex": raw_proposal.hex(),
            "capabilities": cap,
            "projection": proj,
            "dataset_hex": dataset_bytes.hex(),
            "repo": str(repo),
            "catalogue": str(owner.catalogue),
        }
    )
    _require(len(evidence.encode()) <= 512 * 1024, "COMPATIBILITY_EVIDENCE_LIMIT")
    with owner.workspace.queue.transaction() as c:
        c.execute(
            "INSERT OR IGNORE INTO agent_compatibility VALUES(?,?,?,?,?)",
            (record.reference, request_id, raw.decode(), evidence, sha(evidence.encode())),
        )
        saved = c.execute(
            "SELECT * FROM agent_compatibility WHERE reference=?", (record.reference,)
        ).fetchone()
        _require(
            saved["payload"] == raw.decode() and saved["evidence"] == evidence,
            "COMPATIBILITY_RECORD_CONFLICT",
        )
    return record.reference


def load(store, reference):
    with store.connection() as c:
        row = c.execute(
            "SELECT * FROM agent_compatibility WHERE reference=?", (reference,)
        ).fetchone()
    _require(row is not None, "COMPATIBILITY_REFERENCE_REQUIRED")
    record = strict_json(row["payload"].encode(), ProtocolCompatibility)
    record.verify()
    _require(sha(row["evidence"].encode()) == row["evidence_sha"], "COMPATIBILITY_EVIDENCE_CHANGED")
    _require(len(row["evidence"].encode()) <= 512 * 1024, "COMPATIBILITY_EVIDENCE_LIMIT")
    evidence = parse(row["evidence"])
    facts = record.facts
    _require(
        sha(bytes.fromhex(evidence["manifest_hex"]))
        == facts.manifest_bytes_sha256
        == facts.manifest_sha256
        and sha(bytes.fromhex(evidence["specification_hex"])) == facts.specification_sha256
        and sha(bytes.fromhex(evidence["proposal_hex"])) == facts.raw_proposal_sha256
        and sha(bytes.fromhex(evidence["dataset_hex"])) == facts.dataset_file_sha256,
        "COMPATIBILITY_BYTE_BINDING_CHANGED",
    )
    return record, evidence


def permission_binding(record):
    return sha(
        canonical(
            {
                "compatibility": record.reference,
                "facts_sha256": record.facts_sha256,
                "scope": "IMPLEMENTATION",
                "revision": record.facts.revision,
            }
        ).encode()
    )


def validate(store, reference, permission, repo, plan, manifest, *, base_commit=None):
    """Resolve host record and external simulated permission; nothing inferred from JSON."""
    workspace = SimulationWorkspace(store.path.parent.parent)
    _require(
        store.path.absolute() == workspace.queue.path.absolute(),
        "CANONICAL_SIMULATION_QUEUE_REQUIRED",
    )
    journal = AgentJournal(workspace)
    record, e = load(store, reference)
    f = record.facts
    if base_commit is not None:
        _require(base_commit == f.target_base, "COMPATIBILITY_PREPARATION_BASE_CHANGED")
    _require(
        f.checker_sha256_lf == sha(Path(__file__).read_bytes().replace(b"\r\n", b"\n"))
        and f.dependency_versions == _dependencies(),
        "COMPATIBILITY_CHECKER_CHANGED",
    )
    _require(
        _checkpoint(workspace.root, e["catalogue"]) == f.checkpoint,
        "REVIEW_CHECKPOINT_CHANGED",
    )
    _require(str(Path(repo).absolute()) == e["repo"], "COMPATIBILITY_REPOSITORY_CHANGED")
    _require(git(repo, "rev-parse", "HEAD") == f.target_base, "EXECUTOR_BASE_CHANGED")
    _require(_source_hashes(repo, f.target_base) == f.source_hashes_lf, "EXECUTOR_SOURCE_CHANGED")
    _require(
        plan.model_dump_json() and sha(plan.model_dump_json().encode()) == f.plan_sha256,
        "COMPATIBILITY_PLAN_CHANGED",
    )
    _require(
        manifest.snapshot().encode() == bytes.fromhex(e["manifest_hex"])
        and sha(manifest.snapshot().encode()) == f.manifest_sha256
        and manifest.fingerprint() == f.scientific_fingerprint,
        "COMPATIBILITY_MANIFEST_CHANGED",
    )
    spec = strict_json(bytes.fromhex(e["specification_hex"]), StrategySpecification)
    _require(
        spec.manifest == manifest
        and identity("StrategySpecification", spec.model_dump(mode="json"))
        == f.specification_fingerprint,
        "COMPATIBILITY_SPECIFICATION_CHANGED",
    )
    _require(
        identity("DesignCapabilities", e["capabilities"]) == f.capability_fingerprint,
        "CAPABILITY_CHANGED",
    )
    _require(
        projection(spec, e["capabilities"]) == e["projection"]
        and sha(canonical(e["projection"]).encode()) == f.projection_sha256,
        "COMPATIBILITY_MAPPING_CHANGED",
    )
    _require(
        verify_dataset(bytes.fromhex(e["dataset_hex"]), spec, e["capabilities"]) == f.dataset_rows,
        "DATASET_CHANGED",
    )
    row = journal.operation(f.request_id, "DESIGN")
    _require(
        row is not None
        and row["status"] == "COMPLETE"
        and row["result_sha"] == f.design_result_sha256,
        "DESIGN_REVIEW_CHANGED",
    )
    _require(
        sha(canonical(journal.request(f.request_id)).encode()) == f.admission_sha256,
        "ADMISSION_CHANGED",
    )
    with store.connection() as c:
        journal.permission(
            c, permission, f.request_id, "IMPLEMENTATION", permission_binding(record)
        )
    return record


def verify_workspace(record, attempt, boundary, *, request_base=None):
    """Check immutable identities and actual protected inputs before any scaffold."""
    facts = record.facts
    _require(attempt["base_commit"] == facts.target_base, "COMPATIBILITY_ATTEMPT_BASE_CHANGED")
    if request_base is not None:
        _require(request_base == facts.target_base, "COMPATIBILITY_REQUEST_BASE_CHANGED")
    workspace = Path(attempt["workspace"])
    _require(
        git(workspace, "rev-parse", "HEAD") == facts.target_base,
        "COMPATIBILITY_WORKSPACE_BASE_CHANGED",
    )
    boundary.pin_base_files(workspace, facts.target_base)
    _require(
        _source_hashes(workspace, facts.target_base) == facts.source_hashes_lf,
        "COMPATIBILITY_WORKSPACE_SOURCE_CHANGED",
    )
    boundary.check()


def verify_preparation_base(record, repo, base_commit):
    """The HEAD recheck supplements, and never replaces, the immutable binding."""
    _require(base_commit == record.facts.target_base, "COMPATIBILITY_PREPARATION_BASE_CHANGED")
    _require(
        git(repo, "rev-parse", "HEAD") == base_commit,
        "COMPATIBILITY_HEAD_CHANGED_BEFORE_RESERVATION",
    )
    _require(
        _source_hashes(repo, base_commit) == record.facts.source_hashes_lf,
        "EXECUTOR_SOURCE_CHANGED",
    )
