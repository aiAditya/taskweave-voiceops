import uuid
from datetime import datetime, timedelta, timezone

from app.config import settings
from app.domain.models import DemoSession
from app.modules.demo_session.seed_data import (
    get_seed_customers,
    get_seed_orders,
    get_seed_team_members,
)
from app.repositories.firestore_repo import SessionRepository


class DemoSessionService:
    def __init__(self, repo: SessionRepository) -> None:
        self._repo = repo

    def create_session(self) -> DemoSession:
        now = datetime.now(timezone.utc)
        session = DemoSession(
            session_id=str(uuid.uuid4()),
            created_at=now,
            expires_at=now + timedelta(hours=settings.session_ttl_hours),
            max_workflows=settings.max_workflows_per_session,
            workflows_used=0,
        )
        return self._repo.create_session(
            session=session,
            customers=get_seed_customers(),
            orders=get_seed_orders(),
            team_members=get_seed_team_members(),
        )

    def get_session(self, session_id: str) -> DemoSession:
        return self._repo.get_session(session_id)

    def reset_session(self, session_id: str) -> DemoSession:
        return self._repo.reset_session(
            session_id=session_id,
            customers=get_seed_customers(),
            orders=get_seed_orders(),
            team_members=get_seed_team_members(),
        )
