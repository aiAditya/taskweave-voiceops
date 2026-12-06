import hashlib
import json
import re
import uuid
from datetime import datetime, timedelta, timezone
from time import perf_counter

from app.config import settings

from app.domain.exceptions import (
    DomainError,
    DuplicateDeliveryError,
    PlanValidationError,
)
from app.domain.models import (
    AuditLog,
    CreatedRecordsSummary,
    DeliveryRecord,
    ExecutionResult,
    FollowUpTask,
    InputType,
    NotificationChannel,
    NotificationRecord,
    OutboxStatus,
    SlackDispatchResult,
    SlackOutboxJob,
    ProposedActionPlan,
    TaskStatus,
    WorkflowStatus,
)
from app.domain.state_machine import validate_transition
from app.modules.notifications.slack import DeliveryOutcome, SlackWebhookProvider
from app.modules.validation.policy import escalation_recipients
from app.modules.validation.service import check_review_revision, delivered_total, validate_plan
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

        started = perf_counter()
        result = self._repo.commit_execution(session_id, workflow_id, idempotency_key, request_hash, prepare)
        return result.model_copy(update={"approval_ms": round((perf_counter() - started) * 1000)})

    def dispatch_slack(self, session_id: str, workflow_id: str, notification_id: str) -> SlackDispatchResult:
        if not settings.slack_live_enabled:
            raise DomainError("SLACK_DISABLED", "Live Slack dispatch is unavailable.", 404)
        if not re.fullmatch(r"notif_[0-9a-f]{24}", notification_id):
            raise DomainError("SLACK_JOB_NOT_FOUND", "Slack notification was not found.", 404)
        try:
            configured = settings.slack_webhook_url
            provider = SlackWebhookProvider(configured.get_secret_value() if configured else "")
        except ValueError:
            raise DomainError("SLACK_NOT_CONFIGURED", "Slack dispatch is not configured.", 503) from None

        claim_id = uuid.uuid4().hex

        def claim(job: SlackOutboxJob) -> SlackOutboxJob:
            now = datetime.now(timezone.utc)
            if job.status != OutboxStatus.PENDING:
                return job
            if job.claim_id:
                if job.claimed_at and now - job.claimed_at < timedelta(seconds=45):
                    return job
                return job.model_copy(update={
                    "status": OutboxStatus.UNKNOWN, "claim_id": None, "claimed_at": None,
                    "error_code": "DISPATCH_LEASE_EXPIRED",
                })
            if job.next_attempt_at and job.next_attempt_at > now:
                return job
            return job.model_copy(update={
                "attempts": job.attempts + 1, "claim_id": claim_id, "claimed_at": now, "next_attempt_at": None,
            })

        job = self._repo.update_slack_job(session_id, workflow_id, notification_id, claim)
        if job.claim_id == claim_id:
            # No external I/O until the durable claim transaction has committed.
            try:
                outcome = provider.send(job.message)
            except Exception:
                outcome = DeliveryOutcome(OutboxStatus.UNKNOWN, "SLACK_DELIVERY_UNCERTAIN")

            def finish(current: SlackOutboxJob) -> SlackOutboxJob:
                if current.claim_id != claim_id:
                    return current
                status = outcome.status
                retry_at = None
                if status == OutboxStatus.PENDING:
                    if current.attempts >= 3 or outcome.retry_seconds is None:
                        status = OutboxStatus.FAILED
                    else:
                        retry_at = datetime.now(timezone.utc) + timedelta(seconds=outcome.retry_seconds)
                return current.model_copy(update={
                    "status": status, "error_code": outcome.error_code, "next_attempt_at": retry_at,
                    "claim_id": None, "claimed_at": None,
                })

            job = self._repo.update_slack_job(session_id, workflow_id, notification_id, finish)

        return SlackDispatchResult(
            notification_id=job.notification_id, status=job.status, attempts=job.attempts,
            next_attempt_at=job.next_attempt_at, error_code=job.error_code,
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
        check_review_revision(workflow, expected_plan_version, expected_plan_hash)

        plan = edited_plan or workflow.proposed_plan
        if plan is None:
            raise PlanValidationError("Workflow has no proposed plan to execute.")

        if (
            plan.delivery_record is None
            and not plan.follow_up_tasks
            and not plan.notifications
        ):
            raise PlanValidationError("Approved plan contains no actionable records to execute.")

        if workflow.requires_voice_confirmation and not voice_review_confirmed:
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
            require_delivery_evidence=workflow.requires_delivery_evidence,
            described_delivery=workflow.described_delivery,
            operator_reports=workflow.operator_reports,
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

        member_names = {member.member_id: member.name for member in snapshot.team_members}
        delivery_order = next(
            (order for order in snapshot.orders if delivery_entity and order.order_id == delivery_entity.order_id),
            None,
        )
        customer = next(
            (c for c in snapshot.customers if delivery_entity and c.customer_id == delivery_entity.customer_id),
            None,
        )
        eligible = {member.member_id for member in escalation_recipients(customer, snapshot.team_members)}
        manager_names = ", ".join(dict.fromkeys(
            member_names[draft.recipient_id] for draft in normalized_plan.notifications
            if draft.recipient_id in eligible
        )) or "None assigned"
        follow_ups = "; ".join(task.title for task in task_entities)[:400] or "None"
        priority_rank = {"LOW": 0, "MEDIUM": 1, "HIGH": 2, "URGENT": 3}
        priority = max((task.priority.value for task in task_entities), key=priority_rank.__getitem__, default="None")
        notif_entities: list[NotificationRecord] = []
        slack_jobs: list[SlackOutboxJob] = []
        live_enabled = settings.slack_live_enabled
        for index, draft in enumerate(normalized_plan.notifications):
            live = live_enabled and draft.channel == NotificationChannel.SLACK_SIMULATED
            notification_id = "notif_" + hashlib.sha256(f"{workflow_id}:{index}".encode()).hexdigest()[:24]
            notif_entities.append(NotificationRecord(
                notification_id=notification_id,
                workflow_id=workflow_id,
                recipient_id=draft.recipient_id,
                channel="SLACK" if live else draft.channel,
                severity=draft.severity,
                subject=draft.subject,
                message=draft.message,
                status=OutboxStatus.PENDING.value if live else "SENT_SIMULATED",
                dispatch_attempts=0 if live else None,
                created_at=now,
            ))
            if live:
                unit = delivery_order.unit if delivery_order else ""
                delivery_details = (
                    f"Order: {delivery_entity.order_code}\nCustomer: {delivery_entity.customer_name}\n"
                    f"Delivered: {delivery_entity.delivered_quantity} {unit}\n"
                    f"Shortage: {delivery_entity.discrepancy_quantity} {unit}\n"
                    f"Condition: {delivery_entity.condition.value}"
                    if delivery_entity else "Delivery details: Not part of this workflow"
                )
                slack_jobs.append(SlackOutboxJob(
                    notification_id=notification_id,
                    workflow_id=workflow_id,
                    message=(
                        f"TaskWeave VoiceOps | SYNTHETIC DEMO DATA\n"
                        f"Workflow: {workflow_id}\nNotification: {notification_id}\n"
                        f"{delivery_details}\nPriority: {priority} / severity {draft.severity.value}\n"
                        f"Assigned manager: {manager_names}\nRecipient: {member_names[draft.recipient_id]}\n"
                        f"Required action: {draft.subject}\n{draft.message}\nApproved follow-ups: {follow_ups}"
                    ),
                ))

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
            order = current_order.model_copy(update={
                "status": delivery_entity.status.value,
                "delivered_total": delivered_total(current_order, snapshot.deliveries)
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
            slack_jobs=slack_jobs,
        )
