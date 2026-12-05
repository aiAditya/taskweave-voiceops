import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient

from app.dependencies import (
    _plan_limiter,
    _session_limiter,
    get_demo_session_service,
    get_execution_service,
    get_repository,
    get_workflow_service,
)
from app.domain.exceptions import DomainError, DuplicateDeliveryError
from app.domain.models import (
    DeliveryCondition,
    DeliveryRecordDraft,
    DeliveryStatus,
    FollowUpTaskDraft,
    InputType,
    NotificationChannel,
    NotificationDraft,
    NotificationSeverity,
    ProposedActionPlan,
    TaskPriority,
    ToolTraceEntry,
    WorkflowRun,
    WorkflowStatus,
)
from app.main import app
from app.modules.agent.tools import build_read_only_tools
from app.modules.demo_session.service import DemoSessionService
from app.modules.execution.service import ExecutionService
from app.modules.validation.service import normalize_order_code
from app.modules.workflow.service import WorkflowService
from app.repositories.firestore_repo import InMemorySessionRepository


class ScriptedAgent:
    def __init__(self, fn) -> None:
        self._fn = fn

    async def plan_from_voice(self, session_id, audio_bytes, mime_type, context_note=None):
        return self._fn(session_id, "voice"), []

    async def plan_from_text(self, session_id, instruction):
        return self._fn(session_id, instruction), [
            ToolTraceEntry(tool="lookup_order", args={"instruction": instruction}, duration_ms=1)
        ]


def _make_plan(
    *,
    transcript: str,
    order_id: str = "ord_1042",
    order_code: str = "ORD-1042",
    customer_id: str = "cust_acme",
    customer_name: str = "Acme Logistics Corp",
    expected_quantity: int = 10,
    delivered_quantity: int | None = 8,
    condition: DeliveryCondition = DeliveryCondition.DAMAGED,
    status: DeliveryStatus = DeliveryStatus.DAMAGED,
    with_notification: bool = True,
    recipient_id: str = "tm_sarah",
) -> ProposedActionPlan:
    return ProposedActionPlan(
        transcript=transcript,
        confidence_score=0.95,
        clarification_needed=False,
        delivery_record=DeliveryRecordDraft(
            order_id=order_id,
            order_code=order_code,
            customer_id=customer_id,
            customer_name=customer_name,
            status=status,
            expected_quantity=expected_quantity,
            delivered_quantity=delivered_quantity,
            discrepancy_quantity=max(0, expected_quantity - (delivered_quantity or 0)),
            condition=condition,
            notes="Test delivery",
        ),
        follow_up_tasks=[
            FollowUpTaskDraft(
                title=f"Follow up on {order_code}",
                description="Inspect delivery",
                assignee_id="tm_marcus",
                priority=TaskPriority.HIGH,
                due_hours_from_now=4,
            )
        ],
        notifications=(
            [
                NotificationDraft(
                    recipient_id=recipient_id,
                    channel=NotificationChannel.IN_APP_ALERT,
                    severity=NotificationSeverity.HIGH,
                    subject=f"Alert for {order_code}",
                    message=f"Issue on {order_code}",
                )
            ]
            if with_notification
            else []
        ),
    )


def _setup_client(plan_fn):
    _session_limiter.reset()
    _plan_limiter.reset()
    repo = InMemorySessionRepository()
    agent = ScriptedAgent(plan_fn)
    wf_svc = WorkflowService(repo, agent)
    exec_svc = ExecutionService(repo)
    demo_svc = DemoSessionService(repo)

    app.dependency_overrides[get_repository] = lambda: repo
    app.dependency_overrides[get_workflow_service] = lambda: wf_svc
    app.dependency_overrides[get_execution_service] = lambda: exec_svc
    app.dependency_overrides[get_demo_session_service] = lambda: demo_svc
    return TestClient(app), repo


def test_01_order_1044_normalization_and_lookup():
    assert normalize_order_code("order 1044") == "ORD-1044"
    assert normalize_order_code("ORD1044") == "ORD-1044"
    assert normalize_order_code("ORD-1044") == "ORD-1044"

    repo = InMemorySessionRepository()
    session = DemoSessionService(repo).create_session()
    tools = {fn.__name__: fn for fn in build_read_only_tools(repo, session.session_id, [])}

    for variant in ("order 1044", "ORD1044", "ORD-1044", "1044"):
        res = tools["lookup_order"](order_code=variant)
        assert res["found"] is True
        assert len(res["orders"]) == 1
        assert res["orders"][0]["order_code"] == "ORD-1044"
        assert res["orders"][0]["customer_name"] == "BlueWave Pharma"


