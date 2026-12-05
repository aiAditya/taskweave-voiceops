from typing import Any


class DomainError(Exception):
    def __init__(
        self,
        code: str,
        message: str,
        status_code: int = 400,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code
        self.details = details or {}


class SessionNotFoundError(DomainError):
    def __init__(self, session_id: str) -> None:
        super().__init__(
            code="SESSION_NOT_FOUND",
            message=f"Demo session '{session_id}' was not found or has expired.",
            status_code=404,
            details={"session_id": session_id},
        )


class QuotaExceededError(DomainError):
    def __init__(self, limit: int) -> None:
        super().__init__(
            code="SESSION_QUOTA_EXCEEDED",
            message=f"Demo session workflow quota ({limit}) reached. Please reset the demo session.",
            status_code=429,
            details={"max_workflows": limit},
        )


class WorkflowNotFoundError(DomainError):
    def __init__(self, workflow_id: str) -> None:
        super().__init__(
            code="WORKFLOW_NOT_FOUND",
            message=f"Workflow '{workflow_id}' was not found in this demo session.",
            status_code=404,
            details={"workflow_id": workflow_id},
        )


class InvalidStateTransitionError(DomainError):
    def __init__(self, workflow_id: str, current_status: str, target_status: str) -> None:
        super().__init__(
            code="INVALID_STATE_TRANSITION",
            message=f"Workflow '{workflow_id}' cannot transition from {current_status} to {target_status}.",
            status_code=409,
            details={"current_status": current_status, "target_status": target_status},
        )


class PlanValidationError(DomainError):
    def __init__(self, message: str, details: dict[str, Any] | None = None) -> None:
        super().__init__(
            code="PLAN_VALIDATION_FAILED",
            message=message,
            status_code=422,
            details=details or {},
        )


class InvalidAudioError(DomainError):
    def __init__(self, message: str, status_code: int = 400) -> None:
        code = "PAYLOAD_TOO_LARGE" if status_code == 413 else "INVALID_AUDIO"
        super().__init__(code=code, message=message, status_code=status_code)


class AgentUpstreamError(DomainError):
    def __init__(self, message: str) -> None:
        super().__init__(
            code="AGENT_UPSTREAM_ERROR",
            message=message,
            status_code=502,
        )


class DuplicateDeliveryError(DomainError):
    def __init__(self, message: str, details: dict[str, Any] | None = None) -> None:
        super().__init__(
            code="DUPLICATE_DELIVERY",
            message=message,
            status_code=409,
            details=details or {},
        )


class StalePlanError(DomainError):
    def __init__(self, message: str, details: dict[str, Any] | None = None) -> None:
        super().__init__(
            code="STALE_PLAN",
            message=message,
            status_code=409,
            details=details or {},
        )
