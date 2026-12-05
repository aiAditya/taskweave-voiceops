from fastapi import APIRouter, Depends
from pydantic import BaseModel

from app.dependencies import get_repository, require_session_id
from app.domain.models import (
    AuditLog,
    DeliveryRecord,
    FollowUpTask,
    NotificationRecord,
    TaskStatus,
)
from app.repositories.firestore_repo import SessionRepository

router = APIRouter(prefix="/records", tags=["records"])


class UpdateTaskStatusRequest(BaseModel):
    status: TaskStatus


@router.get("/reference")
def get_reference_data(
    session_id: str = Depends(require_session_id),
    repo: SessionRepository = Depends(get_repository),
) -> dict:
    return {
        "customers": repo.list_customers(session_id),
        "orders": repo.list_orders(session_id),
        "team_members": repo.list_team_members(session_id),
    }


@router.get("/deliveries", response_model=list[DeliveryRecord])
def list_deliveries(
    session_id: str = Depends(require_session_id),
    repo: SessionRepository = Depends(get_repository),
) -> list[DeliveryRecord]:
    return repo.list_deliveries(session_id)


@router.get("/tasks", response_model=list[FollowUpTask])
def list_tasks(
    session_id: str = Depends(require_session_id),
    repo: SessionRepository = Depends(get_repository),
) -> list[FollowUpTask]:
    return repo.list_tasks(session_id)


@router.patch("/tasks/{task_id}", response_model=FollowUpTask)
def update_task_status(
    task_id: str,
    payload: UpdateTaskStatusRequest,
    session_id: str = Depends(require_session_id),
    repo: SessionRepository = Depends(get_repository),
) -> FollowUpTask:
    return repo.update_task_status(session_id, task_id, payload.status)


@router.get("/notifications", response_model=list[NotificationRecord])
def list_notifications(
    session_id: str = Depends(require_session_id),
    repo: SessionRepository = Depends(get_repository),
) -> list[NotificationRecord]:
    return repo.list_notifications(session_id)


@router.get("/audit-logs", response_model=list[AuditLog])
def list_audit_logs(
    session_id: str = Depends(require_session_id),
    repo: SessionRepository = Depends(get_repository),
) -> list[AuditLog]:
    return repo.list_audit_logs(session_id)
