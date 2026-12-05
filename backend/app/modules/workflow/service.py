import uuid
from datetime import datetime, timezone

from app.domain.exceptions import QuotaExceededError
from app.domain.models import InputType, ProposedActionPlan, WorkflowRun, WorkflowStatus
from app.domain.state_machine import validate_transition
from app.modules.agent.planner import PlanningAgentProtocol
from app.modules.execution.duplicate_guard import check_delivery_duplicate
from app.modules.voice.service import validate_audio_upload
from app.repositories.firestore_repo import SessionRepository


class WorkflowService:
    def __init__(self, repo: SessionRepository, agent: PlanningAgentProtocol) -> None:
        self._repo = repo
        self._agent = agent

    def _check_quota(self, session_id: str) -> None:
        session = self._repo.get_session(session_id)
        if session.workflows_used >= session.max_workflows:
            raise QuotaExceededError(session.max_workflows)

    def _enrich_duplicate_warnings(
        self, session_id: str, plan: ProposedActionPlan
    ) -> list[str]:
        warnings = list(plan.validation_warnings)
        if plan.delivery_record is None:
            return warnings
        orders = {o.order_id: o for o in self._repo.list_orders(session_id)}
        order = orders.get(plan.delivery_record.order_id)
        if not order:
            return warnings
        deliveries = self._repo.list_deliveries(session_id)
        dup_reason = check_delivery_duplicate(
            order=order,
            delivered_quantity=plan.delivery_record.delivered_quantity,
            condition=plan.delivery_record.condition,
            existing_deliveries=deliveries,
        )
        if dup_reason and not any(dup_reason in w for w in warnings):
            warnings.insert(0, f"POSSIBLE DUPLICATE: {dup_reason}")
        return warnings

    async def submit_voice_workflow(
        self,
        session_id: str,
        audio_bytes: bytes,
        content_type: str | None,
    ) -> WorkflowRun:
        self._check_quota(session_id)
        validated = validate_audio_upload(audio_bytes, content_type)

        now = datetime.now(timezone.utc)
        wf = WorkflowRun(
            workflow_id=f"wf_{uuid.uuid4().hex[:12]}",
            status=WorkflowStatus.PLANNING,
            input_type=InputType.VOICE,
            created_at=now,
        )
        self._repo.save_workflow(session_id, wf)
        self._repo.increment_workflow_count(session_id)

        try:
            plan, trace = await self._agent.plan_from_voice(
                session_id=session_id,
                audio_bytes=validated.data,
                mime_type=validated.mime_type,
            )
        except Exception as exc:
            failed = wf.model_copy(
                update={
                    "status": WorkflowStatus.FAILED,
                    "error_message": str(exc),
                }
            )
            self._repo.save_workflow(session_id, failed)
            raise

        target_status = (
            WorkflowStatus.NEEDS_CLARIFICATION
            if plan.clarification_needed
            else WorkflowStatus.AWAITING_APPROVAL
        )
        validate_transition(wf.workflow_id, wf.status, target_status)

        updated = wf.model_copy(
            update={
                "status": target_status,
                "transcript": plan.transcript,
                "confidence_score": plan.confidence_score,
                "clarification_needed": plan.clarification_needed,
                "clarification_questions": plan.clarification_questions,
                "validation_warnings": self._enrich_duplicate_warnings(session_id, plan),
                "proposed_plan": plan,
                "tool_trace": trace,
            }
        )
        return self._repo.save_workflow(session_id, updated)

    async def submit_text_workflow(
        self,
        session_id: str,
        instruction: str,
    ) -> WorkflowRun:
        self._check_quota(session_id)
        now = datetime.now(timezone.utc)
        wf = WorkflowRun(
            workflow_id=f"wf_{uuid.uuid4().hex[:12]}",
            status=WorkflowStatus.PLANNING,
            input_type=InputType.TEXT,
            transcript=instruction,
            created_at=now,
        )
        self._repo.save_workflow(session_id, wf)
        self._repo.increment_workflow_count(session_id)

        try:
            plan, trace = await self._agent.plan_from_text(
                session_id=session_id,
                instruction=instruction,
            )
        except Exception as exc:
            failed = wf.model_copy(
                update={
                    "status": WorkflowStatus.FAILED,
                    "error_message": str(exc),
                }
            )
            self._repo.save_workflow(session_id, failed)
            raise

        target_status = (
            WorkflowStatus.NEEDS_CLARIFICATION
            if plan.clarification_needed
            else WorkflowStatus.AWAITING_APPROVAL
        )
        validate_transition(wf.workflow_id, wf.status, target_status)

        updated = wf.model_copy(
            update={
                "status": target_status,
                "transcript": plan.transcript or instruction,
                "confidence_score": plan.confidence_score,
                "clarification_needed": plan.clarification_needed,
                "clarification_questions": plan.clarification_questions,
                "validation_warnings": self._enrich_duplicate_warnings(session_id, plan),
                "proposed_plan": plan,
                "tool_trace": trace,
            }
        )
        return self._repo.save_workflow(session_id, updated)

    async def clarify_workflow(
        self,
        session_id: str,
        workflow_id: str,
        clarification_text: str,
    ) -> WorkflowRun:
        wf = self._repo.get_workflow(session_id, workflow_id)
        validate_transition(workflow_id, wf.status, WorkflowStatus.PLANNING)

        combined_instruction = (
            f"Original report: {wf.transcript}\n"
            f"Operator clarification: {clarification_text}"
        )
        planning_wf = wf.model_copy(update={"status": WorkflowStatus.PLANNING})
        self._repo.save_workflow(session_id, planning_wf)

        try:
            plan, trace = await self._agent.plan_from_text(
                session_id=session_id,
                instruction=combined_instruction,
            )
        except Exception as exc:
            failed = planning_wf.model_copy(
                update={"status": WorkflowStatus.FAILED, "error_message": str(exc)}
            )
            self._repo.save_workflow(session_id, failed)
            raise

        target_status = (
            WorkflowStatus.NEEDS_CLARIFICATION
            if plan.clarification_needed
            else WorkflowStatus.AWAITING_APPROVAL
        )
        updated = planning_wf.model_copy(
            update={
                "status": target_status,
                "transcript": f"{wf.transcript} | Clarification: {clarification_text}",
                "confidence_score": plan.confidence_score,
                "clarification_needed": plan.clarification_needed,
                "clarification_questions": plan.clarification_questions,
                "validation_warnings": self._enrich_duplicate_warnings(session_id, plan),
                "proposed_plan": plan,
                "tool_trace": wf.tool_trace + trace,
            }
        )
        return self._repo.save_workflow(session_id, updated)

    def reject_workflow(
        self,
        session_id: str,
        workflow_id: str,
        reason: str | None = None,
    ) -> WorkflowRun:
        wf = self._repo.get_workflow(session_id, workflow_id)
        validate_transition(workflow_id, wf.status, WorkflowStatus.REJECTED)
        updated = wf.model_copy(
            update={
                "status": WorkflowStatus.REJECTED,
                "error_message": reason,
            }
        )
        return self._repo.save_workflow(session_id, updated)

    def get_workflow(self, session_id: str, workflow_id: str) -> WorkflowRun:
        return self._repo.get_workflow(session_id, workflow_id)

    def list_workflows(self, session_id: str) -> list[WorkflowRun]:
        return self._repo.list_workflows(session_id)
