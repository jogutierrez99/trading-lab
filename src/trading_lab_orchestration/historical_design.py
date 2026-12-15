"""Historical scientific handoff through the existing Researcher and Designer."""

from pathlib import Path

from trading_lab_agents.context import SourceDocument
from trading_lab_agents.designer_capabilities import HISTORICAL_MODE
from trading_lab_agents.designer_models import StrategySpecification, strict_json
from trading_lab_agents.models import identity
from trading_lab_catalog.verification import parse, read, sha

from .contracts import canonical
from .design_intake import _events
from .protocol_compatibility import projection

SOURCE_ID = "btc_spot_original_proposal"
SOURCE_KIND = "INTERNAL_RESEARCH_ANTECEDENT"
SOURCE_DOCUMENT_SHA256 = "2964f6aa1687fd217c41bb4668db700407bb4193f275b49ea72708492d1b3762"
SOURCE_SHA256 = "fc7c40c5ebbd16c584ba13578fb0eb8d0bef7c86d7a859ac36dd4da17cf0be90"
ADMISSION_VERSION = "TLAgents.DeclarativeHistoricalAdmission/1.0"


def historical_source(repository):
    """Return the internal crossover proposal as a technical antecedent."""
    content = read(Path(repository) / "docs/btc-spot-1h.md", limit=16 * 1024).replace(
        b"\r\n", b"\n"
    )
    if sha(content) != SOURCE_DOCUMENT_SHA256:
        raise ValueError("HISTORICAL_RESEARCH_SOURCE_CHANGED")
    excerpt = content[content.index(b"1. SMA50") : content.index(b"3. Guardar")]
    if sha(excerpt) != SOURCE_SHA256:
        raise ValueError("HISTORICAL_RESEARCH_EXCERPT_CHANGED")
    return SourceDocument(reference_id=SOURCE_ID, kind=SOURCE_KIND, content=excerpt)


def historical_research_input(repository, request_id):
    """Prepare an internal technical research request. No stage is run or approved."""
    doc = historical_source(repository)
    request = {
        "schema_version": "1.0",
        "contract_kind": "ResearchRequest",
        "request_id": request_id,
        "flow": "FLOW1",
        "objective": "Evaluate fixed SMA50/SMA200 level rules in retrospective BTC spot research",
        "market": {
            "asset": "BTCUSDT",
            "market_type": "spot",
            "timeframe": "1h",
            "requested_years": None,
            "coverage_start_utc": None,
            "coverage_end_utc": None,
        },
        "source_refs": [
            {
                "reference_id": doc.reference_id,
                "kind": doc.kind,
                "sha256": sha(doc.content),
                "verification": "HASH_VERIFIED",
                "limitations": ["Internal crossover antecedent; no validation for level rules"],
            }
        ],
        "catalog_context": [],
        "discovery": dict.fromkeys(
            ("statistics_reference_id", "searches_count", "period_start_utc", "period_end_utc")
        ),
        "max_hypotheses": 1,
        "status": "PREPARED",
        "limitations": ["Historical observations are retrospective; simulated providers only"],
        "notes": None,
    }
    return canonical(request).encode(), (doc,)