def test_02_order_1044_never_silently_resolves_to_1042():
    client, _repo = _setup_client(
        lambda _sid, instr: _make_plan(
            transcript=instr,
            order_id="ord_1042",
            order_code="ORD-1042",
            customer_id="cust_acme",
            customer_name="Acme Logistics Corp",
            expected_quantity=10,
            delivered_quantity=6,
        )
    )
    try:
        sid = client.post("/api/v1/demo-sessions").json()["session_id"]
        headers = {"X-Demo-Session-Id": sid}
        wf = client.post(
            "/api/v1/workflows/text",
            headers=headers,
            json={"instruction": "The order 1044 has arrived, temperature exceeded safe limit."},
        ).json()
        codes = [e["code"] for e in wf["validation_result"]["blocking_errors"]]
        assert "ORDER_ID_MISMATCH" in codes

        app_res = client.post(
            f"/api/v1/workflows/{wf['workflow_id']}/approve",
            headers=headers,
            json={"idempotency_key": str(uuid.uuid4())},
        )
        assert app_res.status_code == 422
        assert app_res.json()["error"]["code"] == "ORDER_ID_MISMATCH"
    finally:
        app.dependency_overrides.clear()


def test_03_previous_1042_does_not_contaminate_1044_and_clarification_retains_context():
    def _plan(_sid, instr):
        if "1044" in instr:
            return _make_plan(
                transcript=instr,
                order_id="ord_1044",
                order_code="ORD-1044",
                customer_id="cust_bluewave",
                customer_name="BlueWave Pharma",
                expected_quantity=6,
                delivered_quantity=None if "6" not in instr else 6,
                condition=DeliveryCondition.DAMAGED,
                recipient_id="tm_priya",
            )
        return _make_plan(transcript=instr)

    client, _repo = _setup_client(_plan)
    try:
        sid = client.post("/api/v1/demo-sessions").json()["session_id"]
        headers = {"X-Demo-Session-Id": sid}

        wf1 = client.post(
            "/api/v1/workflows/text",
            headers=headers,
            json={"instruction": "ORD-1042 delivered 8 of 10 damaged"},
        ).json()
        assert wf1["proposed_plan"]["delivery_record"]["order_code"] == "ORD-1042"

        wf2 = client.post(
            "/api/v1/workflows/text",
            headers=headers,
            json={"instruction": "The order 1044 has arrived, temperature exceeded safe limit."},
        ).json()
        assert wf2["status"] == "NEEDS_CLARIFICATION"
        assert wf2["proposed_plan"]["delivery_record"]["order_code"] == "ORD-1044"

        # Clarification retains ORD-1044 context from wf2
        wf2_clarified = client.post(
            f"/api/v1/workflows/{wf2['workflow_id']}/clarify",
            headers=headers,
            json={"clarification_text": "All 6 thermal containers arrived."},
        ).json()
        assert wf2_clarified["status"] == "AWAITING_APPROVAL"
        assert wf2_clarified["proposed_plan"]["delivery_record"]["order_code"] == "ORD-1044"
        assert wf2_clarified["plan_version"] == 2
    finally:
        app.dependency_overrides.clear()


def test_04_unknown_order_1052_requests_clarification():
    repo = InMemorySessionRepository()
    session = DemoSessionService(repo).create_session()
    tools = {fn.__name__: fn for fn in build_read_only_tools(repo, session.session_id, [])}
    lookup = tools["lookup_order"](order_code="order 1052")
    assert lookup["found"] is False
    assert lookup["orders"] == []

    client, _r = _setup_client(lambda _sid, instr: _make_plan(transcript=instr))
    try:
        sid = client.post("/api/v1/demo-sessions").json()["session_id"]
        wf = client.post(
            "/api/v1/workflows/text",
            headers={"X-Demo-Session-Id": sid},
            json={"instruction": "Delivered order 1052 in full"},
        ).json()
        assert wf["status"] == "NEEDS_CLARIFICATION"
        assert any(e["code"] == "ORDER_NOT_FOUND" for e in wf["validation_result"]["blocking_errors"])
    finally:
        app.dependency_overrides.clear()


