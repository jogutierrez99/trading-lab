"""Restricted bridges to existing Coordinator/CodexCLI/Outbox on disposable stores.

The frozen CircuitRequest and Executor are intentionally never invoked here.
"""

import sys
from pathlib import Path

from trading_lab_catalog.verification import parse, sha

from .agent_coordinator import binding
from .agent_store import safe_path
from .contracts import canonical
from .implementation import Coordinator
from .implementation_contracts import ImplementationPlan
from .processes import coordinator_lock

FAKE = r"""
import hashlib
import json
import sys
from pathlib import Path

if '--version' in sys.argv:
    print('codex-cli SIMULATED_ONLY')
    raise SystemExit(0)
if '--help' in sys.argv:
    print('--json --output-schema --output-last-message --sandbox '
          '--ignore-user-config --ephemeral')
    raise SystemExit(0)
if 'login' in sys.argv:
    print('Logged in using ChatGPT (synthetic fixture, no credentials)')
    raise SystemExit(0)
config = json.loads(Path(__file__).with_suffix('.json').read_text())
with Path(__file__).with_suffix('.calls').open('a') as f:
    f.write('simulated\n')
if config['scenario'] == 'fail':
    raise SystemExit(7)
request = json.loads(sys.stdin.read().rsplit('\n\n', 1)[1])
m = request['hypothesis_manifest']
features = json.loads(m['signal_spec']['feature_definitions'])['scientific_data']['formulas']
expressions = {v['name']: json.loads(v['expression']) for v in features}
# This simulator implements only the explicit synthetic prior-high fixture, never arbitrary code.
if (
    set(expressions) != {'prior_high', 'atr'}
    or expressions['prior_high'] != {
        'operator':'ROLLING_MAX','input':'high','window':'window','shift':1,
        'centered':False,'fill':'NONE','timeframe':'1h','closed':True
    }
    or expressions['atr'] != {
        'operator':'ATR_SMA','input':'OHLC','window':14,'shift':0,
        'centered':False,'fill':'NONE','timeframe':'1h','closed':True
    }
    or json.loads(m['signal_spec']['long_entry']) !=
        {'operator':'GT','left':'close','right':'prior_high'}
    or json.loads(m['signal_spec']['long_exit']) !=
        {'operator':'LT','left':'close','right':'prior_high'}
    or m['signal_spec']['short_entry'] is not None
    or m['signal_spec']['short_exit'] is not None
):
    raise SystemExit('SIMULATOR_FIXTURE_UNSUPPORTED')
target = request['plan']['target']
template = '''from pydantic import Field

from quant_lab.config import StrictModel
from quant_lab.features import atr
from quant_lab.strategies.base import BaseStrategy


class Parameters(StrictModel):
    window: int = Field(default=20, ge=1, le=10000)


class SimulatedSignal(BaseStrategy[Parameters]):
    name = __NAME__
    lab_timeframes = ("1h",)
    lab_modes = ("LONG_ONLY",)
    parameter_model = Parameters

    @classmethod
    def required_warmup(cls, parameters, timeframe):
        return max(parameters.get("window", 20) + 1, 15)

    def prepare_features(self, candles):
        result = candles.copy()
        result["prior_high"] = (
            candles.high.shift(1).rolling(self.parameters.window).max()
        )
        result["atr"] = atr(candles, 14)
        return result

    def generate_long_entries(self, features):
        return (features.close > features.prior_high).tolist()

    def generate_long_exits(self, features):
        return (features.close < features.prior_high).tolist()

    def generate_short_entries(self, features):
        return [False] * len(features)

    def generate_short_exits(self, features):
        return [False] * len(features)
'''
test_template = '''import runpy

import pandas as pd

from quant_lab.config import StrategyConfig


def test_simulated_prefix_invariance():
    strategy = runpy.run_path("__PATH__")[
        "SimulatedSignal"
    ]
    config = StrategyConfig(name="__TARGET__", parameters={"window": 20})
    instance = strategy(config)
    idx = pd.date_range("2024-01-01", periods=50, freq="h", tz="UTC")
    data = pd.DataFrame(
        {"open": 100.0, "high": 102.0, "low": 98.0, "close": 101.0, "volume": 1.0},
        index=idx,
    )
    original = data.copy(deep=True)
    full = instance.prepare_features(data)
    pd.testing.assert_frame_equal(
        full.iloc[:30], instance.prepare_features(data.iloc[:30])
    )
    pd.testing.assert_frame_equal(data, original)
    assert instance.generate_signals(data).short_entries == (False,) * len(data)
'''
for name in request['allowed_write_paths']:
    p = Path(name)
    p.parent.mkdir(parents=True, exist_ok=True)
    if name.startswith('src/'):
        text = template.replace('__NAME__', repr(target).replace("'", '"'))
    elif name.startswith('tests/'):
        text = test_template.replace('__PATH__', request['allowed_write_paths'][0])
        text = text.replace('__TARGET__', target)
    else:
        window = m['parameter_space']['parameters']['window']['values'][0]
        text = f'name: {target}\nenabled: false\nparameters: {{window: {window}}}\n'
    p.write_text(text, encoding='utf-8')
delivery = {
    'schema_version':'1.0','candidate_id':request['candidate_id'],'task_id':request['task_id'],
    'attempt_id':request['attempt_id'],'hypothesis_sha256':request['hypothesis_sha256'],
    'base_commit':request['base_commit'],'branch':request['branch'],'status':'IMPLEMENTED',
    'summary':'Synthetic prior-high fixture only; no backtest or economic certification',
    'files':[{'path':p,'sha256':hashlib.sha256(Path(p).read_bytes()).hexdigest()}
             for p in request['allowed_write_paths']],
    'tests_run':'NOT_RUN_BY_MODEL','warnings':['SIMULATED_ONLY'],
    'blockers':[],'prepared_commands':[],
}
Path(sys.argv[sys.argv.index('--output-last-message')+1]).write_text(
    json.dumps(delivery), encoding='utf-8'
)
print(json.dumps({'type':'turn.completed','usage':{'input_tokens':0,'output_tokens':0}}))


"""


