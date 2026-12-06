from fastapi import APIRouter, Depends, File, Form, UploadFile
from pydantic import BaseModel, Field

from app.api.v1.slack_operator import require_dispatch_operator
from app.config import settings
from app.dependencies import (
    get_execution_service,
    get_workflow_service,
    rate_limit_plan_validation,
    rate_limit_planning,
    require_session_id,
)
from app.domain.models import ExecutionResult, ProposedActionPlan, SlackDispatchResult, ValidationResult, WorkflowRun
from app.modules.execution.service import ExecutionService
from app.modules.workflow.service import WorkflowService

router = APIRouter(prefix="/workflows", tags=["workflows"])


class TextWorkflowRequest(BaseModel):
    instruction: str = Field(min_length=3, max_length=2000)


class ClarifyWorkflowRequest(BaseModel):
    clarification_text: str = Field(min_length=1, max_length=2000)
    expected_plan_version: int | None = Field(default=None, ge=1)
    expected_plan_hash: str | None = Field(default=None, min_length=1, max_length=64)


class ReviewedRevision(BaseModel):
    expected_plan_version: int = Field(ge=1)
    expected_plan_hash: str = Field(min_length=1, max_length=64)


class ValidateWorkflowRequest(ReviewedRevision):
    draft_plan: ProposedActionPlan


class ValidateWorkflowResponse(BaseModel):
    normalized_plan: ProposedActionPlan
    validation_result: ValidationResult


class ApproveWorkflowRequest(ReviewedRevision):
    idempotency_key: str = Field(min_length=8, max_length=128)
    approved_plan: ProposedActionPlan | None = None
    voice_review_confirmed: bool = False


class RejectWorkflowRequest(BaseModel):
    reason: str | None = Field(default=None, max_length=500)


@router.post(
    "/voice",
    response_model=WorkflowRun,
    dependencies=[Depends(rate_limit_planning)],
)
async def create_voice_workflow(
    audio: UploadFile = File(...),
    session_id: str = Depends(require_session_id),
    service: WorkflowService = Depends(get_workflow_service),
) -> WorkflowRun:
    audio_bytes = await audio.read(settings.max_audio_bytes + 1)
    return await service.submit_voice_workflow(
        session_id=session_id,
        audio_bytes=audio_bytes,
        content_type=audio.content_type,
    )


@router.post(
    "/text",
    response_model=WorkflowRun,
    dependencies=[Depends(rate_limit_planning)],
)
async def create_text_workflow(
    payload: TextWorkflowRequest,
    session_id: str = Depends(require_session_id),
    service: WorkflowService = Depends(get_workflow_service),
) -> WorkflowRun:
    return await service.submit_text_workflow(
        session_id=session_id,
        instruction=payload.instruction,
    )


@router.post(
    "/{workflow_id}/clarify",
    response_model=WorkflowRun,
    dependencies=[Depends(rate_limit_planning)],
)
async def clarify_workflow(
    workflow_id: str,
    payload: ClarifyWorkflowRequest,
    session_id: str = Depends(require_session_id),
    service: WorkflowService = Depends(get_workflow_service),
) -> WorkflowRun:
    return await service.clarify_workflow(
        session_id=session_id,
        workflow_id=workflow_id,
        clarification_text=payload.clarification_text,
        expected_plan_version=payload.expected_plan_version,
        expected_plan_hash=payload.expected_plan_hash,
    )


@router.post(
    "/{workflow_id}/clarify/voice",
    response_model=WorkflowRun,
    dependencies=[Depends(rate_limit_planning)],
)
async def clarify_workflow_with_voice(
    workflow_id: str,
    audio: UploadFile = File(...),
    expected_plan_version: int = Form(ge=1),
    expected_plan_hash: str = Form(min_length=1, max_length=64),
    session_id: str = Depends(require_session_id),
    service: WorkflowService = Depends(get_workflow_service),
) -> WorkflowRun:
    audio_bytes = await audio.read(settings.max_audio_bytes + 1)
    return await service.clarify_with_voice(
        session_id, workflow_id, audio_bytes, audio.content_type, expected_plan_version, expected_plan_hash
    )


@router.post(
    "/{workflow_id}/validate",
    response_model=ValidateWorkflowResponse,
    dependencies=[Depends(rate_limit_plan_validation)],
)
def validate_workflow(
    workflow_id: str,
    payload: ValidateWorkflowRequest,
    session_id: str = Depends(require_session_id),
    service: WorkflowService = Depends(get_workflow_service),
) -> ValidateWorkflowResponse:
    plan, result = service.validate_review(
        session_id, workflow_id, payload.draft_plan, payload.expected_plan_version, payload.expected_plan_hash
    )
    return ValidateWorkflowResponse(normalized_plan=plan, validation_result=result)


@router.post("/{workflow_id}/approve", response_model=ExecutionResult)
def approve_workflow(
    workflow_id: str,
    payload: ApproveWorkflowRequest,
    session_id: str = Depends(require_session_id),
    exec_service: ExecutionService = Depends(get_execution_service),
) -> ExecutionResult:
    return exec_service.execute_approved_plan(
        session_id=session_id,
        workflow_id=workflow_id,
        idempotency_key=payload.idempotency_key,
        edited_plan=payload.approved_plan,
        expected_plan_version=payload.expected_plan_version,
        expected_plan_hash=payload.expected_plan_hash,
        voice_review_confirmed=payload.voice_review_confirmed,
    )


@router.post(
    "/{workflow_id}/notifications/{notification_id}/dispatch",
    response_model=SlackDispatchResult,
    dependencies=[Depends(require_dispatch_operator)],
)
def dispatch_slack_notification(
    workflow_id: str,
    notification_id: str,
    session_id: str = Depends(require_session_id),
    service: ExecutionService = Depends(get_execution_service),
) -> SlackDispatchResult:
    return service.dispatch_slack(session_id, workflow_id, notification_id)


@router.post("/{workflow_id}/reject")
def reject_workflow(
    workflow_id: str,
    payload: RejectWorkflowRequest | None = None,
    session_id: str = Depends(require_session_id),
    service: WorkflowService = Depends(get_workflow_service),
) -> dict:
    wf = service.reject_workflow(
        session_id=session_id,
        workflow_id=workflow_id,
        reason=payload.reason if payload else None,
    )
    return {"workflow_id": wf.workflow_id, "status": wf.status.value}


@router.get("", response_model=list[WorkflowRun])
def list_workflows(
    session_id: str = Depends(require_session_id),
    service: WorkflowService = Depends(get_workflow_service),
) -> list[WorkflowRun]:
    return service.list_workflows(session_id)


@router.get("/{workflow_id}", response_model=WorkflowRun)
def get_workflow(
    workflow_id: str,
    session_id: str = Depends(require_session_id),
    service: WorkflowService = Depends(get_workflow_service),
) -> WorkflowRun:
    return service.get_workflow(session_id, workflow_id)
