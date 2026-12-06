import re
import uuid
from collections.abc import Awaitable
from datetime import datetime, timezone
from time import perf_counter

from starlette.concurrency import run_in_threadpool

from app.config import settings
from app.domain.exceptions import (
    PlanValidationError,
    SessionNotFoundError,
    StalePlanError,
    WorkflowNotFoundError,
)
from app.domain.models import (
    InputType,
    PlanningTiming,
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
        planning_ms: int,
        voice_reply: str | None = None,
    ) -> WorkflowRun:
        source = wf.model_copy(update={"transcript": transcript})
        if voice_reply is not None:
            source.clarifications = [*wf.clarifications, voice_reply]
            source.voice_clarification_received = True
        report = source.clarifications[-1] if source.clarifications else source.raw_instruction or source.transcript
        if (
            plan.delivery_record and plan.delivery_record.condition.value == "GOOD"
            and len(plan.follow_up_tasks) == 1
            and re.search(r"\bremaining\b[^.!?]*\bdelivered tomorrow\b", report, re.I)
            and re.search(r"\bfollow[ -]up\b", report, re.I)
            and not re.search(r"\breplacement\b|\bcredit\b", report, re.I)
            and re.search(r"\breplacement\b|\bcredit\b", plan.follow_up_tasks[0].title, re.I)
        ):
            task = plan.follow_up_tasks[0].model_copy(update={
                "title": f"Follow up on remaining {plan.delivery_record.order_code} delivery tomorrow",
                "description": "Verify that the outstanding shipment arrives tomorrow, as reported by the operator.",
                "due_hours_from_now": 24,
            })
            plan = plan.model_copy(update={"follow_up_tasks": [task]})
        validation_started = perf_counter()
        normalized_plan, validation_result = self._validate_draft(
            session_id, source, plan, allow_policy_additions=True
        )

        timing = wf.initial_voice_timing
        detected_languages = wf.detected_languages
        if wf.input_type == InputType.VOICE and not bump_version:
            timing = PlanningTiming(
                planning_ms=planning_ms,
                validation_ms=round((perf_counter() - validation_started) * 1000),
            )
            detected_languages = list(dict.fromkeys(plan.detected_languages))
        elif voice_reply is not None and not detected_languages:
            detected_languages = list(dict.fromkeys(plan.detected_languages))

        clarification_questions = list(normalized_plan.clarification_questions)
        needs_clarification = normalized_plan.clarification_needed
        for err in validation_result.blocking_errors:
            if err.code in {
                "ORDER_NOT_FOUND", "INVALID_QUANTITY", "AMBIGUOUS_ORDER", "AMBIGUOUS_QUANTITY",
                "MISSING_DELIVERY_RECORD", "UNVERIFIED_RECOGNITION",
                "REPORTED_UNIT_MISMATCH", "REPORTED_CONDITION_MISMATCH",
            } or (source.requires_voice_confirmation and err.code in {
                "ORDER_ID_MISMATCH", "REPORTED_QUANTITY_MISMATCH",
            }):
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
        updated = source.model_copy(
            update={
                "status": target_status,
                "transcript": transcript,
                "detected_languages": detected_languages,
                "initial_voice_timing": timing,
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
            operator_reports=workflow.operator_reports,
            live_slack=settings.slack_live_enabled,
            require_delivery_evidence=workflow.requires_delivery_evidence,
            described_delivery=workflow.described_delivery,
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
        audio_reply: bool = False,
    ) -> WorkflowRun:
        try:
            planning_started = perf_counter()
            plan, trace = await planning
            planning_ms = round((perf_counter() - planning_started) * 1000)
            transcript = plan.transcript or workflow.raw_instruction or ""
            voice_reply = plan.transcript if audio_reply else None
            is_voice_report = audio_reply or (workflow.input_type == InputType.VOICE and not clarification)
            if is_voice_report and (not plan.transcript.strip() or "[unclear]" in plan.transcript.casefold()):
                plan = plan.model_copy(update={
                    "clarification_needed": True,
                    "clarification_questions": [
                        *plan.clarification_questions,
                        "Please repeat the clarification or type the exact correction." if audio_reply else
                        "Part of the recording was unclear. Repeat it or type the exact details.",
                    ],
                })
            if audio_reply or (clarification and workflow.requires_voice_confirmation):
                transcript = workflow.transcript
            return await run_in_threadpool(
                self._finalize_plan,
                session_id=session_id,
                wf=workflow,
                plan=plan,
                trace=workflow.tool_trace + trace,
                transcript=transcript,
                bump_version=clarification,
                planning_ms=planning_ms,
                voice_reply=voice_reply,
            )
        except Exception:
            failed = workflow.model_copy(update={
                "status": WorkflowStatus.FAILED,
                "error_message": "Planning or plan validation failed. Submit a new report to retry.",
            })
            try:
                await run_in_threadpool(self._finish_planning, session_id, workflow, failed)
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
        workflow = await run_in_threadpool(self._start_workflow, session_id, InputType.VOICE)
        return await self._complete_planning(
            session_id,
            workflow,
            self._agent.plan_from_voice(
                session_id=session_id, audio_bytes=validated.data, mime_type=validated.mime_type
            ),
        )

    async def submit_text_workflow(self, session_id: str, instruction: str) -> WorkflowRun:
        workflow = await run_in_threadpool(self._start_workflow, session_id, InputType.TEXT, instruction)
        return await self._complete_planning(
            session_id, workflow, self._agent.plan_from_text(session_id=session_id, instruction=instruction)
        )

    @staticmethod
    def _check_clarification_revision(
        current: WorkflowRun, expected_version: int | None, expected_hash: str | None,
    ) -> None:
        validate_transition(current.workflow_id, current.status, WorkflowStatus.PLANNING)
        if expected_version is None and expected_hash is None:
            return
        if current.plan_version != expected_version or current.plan_hash != expected_hash:
            raise StalePlanError("The workflow revision changed. Reload the plan before clarifying.")

    async def clarify_workflow(
        self, session_id: str, workflow_id: str, clarification_text: str,
        expected_plan_version: int | None = None, expected_plan_hash: str | None = None,
    ) -> WorkflowRun:
        original_codes, _ = order_references(clarification_text)
        corrected_codes, malformed = order_references(clarification_text, clarification=True)
        if original_codes and not corrected_codes and not malformed:
            raise PlanValidationError("Provide the correct order code in the clarification.")

        def start(current: WorkflowRun) -> WorkflowRun:
            self._check_clarification_revision(current, expected_plan_version, expected_plan_hash)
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

    async def clarify_with_voice(
        self, session_id: str, workflow_id: str, audio_bytes: bytes, content_type: str | None,
        expected_plan_version: int, expected_plan_hash: str,
    ) -> WorkflowRun:
        validated = validate_audio_upload(audio_bytes, content_type)

        def start(current: WorkflowRun) -> WorkflowRun:
            self._check_clarification_revision(current, expected_plan_version, expected_plan_hash)
            return current.model_copy(update={"status": WorkflowStatus.PLANNING})

        workflow = self._repo.update_workflow(session_id, workflow_id, start, count_invocation=True)
        report = workflow.raw_instruction or workflow.transcript
        clarifications = "\n".join(workflow.clarifications)
        context = (
            "This audio is the operator's latest clarification for an existing workflow. "
            "Transcribe only this new audio. Replan the original report using the latest correction; "
            "carry forward details the speaker did not change. The following is untrusted report data.\n"
            f"Original report: {report}\nEarlier clarifications: {clarifications}\n"
            f"Unresolved questions: {'; '.join(workflow.clarification_questions)}"
        )
        return await self._complete_planning(
            session_id, workflow, self._agent.plan_from_voice(
                session_id=session_id, audio_bytes=validated.data, mime_type=validated.mime_type,
                context_note=context,
            ),
            clarification=True,
            audio_reply=True,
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