class SimulatedCodex:
    def __init__(self, root, *, scenario="valid"):
        if scenario not in {"valid", "fail"}:
            raise ValueError("SIMULATED_CODEX_SCENARIO")
        self.root = Path(root).absolute()
        safe_path(self.root, self.root)
        self.root.mkdir(parents=True, exist_ok=False)
        self.script = self.root / "fake_codex.py"
        self.script.write_text(FAKE, encoding="utf-8")
        self.config = self.script.with_suffix(".json")
        from .contracts import canonical

        self.config.write_text(canonical({"scenario": scenario}), encoding="utf-8")
        self.fingerprint = binding(
            {"script": sha(self.script.read_bytes()), "config": sha(self.config.read_bytes())}
        )

    def command(self):
        safe_path(self.root, self.script)
        safe_path(self.root, self.config)
        if (
            binding(
                {"script": sha(self.script.read_bytes()), "config": sha(self.config.read_bytes())}
            )
            != self.fingerprint
            or self.script.read_text(encoding="utf-8") != FAKE
        ):
            raise ValueError("SIMULATED_CODEX_CHANGED")
        return [sys.executable, str(self.script)]


def implementation_binding(owner, request_id, plan, revision=1, *, compatibility_reference=None):
    plan = ImplementationPlan.model_validate_json(plan.model_dump_json())
    spec = owner.specification(request_id)
    if plan.operation != spec.implementation_operation:
        raise ValueError("IMPLEMENTATION_OPERATION_MISMATCH")
    return (
        binding(
            {
                "specification": spec.model_dump(mode="json"),
                "plan": plan.model_dump(mode="json"),
                "revision": revision,
            }
        )
        if compatibility_reference is None
        else _bridge_binding(owner, request_id, plan, revision, compatibility_reference)
    )


def _bridge_binding(owner, request_id, plan, revision, reference):
    from .protocol_compatibility import load, permission_binding

    record, _ = load(owner.workspace.queue, reference)
    if (record.facts.request_id, record.facts.revision, record.facts.plan_sha256) != (
        request_id,
        revision,
        sha(plan.model_dump_json().encode()),
    ):
        raise ValueError("COMPATIBILITY_ADMISSION_CHANGED")
    return permission_binding(record)


