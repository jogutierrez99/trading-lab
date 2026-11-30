from pathlib import Path

import pytest

from tests.designer.conftest import capabilities as design_capabilities
from tests.designer.conftest import make_handoff, specification
from trading_lab_agents.context import SourceDocument
from trading_lab_orchestration.agent_coordinator import AgentCoordinator, binding
from trading_lab_orchestration.agent_store import SimulationWorkspace
from trading_lab_orchestration.audit_model import Budget
from trading_lab_orchestration.contracts import canonical


@pytest.fixture
def setup(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).parents[1] / "catalog_api"))
    from catalog_read_support import make_catalogue

    work = SimulationWorkspace.create(tmp_path / "simulation")
    catalog = make_catalogue(work.root / "catalogue", audited=True)
    cap = design_capabilities.__wrapped__()
    handoff = make_handoff(catalog, work.root, cap)
    doc = SourceDocument(
        reference_id="source_01",
        kind="SYNTHETIC_PAPER",
        content=b"Synthetic hypothesis source. Not verified economic evidence.",
    )
    controller = AgentCoordinator(work, catalog[0].path)
    controller.admit(handoff["request"], (doc,), origin_key="operator_event_001")
    req = "request_01"
    permit = controller.journal.approve(
        req, "RESEARCH", binding(controller.journal.request(req)), actor="fixture_operator"
    )
    Budget(work.ledger).open_month(0, "Synthetic known global opening, no real budget")
    return {
        "work": work,
        "catalog": catalog,
        "cap": cap,
        "handoff": handoff,
        "doc": doc,
        "controller": controller,
        "request_id": req,
        "permission": permit,
    }


def research(data, **kwargs):
    return data["controller"].research(data["request_id"], data["permission"], **kwargs)


def design(data):
    first = research(data)
    assert first["result"]["status"] == "COMPLETE", first
    ctrl, req, cap = data["controller"], data["request_id"], data["cap"]
    candidate = first["result"]["hypothesis"]["candidates"][0]["hypothesis_id"]
    review = ctrl.journal.approve(
        req, "DESIGN", ctrl.design_binding(req, candidate, cap), actor="fixture_operator"
    )
    proposal = canonical(specification(data["handoff"], cap)).encode()
    result = ctrl.design(req, candidate, review, cap, proposal)
    return result, review, proposal, candidate
