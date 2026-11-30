"""Explicit OFFLINE integration seam on AgentCoordinator, never another controller.

Real admission cannot use the simulation marker, permission or five-cent quote.
No current reviewed real price/billing bound is provided by this phase.
"""

from trading_lab_agents.context import CatalogContext, ResearchError, SourceDocument, source_context
from trading_lab_agents.models import INSTRUCTIONS_VERSION
from trading_lab_agents.openai_researcher import OpenAIResearcherProvider
from trading_lab_agents.researcher import SYSTEM_INSTRUCTIONS, QuantResearcher
from trading_lab_catalog.read_models import public_data
from trading_lab_catalog.verification import parse, sha

from .agent_coordinator import binding
from .contracts import canonical


def research_openai_offline(owner, request_id, permission, provider, *, quote=None):
    if type(provider) is not OpenAIResearcherProvider:
        raise TypeError("OFFLINE_OPENAI_ADAPTER_REQUIRED")
    # Existing _run/reserve/permission/receipts and canonical ledger own all states.
    # The role/operation key is RESEARCH, exactly the same slot as the legacy fake.
    request, raw, payload = owner._request(request_id)
    documents = tuple(
        SourceDocument(
            reference_id=d["reference_id"], kind=d["kind"], content=bytes.fromhex(d["content_hex"])
        )
        for d in payload["documents"]
    )
    provider.check_private_bytes(raw)
    provider.check_private_value(request.model_dump(mode="json"))
    for document in documents:
        provider.check_private_bytes(document.content)
    limits = owner.limits.model_copy(update={"max_pages": 1})
    context = CatalogContext(owner.catalogue, fixture_root=owner.workspace.root, limits=limits)
    inputs = {
        "request_sha": sha(raw),
        "provider_version": provider.version,
        "provider_configuration": provider.fingerprint,
        "instructions_version": INSTRUCTIONS_VERSION,
        "pagination": "SINGLE_PAGE_ONLY_R_LOW_01",
    }
    # Verify host review before a context capture or any API reservation.
    with owner.journal.store.connection() as c:
        owner.journal.permission(c, permission, request_id, "RESEARCH", binding(payload))
    # No continuation is followed: ContextLimits.max_pages=1 blocks rather than
    # truncating when a second page would be required. No catalogue patch or retry.
    prior = owner.journal.operation(request_id, "RESEARCH")
    if prior is None:
        sources = source_context(request, documents)
        provider.check_private_value(sources)
        capture = context.capture(request)
        packet = {
            "namespace": "TLAgents",
            "mode": "SIMULATED",
            "tools": [],
            "agent_id": "quant_researcher_v1",
            "instructions_version": INSTRUCTIONS_VERSION,
            "instructions": SYSTEM_INSTRUCTIONS,
            "request": request.model_dump(mode="json"),
            "documents": sources,
            "catalogue": capture.payload(),
        }
        if public_data(packet) != packet:
            raise ResearchError("PRIVATE_PROVIDER_CONTEXT")
        provider.check_private_value(packet)
        frozen = canonical(packet).encode()
        provider.check_private_bytes(frozen)
        if len(frozen) > limits.max_bytes:
            raise ResearchError("CONTEXT_LIMIT_EXCEEDED")
        inputs["frozen_context_sha256"] = sha(frozen)
    else:
        inputs["frozen_context_sha256"] = parse(prior["input_json"])["inputs"].get(
            "frozen_context_sha256"
        )
        if inputs["frozen_context_sha256"] is None:
            raise ValueError("RESEARCH_PROVIDER_ROUTE_CONFLICT")
    provider.freeze_context(inputs["frozen_context_sha256"])
    book = owner._book(request_id)
    agent = QuantResearcher(context, provider, book)
    result = owner._run(
        request_id,
        "RESEARCH",
        inputs,
        permission,
        binding(payload),
        provider,
        book,
        request.request_id,
        lambda: agent.run(raw, documents=documents),
        quote=quote,
    )
    # A replay is an existing result, never another invocation. Do not expose a
    # cached value that conflicts with the current known-credential policy.
    provider.check_private_value(result)
    return result


def require_real_research_admission():
    """Fail closed; neither simulation permissions nor quotes authorize a real API.

    A later reviewed host integration must supply canonical reserve, actual model
    pricing/upper token bound, billing attribution, and a real external API permit.
    No such permit is issued or fabricated in 5.9C-A.
    """
    raise ValueError("REAL_RESEARCH_BLOCKED_NO_AUTHORIZATION_OR_ACCREDITED_COST_BOUND")
