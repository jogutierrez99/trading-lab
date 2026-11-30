"""Passive exact host capability. No imports of operational verifiers or stores."""

from trading_lab_catalog.verification import parse, sha
from trading_lab_orchestration.audit_contracts import AuditVerdict
from trading_lab_orchestration.contracts import canonical

from .context import ResearchError
from .designer_models import strict_json
from .verified_audit_models import TRANSFORM_VERSION, VERIFIER_VERSION, VerifiedAuditProjection

_FACTORY_TOKEN = object()


class HostVerifiedAuditProjection:
    """Trusted-host capability, not JSON evidence or isolation from hostile Python.

    All IO belongs to the injected host verifier. Providers receive only detached
    public data, never this object, callbacks or private evidence locators.
    """

    __slots__ = (
        "_owner",
        "_body",
        "_bundle",
        "_path",
        "_graph",
        "_raw",
        "_check",
        "_verify",
        "metrics",
    )

    def __init__(
        self, token, owner, body, bundle, path, graph, raw, metrics, check=None, verify=None
    ):
        if token is not _FACTORY_TOKEN:
            raise TypeError("HOST_VERIFIER_FACTORY_REQUIRED")
        self._owner, self._body = owner, canonical(body.model_dump(mode="json")).encode()
        self._bundle, self._path, self._graph, self._raw = bundle, path, graph, raw
        self._check, self._verify, self.metrics = check, verify, dict(metrics)

    def __setattr__(self, name, value):
        if hasattr(self, name):
            raise AttributeError("Immutable host verification capability")
        super().__setattr__(name, value)

    def projection(self):
        return strict_json(self._body, VerifiedAuditProjection, 65536)

    def snapshot(self):
        p = self.projection()
        return {
            "expected_sha256": p.body.original_verdict_sha256,
            "projection_id": p.projection_id,
            "projection_sha256": sha(self._body),
            "evidence_index_sha256": p.body.evidence_index_sha256,
            "verifier_version": VERIFIER_VERSION,
            "transformation_version": TRANSFORM_VERSION,
        }

    def verdict(self):
        return strict_json(self._raw, AuditVerdict, 1048576)

    def verify_bundle(self):
        self._verify(self)

    def validate_for_graph(self, graph):
        self.verify_bundle()
        if sha(canonical(graph).encode()) != self._graph:
            raise ResearchError("PROJECTION_CATALOGUE_CHANGED")
        return parse(canonical(self.projection().body.primary))


def _issue_verified_source(owner, body, bundle, path, graph, raw, metrics, check, verify):
    """Internal Python host entry; never exported as a provider tool or JSON dispatch."""
    return HostVerifiedAuditProjection(
        _FACTORY_TOKEN, owner, body, bundle, path, graph, raw, metrics, check, verify
    )
