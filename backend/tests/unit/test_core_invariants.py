import uuid
import pytest
from fastapi.testclient import TestClient

from app.dependencies import (
    SlidingWindowRateLimiter,
    _plan_limiter,
    _session_limiter,
    get_execution_service,
    get_repository,
    get_workflow_service,
)
from app.domain.models import (
    DeliveryCondition,
    DeliveryRecordDraft,
    DeliveryStatus,
    FollowUpTaskDraft,
    NotificationChannel,
    NotificationDraft,
    NotificationSeverity,
    ProposedActionPlan,
    TaskPriority,
    ToolTraceEntry,
)
from app.main import app
from app.modules.agent.tools import build_read_only_tools
from app.modules.demo_session.service import DemoSessionService
from app.modules.execution.service import ExecutionService
from app.modules.workflow.service import WorkflowService
from app.repositories.firestore_repo import InMemorySessionRepository


class FakePlanningAgent:
    def __init__(self, plan_to_return: ProposedActionPlan) -> None:
        self._plan = plan_to_return

    async def plan_from_voice(self, session_id, audio_bytes, mime_type, context_note=None):
        return self._plan, [ToolTraceEntry(tool="lookup_order", args={"order_code": "ORD-1042"}, duration_ms=5)]

    async def plan_from_text(self, session_id, instruction):
        return self._plan, [ToolTraceEntry(tool="lookup_order", args={"order_code": "ORD-1042"}, duration_ms=5)]


def _valid_plan() -> ProposedActionPlan:
    return ProposedActionPlan(
        transcript="Order ORD-1042: 8 pallets accepted by Acme, 2 pallets damaged, notify Sarah.",
        confidence_score=0.95,
        clarification_needed=False,
        validation_warnings=["2 pallets short of expected 10 pallets on ORD-1042."],
        delivery_record=DeliveryRecordDraft(
            order_id="ord_1042",
            order_code="ORD-1042",
            customer_id="cust_acme",
            customer_name="Acme Logistics Corp",
            status=DeliveryStatus.PARTIAL,
            expected_quantity=10,
            delivered_quantity=8,
            discrepancy_quantity=2,
            condition=DeliveryCondition.DAMAGED,
            notes="2 pallets damaged on arrival.",
        ),
        follow_up_tasks=[
            FollowUpTaskDraft(
                title="Replace 2 damaged pallets for ORD-1042",
                description="4h Enterprise SLA",
                assignee_id="tm_marcus",
                priority=TaskPriority.HIGH,
                due_hours_from_now=4,
            )
        ],
        notifications=[
            NotificationDraft(
                recipient_id="tm_sarah",
                channel=NotificationChannel.IN_APP_ALERT,
                severity=NotificationSeverity.HIGH,
                subject="Partial Delivery: ORD-1042",
                message="8/10 pallets delivered; 2 damaged.",
            )
        ],
    )


@pytest.fixture()
def client_and_repo():
    _session_limiter.reset()
    _plan_limiter.reset()
    repo = InMemorySessionRepository()
    fake_agent = FakePlanningAgent(_valid_plan())
    wf_service = WorkflowService(repo, fake_agent)
    exec_service = ExecutionService(repo)
    demo_service = DemoSessionService(repo)

    app.dependency_overrides[get_repository] = lambda: repo
    app.dependency_overrides[get_workflow_service] = lambda: wf_service
    app.dependency_overrides[get_execution_service] = lambda: exec_service
    from app.dependencies import get_demo_session_service
    app.dependency_overrides[get_demo_session_service] = lambda: demo_service

    with TestClient(app) as client:
        yield client, repo

    app.dependency_overrides.clear()



def _approve(client, url, *, headers, json):
    reviewed = client.get(url.removesuffix("/approve"), headers=headers)
    assert reviewed.status_code == 200
    revision = reviewed.json()
    return client.post(url, headers=headers, json={
        "expected_plan_version": revision["plan_version"],
        "expected_plan_hash": revision["plan_hash"],
        **json,
    })


def test_plan_approve_execute_and_idempotency(client_and_repo):
    client, _repo = client_and_repo

    # 1. Create isolated demo session
    s_res = client.post("/api/v1/demo-sessions")
    assert s_res.status_code == 201
    sid = s_res.json()["session_id"]
    headers = {"X-Demo-Session-Id": sid}

    # 2. Submit voice workflow
    wf_res = client.post(
        "/api/v1/workflows/voice",
        headers=headers,
        files={"audio": ("test.webm", b"RIFF0000WEBMDATA", "audio/webm")},
    )
    assert wf_res.status_code == 200
    wf = wf_res.json()
    assert wf["status"] == "AWAITING_APPROVAL"
    wf_id = wf["workflow_id"]

    # 3. Verify ZERO writes happened before approval
    assert client.get("/api/v1/records/deliveries", headers=headers).json() == []
    assert client.get("/api/v1/records/tasks", headers=headers).json() == []
    assert client.get("/api/v1/records/notifications", headers=headers).json() == []

    # 4. Approve & Execute
    approval = {
        "idempotency_key": str(uuid.uuid4()),
        "expected_plan_version": wf["plan_version"],
        "expected_plan_hash": wf["plan_hash"],
        "voice_review_confirmed": True,
    }
    app_res = _approve(client,
        f"/api/v1/workflows/{wf_id}/approve",
        headers=headers,
        json=approval,
    )
    assert app_res.status_code == 200
    exec_data = app_res.json()
    assert exec_data["status"] == "EXECUTED"
    assert exec_data["idempotent_replay"] is False
    assert exec_data["created_records"]["delivery_id"].startswith("del_")

    # 5. Idempotent replay with same key
    replay_res = _approve(client,
        f"/api/v1/workflows/{wf_id}/approve",
        headers=headers,
        json=approval,
    )
    assert replay_res.status_code == 200
    assert replay_res.json()["idempotent_replay"] is True
    assert len(client.get("/api/v1/records/deliveries", headers=headers).json()) == 1


