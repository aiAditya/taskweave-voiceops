from fastapi import APIRouter, Depends, status

from app.dependencies import (
    get_demo_session_service,
    rate_limit_session_creation,
    require_session_id,
)
from app.domain.models import DemoSession
from app.modules.demo_session.service import DemoSessionService

router = APIRouter(prefix="/demo-sessions", tags=["demo-sessions"])


@router.post(
    "",
    response_model=DemoSession,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(rate_limit_session_creation)],
)
def create_demo_session(
    service: DemoSessionService = Depends(get_demo_session_service),
) -> DemoSession:
    return service.create_session()


@router.get("/current", response_model=DemoSession)
def get_current_demo_session(
    session_id: str = Depends(require_session_id),
    service: DemoSessionService = Depends(get_demo_session_service),
) -> DemoSession:
    return service.get_session(session_id)


@router.post("/reset")
def reset_demo_session(
    session_id: str = Depends(require_session_id),
    service: DemoSessionService = Depends(get_demo_session_service),
) -> dict:
    session = service.reset_session(session_id)
    return {
        "session_id": session.session_id,
        "reset": True,
        "workflows_used": session.workflows_used,
    }