def historical_design_proposal(request_id, candidate, capabilities, *, created_at_utc):
    """Construct the proposed provider bytes; QuantStrategyDesigner still validates them."""
    cap = capabilities.payload()
    if (
        cap["mode"] != HISTORICAL_MODE
        or candidate["hypothesis_id"] != "btc_spot_sma_levels_technical_v1"
    ):
        raise ValueError("HISTORICAL_TECHNICAL_CANDIDATE_REQUIRED")
    dataset, protocol = cap["dataset"], cap["protocol"]
    study = dataset["historical_study"]
    warmup = {"bars": study["warmup_bars"], "nan": "BLOCK_ENTRY"}
    gap = protocol["gap_policy"]
    formulas = [
        {
            "name": name,
            "units": "PRICE",
            "availability": "CANDLE_CLOSE",
            "lookback_bars": window,
            "shift_bars": 0,
            "warmup_rule": canonical(warmup),
            "gap_rule": gap,
            "expression": canonical(
                {
                    "operator": operator,
                    "input": column,
                    "window": window,
                    "shift": 0,
                    "centered": False,
                    "fill": "NONE",
                    "timeframe": "1h",
                    "closed": True,
                }
            ),
        }
        for name, operator, column, window in (
            ("sma50", "SMA", "close", 50),
            ("sma200", "SMA", "close", 200),
            ("atr14", "ATR_SMA", "OHLC", 14),
        )
    ]
    risk = {
        "risk_per_trade_pct": 1.0,
        "max_position_pct": 25.0,
        "max_exposure_pct": 100.0,
        "max_open_positions": 1,
    }
    base = {"trading_fee_pct": 0.05, "slippage_pct": 0.03, "spread_pct": 0.01}
    capital_policy = "RESET_PER_SEGMENT"
    payload = {
        "schema_version": "1.0",
        "contract_kind": "StrategySpecification",
        "request_id": request_id,
        "research_hypothesis_id": candidate["hypothesis_id"],
        "status": "SPECIFICATION_PREPARED",
        "capital_policy": capital_policy,
        "capability_reference_ids": [protocol["reference_id"]],
        "implementation_operation": "NEW_STRATEGY",
        "formulas": formulas,
        "risk_constraints": risk,
        "missing_fields": [],
        "review_requirements": [],
        "notes": None,
        "cost_scenarios": [
            {"name": "BASE", **base},
            {"name": "ADVERSE", **{k: 2 * v for k, v in base.items()}},
        ],
        "manifest": {
            "schema_version": "1.0",
            "hypothesis_id": candidate["hypothesis_id"],
            "created_at_utc": created_at_utc,
            "researcher_version": "TLAgents.designer/1.0",
            "title": "BTC spot SMA50/SMA200 fixed levels",
            "market_hypothesis": candidate["statement"],
            "rationale": candidate["justification"],
            "source_refs": [
                {
                    "reference": source,
                    "accessed_on": created_at_utc[:10],
                    "verification": "UNVERIFIED",
                }
                for source in candidate["source_ids"]
            ],
            "data_requirements": {
                "assets": ["BTCUSDT"],
                "timeframe": "1h",
                "horizon": "Approved contiguous retrospective windows",
                "warmup_bars": warmup["bars"],
                "gap_policy": gap,
                "funding_policy": "NOT_APPLICABLE",
                "dataset_refs": [dataset["reference_id"] + ":sha256:" + dataset["sha256"]],
                "availability": "MANUALLY_VERIFIED",
            },
            "signal_spec": {
                "long_entry": canonical({"operator": "GT", "left": "sma50", "right": "sma200"}),
                "long_exit": canonical({"operator": "LT", "left": "sma50", "right": "sma200"}),
                "short_entry": None,
                "short_exit": None,
                "unsupported_modes": ["SHORT_ONLY"],
                "availability": "CANDLE_CLOSE",
                "feature_definitions": canonical(
                    {"formulas": [f["name"] for f in formulas], "warmup": warmup, "gaps": gap}
                ),
            },
            "parameter_space": {
                "parameters": {},
                "combination_limit": 1,
                "limit_rationale": "Fixed formula windows",
            },
            "execution_assumptions": {
                "market_mode": "spot",
                "runner_protocol": protocol["reference_id"],
                "entry_timing": "NEXT_OPEN",
                **base,
                "stop": canonical(
                    {"type": "ATR", "formula": "atr14", "multiple": 2.0, "freeze": "SIGNAL_CLOSE"}
                ),
                "target": canonical(
                    {
                        "type": "RISK_REWARD",
                        "multiple": 2.0,
                        "trailing": False,
                        "time_stop_bars": None,
                    }
                ),
                "sizing": canonical(
                    {
                        "method": "stop_risk",
                        "capital_initial": 10000.0,
                        "capital_policy": capital_policy,
                        **risk,
                        "position_pct": None,
                    }
                ),
                "intrabar_policy": protocol["intrabar"],
            },
            "evaluation_plan": {
                **{name: study[name] for name in ("train", "validation", "test")},
                "holdout_status": "CONSUMED",
                "holdout_risk": "Previously observed historical data",
                "walk_forward": "DISABLED_TRAIN_ONLY_SELECTION",
                "primary_metric": "net_expectancy_after_costs",
                "falsification": candidate["falsification"][0],
                "robustness_plan": canonical(
                    {
                        "selection_segment": "TRAIN",
                        "holdout_independent": False,
                        "cost_application": protocol["cost_application"],
                        "tests": ["Fixed BASE and ADVERSE retrospective scenarios"],
                    }
                ),
            },
            "novelty": {
                "prior_work": "Internal crossover antecedent",
                "known_searches": None,
                "known_variants": None,
            },
            "limitations": candidate["limitations"],
            "expected_compute_class": "SMALL",
            "requires_new_strategy_code": True,
            "status": "PROPOSED",
        },
    }
    raw = canonical(payload).encode()
    strict_json(raw, StrategySpecification)
    return raw