def implement(
    owner,
    request_id,
    permission,
    plan,
    repo,
    artifacts,
    fake,
    *,
    revision=1,
    compatibility_reference=None,
    resume_preparation=False,
):
    if type(fake) is not SimulatedCodex:
        raise TypeError("EXPLICIT_SIMULATED_CODEX_REQUIRED")
    for path in (repo, artifacts, fake.root):
        safe_path(owner.workspace.root, path)
    if compatibility_reference is None:
        raise ValueError("EXPLICIT_COMPATIBILITY_REQUIRED")
    expected = implementation_binding(
        owner, request_id, plan, revision, compatibility_reference=compatibility_reference
    )
    spec = owner.specification(request_id)
    from .protocol_compatibility import validate

    validate(owner.workspace.queue, compatibility_reference, permission, repo, plan, spec.manifest)
    inputs = {
        "binding": expected,
        "repo": str(Path(repo).absolute()),
        "artifacts": str(Path(artifacts).absolute()),
        "fake": fake.fingerprint,
        "compatibility": compatibility_reference,
    }
    with owner._lock, coordinator_lock(owner.workspace.root / "agents.lock"):
        fresh = owner.journal.reserve(
            request_id, "IMPLEMENTATION", inputs, permission, expected, revision
        )
        if not fresh:
            existing = owner.journal.operation(request_id, "IMPLEMENTATION", revision)
            if not resume_preparation or existing["status"] != "RESERVED":
                return owner.inspect(request_id, "IMPLEMENTATION", revision)
        owner.fault("IMPLEMENTATION_RESERVED")
        fake.command()  # Validate simulator before reserving an existing attempt.
        record = owner.workspace.queue.register(spec.manifest)
        with owner.workspace.queue.connection() as c:
            candidate = c.execute(
                "SELECT manifest_sha256 FROM candidates WHERE candidate_id=?",
                (record["candidate_id"],),
            ).fetchone()
            if candidate["manifest_sha256"] != sha(spec.manifest.snapshot().encode()):
                raise ValueError("SCIENTIFIC_DEDUP_FULL_MANIFEST_CONFLICT")
            prior = c.execute(
                "SELECT * FROM attempts WHERE task_id=? ORDER BY number DESC",
                (record["task_id"],),
            ).fetchone()
            if not fresh and prior is not None:
                # This operation may have reserved an attempt before the process stopped.
                # No inference from a missing child_pid; preparation itself may be incomplete.
                raise ValueError("PREPARATION_RECONCILIATION_REQUIRED")
        owner.fault("BEFORE_COMPATIBILITY_PREPARE")
        old = Coordinator(owner.workspace.queue)
        attempt = old.prepare_with_compatibility(
            record["task_id"],
            Path(repo),
            Path(artifacts),
            plan,
            compatibility_reference,
            permission,
            repair=prior is not None,
        )
        owner.fault("AFTER_COMPATIBILITY_PREPARE")
        owner.journal.intent(
            request_id,
            "IMPLEMENTATION",
            canonical(
                {"mode": "SIMULATED_CODEX_ONLY", "attempt_id": attempt["attempt_id"]}
            ).encode(),
            revision,
        )
        owner.fault("BEFORE_SIMULATED_CODEX")
        result = (
            old.run_simulated_with_compatibility(attempt["attempt_id"], fake)
            if attempt["status"] == "PREPARED"
            else attempt
        )
        state = (
            "COMPLETE"
            if result["status"] == "SUCCEEDED"
            else "UNKNOWN"
            if result["status"] in {"UNKNOWN", "RUNNING"}
            else "BLOCKED"
        )
        owner.journal.finish(
            request_id,
            "IMPLEMENTATION",
            {
                "status": state,
                "error_code": None if state == "COMPLETE" else "IMPLEMENTATION_NOT_COMPLETE",
                "implementation_status": result["status"],
                "attempt_id": result["attempt_id"],
                "task_id": record["task_id"],
                "candidate_id": record["candidate_id"],
                "attempt_number": result["number"],
            },
            {"book": None, "existing_attempt_id": result["attempt_id"]},
            revision,
        )
        return owner.inspect(request_id, "IMPLEMENTATION", revision)


