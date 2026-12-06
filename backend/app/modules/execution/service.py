import hashlib
import json
import uuid
from datetime import datetime, timedelta, timezone

from app.domain.exceptions import (
    DomainError,
    DuplicateDeliveryError,
    PlanValidationError,
    StalePlanError,
)
from app.domain.models import (
    AuditLog,
    CreatedRecordsSummary,
    DeliveryRecord,
    ExecutionResult,
    FollowUpTask,
    InputType,
    NotificationRecord,
    ProposedActionPlan,
    TaskStatus,
    WorkflowStatus,
)
from app.domain.state_machine import validate_transition
from app.modules.validation.service import validate_plan
from app.repositories.firestore_repo import ExecutionSnapshot, ExecutionWrite, SessionRepository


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
        expected_plan_version: int | None = None,
        expected_plan_hash: str | None = None,
        voice_review_confirmed: bool = False,
    ) -> ExecutionResult:
        if not idempotency_key or len(idempotency_key.strip()) < 8:
            raise PlanValidationError("A valid idempotency_key (min 8 chars) is required.")

        request = {
            "plan": edited_plan.model_dump(mode="json") if edited_plan is not None else None,
            "version": expected_plan_version,
            "hash": expected_plan_hash,
            "voice_review_confirmed": voice_review_confirmed,
        }
        request_hash = hashlib.sha256(json.dumps(request, sort_keys=True).encode()).hexdigest()
        now = datetime.now(timezone.utc)

        def prepare(snapshot: ExecutionSnapshot) -> ExecutionWrite:
            return self._prepare_execution(
                snapshot, edited_plan, expected_plan_version, expected_plan_hash,
                voice_review_confirmed, now,
            )

        return self._repo.commit_execution(
            session_id, workflow_id, idempotency_key, request_hash, prepare
        )

    def _prepare_execution(
        self,
        snapshot: ExecutionSnapshot,
        edited_plan: ProposedActionPlan | None,
        expected_plan_version: int | None,
        expected_plan_hash: str | None,
        voice_review_confirmed: bool,
        now: datetime,
    ) -> ExecutionWrite:
        workflow = snapshot.workflow
        workflow_id = workflow.workflow_id
        validate_transition(workflow_id, workflow.status, WorkflowStatus.APPROVED)

        if expected_plan_version is None or not expected_plan_hash or not workflow.plan_hash:
            raise StalePlanError("Approval requires the reviewed plan version and hash.")

        if expected_plan_version != workflow.plan_version:
            raise StalePlanError(
                f"Plan version mismatch: expected {expected_plan_version}, current is {workflow.plan_version}.",
                details={
                    "expected_plan_version": expected_plan_version,
                    "current_plan_version": workflow.plan_version,
                },
            )
        if expected_plan_hash != workflow.plan_hash:
            raise StalePlanError(
                "Plan hash mismatch: workflow plan has changed since it was loaded.",
                details={"expected_plan_hash": expected_plan_hash},
            )

        plan = edited_plan or workflow.proposed_plan
        if plan is None:
            raise PlanValidationError("Workflow has no proposed plan to execute.")

        if (
            plan.delivery_record is None
            and not plan.follow_up_tasks
            and not plan.notifications
        ):
            raise PlanValidationError("Approved plan contains no actionable records to execute.")

        if workflow.input_type == InputType.VOICE and not voice_review_confirmed:
            raise PlanValidationError("Confirm the recognized voice order and quantities for this plan revision.")
        if workflow.input_type == InputType.TEXT and workflow.raw_instruction is None:
            raise PlanValidationError("Submit the original instruction as a clarification before approving this legacy plan.")

        normalized_plan, validation_result = validate_plan(
            plan=plan,
            order_authority=workflow.order_authority,
            quantity_authority=workflow.quantity_authority,
            orders=snapshot.orders,
            customers=snapshot.customers,
            team_members=snapshot.team_members,
            existing_deliveries=snapshot.deliveries,
        )

        if not validation_result.valid:
            first_err = validation_result.blocking_errors[0]
            details = {
                "blocking_errors": [e.model_dump(mode="json") for e in validation_result.blocking_errors]
            }
            if first_err.code == "DUPLICATE_DELIVERY":
                raise DuplicateDeliveryError(first_err.message, details=details)
            if first_err.code == "INVALID_REFERENCE":
                raise PlanValidationError(first_err.message, details=details)
            raise DomainError(
                code=first_err.code,
                message=first_err.message,
                status_code=422,
                details=details,
            )

        validate_transition(workflow_id, WorkflowStatus.APPROVED, WorkflowStatus.EXECUTED)
        delivery_entity: DeliveryRecord | None = None
        delivery_id: str | None = None

        if normalized_plan.delivery_record is not None:
            dr = normalized_plan.delivery_record
            assert dr.delivered_quantity is not None
            delivery_id = f"del_{uuid.uuid4().hex[:12]}"
            delivery_entity = DeliveryRecord(
                delivery_id=delivery_id,
                workflow_id=workflow_id,
                order_id=dr.order_id,
                order_code=dr.order_code,
                customer_id=dr.customer_id,
                customer_name=dr.customer_name,
                status=dr.status,
                expected_quantity=dr.expected_quantity,
                delivered_quantity=dr.delivered_quantity,
                discrepancy_quantity=dr.discrepancy_quantity,
                condition=dr.condition,
                notes=dr.notes,
                created_at=now,
            )

        task_entities: list[FollowUpTask] = [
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
            for task_draft in normalized_plan.follow_up_tasks
        ]

        notif_entities: list[NotificationRecord] = [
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
            for notif_draft in normalized_plan.notifications
        ]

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
                "approved_plan": normalized_plan,
                "validation_result": validation_result,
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

        order = None
        if delivery_entity is not None:
            current_order = next(o for o in snapshot.orders if o.order_id == delivery_entity.order_id)
            recorded_total = sum(
                record.delivered_quantity for record in snapshot.deliveries
                if record.order_id == current_order.order_id
            )
            order = current_order.model_copy(update={
                "status": delivery_entity.status.value,
                "delivered_total": max(current_order.delivered_total, recorded_total)
                + delivery_entity.delivered_quantity,
            })

        return ExecutionWrite(
            workflow=updated_workflow,
            order=order,
            delivery=delivery_entity,
            tasks=task_entities,
            notifications=notif_entities,
            audit_log=audit_log,
            result=result,
        )
