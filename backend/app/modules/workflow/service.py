import uuid
from datetime import datetime, timezone

from app.domain.exceptions import QuotaExceededError
from app.domain.models import (
    InputType,
    ProposedActionPlan,
    ToolTraceEntry,
    WorkflowRun,
    WorkflowStatus,
)
from app.domain.state_machine import validate_transition
from app.modules.agent.planner import PlanningAgentProtocol
from app.modules.validation.service import compute_plan_hash, validate_plan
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

    def _finalize_plan(
        self,
        *,
        session_id: str,
        wf: WorkflowRun,
        plan: ProposedActionPlan,
        trace: list[ToolTraceEntry],
        transcript: str,
        bump_version: bool = False,
    ) -> WorkflowRun:
        normalized_plan, validation_result = validate_plan(
            plan=plan,
            transcript=transcript,
            orders=self._repo.list_orders(session_id),
            customers=self._repo.list_customers(session_id),
            team_members=self._repo.list_team_members(session_id),
            existing_deliveries=self._repo.list_deliveries(session_id),
        )

        clarification_questions = list(normalized_plan.clarification_questions)
        needs_clarification = normalized_plan.clarification_needed
        for err in validation_result.blocking_errors:
            if err.code in {"ORDER_NOT_FOUND", "INVALID_QUANTITY"}:
                needs_clarification = True
                if err.message not in clarification_questions:
                    clarification_questions.append(err.message)

        target_status = (
            WorkflowStatus.NEEDS_CLARIFICATION
            if needs_clarification
            else WorkflowStatus.AWAITING_APPROVAL
        )
        validate_transition(wf.workflow_id, wf.status, target_status)

        next_version = (wf.plan_version + 1) if bump_version else 1
        updated = wf.model_copy(
            update={
                "status": target_status,
                "transcript": transcript,
                "confidence_score": normalized_plan.confidence_score,
                "clarification_needed": needs_clarification,
                "clarification_questions": clarification_questions,
                "validation_warnings": validation_result.warnings,
                "validation_result": validation_result,
                "plan_version": next_version,
                "plan_hash": compute_plan_hash(normalized_plan),
                "proposed_plan": normalized_plan,
                "tool_trace": trace,
            }
        )
        return self._repo.save_workflow(session_id, updated)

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

        return self._finalize_plan(
            session_id=session_id,
            wf=wf,
            plan=plan,
            trace=trace,
            transcript=plan.transcript,
        )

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

        return self._finalize_plan(
            session_id=session_id,
            wf=wf,
            plan=plan,
            trace=trace,
            transcript=plan.transcript or instruction,
        )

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

        return self._finalize_plan(
            session_id=session_id,
            wf=planning_wf,
            plan=plan,
            trace=wf.tool_trace + trace,
            transcript=f"{wf.transcript} | Clarification: {clarification_text}",
            bump_version=True,
        )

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