def test_05_delivery_50_against_10_blocked():
    client, _repo = _setup_client(
        lambda _sid, instr: _make_plan(
            transcript=instr,
            delivered_quantity=50,
            condition=DeliveryCondition.GOOD,
            status=DeliveryStatus.DELIVERED,
        )
    )
    try:
        sid = client.post("/api/v1/demo-sessions").json()["session_id"]
        headers = {"X-Demo-Session-Id": sid}
        wf = client.post(
            "/api/v1/workflows/text",
            headers=headers,
            json={"instruction": "I delivered 50 pallets for order ORD-1042."},
        ).json()
        assert wf["validation_result"]["valid"] is False
        assert any(
            e["code"] == "QUANTITY_EXCEEDS_EXPECTED"
            for e in wf["validation_result"]["blocking_errors"]
        )
        res = client.post(
            f"/api/v1/workflows/{wf['workflow_id']}/approve",
            headers=headers,
            json={"idempotency_key": str(uuid.uuid4())},
        )
        assert res.status_code == 422
        assert res.json()["error"]["code"] == "QUANTITY_EXCEEDS_EXPECTED"
    finally:
        app.dependency_overrides.clear()


def test_06_negative_quantity_blocked():
    client, _repo = _setup_client(
        lambda _sid, instr: _make_plan(transcript=instr, delivered_quantity=-3)
    )
    try:
        sid = client.post("/api/v1/demo-sessions").json()["session_id"]
        headers = {"X-Demo-Session-Id": sid}
        wf = client.post(
            "/api/v1/workflows/text",
            headers=headers,
            json={"instruction": "Delivered -3 pallets for ORD-1042"},
        ).json()
        assert wf["status"] == "NEEDS_CLARIFICATION"
        assert any(e["code"] == "INVALID_QUANTITY" for e in wf["validation_result"]["blocking_errors"])
    finally:
        app.dependency_overrides.clear()


def test_07_missing_quantity_not_invented_requests_clarification():
    client, _repo = _setup_client(
        lambda _sid, instr: _make_plan(
            transcript=instr,
            order_id="ord_1044",
            order_code="ORD-1044",
            customer_id="cust_bluewave",
            customer_name="BlueWave Pharma",
            expected_quantity=6,
            delivered_quantity=None,
            recipient_id="tm_priya",
        )
    )
    try:
        sid = client.post("/api/v1/demo-sessions").json()["session_id"]
        wf = client.post(
            "/api/v1/workflows/text",
            headers={"X-Demo-Session-Id": sid},
            json={"instruction": "Order 1044 arrived with temperature excursion."},
        ).json()
        assert wf["status"] == "NEEDS_CLARIFICATION"
        assert wf["proposed_plan"]["delivery_record"]["delivered_quantity"] is None
        assert any(e["code"] == "INVALID_QUANTITY" for e in wf["validation_result"]["blocking_errors"])
    finally:
        app.dependency_overrides.clear()


def test_08_equivalent_duplicate_commands_blocked():
    client, _repo = _setup_client(lambda _sid, instr: _make_plan(transcript=instr))
    try:
        sid = client.post("/api/v1/demo-sessions").json()["session_id"]
        headers = {"X-Demo-Session-Id": sid}
        wf1 = client.post(
            "/api/v1/workflows/text",
            headers=headers,
            json={"instruction": "ORD-1042 8/10 pallets delivered, 2 damaged"},
        ).json()
        assert client.post(
            f"/api/v1/workflows/{wf1['workflow_id']}/approve",
            headers=headers,
            json={"idempotency_key": str(uuid.uuid4())},
        ).status_code == 200

        wf2 = client.post(
            "/api/v1/workflows/text",
            headers=headers,
            json={"instruction": "Acme received 8 pallets for ORD-1042, 2 pallets broken"},
        ).json()
        assert any(
            e["code"] == "DUPLICATE_DELIVERY"
            for e in wf2["validation_result"]["blocking_errors"]
        )
        dup_res = client.post(
            f"/api/v1/workflows/{wf2['workflow_id']}/approve",
            headers=headers,
            json={"idempotency_key": str(uuid.uuid4())},
        )
        assert dup_res.status_code == 409
        assert dup_res.json()["error"]["code"] == "DUPLICATE_DELIVERY"
        assert len(client.get("/api/v1/records/deliveries", headers=headers).json()) == 1
        assert len(client.get("/api/v1/records/tasks", headers=headers).json()) == 1
        assert len(client.get("/api/v1/records/notifications", headers=headers).json()) == 1
    finally:
        app.dependency_overrides.clear()


