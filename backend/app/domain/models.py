from datetime import datetime
from enum import Enum
from typing import Any, Literal
from pydantic import BaseModel, Field

from app.domain.delivery_quantities import reported_delivery_quantity
from app.domain.order_codes import order_references, without_order_references
from app.domain.voice_language import is_regional_report, reported_condition, reported_units


class WorkflowStatus(str, Enum):
    PLANNING = "PLANNING"
    NEEDS_CLARIFICATION = "NEEDS_CLARIFICATION"
    AWAITING_APPROVAL = "AWAITING_APPROVAL"
    APPROVED = "APPROVED"
    EXECUTED = "EXECUTED"
    REJECTED = "REJECTED"
    FAILED = "FAILED"


class InputType(str, Enum):
    VOICE = "VOICE"
    TEXT = "TEXT"


class DeliveryStatus(str, Enum):
    DELIVERED = "DELIVERED"
    PARTIAL = "PARTIAL"
    DAMAGED = "DAMAGED"
    REFUSED = "REFUSED"


class DeliveryCondition(str, Enum):
    GOOD = "GOOD"
    DAMAGED = "DAMAGED"
    PARTIAL = "PARTIAL"
    REFUSED = "REFUSED"


class TaskPriority(str, Enum):
    LOW = "LOW"
    MEDIUM = "MEDIUM"
    HIGH = "HIGH"
    URGENT = "URGENT"


class TaskStatus(str, Enum):
    OPEN = "OPEN"
    IN_PROGRESS = "IN_PROGRESS"
    DONE = "DONE"


class NotificationChannel(str, Enum):
    IN_APP_ALERT = "IN_APP_ALERT"
    EMAIL_SIMULATED = "EMAIL_SIMULATED"
    SLACK_SIMULATED = "SLACK_SIMULATED"


class NotificationSeverity(str, Enum):
    INFO = "INFO"
    WARNING = "WARNING"
    HIGH = "HIGH"
    CRITICAL = "CRITICAL"


class TeamRole(str, Enum):
    MANAGER = "MANAGER"
    DISPATCHER = "DISPATCHER"
    WAREHOUSE = "WAREHOUSE"
    SUPPORT = "SUPPORT"


class CustomerTier(str, Enum):
    ENTERPRISE = "ENTERPRISE"
    STANDARD = "STANDARD"


# --- Synthetic Reference Entities ---

class Customer(BaseModel):
    customer_id: str
    name: str
    tier: CustomerTier
    account_manager_id: str
    sla_hours: int


class Order(BaseModel):
    order_id: str
    order_code: str
    customer_id: str
    customer_name: str
    expected_quantity: int
    delivered_total: int = 0
    unit: str
    item_summary: str
    scheduled_date: str
    status: str


class TeamMember(BaseModel):
    member_id: str
    name: str
    role: TeamRole
    department: str
    email: str


# --- Agent Proposed Action Plan (Structured Output) ---

class DeliveryRecordDraft(BaseModel):
    order_id: str
    order_code: str
    customer_id: str
    customer_name: str
    status: DeliveryStatus
    expected_quantity: int = Field(ge=0)
    delivered_quantity: int | None = Field(default=None, strict=True)
    discrepancy_quantity: int = Field(default=0, ge=0)
    condition: DeliveryCondition
    notes: str = ""