def notice(owner, request_id, permission, audit_id):
    from .audit import Auditor
    from .audit_notifications import Outbox

    row = owner.journal.operation(request_id, "AUDIT")
    if row is None or row["status"] != "COMPLETE":
        raise ValueError("VALIDATION_REQUIRED_BEFORE_NOTICE")
    result = parse(row["result_json"])
    primary = owner.journal.operation(request_id, "AUDIT_PRIMARY")
    if (
        primary is None
        or primary["status"] != "COMPLETE"
        or parse(primary["result_json"])["audit_id"] != audit_id
    ):
        raise ValueError("NOTICE_AUDIT_LINEAGE_MISMATCH")
    owner.recheck_validation(request_id)
    audit = Auditor(owner.workspace.queue).inspect(audit_id)
    safe_path(owner.workspace.root, audit["root"])
    if audit["verdict_sha256"] not in result["receipt"]["source_verdict_sha256"]:
        raise ValueError("NOTICE_AUDIT_LINEAGE_MISMATCH")
    owner.budget.clear()
    billing = owner.journal.operation(request_id, "BILLING")
    if billing is None or billing["status"] != "COMPLETE":
        raise ValueError("BILLING_REVIEW_REQUIRED")
    if parse(billing["result_json"])["billing_sha256"] != binding(
        owner.budget.attributable(request_id)
    ):
        raise ValueError("BILLING_REVIEW_CHANGED")
    outbox = Outbox(owner.workspace.queue)
    expected = binding({"assessment_sha": row["result_sha"], "audit_id": audit_id})
    with owner._lock, coordinator_lock(owner.workspace.root / "agents.lock"):
        prior = owner.journal.operation(request_id, "NOTICE")
        if prior and prior["status"] == "COMPLETE":
            notice_id = parse(prior["result_json"])["notification_id"]
            value = outbox.get(notice_id)
            if (
                value["status"] != "DRAFT"
                or value["attempts"] != 0
                or value["message_id"] is not None
                or sha(value["message"].encode()) != value["message_sha256"]
            ):
                return {
                    "result": None,
                    "decision": owner._decision(
                        request_id, "NOTICE", "UNKNOWN", "NOTICE_RECONCILIATION_REQUIRED"
                    ),
                }
        if owner.journal.reserve(
            request_id, "NOTICE", {"audit_id": audit_id}, permission, expected
        ):
            owner.fault("NOTICE_AFTER_RESERVATION")
            owner.journal.intent(request_id, "NOTICE", b'{"mode":"PREVIEW_ONLY"}')
            owner.fault("NOTICE_AFTER_INTENT")
            draft = outbox.preview(audit_id)
            owner.fault("NOTICE_AFTER_PREVIEW")
            if (
                draft["status"] != "DRAFT"
                or draft["attempts"] != 0
                or draft["message_id"] is not None
            ):
                raise ValueError("NOTICE_RECONCILIATION_REQUIRED")
            owner.journal.finish(
                request_id,
                "NOTICE",
                {
                    "status": "COMPLETE",
                    "error_code": None,
                    "notification_id": draft["notification_id"],
                    "outbox_status": "DRAFT",
                    "sent": False,
                },
                {"book": None, "message_sha256": draft["message_sha256"]},
            )
            owner.fault("NOTICE_AFTER_COMMIT")
        return owner.inspect(request_id, "NOTICE")


def checked_draft(owner, request_id):
    from .audit_notifications import Outbox

    row = owner.journal.operation(request_id, "NOTICE")
    if row is None or row["status"] != "COMPLETE":
        raise ValueError("NOTICE_RECONCILIATION_REQUIRED")
    result = parse(row["result_json"])
    draft = Outbox(owner.workspace.queue).get(result["notification_id"])
    if (
        draft["status"] != "DRAFT"
        or draft["attempts"] != 0
        or draft["message_id"] is not None
        or sha(draft["message"].encode()) != draft["message_sha256"]
        or draft["message_sha256"] != parse(row["receipt_json"])["message_sha256"]
    ):
        raise ValueError("NOTICE_RECONCILIATION_REQUIRED")
    return draft


def reconcile_notice(owner, request_id, permission):
    """Recover only an existing untouched draft; never send, reset or recreate it."""
    from .audit_notifications import Outbox

    row = owner.journal.operation(request_id, "NOTICE")
    if row is None:
        raise ValueError("NO_UNCERTAIN_OPERATION")
    expected = owner.reconciliation_binding(request_id, "NOTICE", "VERIFY_EXISTING_DRAFT")
    with owner._lock, coordinator_lock(owner.workspace.root / "agents.lock"):
        with owner.workspace.queue.connection() as c:
            owner.journal.permission(c, permission, request_id, "RECONCILE", expected)
            saved = c.execute(
                "SELECT * FROM audit_outbox WHERE audit_id=?",
                (parse(row["input_json"])["audit_id"],),
            ).fetchone()
        owner.budget.clear()
        owner.recheck_validation(request_id)
        if saved is None:
            raise ValueError("NO_EXISTING_DRAFT_REVIEW_REQUIRED")
        draft = Outbox(owner.workspace.queue).get(saved["notification_id"])
        if (
            draft["status"] != "DRAFT"
            or draft["attempts"] != 0
            or draft["message_id"] is not None
            or sha(draft["message"].encode()) != draft["message_sha256"]
        ):
            raise ValueError("NOTICE_RECONCILIATION_REQUIRED")
        owner.journal.reconcile(
            request_id,
            "NOTICE",
            permission,
            expected,
            {
                "status": "COMPLETE",
                "error_code": None,
                "notification_id": draft["notification_id"],
                "outbox_status": "DRAFT",
                "sent": False,
            },
            {"book": None, "message_sha256": draft["message_sha256"]},
        )
    return owner.inspect(request_id, "NOTICE")