def test_09_legitimate_subsequent_partial_deliveries_supported():
    client, _repo = _setup_client(
        lambda _sid, instr: _make_plan(
            transcript=instr,
            delivered_quantity=6 if "6" in instr else 4,
            condition=DeliveryCondition.GOOD,
            status=DeliveryStatus.PARTIAL if "6" in instr else DeliveryStatus.DELIVERED,
        )
    )
    try:
        sid = client.post("/api/v1/demo-sessions").json()["session_id"]
        headers = {"X-Demo-Session-Id": sid}
        wf1 = client.post(
            "/api/v1/workflows/text",
            headers=headers,
            json={"instruction": "First truck delivered 6 pallets for ORD-1042"},
        ).json()
        assert client.post(
            f"/api/v1/workflows/{wf1['workflow_id']}/approve",
            headers=headers,
            json={"idempotency_key": str(uuid.uuid4())},
        ).status_code == 200

        wf2 = client.post(
            "/api/v1/workflows/text",
            headers=headers,
            json={"instruction": "Second truck delivered 4 pallets for ORD-1042"},
        ).json()
        assert wf2["validation_result"]["valid"] is True
        res2 = client.post(
            f"/api/v1/workflows/{wf2['workflow_id']}/approve",
            headers=headers,
            json={"idempotency_key": str(uuid.uuid4())},
        )
        assert res2.status_code == 200
        deliveries = client.get("/api/v1/records/deliveries", headers=headers).json()
        assert len(deliveries) == 2
        assert deliveries[0]["status"] == "DELIVERED"
    finally:
        app.dependency_overrides.clear()


def test_10_concurrent_approvals_cannot_exceed_authorized_quantity():
    repo = InMemorySessionRepository()
    session = DemoSessionService(repo).create_session()
    exec_svc = ExecutionService(repo)
    plan = _make_plan(
        transcript="6 pallets delivered",
        delivered_quantity=6,
        condition=DeliveryCondition.GOOD,
        status=DeliveryStatus.PARTIAL,
    )
    now = datetime.now(timezone.utc)
    for wid in ("wf_c1", "wf_c2"):
        repo.save_workflow(
            session.session_id,
            WorkflowRun(
                workflow_id=wid,
                status=WorkflowStatus.AWAITING_APPROVAL,
                input_type=InputType.TEXT,
                transcript="ORD-1042 6 pallets",
                proposed_plan=plan,
                created_at=now,
            ),
        )

    def _run(wid: str):
        return exec_svc.execute_approved_plan(
            session_id=session.session_id,
            workflow_id=wid,
            idempotency_key=str(uuid.uuid4()),
        )

    ok_count, err_count = 0, 0
    with ThreadPoolExecutor(max_workers=2) as pool:
        for fut in [pool.submit(_run, "wf_c1"), pool.submit(_run, "wf_c2")]:
            try:
                fut.result()
                ok_count += 1
            except (DuplicateDeliveryError, DomainError):
                err_count += 1

    assert ok_count == 1
    assert err_count == 1
    assert sum(d.delivered_quantity for d in repo.list_deliveries(session.session_id)) == 6


def test_11_repeated_approval_remains_idempotent():
    client, _repo = _setup_client(lambda _sid, instr: _make_plan(transcript=instr))
    try:
        sid = client.post("/api/v1/demo-sessions").json()["session_id"]
        headers = {"X-Demo-Session-Id": sid}
        wf = client.post(
            "/api/v1/workflows/text",
            headers=headers,
            json={"instruction": "ORD-1042 8/10 damaged"},
        ).json()
        key = str(uuid.uuid4())
        r1 = client.post(
            f"/api/v1/workflows/{wf['workflow_id']}/approve",
            headers=headers,
            json={"idempotency_key": key},
        ).json()
        r2 = client.post(
            f"/api/v1/workflows/{wf['workflow_id']}/approve",
            headers=headers,
            json={"idempotency_key": key},
        ).json()
        assert r1["idempotent_replay"] is False
        assert r2["idempotent_replay"] is True
        assert r1["created_records"] == r2["created_records"]
    finally:
        app.dependency_overrides.clear()


