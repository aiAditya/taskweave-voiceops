from fastapi import APIRouter, Depends

from app.config import settings
from app.dependencies import get_repository, require_session_id
from app.domain.models import (
    AuditLog,
    DeliveryRecord,
    FollowUpTask,
    NotificationRecord,
)
from app.repositories.firestore_repo import SessionRepository

router = APIRouter(prefix="/records", tags=["records"])


@router.get("/reference")
def get_reference_data(
    session_id: str = Depends(require_session_id),
    repo: SessionRepository = Depends(get_repository),
) -> dict:
    return {
        "customers": repo.list_customers(session_id),
        "orders": repo.list_orders(session_id),
        "team_members": repo.list_team_members(session_id),
        "slack_live_enabled": settings.slack_live_enabled,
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
