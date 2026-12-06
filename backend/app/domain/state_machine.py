from app.domain.exceptions import InvalidStateTransitionError
from app.domain.models import WorkflowStatus

ALLOWED_TRANSITIONS: dict[WorkflowStatus, set[WorkflowStatus]] = {
    WorkflowStatus.PLANNING: {
        WorkflowStatus.AWAITING_APPROVAL,
        WorkflowStatus.NEEDS_CLARIFICATION,
        WorkflowStatus.FAILED,
    },
    WorkflowStatus.NEEDS_CLARIFICATION: {
        WorkflowStatus.PLANNING,
        WorkflowStatus.REJECTED,
    },
    WorkflowStatus.AWAITING_APPROVAL: {
        WorkflowStatus.PLANNING,
        WorkflowStatus.APPROVED,
        WorkflowStatus.REJECTED,
    },
    WorkflowStatus.APPROVED: {
        WorkflowStatus.EXECUTED,
        WorkflowStatus.FAILED,
    },
    WorkflowStatus.EXECUTED: set(),
    WorkflowStatus.REJECTED: set(),
    WorkflowStatus.FAILED: set(),
}


def validate_transition(
    workflow_id: str,
    current: WorkflowStatus,
    target: WorkflowStatus,
) -> None:
    if target not in ALLOWED_TRANSITIONS.get(current, set()):
        raise InvalidStateTransitionError(
            workflow_id=workflow_id,
            current_status=current.value,
            target_status=target.value,
        )