class FollowUpTaskDraft(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    description: str = ""
    assignee_id: str
    priority: TaskPriority = TaskPriority.MEDIUM
    due_hours_from_now: int = Field(default=24, ge=1, le=720)


class NotificationDraft(BaseModel):
    recipient_id: str
    channel: NotificationChannel = NotificationChannel.IN_APP_ALERT
    severity: NotificationSeverity = NotificationSeverity.INFO
    subject: str = Field(min_length=1, max_length=200)
    message: str = Field(min_length=1, max_length=1000)


DetectedLanguage = Literal["en", "hi", "mr", "kn", "te", "und"]


class PlanningTiming(BaseModel):
    planning_ms: int = Field(ge=0)
    validation_ms: int = Field(ge=0)


class ProposedActionPlan(BaseModel):
    transcript: str
    detected_languages: list[DetectedLanguage] = Field(default_factory=list, max_length=6)
    confidence_score: float = Field(ge=0.0, le=1.0)
    clarification_needed: bool = False
    clarification_questions: list[str] = Field(default_factory=list)
    validation_warnings: list[str] = Field(default_factory=list)
    delivery_record: DeliveryRecordDraft | None = None
    follow_up_tasks: list[FollowUpTaskDraft] = Field(default_factory=list)
    notifications: list[NotificationDraft] = Field(default_factory=list)


# --- Persisted Entities ---

class DemoSession(BaseModel):
    session_id: str
    created_at: datetime
    expires_at: datetime
    max_workflows: int = 25
    workflows_used: int = 0


class ToolTraceEntry(BaseModel):
    tool: str
    args: dict[str, Any] = Field(default_factory=dict)
    duration_ms: int = 0


class ValidationIssue(BaseModel):
    code: str
    message: str
    field: str | None = None
    blocking: bool = True


class ValidationResult(BaseModel):
    valid: bool
    blocking_errors: list[ValidationIssue] = Field(default_factory=list)
    policy_additions: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class WorkflowRun(BaseModel):
    workflow_id: str
    status: WorkflowStatus
    input_type: InputType
    transcript: str = ""
    detected_languages: list[DetectedLanguage] = Field(default_factory=list)
    initial_voice_timing: PlanningTiming | None = None
    voice_clarification_received: bool = False
    raw_instruction: str | None = None
    clarifications: list[str] = Field(default_factory=list)
    confidence_score: float = 0.0
    clarification_needed: bool = False
    clarification_questions: list[str] = Field(default_factory=list)
    validation_warnings: list[str] = Field(default_factory=list)
    validation_result: ValidationResult | None = None
    plan_version: int = 1
    plan_hash: str = ""
    proposed_plan: ProposedActionPlan | None = None
    approved_plan: ProposedActionPlan | None = None
    tool_trace: list[ToolTraceEntry] = Field(default_factory=list)
    error_message: str | None = None
    created_at: datetime
    executed_at: datetime | None = None


    @property
    def operator_reports(self) -> tuple[str, ...]:
        original = self.transcript if self.input_type == InputType.VOICE else self.raw_instruction or ""
        return (original, *self.clarifications)

    @property
    def order_authority(self) -> tuple[list[str], bool]:
        for clarification in reversed(self.clarifications):
            references = order_references(clarification, clarification=True)
            if references[0] or references[1]:
                return references
        return order_references(self.raw_instruction if self.raw_instruction is not None else self.transcript)


    @property
    def requires_voice_confirmation(self) -> bool:
        return self.input_type == InputType.VOICE or self.voice_clarification_received

    @property
    def requires_delivery_evidence(self) -> bool:
        return self.requires_voice_confirmation or any(
            is_regional_report(report) for report in (self.raw_instruction or "", *self.clarifications)
        )

    @property
    def quantity_authority(self) -> tuple[int | None, bool]:
        for report in reversed(self.clarifications):
            quantity, ambiguous = reported_delivery_quantity(report, clarification=True)
            if quantity is not None or ambiguous:
                return quantity, ambiguous
        return reported_delivery_quantity(
            self.transcript if self.input_type == InputType.VOICE else self.raw_instruction or ""
        )


    @property
    def described_delivery(self) -> tuple[set[str], str | None]:
        if not self.requires_delivery_evidence:
            return set(), None
        units: set[str] = set()
        condition: str | None = None
        original = self.transcript if self.input_type == InputType.VOICE else self.raw_instruction or ""
        for text in reversed([original, *self.clarifications]):
            if condition is None:
                condition = reported_condition(text)
            if not units:
                quantity, ambiguous = reported_delivery_quantity(text)
                if quantity is not None and not ambiguous:
                    units = reported_units(without_order_references(text), quantity)
            if units and condition is not None:
                break
        return units, condition


class DeliveryRecord(BaseModel):
    delivery_id: str
    workflow_id: str
    order_id: str
    order_code: str
    customer_id: str
    customer_name: str
    status: DeliveryStatus
    expected_quantity: int
    delivered_quantity: int
    discrepancy_quantity: int
    condition: DeliveryCondition
    notes: str
    created_at: datetime


class FollowUpTask(BaseModel):
    task_id: str
    workflow_id: str
    delivery_id: str | None = None
    title: str
    description: str
    assignee_id: str
    priority: TaskPriority
    status: TaskStatus = TaskStatus.OPEN
    due_at: datetime
    created_at: datetime


class NotificationRecord(BaseModel):
    notification_id: str
    workflow_id: str
    recipient_id: str
    channel: NotificationChannel | Literal['SLACK']
    severity: NotificationSeverity
    subject: str
    message: str
    status: str = "SENT_SIMULATED"
    created_at: datetime
    dispatch_attempts: int | None = None
    delivery_updated_at: datetime | None = None
    next_attempt_at: datetime | None = None
    sending_since: datetime | None = None


class OutboxStatus(str, Enum):
    PENDING = "PENDING"
    SENT = "SENT"
    FAILED = "FAILED"
    UNKNOWN = "UNKNOWN"


class SlackOutboxJob(BaseModel):
    notification_id: str
    workflow_id: str
    message: str
    status: OutboxStatus = OutboxStatus.PENDING
    attempts: int = 0
    claim_id: str | None = None
    claimed_at: datetime | None = None
    next_attempt_at: datetime | None = None
    error_code: str | None = None


class SlackDispatchResult(BaseModel):
    notification_id: str
    status: OutboxStatus
    attempts: int
    next_attempt_at: datetime | None = None
    error_code: str | None = None


class AuditLog(BaseModel):
    audit_id: str
    workflow_id: str
    actor: str = "demo_operator"
    action: str
    created_entity_ids: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime


class CreatedRecordsSummary(BaseModel):
    delivery_id: str | None = None
    task_ids: list[str] = Field(default_factory=list)
    notification_ids: list[str] = Field(default_factory=list)
    audit_log_id: str


class ExecutionResult(BaseModel):
    workflow_id: str
    status: WorkflowStatus
    idempotent_replay: bool = False
    created_records: CreatedRecordsSummary
    executed_at: datetime
    approval_ms: int | None = None
