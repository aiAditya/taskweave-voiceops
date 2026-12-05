import uuid
from datetime import datetime, timedelta, timezone

from app.domain.exceptions import DuplicateDeliveryError, PlanValidationError
from app.domain.models import (
    AuditLog,
    CreatedRecordsSummary,
    DeliveryRecord,
    ExecutionResult,
    FollowUpTask,
    NotificationRecord,
    ProposedActionPlan,
    TaskStatus,
    WorkflowStatus,
)
from app.domain.state_machine import validate_transition
from app.modules.execution.duplicate_guard import check_delivery_duplicate
from app.repositories.firestore_repo import SessionRepository


class ExecutionService:
    """
    Deterministic backend execution engine.
    All business writes MUST pass through this service after explicit human approval.
    """

    def __init__(self, repo: SessionRepository) -> None:
        self._repo = repo

    def execute_approved_plan(
        self,
        session_id: str,
        workflow_id: str,
        idempotency_key: str,
        edited_plan: ProposedActionPlan | None = None,
    ) -> ExecutionResult:
        if not idempotency_key or len(idempotency_key.strip()) < 8:
            raise PlanValidationError("A valid idempotency_key (min 8 chars) is required.")

        # 1. Idempotency replay check
        existing = self._repo.get_idempotency_result(session_id, idempotency_key)
        if existing is not None:
            return existing.model_copy(update={"idempotent_replay": True})

        # 2. Load workflow & enforce state machine
        workflow = self._repo.get_workflow(session_id, workflow_id)
        validate_transition(workflow_id, workflow.status, WorkflowStatus.APPROVED)

        plan = edited_plan or workflow.proposed_plan
        if plan is None:
            raise PlanValidationError("Workflow has no proposed plan to execute.")

        # 3. Deterministic referential integrity validation against session data
        orders_by_id = {o.order_id: o for o in self._repo.list_orders(session_id)}
        customers_by_id = {c.customer_id: c for c in self._repo.list_customers(session_id)}
        members_by_id = {m.member_id: m for m in self._repo.list_team_members(session_id)}

        if plan.delivery_record is not None:
            dr = plan.delivery_record
            if dr.order_id not in orders_by_id:
                raise PlanValidationError(
                    f"Order '{dr.order_id}' does not exist in this demo session.",
                    details={"order_id": dr.order_id},
                )
            if dr.customer_id not in customers_by_id:
                raise PlanValidationError(
                    f"Customer '{dr.customer_id}' does not exist in this demo session.",
                    details={"customer_id": dr.customer_id},
                )
            existing_deliveries = self._repo.list_deliveries(session_id)
            dup_reason = check_delivery_duplicate(
                order=orders_by_id[dr.order_id],
                delivered_quantity=dr.delivered_quantity,
                condition=dr.condition,
                existing_deliveries=existing_deliveries,
            )
            if dup_reason:
                raise DuplicateDeliveryError(
                    dup_reason,
                    details={"order_id": dr.order_id, "order_code": dr.order_code},
                )

        for idx, task in enumerate(plan.follow_up_tasks):
            if task.assignee_id not in members_by_id:
                raise PlanValidationError(
                    f"Task #{idx + 1} assignee '{task.assignee_id}' does not exist in this demo session.",
                    details={"assignee_id": task.assignee_id},
                )

        for idx, notif in enumerate(plan.notifications):
            if notif.recipient_id not in members_by_id:
                raise PlanValidationError(
                    f"Notification #{idx + 1} recipient '{notif.recipient_id}' does not exist in this demo session.",
                    details={"recipient_id": notif.recipient_id},
                )

        if (
            plan.delivery_record is None
            and not plan.follow_up_tasks
            and not plan.notifications
        ):
            raise PlanValidationError("Approved plan contains no actionable records to execute.")

        # 4. Construct deterministic persisted entities
        now = datetime.now(timezone.utc)
        delivery_entity: DeliveryRecord | None = None
        delivery_id: str | None = None

        if plan.delivery_record is not None:
            dr = plan.delivery_record
            order = orders_by_id[dr.order_id]
            customer = customers_by_id[dr.customer_id]
            delivery_id = f"del_{uuid.uuid4().hex[:12]}"
            discrepancy = max(0, order.expected_quantity - dr.delivered_quantity)
            delivery_entity = DeliveryRecord(
                delivery_id=delivery_id,
                workflow_id=workflow_id,
                order_id=order.order_id,
                order_code=order.order_code,
                customer_id=customer.customer_id,
                customer_name=customer.name,
                status=dr.status,
                expected_quantity=order.expected_quantity,
                delivered_quantity=dr.delivered_quantity,
                discrepancy_quantity=discrepancy,
                condition=dr.condition,
                notes=dr.notes,
                created_at=now,
            )

        task_entities: list[FollowUpTask] = []
        for task_draft in plan.follow_up_tasks:
            task_entities.append(
                FollowUpTask(
                    task_id=f"task_{uuid.uuid4().hex[:12]}",
                    workflow_id=workflow_id,
                    delivery_id=delivery_id,
                    title=task_draft.title,
                    description=task_draft.description,
                    assignee_id=task_draft.assignee_id,
                    priority=task_draft.priority,
                    status=TaskStatus.OPEN,
                    due_at=now + timedelta(hours=task_draft.due_hours_from_now),
                    created_at=now,
                )
            )

        notif_entities: list[NotificationRecord] = []
        for notif_draft in plan.notifications:
            notif_entities.append(
                NotificationRecord(
                    notification_id=f"notif_{uuid.uuid4().hex[:12]}",
                    workflow_id=workflow_id,
                    recipient_id=notif_draft.recipient_id,
                    channel=notif_draft.channel,
                    severity=notif_draft.severity,
                    subject=notif_draft.subject,
                    message=notif_draft.message,
                    status="SENT_SIMULATED",
                    created_at=now,
                )
            )

        summary = CreatedRecordsSummary(
            delivery_id=delivery_id,
            task_ids=[t.task_id for t in task_entities],
            notification_ids=[n.notification_id for n in notif_entities],
            audit_log_id=f"aud_{uuid.uuid4().hex[:12]}",
        )

        audit_log = AuditLog(
            audit_id=summary.audit_log_id,
            workflow_id=workflow_id,
            actor="demo_operator",
            action="PLAN_EXECUTED",
            created_entity_ids=summary.model_dump(mode="json"),
            created_at=now,
        )

        updated_workflow = workflow.model_copy(
            update={
                "status": WorkflowStatus.EXECUTED,
                "approved_plan": plan,
                "executed_at": now,
            }
        )

        result = ExecutionResult(
            workflow_id=workflow_id,
            status=WorkflowStatus.EXECUTED,
            idempotent_replay=False,
            created_records=summary,
            executed_at=now,
        )

        # 5. Atomic commit
        self._repo.commit_execution(
            session_id=session_id,
            workflow=updated_workflow,
            delivery=delivery_entity,
            tasks=task_entities,
            notifications=notif_entities,
            audit_log=audit_log,
            idempotency_key=idempotency_key,
            result=result,
        )
        return result
