import uuid
from collections.abc import Awaitable
from datetime import datetime, timezone

from app.domain.exceptions import (
    PlanValidationError,
    SessionNotFoundError,
    StalePlanError,
    WorkflowNotFoundError,
)
from app.domain.models import (
    InputType,
    ProposedActionPlan,
    ToolTraceEntry,
    ValidationResult,
    WorkflowRun,
    WorkflowStatus,
)
from app.domain.order_codes import order_references
from app.domain.state_machine import validate_transition
from app.modules.agent.planner import PlanningAgentProtocol
from app.modules.validation.service import check_review_revision, compute_plan_hash, validate_plan
from app.modules.voice.service import validate_audio_upload
from app.repositories.firestore_repo import SessionRepository


class WorkflowService:
    def __init__(self, repo: SessionRepository, agent: PlanningAgentProtocol) -> None:
        self._repo = repo
        self._agent = agent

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
        source = wf.model_copy(update={"transcript": transcript})
        normalized_plan, validation_result = self._validate_draft(
            session_id, source, plan, allow_policy_additions=True
        )

        clarification_questions = list(normalized_plan.clarification_questions)
        needs_clarification = normalized_plan.clarification_needed
        for err in validation_result.blocking_errors:
            if err.code in {"ORDER_NOT_FOUND", "INVALID_QUANTITY", "AMBIGUOUS_ORDER", "AMBIGUOUS_QUANTITY", "MISSING_DELIVERY_RECORD"}:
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
        return self._finish_planning(session_id, wf, updated)

    def _validate_draft(
        self,
        session_id: str,
        workflow: WorkflowRun,
        plan: ProposedActionPlan,
        *,
        allow_policy_additions: bool = False,
    ) -> tuple[ProposedActionPlan, ValidationResult]:
        return validate_plan(
            plan=plan,
            order_authority=workflow.order_authority,
            quantity_authority=workflow.quantity_authority,
            orders=self._repo.list_orders(session_id),
            customers=self._repo.list_customers(session_id),
            team_members=self._repo.list_team_members(session_id),
            existing_deliveries=self._repo.list_deliveries(session_id),
            allow_policy_additions=allow_policy_additions,
        )

    def validate_review(
        self,
        session_id: str,
        workflow_id: str,
        plan: ProposedActionPlan,
        expected_plan_version: int,
        expected_plan_hash: str,
    ) -> tuple[ProposedActionPlan, ValidationResult]:
        workflow = self._repo.get_workflow(session_id, workflow_id)
        check_review_revision(workflow, expected_plan_version, expected_plan_hash)
        if workflow.input_type == InputType.TEXT and workflow.raw_instruction is None:
            raise PlanValidationError("Restate the original instruction before approving this legacy plan.")
        response = self._validate_draft(session_id, workflow, plan)
        # Detect a concurrent replan or decision while reading reference records.
        current = self._repo.get_workflow(session_id, workflow_id)
        check_review_revision(current, expected_plan_version, expected_plan_hash)
        return response

    def _finish_planning(
        self, session_id: str, original: WorkflowRun, updated: WorkflowRun
    ) -> WorkflowRun:
        def finish(current: WorkflowRun) -> WorkflowRun:
            if current != original:
                raise StalePlanError("The workflow changed during planning.")
            validate_transition(current.workflow_id, current.status, updated.status)
            return updated

        return self._repo.update_workflow(session_id, original.workflow_id, finish)

    async def _complete_planning(
        self,
        session_id: str,
        workflow: WorkflowRun,
        planning: Awaitable[tuple[ProposedActionPlan, list[ToolTraceEntry]]],
        *,
        clarification: bool = False,
    ) -> WorkflowRun:
        try:
            plan, trace = await planning
            transcript = plan.transcript or workflow.raw_instruction or ""
            if clarification and workflow.input_type == InputType.VOICE:
                transcript = workflow.transcript
            return self._finalize_plan(
                session_id=session_id,
                wf=workflow,
                plan=plan,
                trace=workflow.tool_trace + trace,
                transcript=transcript,
                bump_version=clarification,
            )
        except Exception:
            failed = workflow.model_copy(update={
                "status": WorkflowStatus.FAILED,
                "error_message": "Planning or plan validation failed. Submit a new report to retry.",
            })
            try:
                self._finish_planning(session_id, workflow, failed)
            except (StalePlanError, SessionNotFoundError, WorkflowNotFoundError):
                # A concurrent state change or reset already owns the workflow.
                pass
            raise

    def _start_workflow(
        self, session_id: str, input_type: InputType, instruction: str | None = None
    ) -> WorkflowRun:
        workflow = WorkflowRun(
            workflow_id=f"wf_{uuid.uuid4().hex[:12]}",
            status=WorkflowStatus.PLANNING,
            input_type=input_type,
            raw_instruction=instruction,
            transcript=instruction or "",
            created_at=datetime.now(timezone.utc),
        )
        return self._repo.start_planning(session_id, workflow)

    async def submit_voice_workflow(
        self, session_id: str, audio_bytes: bytes, content_type: str | None
    ) -> WorkflowRun:
        validated = validate_audio_upload(audio_bytes, content_type)
        workflow = self._start_workflow(session_id, InputType.VOICE)
        return await self._complete_planning(
            session_id,
            workflow,
            self._agent.plan_from_voice(
                session_id=session_id, audio_bytes=validated.data, mime_type=validated.mime_type
            ),
        )

    async def submit_text_workflow(self, session_id: str, instruction: str) -> WorkflowRun:
        workflow = self._start_workflow(session_id, InputType.TEXT, instruction)
        return await self._complete_planning(
            session_id, workflow, self._agent.plan_from_text(session_id=session_id, instruction=instruction)
        )

    async def clarify_workflow(
        self, session_id: str, workflow_id: str, clarification_text: str
    ) -> WorkflowRun:
        original_codes, _ = order_references(clarification_text)
        corrected_codes, malformed = order_references(clarification_text, clarification=True)
        if original_codes and not corrected_codes and not malformed:
            raise PlanValidationError("Provide the correct order code in the clarification.")

        def start(current: WorkflowRun) -> WorkflowRun:
            validate_transition(workflow_id, current.status, WorkflowStatus.PLANNING)
            raw_instruction = current.raw_instruction
            if current.input_type == InputType.TEXT and raw_instruction is None:
                raw_instruction = clarification_text
            return current.model_copy(update={
                "status": WorkflowStatus.PLANNING,
                "raw_instruction": raw_instruction,
                "clarifications": [*current.clarifications, clarification_text],
            })

        workflow = self._repo.update_workflow(session_id, workflow_id, start, count_invocation=True)
        report = workflow.raw_instruction or workflow.transcript
        clarifications = "\n".join(workflow.clarifications)
        codes = ", ".join(workflow.order_authority[0])
        order_context = f"Authoritative order reference for this revision: {codes}." if codes else ""
        instruction = (
            f"Original report: {report}\nOperator clarifications (latest takes precedence):\n"
            f"{clarifications}\n{order_context}"
        )
        return await self._complete_planning(
            session_id, workflow, self._agent.plan_from_text(session_id=session_id, instruction=instruction),
            clarification=True,
        )

    def reject_workflow(
        self, session_id: str, workflow_id: str, reason: str | None = None
    ) -> WorkflowRun:
        def reject(current: WorkflowRun) -> WorkflowRun:
            validate_transition(workflow_id, current.status, WorkflowStatus.REJECTED)
            return current.model_copy(update={"status": WorkflowStatus.REJECTED, "error_message": reason})

        return self._repo.update_workflow(session_id, workflow_id, reject)

    def get_workflow(self, session_id: str, workflow_id: str) -> WorkflowRun:
        return self._repo.get_workflow(session_id, workflow_id)

    def list_workflows(self, session_id: str) -> list[WorkflowRun]:
        return self._repo.list_workflows(session_id)