def require_historical_source(request, hypothesis):
    refs = {ref.reference_id: ref for ref in request.source_refs}
    source = refs.get(SOURCE_ID)
    if (
        source is None
        or source.kind != SOURCE_KIND
        or source.sha256 != SOURCE_SHA256
        or source.verification != "HASH_VERIFIED"
        or SOURCE_ID not in hypothesis["source_ids"]
    ):
        raise ValueError("HISTORICAL_RESEARCH_SOURCE_REQUIRED")


def historical_admission(owner, request_id, *, create=False):
    """Revalidate the persisted scientific stages and optionally seal an inert admission."""
    from .agent_coordinator import AgentCoordinator, binding

    if type(owner) is not AgentCoordinator or not owner.workspace.historical_research:
        raise TypeError("HISTORICAL_COORDINATOR_REQUIRED")
    request, _, _ = owner._request(request_id)
    research = owner.journal.operation(request_id, "RESEARCH")
    design = owner.journal.operation(request_id, "DESIGN")
    if any(row is None or row["status"] != "COMPLETE" for row in (research, design)):
        raise ValueError("HISTORICAL_RESEARCH_AND_DESIGN_REQUIRED")
    inputs = parse(design["input_json"])["inputs"]
    cap = inputs.get("historical_capabilities")
    if (
        type(cap) is not dict
        or cap["mode"] != HISTORICAL_MODE
        or identity("DesignCapabilities", cap) != inputs["capabilities"]
    ):
        raise ValueError("HISTORICAL_CAPABILITIES_REQUIRED")
    hypothesis = parse(research["result_json"])["hypothesis"]
    matching = [
        item for item in hypothesis["candidates"] if item["hypothesis_id"] == inputs["candidate_id"]
    ]
    if hypothesis["status"] != "HYPOTHESIS_PROPOSED" or len(matching) != 1:
        raise ValueError("HISTORICAL_HYPOTHESIS_REQUIRED")
    require_historical_source(request, matching[0])
    spec = owner.specification(request_id)
    planned = spec.manifest.evaluation_plan
    review_binding = binding(
        {
            "research_result_sha": research["result_sha"],
            "candidate_id": inputs["candidate_id"],
            "capabilities": inputs["capabilities"],
        }
    )
    with owner.journal.store.connection() as conn:
        owner.journal.permission(conn, design["permission"], request_id, "DESIGN", review_binding)
    if (
        spec.research_hypothesis_id != inputs["candidate_id"]
        or spec.manifest.data_requirements.dataset_refs
        != [cap["dataset"]["reference_id"] + ":sha256:" + cap["dataset"]["sha256"]]
        or spec.manifest.evaluation_plan.holdout_status != "CONSUMED"
        or (
            planned.model_dump(mode="json", include={"train", "validation", "test"})
            | {"warmup_bars": spec.manifest.data_requirements.warmup_bars}
        )
        != cap["dataset"]["historical_study"]
    ):
        raise ValueError("HISTORICAL_DESIGN_IDENTITY_OR_HOLDOUT_INVALID")
    projected = projection(spec, cap)
    value = {
        "protocol": ADMISSION_VERSION,
        "kind": "PRE_BACKTEST_DECISION",
        "scope": HISTORICAL_MODE,
        "request_id": request_id,
        "candidate_id": inputs["candidate_id"],
        "research_result_sha": research["result_sha"],
        "design_result_sha": design["result_sha"],
        "source_sha256": SOURCE_SHA256,
        "source_document_sha256": SOURCE_DOCUMENT_SHA256,
        "capabilities_sha": inputs["capabilities"],
        "specification_sha": sha(canonical(spec.model_dump(mode="json")).encode()),
        "manifest_sha": sha(spec.manifest.snapshot().encode()),
        "projection_fingerprint": identity("PreBacktestProjection", projected),
        "dataset_id": cap["dataset"]["historical_evidence"]["dataset_id"],
        "dataset_sha256": cap["dataset"]["sha256"],
        "data_approval_sha256": cap["dataset"]["historical_data_approval_sha256"],
        "admitted": True,
        "authorizes_execution": False,
    }
    value["decision_id"] = identity("HistoricalPreBacktestDecision", value)
    store = owner.journal.store
    with store.transaction() if create else store.connection() as conn:
        records = [e for e in _events(conn, request_id) if e.get("protocol") == ADMISSION_VERSION]
        if records:
            if records != [value]:
                raise ValueError("HISTORICAL_ADMISSION_CHANGED")
        elif create:
            owner.journal.event(conn, request_id, value)
        else:
            raise ValueError("HISTORICAL_ADMISSION_REQUIRED")
    return value, spec, cap, projected
