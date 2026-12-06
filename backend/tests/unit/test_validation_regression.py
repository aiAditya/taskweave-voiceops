import copy
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from threading import Barrier

import pytest
from fastapi.testclient import TestClient

from app.dependencies import (
    _plan_limiter,
    _session_limiter,
    _validation_limiter,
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
from app.domain.order_codes import normalize_order_code
from app.modules.validation.service import compute_plan_hash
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
    _validation_limiter.reset()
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



def _approve(client, url, *, headers, json):
    reviewed = client.get(url.removesuffix("/approve"), headers=headers)
    assert reviewed.status_code == 200
    revision = reviewed.json()
    return client.post(url, headers=headers, json={
        "expected_plan_version": revision["plan_version"],
        "expected_plan_hash": revision["plan_hash"],
        **json,
    })


def test_01_order_1044_normalization_and_lookup():
    assert normalize_order_code("order 1044") == "ORD-1044"
    assert normalize_order_code("ORD1044") == "ORD-1044"
    assert normalize_order_code("ORD-1044") == "ORD-1044"
    assert normalize_order_code("order id # 1044") == "ORD-1044"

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

        app_res = _approve(client,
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
        res = _approve(client,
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
        assert _approve(client,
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
        dup_res = _approve(client,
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
        assert _approve(client,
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
        res2 = _approve(client,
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
                transcript="ORD-1042 delivered 6 pallets",
                raw_instruction="ORD-1042 delivered 6 pallets",
                proposed_plan=plan,
                plan_hash=compute_plan_hash(plan),
                created_at=now,
            ),
        )

    barrier = Barrier(2)

    def _run(wid: str):
        barrier.wait(timeout=5)
        return exec_svc.execute_approved_plan(
            session_id=session.session_id,
            workflow_id=wid,
            idempotency_key=str(uuid.uuid4()),
            expected_plan_version=1, expected_plan_hash=compute_plan_hash(plan),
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
            json={"instruction": "ORD-1042 delivered 8 of 10 pallets, 2 damaged"},
        ).json()
        key = str(uuid.uuid4())
        r1 = _approve(client,
            f"/api/v1/workflows/{wf['workflow_id']}/approve",
            headers=headers,
            json={"idempotency_key": key},
        ).json()
        r2 = _approve(client,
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
            json={"instruction": "ORD-1042 delivered 8 of 10 pallets, 2 damaged"},
        ).json()

        # Stale plan version -> 409 STALE_PLAN
        stale = _approve(client,
            f"/api/v1/workflows/{wf['workflow_id']}/approve",
            headers=headers,
            json={"idempotency_key": str(uuid.uuid4()), "expected_plan_version": 99},
        )
        assert stale.status_code == 409
        assert stale.json()["error"]["code"] == "STALE_PLAN"

        # Edited invalid quantity -> 422 QUANTITY_EXCEEDS_EXPECTED
        bad_plan = wf["proposed_plan"]
        bad_plan["delivery_record"]["delivered_quantity"] = 25
        bad_res = _approve(client,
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
            json={"instruction": "ORD-1042 delivered 8 of 10 pallets, 2 damaged"},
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
            json={"instruction": "ORD-1042 delivered 8 of 10 pallets, 2 damaged"},
        ).json()
        assert wf["validation_result"]["valid"] is True
        assert wf["validation_result"]["policy_additions"]
        assert len(wf["proposed_plan"]["notifications"]) == 1
        edited = copy.deepcopy(wf["proposed_plan"])
        edited["notifications"].clear()
        res = _approve(client,
            f"/api/v1/workflows/{wf['workflow_id']}/approve",
            headers=headers,
            json={"idempotency_key": str(uuid.uuid4()), "approved_plan": edited},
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
            json={"instruction": "ORD-1042 delivered 8 of 10 pallets, 2 damaged"},
        ).json()
        assert _approve(client,
            f"/api/v1/workflows/{wf1['workflow_id']}/approve",
            headers={"X-Demo-Session-Id": sid1},
            json={"idempotency_key": str(uuid.uuid4())},
        ).status_code == 200

        assert len(client.get("/api/v1/records/deliveries", headers={"X-Demo-Session-Id": sid1}).json()) == 1
        assert client.get("/api/v1/records/deliveries", headers={"X-Demo-Session-Id": sid2}).json() == []
    finally:
        app.dependency_overrides.clear()



def test_model_rewriting_raw_instruction_cannot_substitute_order():
    client, repo = _setup_client(lambda _sid, _text: _make_plan(transcript="ORD-1042 delivered"))
    try:
        sid = client.post("/api/v1/demo-sessions").json()["session_id"]
        headers = {"X-Demo-Session-Id": sid}
        response = client.post(
            "/api/v1/workflows/text", headers=headers, json={"instruction": "ORD_1044 delivered"}
        )
        workflow = response.json()
        assert workflow["raw_instruction"] == "ORD_1044 delivered"
        assert workflow["transcript"] == "ORD-1042 delivered"
        assert workflow["proposed_plan"]["delivery_record"]["order_code"] == "ORD-1042"
        assert workflow["validation_result"]["blocking_errors"][0]["code"] == "ORDER_ID_MISMATCH"
        approval = _approve(client,
            f"/api/v1/workflows/{workflow['workflow_id']}/approve",
            headers=headers, json={"idempotency_key": "rewritten-order"},
        )
        assert approval.status_code == 422
        assert approval.json()["error"]["code"] == "ORDER_ID_MISMATCH"
        assert repo.list_deliveries(sid) == []
        assert repo.list_audit_logs(sid) == []
    finally:
        app.dependency_overrides.clear()


def test_clarification_supersedes_original_order_and_revalidates():
    def propose(_sid, instruction):
        if "Authoritative order reference for this revision: ORD-1044." in instruction:
            return _make_plan(
                transcript="Normalized correction", order_id="ord_1044", order_code="ORD-1044",
                customer_id="cust_bluewave", expected_quantity=6, delivered_quantity=6,
            )
        return _make_plan(transcript="ORD-1042 arrived", delivered_quantity=None)

    client, repo = _setup_client(propose)
    try:
        sid = client.post("/api/v1/demo-sessions").json()["session_id"]
        headers = {"X-Demo-Session-Id": sid}
        original = client.post(
            "/api/v1/workflows/text", headers=headers, json={"instruction": "ORD-1042 arrived"}
        ).json()
        assert original["status"] == "NEEDS_CLARIFICATION"
        url = f"/api/v1/workflows/{original['workflow_id']}"
        unresolved = client.post(
            f"{url}/clarify", headers=headers,
            json={"clarification_text": "It was not ORD-1042, I will check."},
        )
        assert unresolved.status_code == 422
        assert repo.get_workflow(sid, original["workflow_id"]).status == WorkflowStatus.NEEDS_CLARIFICATION
        revised = client.post(
            f"{url}/clarify", headers=headers,
            json={"clarification_text": "Correction: ORD-1044, not ORD-1042. Six containers."},
        ).json()
        assert revised["raw_instruction"] == "ORD-1042 arrived"
        assert revised["plan_version"] == original["plan_version"] + 1
        assert revised["validation_result"]["valid"] is True
        approved = _approve(client,
            f"{url}/approve", headers=headers, json={
                "idempotency_key": "corrected-order", "expected_plan_version": revised["plan_version"],
                "expected_plan_hash": revised["plan_hash"],
            },
        )
        assert approved.status_code == 200
        assert [delivery.order_code for delivery in repo.list_deliveries(sid)] == ["ORD-1044"]
    finally:
        app.dependency_overrides.clear()


def test_voice_approval_requires_review_of_current_revision():
    client, repo = _setup_client(lambda _sid, _text: _make_plan(transcript="ORD-1042 delivered eight"))
    try:
        sid = client.post("/api/v1/demo-sessions").json()["session_id"]
        headers = {"X-Demo-Session-Id": sid}
        workflow = client.post(
            "/api/v1/workflows/voice", headers=headers, files={"audio": ("clip.webm", b"audio", "audio/webm")}
        ).json()
        url = f"/api/v1/workflows/{workflow['workflow_id']}/approve"
        payload = {
            "idempotency_key": "voice-approval", "expected_plan_version": workflow["plan_version"],
            "expected_plan_hash": workflow["plan_hash"],
        }
        refused = client.post(url, headers=headers, json=payload)
        assert refused.status_code == 422
        assert repo.list_deliveries(sid) == []
        approved = client.post(url, headers=headers, json={**payload, "voice_review_confirmed": True})
        assert approved.status_code == 200
        assert len(repo.list_deliveries(sid)) == 1
    finally:
        app.dependency_overrides.clear()


def _seed_approval(
    repo: InMemorySessionRepository, session_id: str, workflow_id: str, *, task_only: bool = False,
) -> WorkflowRun:
    plan = _make_plan(transcript="ORD-1042 received three pallets", delivered_quantity=3)
    if task_only:
        plan.transcript = "Create a follow-up for ORD-1042"
        plan.delivery_record = None
        plan.notifications = []
    return repo.save_workflow(session_id, WorkflowRun(
        workflow_id=workflow_id, status=WorkflowStatus.AWAITING_APPROVAL, input_type=InputType.TEXT,
        transcript=plan.transcript, raw_instruction=plan.transcript, proposed_plan=plan,
        plan_version=2, plan_hash=compute_plan_hash(plan), created_at=datetime.now(timezone.utc),
    ))


@pytest.mark.parametrize(("same_key", "task_only"), [(True, False), (False, False), (True, True), (False, True)])
def test_overlapping_approvals_commit_once(same_key: bool, task_only: bool):
    barrier = Barrier(2)

    class ConcurrentRepository(InMemorySessionRepository):
        def commit_execution(self, session_id, workflow_id, idempotency_key, request_hash, prepare):
            barrier.wait(timeout=5)
            return super().commit_execution(session_id, workflow_id, idempotency_key, request_hash, prepare)

    repo = ConcurrentRepository()
    sid = DemoSessionService(repo).create_session().session_id
    workflow = _seed_approval(repo, sid, "wf_race", task_only=task_only)
    execution = ExecutionService(repo)

    def approve(key):
        try:
            return execution.execute_approved_plan(
                sid, workflow.workflow_id, key, expected_plan_version=2, expected_plan_hash=workflow.plan_hash
            )
        except DomainError as exc:
            return exc

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(approve, ["approval-first", "approval-first" if same_key else "approval-second"]))
    if same_key:
        first, replay = sorted(results, key=lambda result: result.idempotent_replay)
        assert not first.idempotent_replay and replay.idempotent_replay
        assert first.created_records == replay.created_records
        assert first.executed_at == replay.executed_at
    else:
        conflicts = [r for r in results if isinstance(r, DomainError)]
        assert [r.code for r in conflicts] == ["INVALID_STATE_TRANSITION"]
        assert sum(not isinstance(r, DomainError) for r in results) == 1
    assert len(repo.list_deliveries(sid)) == (0 if task_only else 1)
    assert len(repo.list_tasks(sid)) == 1
    assert len(repo.list_notifications(sid)) == (0 if task_only else 1)
    assert len(repo.list_audit_logs(sid)) == 1


@pytest.mark.parametrize("approve_first", [True, False])
def test_approval_and_rejection_cannot_both_win(approve_first: bool):
    from threading import Event

    barrier = Barrier(2)
    winner_finished = Event()

    class ConcurrentRepository(InMemorySessionRepository):
        def commit_execution(self, session_id, workflow_id, idempotency_key, request_hash, prepare):
            barrier.wait(timeout=5)
            if not approve_first:
                assert winner_finished.wait(timeout=5)
            try:
                return super().commit_execution(session_id, workflow_id, idempotency_key, request_hash, prepare)
            finally:
                if approve_first:
                    winner_finished.set()

        def update_workflow(self, session_id, workflow_id, change):
            barrier.wait(timeout=5)
            if approve_first:
                assert winner_finished.wait(timeout=5)
            try:
                return super().update_workflow(session_id, workflow_id, change)
            finally:
                if not approve_first:
                    winner_finished.set()

    repo = ConcurrentRepository()
    sid = DemoSessionService(repo).create_session().session_id
    workflow = _seed_approval(repo, sid, "wf_rejection_race")
    workflows = WorkflowService(repo, ScriptedAgent(lambda *_: workflow.proposed_plan))
    execution = ExecutionService(repo)
    with ThreadPoolExecutor(max_workers=2) as pool:
        approval = pool.submit(execution.execute_approved_plan, sid, workflow.workflow_id, "approval-race", expected_plan_version=workflow.plan_version, expected_plan_hash=workflow.plan_hash)
        rejection = pool.submit(workflows.reject_workflow, sid, workflow.workflow_id)
        winner, loser = (approval, rejection) if approve_first else (rejection, approval)
        status = WorkflowStatus.EXECUTED if approve_first else WorkflowStatus.REJECTED
        assert winner.result().status == status
        with pytest.raises(DomainError) as conflict:
            loser.result()
        assert conflict.value.code == "INVALID_STATE_TRANSITION"
    assert repo.get_workflow(sid, workflow.workflow_id).status == status
    for records in (repo.list_deliveries, repo.list_tasks, repo.list_notifications, repo.list_audit_logs):
        assert len(records(sid)) == int(approve_first)


def test_idempotency_key_binds_workflow_payload_and_session():
    repo = InMemorySessionRepository()
    sessions = DemoSessionService(repo)
    sid = sessions.create_session().session_id
    other_sid = sessions.create_session().session_id
    first = _seed_approval(repo, sid, "wf_first")
    second = _seed_approval(repo, sid, "wf_second")
    independent = _seed_approval(repo, other_sid, "wf_independent")
    execution = ExecutionService(repo)
    key = "approval-bound"
    execution.execute_approved_plan(sid, first.workflow_id, key, edited_plan=first.proposed_plan, expected_plan_version=first.plan_version, expected_plan_hash=first.plan_hash)
    changed = first.proposed_plan.model_copy(update={"confidence_score": 0.5})
    for workflow, plan in ((second, second.proposed_plan), (first, changed)):
        with pytest.raises(DomainError) as conflict:
            execution.execute_approved_plan(sid, workflow.workflow_id, key, edited_plan=plan, expected_plan_version=workflow.plan_version, expected_plan_hash=workflow.plan_hash)
        assert conflict.value.code == "IDEMPOTENCY_CONFLICT"
    with pytest.raises(DomainError) as missing:
        execution.execute_approved_plan(other_sid, first.workflow_id, key, expected_plan_version=first.plan_version, expected_plan_hash=first.plan_hash)
    assert missing.value.code == "WORKFLOW_NOT_FOUND"
    execution.execute_approved_plan(other_sid, independent.workflow_id, key, expected_plan_version=independent.plan_version, expected_plan_hash=independent.plan_hash)
    assert len(repo.list_audit_logs(sid)) == len(repo.list_audit_logs(other_sid)) == 1
    assert repo.get_workflow(sid, second.workflow_id).status == WorkflowStatus.AWAITING_APPROVAL


@pytest.mark.parametrize(("version", "plan_hash"), [(1, "stale"), (2, "stale")])
def test_stale_version_or_hash_leaves_no_records(version, plan_hash):
    repo = InMemorySessionRepository()
    sid = DemoSessionService(repo).create_session().session_id
    workflow = _seed_approval(repo, sid, "wf_stale")
    with pytest.raises(DomainError) as error:
        ExecutionService(repo).execute_approved_plan(
            sid, workflow.workflow_id, "approval-stale",
            expected_plan_version=version, expected_plan_hash=workflow.plan_hash if version == 1 else plan_hash,
        )
    assert error.value.code == "STALE_PLAN"
    assert repo.list_audit_logs(sid) == []
    assert repo.get_workflow(sid, workflow.workflow_id).status == WorkflowStatus.AWAITING_APPROVAL


def test_static_file_resolution_stays_within_root(tmp_path):
    from fastapi import HTTPException
    from app.main import resolve_static_path

    root = tmp_path / "static"
    root.mkdir()
    index = root / "index.html"
    index.write_text("public")
    sibling = tmp_path / "static-private"
    sibling.mkdir()
    outside = sibling / "fixture.txt"
    outside.write_text("outside the static root")
    assert resolve_static_path(root, "index.html") == index.resolve()
    for requested in (str(outside), str(Path("..") / sibling.name / outside.name)):
        with pytest.raises(HTTPException) as error:
            resolve_static_path(root, requested)
        assert error.value.status_code == 404


def test_task_patch_cannot_mutate_business_records():
    client, repo = _setup_client(lambda _sid, instruction: _make_plan(transcript=instruction))
    try:
        sid = client.post("/api/v1/demo-sessions").json()["session_id"]
        headers = {"X-Demo-Session-Id": sid}
        workflow = _seed_approval(repo, sid, "wf_task_patch", task_only=True)
        result = ExecutionService(repo).execute_approved_plan(sid, workflow.workflow_id, "approval-patch", expected_plan_version=workflow.plan_version, expected_plan_hash=workflow.plan_hash)
        task_id = result.created_records.task_ids[0]
        response = client.patch(f"/api/v1/records/tasks/{task_id}", headers=headers, json={"status": "DONE"})
        assert response.status_code == 404
        assert repo.list_tasks(sid)[0].status.value == "OPEN"
        assert len(repo.list_audit_logs(sid)) == 1
    finally:
        app.dependency_overrides.clear()


def test_equal_partial_shipments_can_both_be_legitimate():
    repo = InMemorySessionRepository()
    sid = DemoSessionService(repo).create_session().session_id
    first = _seed_approval(repo, sid, "wf_truck_one")
    second = _seed_approval(repo, sid, "wf_truck_two")
    service = ExecutionService(repo)
    service.execute_approved_plan(sid, first.workflow_id, "truck-one", expected_plan_version=first.plan_version, expected_plan_hash=first.plan_hash)
    service.execute_approved_plan(sid, second.workflow_id, "truck-two", expected_plan_version=second.plan_version, expected_plan_hash=second.plan_hash)
    assert sorted(record.delivered_quantity for record in repo.list_deliveries(sid)) == [3, 3]
    assert next(o for o in repo.list_orders(sid) if o.order_id == "ord_1042").delivered_total == 6


@pytest.mark.asyncio
async def test_finalization_error_marks_workflow_failed():
    class FailingReferenceRepository(InMemorySessionRepository):
        def list_orders(self, session_id):
            raise RuntimeError("reference data temporarily unavailable")

    repo = FailingReferenceRepository()
    sid = DemoSessionService(repo).create_session().session_id
    service = WorkflowService(repo, ScriptedAgent(lambda _sid, text: _make_plan(transcript=text)))
    with pytest.raises(RuntimeError, match="reference data"):
        await service.submit_text_workflow(sid, "ORD-1042 delivered")
    (workflow,) = repo.list_workflows(sid)
    assert workflow.status == WorkflowStatus.FAILED
    assert workflow.error_message
    assert repo.list_audit_logs(sid) == []



@pytest.mark.parametrize("reference", [
    "ORD-1044", "ORD1044", "ORD_1044", "ORD 1044", "Order 1044", "Order: 1044",
    "Order #1044", "Order number 1044", "Order ID: 1044",
])
def test_order_reference_formats_block_rewritten_order(reference):
    from app.domain.order_codes import order_references

    assert normalize_order_code(reference) == "ORD-1044"
    assert order_references(f"{reference} delivered 8 pallets") == (["ORD-1044"], False)
    client, repo = _setup_client(lambda *_: _make_plan(transcript="ORD-1042 received 8 pallets"))
    try:
        sid = client.post("/api/v1/demo-sessions").json()["session_id"]
        headers = {"X-Demo-Session-Id": sid}
        workflow = client.post("/api/v1/workflows/text", headers=headers,
                               json={"instruction": f"{reference} delivered 8 pallets"}).json()
        assert workflow["raw_instruction"].startswith(reference)
        assert workflow["validation_result"]["blocking_errors"][0]["code"] == "ORDER_ID_MISMATCH"
        response = _approve(client, f"/api/v1/workflows/{workflow['workflow_id']}/approve",
                            headers=headers, json={"idempotency_key": "order-reference"})
        assert response.status_code == 422
        assert repo.list_deliveries(sid) == []
    finally:
        app.dependency_overrides.clear()


@pytest.mark.parametrize(("report", "code"), [
    ("Order: 999999 delivered 8 pallets", "ORDER_NOT_FOUND"),
    ("Order ID: ABC123 delivered 8 pallets", "AMBIGUOUS_ORDER"),
    ("Order number: ORD-XYZ delivered 8 pallets", "AMBIGUOUS_ORDER"),
    ("ORD-1042 or Order #1044 delivered 8 pallets", "AMBIGUOUS_ORDER"),
])
def test_unknown_and_ambiguous_references_require_clarification(report, code):
    client, repo = _setup_client(lambda *_: _make_plan(transcript="ORD-1042 received 8 pallets"))
    try:
        sid = client.post("/api/v1/demo-sessions").json()["session_id"]
        headers = {"X-Demo-Session-Id": sid}
        workflow = client.post("/api/v1/workflows/text", headers=headers, json={"instruction": report}).json()
        assert workflow["status"] == "NEEDS_CLARIFICATION"
        assert code in {issue["code"] for issue in workflow["validation_result"]["blocking_errors"]}
        assert repo.list_deliveries(sid) == []
    finally:
        app.dependency_overrides.clear()


@pytest.mark.parametrize("report", ["1044", "Delivered 1044 pallets, expected 1200", "8 pallets at dock 1044"])
def test_arbitrary_numbers_are_not_order_references(report):
    from app.domain.order_codes import order_references

    assert order_references(report) == ([], False)


@pytest.mark.parametrize(("report", "quantity", "ambiguous"), [
    ("ORD-1042 delivered 50 pallets", 50, False),
    ("ORD-1042 delivered fifty pallets", 50, False),
    ("ORD-1042 delivered twenty-five pallets", 25, False),
    ("ORD-1042 delivered 1,000 pallets", 1000, False),
    ("ORD-1042 delivered one hundred pallets", None, True),
    ("Expected 50 pallets delivered today", None, True),
    ("Expected 10 pallets, 8 accepted, 2 damaged, 2 missing and 2 remaining", 8, False),
    ("8 out of 10 pallets were accepted", 8, False),
    ("8/10 pallets delivered; 2 arrived damaged", 8, False),
    ("No delivered count. 10 expected and 2 damaged pallets", None, True),
    ("8/10 damaged", None, True),
    ("ORD-1042: 8 and 2", None, True),
    ("ORD-1042: delivered 8 or 9 pallets", None, True),
    ("ORD-1042: received around 8 pallets", None, True),
    ("ORD-1042 delivered 8.5 pallets", None, True),
    ("ORD-1042 delivered -3 pallets", -3, False),
])
def test_delivery_quantity_roles(report, quantity, ambiguous):
    from app.domain.delivery_quantities import reported_delivery_quantity

    assert reported_delivery_quantity(report) == (quantity, ambiguous)


def test_rewritten_quantity_requires_explicit_correction():
    client, repo = _setup_client(lambda *_: _make_plan(transcript="ORD-1042 delivered 8 pallets"))
    try:
        sid = client.post("/api/v1/demo-sessions").json()["session_id"]
        headers = {"X-Demo-Session-Id": sid}
        workflow = client.post("/api/v1/workflows/text", headers=headers,
                               json={"instruction": "ORD-1042 delivered 50 pallets."}).json()
        url = f"/api/v1/workflows/{workflow['workflow_id']}"
        errors = workflow["validation_result"]["blocking_errors"]
        assert [issue["code"] for issue in errors] == ["REPORTED_QUANTITY_MISMATCH"]
        failed = _approve(client, f"{url}/approve", headers=headers, json={"idempotency_key": "quantity-review"})
        assert failed.status_code == 422
        assert failed.json()["error"]["code"] == "REPORTED_QUANTITY_MISMATCH"
        assert repo.list_deliveries(sid) == []
        corrected = client.post(f"{url}/clarify", headers=headers,
                                json={"clarification_text": "Correction: 8 pallets delivered. 2 damaged."}).json()
        assert corrected["raw_instruction"] == workflow["raw_instruction"]
        assert corrected["validation_result"]["valid"]
        result = _approve(client, f"{url}/approve", headers=headers, json={"idempotency_key": "corrected-qty"})
        assert result.status_code == 200
        assert [record.delivered_quantity for record in repo.list_deliveries(sid)] == [8]
    finally:
        app.dependency_overrides.clear()



def test_clarifying_damage_keeps_prior_delivered_quantity():
    workflow = WorkflowRun(
        workflow_id="wf_quantities", status=WorkflowStatus.PLANNING, input_type=InputType.TEXT,
        raw_instruction="ORD-1042 delivered 8 pallets", clarifications=["2 pallets broken"],
        created_at=datetime.now(timezone.utc),
    )
    assert workflow.quantity_authority == (8, False)


def test_conflicting_quantity_requires_clarification_even_when_proposal_is_in_bounds():
    client, repo = _setup_client(lambda *_: _make_plan(transcript="ORD-1042 delivered 8"))
    try:
        sid = client.post("/api/v1/demo-sessions").json()["session_id"]
        headers = {"X-Demo-Session-Id": sid}
        workflow = client.post("/api/v1/workflows/text", headers=headers,
                               json={"instruction": "ORD-1042 delivered 7 or 8 pallets"}).json()
        assert workflow["status"] == "NEEDS_CLARIFICATION"
        assert workflow["validation_result"]["blocking_errors"][0]["code"] == "AMBIGUOUS_QUANTITY"
        assert repo.list_deliveries(sid) == []
    finally:
        app.dependency_overrides.clear()


def test_stale_edited_typed_plan_requires_reviewed_revision():
    client, repo = _setup_client(lambda _sid, text: _make_plan(
        transcript=text, delivered_quantity=4 if "4 pallets delivered" in text else 8,
    ))
    try:
        sid = client.post("/api/v1/demo-sessions").json()["session_id"]
        headers = {"X-Demo-Session-Id": sid}
        workflow = client.post("/api/v1/workflows/text", headers=headers,
                               json={"instruction": "ORD-1042 delivered 8 pallets"}).json()
        url = f"/api/v1/workflows/{workflow['workflow_id']}"
        revised = client.post(f"{url}/clarify", headers=headers,
                              json={"clarification_text": "Correction: 4 pallets delivered"}).json()
        assert revised["plan_version"] > workflow["plan_version"]
        request = {"idempotency_key": "old-edited-plan", "approved_plan": workflow["proposed_plan"]}
        missing = client.post(f"{url}/approve", headers=headers, json=request)
        assert missing.status_code == 422
        assert {tuple(error["loc"]) for error in missing.json()["detail"]} == {
            ("body", "expected_plan_version"), ("body", "expected_plan_hash"),
        }
        with pytest.raises(DomainError) as missing_in_transaction:
            ExecutionService(repo).execute_approved_plan(sid, workflow["workflow_id"], "internal-missing")
        assert missing_in_transaction.value.code == "STALE_PLAN"
        stale = client.post(f"{url}/approve", headers=headers, json={
            **request,
            "expected_plan_version": workflow["plan_version"],
            "expected_plan_hash": workflow["plan_hash"],
        })
        assert stale.status_code == 409
        assert stale.json()["error"]["code"] == "STALE_PLAN"
        assert repo.list_deliveries(sid) == []
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_session_replacement_while_planning():
    import asyncio

    started = asyncio.Event()
    resume = asyncio.Event()

    class PausedAgent(ScriptedAgent):
        async def plan_from_text(self, session_id, instruction):
            started.set()
            await asyncio.wait_for(resume.wait(), timeout=5)
            return await super().plan_from_text(session_id, instruction)

    repo = InMemorySessionRepository()
    sessions = DemoSessionService(repo)
    original = sessions.create_session()
    service = WorkflowService(repo, PausedAgent(lambda *_: _make_plan(transcript="ORD-1042 delivered 8")))
    pending = asyncio.create_task(service.submit_text_workflow(original.session_id, "ORD-1042 delivered 8 pallets"))
    await asyncio.wait_for(started.wait(), timeout=5)
    replacement = sessions.reset_session(original.session_id)
    assert replacement.session_id != original.session_id
    assert replacement.workflows_used == 0
    assert repo.get_session(original.session_id).expires_at == original.expires_at
    assert repo.list_workflows(replacement.session_id) == []
    resume.set()
    completed = await pending
    assert completed.status == WorkflowStatus.AWAITING_APPROVAL
    assert repo.get_workflow(original.session_id, completed.workflow_id) == completed
    assert repo.list_workflows(replacement.session_id) == []


def test_session_replacement_while_approving():
    from threading import Event

    started = Event()
    resume = Event()

    class PausedRepository(InMemorySessionRepository):
        def commit_execution(self, session_id, workflow_id, idempotency_key, request_hash, prepare):
            started.set()
            assert resume.wait(timeout=5)
            return super().commit_execution(session_id, workflow_id, idempotency_key, request_hash, prepare)

    repo = PausedRepository()
    sessions = DemoSessionService(repo)
    original = sessions.create_session()
    workflow = _seed_approval(repo, original.session_id, "wf_reset_approval")
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(
            ExecutionService(repo).execute_approved_plan,
            original.session_id, workflow.workflow_id, "before-reset",
            expected_plan_version=workflow.plan_version, expected_plan_hash=workflow.plan_hash,
        )
        assert started.wait(timeout=5)
        replacement = sessions.reset_session(original.session_id)
        resume.set()
        assert pending.result(timeout=5).status == WorkflowStatus.EXECUTED
    assert replacement.session_id != original.session_id
    assert len(repo.list_deliveries(original.session_id)) == 1
    for records in (repo.list_workflows, repo.list_deliveries, repo.list_tasks,
                    repo.list_notifications, repo.list_audit_logs):
        assert records(replacement.session_id) == []


def test_reset_endpoint_issues_fresh_bearer_and_leaves_old_records_in_original_session():
    client, repo = _setup_client(lambda *_: _make_plan(transcript="ORD-1042 delivered"))
    try:
        sid = client.post("/api/v1/demo-sessions").json()["session_id"]
        headers = {"X-Demo-Session-Id": sid}
        workflow = _seed_approval(repo, sid, "wf_before_reset")
        response = client.post("/api/v1/demo-sessions/reset", headers=headers)
        assert response.status_code == 200
        replacement = response.json()
        assert replacement["session_id"] != sid
        assert replacement["workflows_used"] == 0
        url = f"/api/v1/workflows/{workflow.workflow_id}"
        assert client.get(url, headers=headers).status_code == 200
        assert client.get(url, headers={"X-Demo-Session-Id": replacement["session_id"]}).status_code == 404
    finally:
        app.dependency_overrides.clear()


def test_concurrent_planning_claims_only_available_quota(monkeypatch):
    import asyncio
    from threading import Lock
    from app.config import settings

    monkeypatch.setattr(settings, "max_workflows_per_session", 2)
    repo = InMemorySessionRepository()
    sid = DemoSessionService(repo).create_session().session_id
    barrier = Barrier(6)
    lock = Lock()
    calls = []

    def model(_sid, report):
        with lock:
            calls.append(report)
        return _make_plan(transcript=report)

    service = WorkflowService(repo, ScriptedAgent(model))

    def submit(_index):
        barrier.wait(timeout=5)
        try:
            asyncio.run(service.submit_text_workflow(sid, "ORD-1042 delivered 8 pallets"))
        except DomainError as error:
            return error.code
        return "PLANNED"

    with ThreadPoolExecutor(max_workers=6) as pool:
        outcomes = list(pool.map(submit, range(6)))
    assert outcomes.count("PLANNED") == 2
    assert outcomes.count("SESSION_QUOTA_EXCEEDED") == 4
    assert len(calls) == repo.get_session(sid).workflows_used == len(repo.list_workflows(sid)) == 2


def test_clarification_charges_quota_before_calling_model(monkeypatch):
    from app.config import settings

    monkeypatch.setattr(settings, "max_workflows_per_session", 2)
    calls = []

    def model(_sid, report):
        calls.append(report)
        return _make_plan(transcript=report)

    client, repo = _setup_client(model)
    try:
        sid = client.post("/api/v1/demo-sessions").json()["session_id"]
        headers = {"X-Demo-Session-Id": sid}
        workflow = client.post("/api/v1/workflows/text", headers=headers,
                               json={"instruction": "ORD-1042 delivered 8 pallets"}).json()
        url = f"/api/v1/workflows/{workflow['workflow_id']}/clarify"
        body = {"clarification_text": "Confirmed 8 pallets delivered"}
        assert client.post(url, headers=headers, json=body).status_code == 200
        denied = client.post(url, headers=headers, json=body)
        assert denied.status_code == 429
        assert denied.json()["error"]["code"] == "SESSION_QUOTA_EXCEEDED"
        assert len(calls) == repo.get_session(sid).workflows_used == 2
        assert repo.get_workflow(sid, workflow["workflow_id"]).plan_version == 2
    finally:
        app.dependency_overrides.clear()


def test_oversize_audio_does_not_charge_or_call_model(monkeypatch):
    from app.config import settings

    monkeypatch.setattr(settings, "max_audio_bytes", 4)
    calls = []
    client, repo = _setup_client(lambda *_: calls.append(True))
    try:
        sid = client.post("/api/v1/demo-sessions").json()["session_id"]
        response = client.post("/api/v1/workflows/voice", headers={"X-Demo-Session-Id": sid},
                               files={"audio": ("recording.webm", b"12345", "audio/webm")})
        assert response.status_code == 413
        assert repo.get_session(sid).workflows_used == 0
        assert calls == []
    finally:
        app.dependency_overrides.clear()


def test_rate_limit_identity_uses_transport_peer():
    from fastapi import Request
    from app.dependencies import _client_ip

    request = Request({"type": "http", "client": ("192.0.2.10", 1234),
                       "headers": [(b"x-forwarded-for", b"192.0.2.20")]})
    assert _client_ip(request) == "192.0.2.10"



ORD_1043_REPORT = (
    "Order ORD-1043. I delivered 20 out of 24 crates. "
    "The remaining 4 crates will be delivered tomorrow. Create a follow-up task."
)


def _dispatcher_plan(transcript: str) -> ProposedActionPlan:
    return _make_plan(
        transcript=transcript, order_id="ord_1043", order_code="ORD-1043",
        customer_id="cust_northstar", expected_quantity=24, delivered_quantity=20,
        condition=DeliveryCondition.GOOD, recipient_id="tm_david",
    )


def _review_payload(workflow: dict, plan: dict) -> dict:
    return {
        "expected_plan_version": workflow["plan_version"],
        "expected_plan_hash": workflow["plan_hash"],
        "draft_plan": plan,
    }


@pytest.mark.parametrize("recipient_request", ["", " Notify David Kim as well."])
def test_1043_policy_adds_eligible_recipient_without_retargeting_existing_actions(recipient_request):
    client, repo = _setup_client(lambda _sid, text: _dispatcher_plan(text))
    try:
        sid = client.post("/api/v1/demo-sessions").json()["session_id"]
        headers = {"X-Demo-Session-Id": sid}
        start = client.post(
            "/api/v1/workflows/text", headers=headers,
            json={"instruction": ORD_1043_REPORT + recipient_request},
        )
        assert start.status_code == 200
        workflow = start.json()
        assert workflow["status"] == "AWAITING_APPROVAL"
        assert workflow["validation_result"]["valid"]
        assert len(workflow["validation_result"]["policy_additions"]) == 1
        proposed = workflow["proposed_plan"]
        assert proposed["delivery_record"]["order_code"] == "ORD-1043"
        assert proposed["delivery_record"]["delivered_quantity"] == 20
        assert proposed["delivery_record"]["discrepancy_quantity"] == 4
        assert [task["assignee_id"] for task in proposed["follow_up_tasks"]] == ["tm_marcus"]
        customer = next(c for c in repo.list_customers(sid) if c.customer_id == "cust_northstar")
        assert [alert["recipient_id"] for alert in proposed["notifications"]] == [
            "tm_david", customer.account_manager_id,
        ]
        assert repo.list_notifications(sid) == []
        approved = _approve(
            client, f"/api/v1/workflows/{workflow['workflow_id']}/approve", headers=headers,
            json={"idempotency_key": "v11-policy-1043"},
        )
        assert approved.status_code == 200
        assert {alert.recipient_id for alert in repo.list_notifications(sid)} == {
            "tm_david", customer.account_manager_id,
        }
    finally:
        app.dependency_overrides.clear()


def test_order_policy_tool_derives_shortage_and_returns_only_eligible_recipients():
    repo = InMemorySessionRepository()
    sid = DemoSessionService(repo).create_session().session_id
    trace: list[ToolTraceEntry] = []
    tools = {tool.__name__: tool for tool in build_read_only_tools(repo, sid, trace)}
    policy = tools["check_delivery_policy"](
        order_id="ord_1043", delivered_quantity=20, condition="GOOD",
        discrepancy_quantity=0, customer_tier="STANDARD",
    )
    assert policy["resolved"] is True
    assert policy["discrepancy_quantity"] == 4
    assert policy["policy_code"] == "SOP-SHORTAGE-ENT-01"
    assert policy["requires_manager_escalation"] is True
    assert [member["member_id"] for member in policy["eligible_escalation_recipients"]] == ["tm_sarah"]
    assert trace[-1].tool == "check_delivery_policy"
    unknown = tools["check_delivery_policy"](order_id="ord_missing", delivered_quantity=20)
    assert unknown["resolved"] is False


@pytest.mark.asyncio
@pytest.mark.parametrize("include_multiple_managers", [False, True])
async def test_planning_requests_clarification_when_no_safe_default_recipient(include_multiple_managers):
    from app.domain.models import TeamRole

    class RestrictedTeamRepository(InMemorySessionRepository):
        def list_team_members(self, session_id):
            team = super().list_team_members(session_id)
            members = [member for member in team if member.member_id != "tm_sarah"]
            if include_multiple_managers:
                return [
                    member.model_copy(update={"role": TeamRole.MANAGER})
                    if member.member_id in {"tm_priya", "tm_marcus"} else member
                    for member in members
                ]
            return members

    repo = RestrictedTeamRepository()
    sid = DemoSessionService(repo).create_session().session_id
    service = WorkflowService(repo, ScriptedAgent(lambda _sid, text: _dispatcher_plan(text)))
    workflow = await service.submit_text_workflow(sid, ORD_1043_REPORT)
    assert workflow.status == WorkflowStatus.NEEDS_CLARIFICATION
    assert any("mandatory escalation" in question for question in workflow.clarification_questions)
    assert [notice.recipient_id for notice in workflow.proposed_plan.notifications] == ["tm_david"]
    assert not workflow.validation_result.policy_additions
    assert repo.list_notifications(sid) == []


def test_live_validation_checks_edits_without_model_calls_or_writes():
    calls = []

    def planner(_sid, text):
        calls.append(text)
        return _dispatcher_plan(text)

    client, repo = _setup_client(planner)
    try:
        sid = client.post("/api/v1/demo-sessions").json()["session_id"]
        other_sid = client.post("/api/v1/demo-sessions").json()["session_id"]
        headers = {"X-Demo-Session-Id": sid}
        workflow = client.post("/api/v1/workflows/text", headers=headers,
                               json={"instruction": ORD_1043_REPORT}).json()
        url = f"/api/v1/workflows/{workflow['workflow_id']}/validate"
        initial = repo.get_workflow(sid, workflow["workflow_id"])
        edited = copy.deepcopy(workflow["proposed_plan"])
        edited["delivery_record"]["delivered_quantity"] = 25
        edited["notifications"][1]["recipient_id"] = "tm_david"
        edited["follow_up_tasks"][0]["assignee_id"] = "nonexistent"
        blocked = client.post(url, headers=headers, json=_review_payload(workflow, edited))
        assert blocked.status_code == 200
        blocked_json = blocked.json()
        assert blocked_json["validation_result"]["valid"] is False
        assert {issue["code"] for issue in blocked_json["validation_result"]["blocking_errors"]} == {
            "INVALID_REFERENCE", "QUANTITY_EXCEEDS_EXPECTED", "REPORTED_QUANTITY_MISMATCH",
        }
        # Restoring the shortage makes an eligible escalation mandatory again.
        edited["delivery_record"]["delivered_quantity"] = 20
        policy_blocked = client.post(url, headers=headers, json=_review_payload(workflow, edited))
        assert policy_blocked.status_code == 200
        assert {issue["code"] for issue in policy_blocked.json()["validation_result"]["blocking_errors"]} == {
            "INVALID_REFERENCE", "POLICY_VIOLATION",
        }
        assert blocked_json["validation_result"]["policy_additions"] == []
        assert [n["recipient_id"] for n in blocked_json["normalized_plan"]["notifications"]] == ["tm_david", "tm_david"]

        repaired = copy.deepcopy(workflow["proposed_plan"])
        repaired["follow_up_tasks"][0]["assignee_id"] = "tm_david"
        repaired["delivery_record"]["discrepancy_quantity"] = 999
        valid = client.post(url, headers=headers, json=_review_payload(workflow, repaired))
        assert valid.status_code == 200
        assert valid.json()["validation_result"]["valid"]
        assert valid.json()["normalized_plan"]["delivery_record"]["discrepancy_quantity"] == 4

        missing = copy.deepcopy(repaired)
        missing["notifications"][0]["recipient_id"] = ""
        response = client.post(url, headers=headers, json=_review_payload(workflow, missing))
        assert response.status_code == 200
        validation = response.json()["validation_result"]
        assert not validation["valid"]
        assert [(issue["field"], issue["message"]) for issue in validation["blocking_errors"]] == [
            ("notifications[0].recipient_id", "Please select a notification recipient."),
        ]

        denied = client.post(url, headers={"X-Demo-Session-Id": other_sid}, json=_review_payload(workflow, repaired))
        assert denied.status_code == 404
        assert denied.json()["error"]["code"] == "WORKFLOW_NOT_FOUND"
        for key, value in (("expected_plan_version", workflow["plan_version"] + 1),
                           ("expected_plan_hash", "stale")):
            payload = _review_payload(workflow, repaired)
            payload[key] = value
            stale = client.post(url, headers=headers, json=payload)
            assert stale.status_code == 409
            assert stale.json()["error"]["code"] == "STALE_PLAN"
        assert repo.get_workflow(sid, workflow["workflow_id"]) == initial
        assert calls == [ORD_1043_REPORT]
        assert repo.get_session(sid).workflows_used == 1
        for records in (repo.list_deliveries, repo.list_tasks, repo.list_notifications, repo.list_audit_logs):
            assert records(sid) == []

        rejected = client.post(url.removesuffix("/validate") + "/reject", headers=headers, json={})
        assert rejected.status_code == 200
        decided = client.post(url, headers=headers, json=_review_payload(workflow, repaired))
        assert decided.status_code == 409
        assert decided.json()["error"]["code"] == "INVALID_STATE_TRANSITION"
    finally:
        app.dependency_overrides.clear()



def test_validating_a_voice_draft_does_not_confirm_the_recognized_delivery():
    client, repo = _setup_client(lambda *_: _dispatcher_plan("ORD-1043 delivered 20 crates"))
    try:
        sid = client.post("/api/v1/demo-sessions").json()["session_id"]
        headers = {"X-Demo-Session-Id": sid}
        workflow = client.post(
            "/api/v1/workflows/voice", headers=headers,
            files={"audio": ("clip.webm", b"audio", "audio/webm")},
        ).json()
        url = f"/api/v1/workflows/{workflow['workflow_id']}"
        reviewed = client.post(
            f"{url}/validate", headers=headers,
            json=_review_payload(workflow, workflow["proposed_plan"]),
        )
        assert reviewed.status_code == 200
        assert reviewed.json()["validation_result"]["valid"]
        denied = _approve(
            client, f"{url}/approve", headers=headers,
            json={"idempotency_key": "v11-voice-review"},
        )
        assert denied.status_code == 422
        assert "Confirm the recognized voice order and quantities" in denied.json()["error"]["message"]
        assert repo.list_deliveries(sid) == []
        assert repo.get_session(sid).workflows_used == 1
    finally:
        app.dependency_overrides.clear()



MULTILINGUAL_CASES = [
    (["en"], "Order one zero four two. Eight pallets delivered. Two pallets damaged."),
    (["hi"], "ऑर्डर एक हज़ार बयालीस में से आठ पैलेट डिलीवर हुए। दो पैलेट खराब हैं।"),
    (["hi", "en"], "Order 1042 ke 10 pallets mein se 8 deliver ho gaye hain. Baaki 2 damaged hain aur warehouse mein return kar diye. Manager ko notify kar do aur replacement task create karo."),
    (["mr"], "ऑर्डर क्रमांक १०४२. आठ पॅलेट पोहोचले. दोन पॅलेट खराब आहेत."),
    (["kn"], "ಆರ್ಡರ್ ಒಂದು ಸಾವಿರ ನಲವತ್ತೆರಡು. ಎಂಟು pallets ತಲುಪಿದವು. ಎರಡು pallets ಗೆ ಹಾನಿ."),
    (["te"], "ఆర్డర్ ౧౦౪౨. ఎనిమిది pallets చేరాయి. రెండు pallets దెబ్బతిన్నాయి."),
]


@pytest.mark.parametrize(("languages", "report"), MULTILINGUAL_CASES)
def test_multilingual_voice_transcript_and_confirmation(languages, report):
    def planner(_sid, _text):
        return _make_plan(transcript=report, with_notification=False).model_copy(
            update={"detected_languages": languages}
        )

    client, repo = _setup_client(planner)
    try:
        sid = client.post("/api/v1/demo-sessions").json()["session_id"]
        headers = {"X-Demo-Session-Id": sid}
        response = client.post("/api/v1/workflows/voice", headers=headers,
                               files={"audio": ("clip.webm", b"mock-audio", "audio/webm")})
        assert response.status_code == 200
        workflow = response.json()
        assert workflow["transcript"] == report
        assert workflow["detected_languages"] == languages
        assert workflow["status"] == "AWAITING_APPROVAL", workflow["validation_result"]
        assert workflow["validation_result"]["valid"]
        assert workflow["validation_result"]["policy_additions"]
        assert workflow["initial_voice_timing"]["planning_ms"] >= 0
        assert workflow["initial_voice_timing"]["validation_ms"] >= 0
        plan = workflow["proposed_plan"]
        delivery = plan["delivery_record"]
        assert delivery["order_code"] == "ORD-1042"
        assert delivery["customer_name"] == "Acme Logistics Corp"
        assert delivery["expected_quantity"] == 10
        assert delivery["delivered_quantity"] == 8
        assert delivery["discrepancy_quantity"] == 2
        assert delivery["condition"] == "DAMAGED"
        assert plan["follow_up_tasks"]
        assert plan["notifications"][0]["recipient_id"] == "tm_sarah"
        url = f"/api/v1/workflows/{workflow['workflow_id']}/approve"
        denied = _approve(client, url, headers=headers, json={"idempotency_key": "voice-test-confirm"})
        assert denied.status_code == 422
        assert repo.list_deliveries(sid) == []
        allowed = _approve(client, url, headers=headers, json={
            "idempotency_key": "voice-test-confirm", "voice_review_confirmed": True,
        })
        assert allowed.status_code == 200
        assert [entry.delivered_quantity for entry in repo.list_deliveries(sid)] == [8]
    finally:
        app.dependency_overrides.clear()


@pytest.mark.parametrize(("report", "expected"), [
    ("ऑर्डर १०४२ या १०४४। आठ पैलेट डिलीवर हुए।", "AMBIGUOUS_ORDER"),
    ("ऑर्डर १०४२। आठ या नौ पैलेट डिलीवर हुए।", "AMBIGUOUS_QUANTITY"),
    ("ऑर्डर १०४२। सात पैलेट डिलीवर हुए।", "REPORTED_QUANTITY_MISMATCH"),
    ("ऑर्डर १०४२। पचास पैलेट डिलीवर हुए।", "REPORTED_QUANTITY_MISMATCH"),
    ("ऑर्डर १०४२ डिलीवर हुआ।", "UNVERIFIED_RECOGNITION"),
    ("ऑर्डर [unclear]। आठ पैलेट डिलीवर हुए।", "AMBIGUOUS_ORDER"),
    ("Order 1044 ke 10 pallets mein se 8 deliver ho gaye hain.", "ORDER_ID_MISMATCH"),
    ("Order 1042 ke 10 crates mein se 8 crates deliver ho gaye hain.", "REPORTED_UNIT_MISMATCH"),
    ("ORD-1042 delivered eight pallets in good condition.", "REPORTED_CONDITION_MISMATCH"),
])
def test_voice_recognition_conflicts_never_reach_approval(report, expected):
    client, repo = _setup_client(lambda *_: _make_plan(transcript=report))
    try:
        sid = client.post("/api/v1/demo-sessions").json()["session_id"]
        headers = {"X-Demo-Session-Id": sid}
        workflow = client.post("/api/v1/workflows/voice", headers=headers,
                               files={"audio": ("clip.webm", b"mock-audio", "audio/webm")}).json()
        assert workflow["status"] == "NEEDS_CLARIFICATION", workflow["validation_result"]
        assert expected in {issue["code"] for issue in workflow["validation_result"]["blocking_errors"]}
        response = _approve(client, f"/api/v1/workflows/{workflow['workflow_id']}/approve",
                            headers=headers, json={"idempotency_key": "voice-evidence", "voice_review_confirmed": True})
        assert response.status_code == 409
        assert repo.list_deliveries(sid) == []
    finally:
        app.dependency_overrides.clear()


@pytest.mark.parametrize(("languages", "report"), MULTILINGUAL_CASES[1:])
def test_multilingual_typed_authority_does_not_use_rewritten_transcript(languages, report):
    client, repo = _setup_client(lambda *_: _make_plan(transcript="ORD-1042 delivered seven", delivered_quantity=7))
    try:
        sid = client.post("/api/v1/demo-sessions").json()["session_id"]
        headers = {"X-Demo-Session-Id": sid}
        workflow = client.post("/api/v1/workflows/text", headers=headers, json={"instruction": report}).json()
        assert workflow["raw_instruction"] == report
        assert workflow["validation_result"]["valid"] is False
        assert any(issue["code"] == "REPORTED_QUANTITY_MISMATCH"
                   for issue in workflow["validation_result"]["blocking_errors"])
        assert repo.list_deliveries(sid) == []
    finally:
        app.dependency_overrides.clear()


def test_voice_clarification_preserves_original_transcript_and_rejects_old_revision():
    report = "ऑर्डर १०४२। आठ पैलेट डिलीवर हुए।"

    def planner(_sid, instruction):
        if instruction == "voice":
            return _make_plan(transcript=report).model_copy(update={"detected_languages": ["hi"]})
        return _make_plan(transcript="Order ORD-1042 delivered 7 pallets", delivered_quantity=7)

    client, repo = _setup_client(planner)
    try:
        sid = client.post("/api/v1/demo-sessions").json()["session_id"]
        headers = {"X-Demo-Session-Id": sid}
        initial = client.post("/api/v1/workflows/voice", headers=headers,
                              files={"audio": ("clip.webm", b"mock-audio", "audio/webm")}).json()
        assert initial["status"] == "AWAITING_APPROVAL"
        url = f"/api/v1/workflows/{initial['workflow_id']}"
        corrected = client.post(f"{url}/clarify", headers=headers,
                                json={"clarification_text": "Correction: 7 pallets delivered."}).json()
        assert corrected["status"] == "AWAITING_APPROVAL"
        assert corrected["transcript"] == report
        assert corrected["detected_languages"] == ["hi"]
        assert corrected["initial_voice_timing"] == initial["initial_voice_timing"]
        assert corrected["proposed_plan"]["delivery_record"]["delivered_quantity"] == 7
        stale = client.post(f"{url}/approve", headers=headers, json={
            "idempotency_key": "stale-voice-review", "voice_review_confirmed": True,
            "expected_plan_version": initial["plan_version"], "expected_plan_hash": initial["plan_hash"],
        })
        assert stale.status_code == 409
        assert stale.json()["error"]["code"] == "STALE_PLAN"
        assert repo.list_deliveries(sid) == []
    finally:
        app.dependency_overrides.clear()


@pytest.mark.parametrize(("payload", "mime"), [(b"", "audio/webm"), (b"fake", "video/webm")])
def test_invalid_audio_never_calls_the_agent(payload, mime):
    def unexpected_planner(*_):
        pytest.fail("Invalid audio reached the planner")

    client, repo = _setup_client(unexpected_planner)
    try:
        sid = client.post("/api/v1/demo-sessions").json()["session_id"]
        response = client.post("/api/v1/workflows/voice", headers={"X-Demo-Session-Id": sid},
                               files={"audio": ("clip.webm", payload, mime)})
        assert response.status_code == 400
        assert response.json()["error"]["code"] == "INVALID_AUDIO"
        assert repo.get_session(sid).workflows_used == 0
    finally:
        app.dependency_overrides.clear()



def test_spoken_clarification_is_revision_scoped_and_requires_voice_confirmation():
    heard = []

    def planner(_sid, report):
        heard.append(report)
        if report == "voice":
            return _make_plan(transcript="Order ORD-1042 delivered 8 pallets. Two damaged.")
        return _make_plan(transcript=report, delivered_quantity=None)

    client, repo = _setup_client(planner)
    try:
        sid = client.post("/api/v1/demo-sessions").json()["session_id"]
        other = client.post("/api/v1/demo-sessions").json()["session_id"]
        headers = {"X-Demo-Session-Id": sid}
        report = "Order ORD-1042 arrived damaged."
        initial = client.post("/api/v1/workflows/text", headers=headers,
                              json={"instruction": report}).json()
        assert initial["status"] == "NEEDS_CLARIFICATION"
        path = f"/api/v1/workflows/{initial['workflow_id']}"
        clip = {"audio": ("clip.webm", b"fake-audio", "audio/webm")}
        revision = {
            "expected_plan_version": initial["plan_version"],
            "expected_plan_hash": initial["plan_hash"],
        }
        assert client.post(f"{path}/clarify/voice", headers={"X-Demo-Session-Id": other},
                           files=clip, data=revision).status_code == 404
        assert client.post(f"{path}/clarify/voice", headers=headers, files=clip,
                           data={**revision, "expected_plan_hash": "stale"}).status_code == 409
        assert repo.get_session(sid).workflows_used == 1
        corrected = client.post(f"{path}/clarify/voice", headers=headers, files=clip, data=revision)
        assert corrected.status_code == 200
        revised = corrected.json()
        assert revised["status"] == "AWAITING_APPROVAL", revised["validation_result"]
        assert revised["transcript"] == initial["transcript"]
        assert revised["clarifications"] == ["Order ORD-1042 delivered 8 pallets. Two damaged."]
        assert revised["plan_version"] == initial["plan_version"] + 1
        assert revised["voice_clarification_received"] is True
        assert heard == [report, "voice"]
        assert repo.get_session(sid).workflows_used == 2
        blocked = _approve(client, f"{path}/approve", headers=headers, json={"idempotency_key": "clarify-confirm"})
        assert blocked.status_code == 422
        assert client.post(f"{path}/approve", headers=headers, json={
            **revision, "idempotency_key": "clarify-old-plan", "voice_review_confirmed": True,
        }).status_code == 409
        success = _approve(client, f"{path}/approve", headers=headers, json={
            "idempotency_key": "clarify-confirm", "voice_review_confirmed": True,
        })
        assert success.status_code == 200
        assert len(repo.list_deliveries(sid)) == 1
    finally:
        app.dependency_overrides.clear()



def test_1043_tomorrow_followup_corrects_generic_replacement_draft():
    def planner(_sid, report):
        plan = _dispatcher_plan(report)
        plan.follow_up_tasks[0].title = "Open replacement or credit review"
        return plan

    client, repo = _setup_client(planner)
    try:
        sid = client.post("/api/v1/demo-sessions").json()["session_id"]
        payload = {"instruction": ORD_1043_REPORT}
        workflow = client.post("/api/v1/workflows/text", headers={"X-Demo-Session-Id": sid}, json=payload).json()
        assert workflow["validation_result"]["valid"]
        proposed = workflow["proposed_plan"]
        assert proposed["delivery_record"]["delivered_quantity"] == 20
        assert proposed["delivery_record"]["discrepancy_quantity"] == 4
        assert len(proposed["follow_up_tasks"]) == 1
        task = proposed["follow_up_tasks"][0]
        assert task["title"] == "Follow up on remaining ORD-1043 delivery tomorrow"
        assert task["due_hours_from_now"] == 24
        assert task["assignee_id"] == "tm_marcus"
        assert repo.list_tasks(sid) == []
    finally:
        app.dependency_overrides.clear()


def test_unclear_initial_audio_requires_clarification_even_with_matching_order_and_quantity():
    client, repo = _setup_client(
        lambda *_: _make_plan(transcript="ORD-1042 delivered 8 pallets. Notify [unclear].")
    )
    try:
        sid = client.post("/api/v1/demo-sessions").json()["session_id"]
        headers = {"X-Demo-Session-Id": sid}
        workflow = client.post("/api/v1/workflows/voice", headers=headers,
                               files={"audio": ("clip.webm", b"mock-audio", "audio/webm")}).json()
        assert workflow["status"] == "NEEDS_CLARIFICATION"
        assert any("recording was unclear" in question for question in workflow["clarification_questions"])
        response = _approve(client, f"/api/v1/workflows/{workflow['workflow_id']}/approve",
                            headers=headers, json={"idempotency_key": "unclear-audio", "voice_review_confirmed": True})
        assert response.status_code == 409
        assert repo.list_deliveries(sid) == []
    finally:
        app.dependency_overrides.clear()
