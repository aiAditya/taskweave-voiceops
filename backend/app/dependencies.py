import secrets
import threading
import time
from collections import defaultdict, deque
from functools import lru_cache

from fastapi import Header, Request

from app.config import settings
from app.domain.exceptions import DomainError, SessionNotFoundError
from app.modules.agent.planner import AdkPlanningAgent
from app.modules.demo_session.service import DemoSessionService
from app.modules.execution.service import ExecutionService
from app.modules.workflow.service import WorkflowService
from app.repositories.firestore_repo import (
    FirestoreSessionRepository,
    InMemorySessionRepository,
    SessionRepository,
)


class SlidingWindowRateLimiter:
    """Lightweight per-IP rate limiter to protect public Cloud Run demo budgets."""

    def __init__(self, max_requests: int, window_seconds: int = 60) -> None:
        self._max_requests = max_requests
        self._window_seconds = window_seconds
        self._hits: dict[str, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def check(self, key: str) -> None:
        now = time.monotonic()
        cutoff = now - self._window_seconds
        with self._lock:
            q = self._hits[key]
            while q and q[0] < cutoff:
                q.popleft()
            if len(q) >= self._max_requests:
                raise DomainError(
                    code="RATE_LIMIT_EXCEEDED",
                    message="Too many requests from this IP. Please wait a minute and try again.",
                    status_code=429,
                )
            q.append(now)

    def reset(self) -> None:
        with self._lock:
            self._hits.clear()


_session_limiter = SlidingWindowRateLimiter(settings.rate_limit_sessions_per_minute)
_plan_limiter = SlidingWindowRateLimiter(settings.rate_limit_plans_per_minute)
_validation_limiter = SlidingWindowRateLimiter(settings.rate_limit_validations_per_minute)


def _client_ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def rate_limit_session_creation(request: Request) -> None:
    _session_limiter.check(_client_ip(request))


def rate_limit_planning(request: Request) -> None:
    _plan_limiter.check(_client_ip(request))


def rate_limit_plan_validation(request: Request) -> None:
    _validation_limiter.check(_client_ip(request))


@lru_cache(maxsize=1)
def get_repository() -> SessionRepository:
    if settings.storage_backend == "memory":
        return InMemorySessionRepository()
    return FirestoreSessionRepository(
        project=settings.google_cloud_project or None,
        database=settings.firestore_database,
    )


@lru_cache(maxsize=1)
def get_demo_session_service() -> DemoSessionService:
    return DemoSessionService(get_repository())


@lru_cache(maxsize=1)
def get_planning_agent() -> AdkPlanningAgent:
    return AdkPlanningAgent(get_repository())


@lru_cache(maxsize=1)
def get_workflow_service() -> WorkflowService:
    return WorkflowService(get_repository(), get_planning_agent())


@lru_cache(maxsize=1)
def get_execution_service() -> ExecutionService:
    return ExecutionService(get_repository())


def require_session_id(
    x_demo_session_id: str | None = Header(default=None, alias="X-Demo-Session-Id"),
) -> str:
    if not x_demo_session_id or not x_demo_session_id.strip():
        raise SessionNotFoundError("missing")
    return x_demo_session_id.strip()



def slack_operator_secret() -> bytes:
    if not settings.slack_live_enabled:
        raise DomainError("SLACK_DISABLED", "Live Slack dispatch is unavailable.", 404)
    secret = settings.slack_operator_token
    expected = secret.get_secret_value() if secret else ""
    if len(expected) < 32:
        raise DomainError("SLACK_DISABLED", "Live Slack dispatch is unavailable.", 404)
    return expected.encode()


def require_slack_operator(
    token: str | None = Header(default=None, alias="X-Slack-Operator-Token"),
) -> None:
    expected = slack_operator_secret()
    if not token or not secrets.compare_digest(token.encode(), expected):
        raise DomainError("SLACK_OPERATOR_REQUIRED", "Slack operator authorization is required.", 403)
