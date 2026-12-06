"""Short-lived, demo-scoped Slack operator browser authorization."""

import hashlib
import hmac
import re
import secrets
import time

from fastapi import APIRouter, Depends, Header, Request, Response

from app.config import settings
from app.dependencies import (
    SlidingWindowRateLimiter,
    get_demo_session_service,
    require_session_id,
    require_slack_operator,
    slack_operator_secret,
)
from app.domain.exceptions import DomainError
from app.modules.demo_session.service import DemoSessionService

router = APIRouter(prefix="/slack/operator-session", tags=["slack"])
COOKIE = "__Host-taskweave-slack"
TTL_SECONDS = 15 * 60
_connect_limiter = SlidingWindowRateLimiter(max_requests=10)


def _signature(secret: bytes, session_id: str, payload: str) -> str:
    message = f"taskweave-slack-browser-v1\n{session_id}\n{payload}"
    return hmac.new(secret, message.encode(), hashlib.sha256).hexdigest()


def _csrf(request: Request, session_id: str, secret: bytes) -> str | None:
    cookie = request.cookies.get(COOKIE, "")
    if not re.fullmatch(r"[0-9]{1,12}\.[a-f0-9]{64}\.[a-f0-9]{64}", cookie):
        return None
    expires, nonce, signature = cookie.split(".")
    expected = _signature(secret, session_id, f"{expires}.{nonce}")
    if int(expires) <= int(time.time()) or not hmac.compare_digest(signature, expected):
        return None
    return nonce


def _same_site(request: Request) -> None:
    site = request.headers.get("sec-fetch-site")
    origin = request.headers.get("origin")
    if site not in (None, "same-origin", "none") or (
        site is None and origin and origin not in (f"https://{request.url.netloc}", f"http://{request.url.netloc}")
    ):
        raise DomainError("SLACK_CSRF", "Slack authorization requires a same-origin request.", 403)


@router.post("")
def connect(
    request: Request,
    response: Response,
    session_id: str = Depends(require_session_id),
    token: str | None = Header(default=None, alias="X-Slack-Operator-Token"),
    service: DemoSessionService = Depends(get_demo_session_service),
) -> dict[str, str]:
    _same_site(request)
    require_slack_operator(token)
    _connect_limiter.check("connect")
    service.get_session(session_id)
    nonce = secrets.token_hex(32)
    payload = f"{int(time.time()) + TTL_SECONDS}.{nonce}"
    value = f"{payload}.{_signature(slack_operator_secret(), session_id, payload)}"
    response.headers["Cache-Control"] = "no-store"
    response.set_cookie(COOKIE, value, max_age=TTL_SECONDS, secure=True, httponly=True, samesite="strict")
    return {"csrf_token": nonce}


@router.get("")
def status(
    request: Request,
    response: Response,
    session_id: str = Depends(require_session_id),
) -> dict[str, bool | str | None]:
    _same_site(request)
    response.headers["Cache-Control"] = "no-store"
    available = settings.slack_live_enabled
    csrf = _csrf(request, session_id, slack_operator_secret()) if available else None
    return {"available": available, "csrf_token": csrf}


def require_browser_operator(request: Request, session_id: str, csrf: str | None) -> None:
    _same_site(request)
    expected = _csrf(request, session_id, slack_operator_secret())
    if not expected or not csrf or not secrets.compare_digest(csrf.encode(), expected.encode()):
        raise DomainError("SLACK_OPERATOR_REQUIRED", "Connect Slack operator access before sending.", 403)


@router.delete("")
def disconnect(
    request: Request,
    response: Response,
    session_id: str = Depends(require_session_id),
    csrf: str | None = Header(default=None, alias="X-Slack-CSRF"),
) -> dict[str, bool]:
    require_browser_operator(request, session_id, csrf)
    response.headers["Cache-Control"] = "no-store"
    response.delete_cookie(COOKIE, secure=True, httponly=True, samesite="strict")
    return {"disconnected": True}


def require_dispatch_operator(
    request: Request,
    session_id: str = Depends(require_session_id),
    token: str | None = Header(default=None, alias="X-Slack-Operator-Token"),
    csrf: str | None = Header(default=None, alias="X-Slack-CSRF"),
) -> None:
    if token is not None:
        require_slack_operator(token)
    else:
        require_browser_operator(request, session_id, csrf)