def test_session_isolation_and_referential_validation(client_and_repo):
    client, _repo = client_and_repo

    sid1 = client.post("/api/v1/demo-sessions").json()["session_id"]
    sid2 = client.post("/api/v1/demo-sessions").json()["session_id"]

    wf_id = client.post(
        "/api/v1/workflows/text",
        headers={"X-Demo-Session-Id": sid1},
        json={"instruction": "Order ORD-1042 delivered"},
    ).json()["workflow_id"]

    # Session 2 cannot access Session 1's workflow
    cross_res = client.get(
        f"/api/v1/workflows/{wf_id}",
        headers={"X-Demo-Session-Id": sid2},
    )
    assert cross_res.status_code == 404

    # Invalid assignee_id in edited plan is rejected deterministically (422)
    bad_plan = _valid_plan().model_dump(mode="json")
    bad_plan["follow_up_tasks"][0]["assignee_id"] = "tm_nonexistent"
    bad_res = _approve(client,
        f"/api/v1/workflows/{wf_id}/approve",
        headers={"X-Demo-Session-Id": sid1},
        json={"idempotency_key": str(uuid.uuid4()), "approved_plan": bad_plan},
    )
    assert bad_res.status_code == 422
    assert bad_res.json()["error"]["code"] == "PLAN_VALIDATION_FAILED"


def test_read_only_tools_grounding():
    repo = InMemorySessionRepository()
    service = DemoSessionService(repo)
    session = service.create_session()
    trace: list[ToolTraceEntry] = []
    tools = {fn.__name__: fn for fn in build_read_only_tools(repo, session.session_id, trace)}

    order_res = tools["lookup_order"](order_code="ORD-1042")
    assert order_res["found"] is True
    assert order_res["orders"][0]["customer_id"] == "cust_acme"

    policy_res = tools["check_delivery_policy"](
        discrepancy_quantity=2,
        condition="DAMAGED",
        customer_tier="ENTERPRISE",
    )
    assert policy_res["requires_manager_escalation"] is True
    assert len(trace) == 2


def test_rate_limiter_enforces_limit():
    from app.domain.exceptions import DomainError

    limiter = SlidingWindowRateLimiter(max_requests=2, window_seconds=60)
    limiter.check("203.0.113.10")
    limiter.check("203.0.113.10")
    with pytest.raises(DomainError) as exc_info:
        limiter.check("203.0.113.10")
    assert exc_info.value.status_code == 429
    assert exc_info.value.code == "RATE_LIMIT_EXCEEDED"


def test_extract_json_payload_handles_leading_braces():
    from app.modules.agent.planner import _extract_json_payload

    raw = 'Here is the plan for {order}: ```json\n{"transcript": "test", "confidence_score": 0.9, "clarification_needed": false, "clarification_questions": [], "validation_warnings": [], "delivery_record": null, "follow_up_tasks": [], "notifications": []}\n```'
    plan = _extract_json_payload(raw)
    assert plan.transcript == "test"
    assert plan.confidence_score == 0.9


def test_duplicate_delivery_different_wording_warns_and_blocks(client_and_repo):
    client, _repo = client_and_repo
    sid = client.post("/api/v1/demo-sessions").json()["session_id"]
    headers = {"X-Demo-Session-Id": sid}

    # 1. First workflow committed
    wf1 = client.post(
        "/api/v1/workflows/text",
        headers=headers,
        json={"instruction": "Order ORD-1042 delivered to Acme, 2 pallets damaged, 8 accepted."},
    ).json()
    assert _approve(client,
        f"/api/v1/workflows/{wf1['workflow_id']}/approve",
        headers=headers,
        json={"idempotency_key": str(uuid.uuid4())},
    ).status_code == 200

    # 2. Second workflow with different wording for the same 8/10 DAMAGED event
    wf2 = client.post(
        "/api/v1/workflows/text",
        headers=headers,
        json={"instruction": "Acme Logistics Corp received 8 of 10 pallets on ORD-1042; 2 arrived damaged."},
    ).json()
    assert any("POSSIBLE DUPLICATE" in w for w in wf2["validation_warnings"])

    # 3. Approval is blocked deterministically (409) with zero extra records created
    dup_res = _approve(client,
        f"/api/v1/workflows/{wf2['workflow_id']}/approve",
        headers=headers,
        json={"idempotency_key": str(uuid.uuid4())},
    )
    assert dup_res.status_code == 409
    # Planning, approval, and a racing commit share the canonical conflict code.
    assert dup_res.json()["error"]["code"] == "DUPLICATE_DELIVERY"
    assert len(client.get("/api/v1/records/deliveries", headers=headers).json()) == 1
    assert len(client.get("/api/v1/records/tasks", headers=headers).json()) == 1
    assert len(client.get("/api/v1/records/notifications", headers=headers).json()) == 1
    assert len(client.get("/api/v1/records/audit-logs", headers=headers).json()) == 1