def test_12_edited_invalid_plan_and_stale_version_rejected():
    client, _repo = _setup_client(lambda _sid, instr: _make_plan(transcript=instr))
    try:
        sid = client.post("/api/v1/demo-sessions").json()["session_id"]
        headers = {"X-Demo-Session-Id": sid}
        wf = client.post(
            "/api/v1/workflows/text",
            headers=headers,
            json={"instruction": "ORD-1042 8/10 damaged"},
        ).json()

        # Stale plan version -> 409 STALE_PLAN
        stale = client.post(
            f"/api/v1/workflows/{wf['workflow_id']}/approve",
            headers=headers,
            json={"idempotency_key": str(uuid.uuid4()), "expected_plan_version": 99},
        )
        assert stale.status_code == 409
        assert stale.json()["error"]["code"] == "STALE_PLAN"

        # Edited invalid quantity -> 422 QUANTITY_EXCEEDS_EXPECTED
        bad_plan = wf["proposed_plan"]
        bad_plan["delivery_record"]["delivered_quantity"] = 25
        bad_res = client.post(
            f"/api/v1/workflows/{wf['workflow_id']}/approve",
            headers=headers,
            json={"idempotency_key": str(uuid.uuid4()), "approved_plan": bad_plan},
        )
        assert bad_res.status_code == 422
        assert bad_res.json()["error"]["code"] == "QUANTITY_EXCEEDS_EXPECTED"
    finally:
        app.dependency_overrides.clear()


def test_13_rejected_workflow_never_creates_records():
    client, _repo = _setup_client(lambda _sid, instr: _make_plan(transcript=instr))
    try:
        sid = client.post("/api/v1/demo-sessions").json()["session_id"]
        headers = {"X-Demo-Session-Id": sid}
        wf = client.post(
            "/api/v1/workflows/text",
            headers=headers,
            json={"instruction": "ORD-1042 8/10 damaged"},
        ).json()
        rej = client.post(
            f"/api/v1/workflows/{wf['workflow_id']}/reject",
            headers=headers,
            json={"reason": "Incorrect"},
        )
        assert rej.status_code == 200
        assert rej.json()["status"] == "REJECTED"
        assert client.get("/api/v1/records/deliveries", headers=headers).json() == []
        assert client.get("/api/v1/records/tasks", headers=headers).json() == []
        assert client.get("/api/v1/records/notifications", headers=headers).json() == []
    finally:
        app.dependency_overrides.clear()


def test_14_mandatory_manager_escalation_cannot_be_removed():
    client, _repo = _setup_client(
        lambda _sid, instr: _make_plan(transcript=instr, with_notification=False)
    )
    try:
        sid = client.post("/api/v1/demo-sessions").json()["session_id"]
        headers = {"X-Demo-Session-Id": sid}
        wf = client.post(
            "/api/v1/workflows/text",
            headers=headers,
            json={"instruction": "ORD-1042 8/10 damaged"},
        ).json()
        assert any(
            e["code"] == "POLICY_VIOLATION"
            for e in wf["validation_result"]["blocking_errors"]
        )
        res = client.post(
            f"/api/v1/workflows/{wf['workflow_id']}/approve",
            headers=headers,
            json={"idempotency_key": str(uuid.uuid4())},
        )
        assert res.status_code == 422
        assert res.json()["error"]["code"] == "POLICY_VIOLATION"
    finally:
        app.dependency_overrides.clear()


def test_15_independent_demo_sessions_remain_isolated():
    client, _repo = _setup_client(lambda _sid, instr: _make_plan(transcript=instr))
    try:
        sid1 = client.post("/api/v1/demo-sessions").json()["session_id"]
        sid2 = client.post("/api/v1/demo-sessions").json()["session_id"]
        wf1 = client.post(
            "/api/v1/workflows/text",
            headers={"X-Demo-Session-Id": sid1},
            json={"instruction": "ORD-1042 8/10 damaged"},
        ).json()
        assert client.post(
            f"/api/v1/workflows/{wf1['workflow_id']}/approve",
            headers={"X-Demo-Session-Id": sid1},
            json={"idempotency_key": str(uuid.uuid4())},
        ).status_code == 200

        assert len(client.get("/api/v1/records/deliveries", headers={"X-Demo-Session-Id": sid1}).json()) == 1
        assert client.get("/api/v1/records/deliveries", headers={"X-Demo-Session-Id": sid2}).json() == []
    finally:
        app.dependency_overrides.clear()