def test_concurrent_approvals_only_one_commits():
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    from app.domain.exceptions import DuplicateDeliveryError
    from app.modules.validation.service import compute_plan_hash
    from app.domain.models import InputType, WorkflowRun, WorkflowStatus
    from datetime import datetime, timezone

    repo = InMemorySessionRepository()
    session = DemoSessionService(repo).create_session()
    exec_service = ExecutionService(repo)
    plan = _valid_plan()
    now = datetime.now(timezone.utc)

    wf1 = repo.save_workflow(
        session.session_id,
        WorkflowRun(
            workflow_id="wf_conc_1",
            status=WorkflowStatus.AWAITING_APPROVAL,
            input_type=InputType.TEXT,
            transcript="ORD-1042 delivered 8 of 10 pallets, 2 damaged",
            raw_instruction="ORD-1042 delivered 8 of 10 pallets, 2 damaged",
            proposed_plan=plan,
            plan_hash=compute_plan_hash(plan),
            created_at=now,
        ),
    )
    wf2 = repo.save_workflow(
        session.session_id,
        WorkflowRun(
            workflow_id="wf_conc_2",
            status=WorkflowStatus.AWAITING_APPROVAL,
            input_type=InputType.TEXT,
            transcript="Acme ORD-1042 accepted 8 pallets, 2 pallets damaged",
            raw_instruction="Acme ORD-1042 accepted 8 pallets, 2 pallets damaged",
            proposed_plan=plan,
            plan_hash=compute_plan_hash(plan),
            created_at=now,
        ),
    )

    barrier = Barrier(2)

    def _approve(wf_id: str):
        barrier.wait(timeout=5)
        return exec_service.execute_approved_plan(
            session_id=session.session_id,
            workflow_id=wf_id,
            idempotency_key=str(uuid.uuid4()),
            expected_plan_version=1, expected_plan_hash=compute_plan_hash(plan),
        )

    outcomes = []
    with ThreadPoolExecutor(max_workers=2) as pool:
        futs = [pool.submit(_approve, wf1.workflow_id), pool.submit(_approve, wf2.workflow_id)]
        for f in futs:
            try:
                outcomes.append(("ok", f.result()))
            except DuplicateDeliveryError as exc:
                outcomes.append(("dup", exc))

    assert len([o for o in outcomes if o[0] == "ok"]) == 1
    assert len([o for o in outcomes if o[0] == "dup"]) == 1
    assert len(repo.list_deliveries(session.session_id)) == 1
    assert len(repo.list_tasks(session.session_id)) == 1
    assert len(repo.list_notifications(session.session_id)) == 1
    assert len(repo.list_audit_logs(session.session_id)) == 1


def test_legitimate_subsequent_partial_and_replacement_deliveries(client_and_repo):
    client, _repo = client_and_repo
    sid = client.post("/api/v1/demo-sessions").json()["session_id"]
    headers = {"X-Demo-Session-Id": sid}

    # 1. Initial partial/damaged delivery: 8/10 on ORD-1042
    wf1 = client.post(
        "/api/v1/workflows/text",
        headers=headers,
        json={"instruction": "ORD-1042 delivered 8 of 10 pallets, 2 damaged"},
    ).json()
    assert _approve(client,
        f"/api/v1/workflows/{wf1['workflow_id']}/approve",
        headers=headers,
        json={"idempotency_key": str(uuid.uuid4())},
    ).status_code == 200

    # 2. Legitimate replacement delivery: remaining 2/10 in GOOD condition
    wf2 = client.post(
        "/api/v1/workflows/text",
        headers=headers,
        json={"instruction": "Replacement 2 pallets for ORD-1042 delivered in good condition"},
    ).json()
    replacement_plan = _valid_plan().model_dump(mode="json")
    replacement_plan["delivery_record"].update(
        {
            "status": "DELIVERED",
            "delivered_quantity": 2,
            "discrepancy_quantity": 0,
            "condition": "GOOD",
            "notes": "Replacement 2 pallets delivered.",
        }
    )
    rep_res = _approve(client,
        f"/api/v1/workflows/{wf2['workflow_id']}/approve",
        headers=headers,
        json={"idempotency_key": str(uuid.uuid4()), "approved_plan": replacement_plan},
    )
    assert rep_res.status_code == 200
    assert len(client.get("/api/v1/records/deliveries", headers=headers).json()) == 2



