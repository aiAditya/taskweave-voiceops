import hashlib

from app.domain.exceptions import StalePlanError
from app.domain.models import (
    Customer,
    DeliveryCondition,
    DeliveryRecord,
    DeliveryStatus,
    NotificationChannel,
    NotificationDraft,
    NotificationSeverity,
    Order,
    ProposedActionPlan,
    TeamMember,
    ValidationIssue,
    ValidationResult,
    WorkflowRun,
    WorkflowStatus,
)
from app.domain.order_codes import extract_order_codes_from_text, normalize_order_code
from app.domain.state_machine import validate_transition
from app.domain.voice_language import canonical_delivery_unit
from app.modules.execution.duplicate_guard import check_delivery_duplicate
from app.modules.validation.policy import (
    default_escalation_recipient,
    delivery_policy,
    escalation_recipients,
    notification_channel_intent,
    temperature_exception_reported,
)


def compute_plan_hash(plan: ProposedActionPlan) -> str:
    return hashlib.sha256(plan.model_dump_json().encode("utf-8")).hexdigest()[:16]


def derive_delivery_status(
    delivered_quantity: int,
    expected_quantity: int,
    existing_delivered_total: int,
    condition: DeliveryCondition,
) -> DeliveryStatus:
    if condition == DeliveryCondition.REFUSED:
        return DeliveryStatus.REFUSED
    if condition == DeliveryCondition.DAMAGED:
        return DeliveryStatus.DAMAGED
    if existing_delivered_total + delivered_quantity < expected_quantity:
        return DeliveryStatus.PARTIAL
    return DeliveryStatus.DELIVERED


def check_review_revision(
    workflow: WorkflowRun, expected_plan_version: int | None, expected_plan_hash: str | None
) -> None:
    validate_transition(workflow.workflow_id, workflow.status, WorkflowStatus.APPROVED)
    if expected_plan_version is None or not expected_plan_hash or not workflow.plan_hash:
        raise StalePlanError("Approval requires the reviewed plan version and hash.")
    if expected_plan_version != workflow.plan_version:
        raise StalePlanError(
            f"Plan version mismatch: expected {expected_plan_version}, current is {workflow.plan_version}.",
            details={
                "expected_plan_version": expected_plan_version,
                "current_plan_version": workflow.plan_version,
            },
        )
    if expected_plan_hash != workflow.plan_hash:
        raise StalePlanError(
            "Plan hash mismatch: workflow plan has changed since it was loaded.",
            details={"expected_plan_hash": expected_plan_hash},
        )


def delivered_total(order: Order, deliveries: list[DeliveryRecord]) -> int:
    return max(
        order.delivered_total,
        sum(record.delivered_quantity for record in deliveries if record.order_id == order.order_id),
    )


def validate_plan(
    *,
    plan: ProposedActionPlan,
    order_authority: tuple[list[str], bool],
    quantity_authority: tuple[int | None, bool],
    orders: list[Order],
    customers: list[Customer],
    team_members: list[TeamMember],
    existing_deliveries: list[DeliveryRecord],
    allow_policy_additions: bool = False,
    operator_reports: tuple[str, ...] = (),
    live_slack: bool = False,
    require_delivery_evidence: bool = False,
    described_delivery: tuple[set[str], str | None] | None = None,
) -> tuple[ProposedActionPlan, ValidationResult]:
    """Validate a draft against the session's authoritative data."""
    policy_additions: list[str] = []
    eligible_ids: set[str] = set()
    temperature_exception = temperature_exception_reported(operator_reports)
    pending_escalation: tuple[NotificationDraft, str] | None = None
    escalation_error: ValidationIssue | None = None
    blocking: list[ValidationIssue] = []
    warnings: list[str] = [w for w in plan.validation_warnings if not w.startswith("POSSIBLE DUPLICATE:")]

    orders_by_id = {o.order_id: o for o in orders}
    orders_by_code = {o.order_code.upper(): o for o in orders}
    customers_by_id = {c.customer_id: c for c in customers}
    members_by_id = {m.member_id: m for m in team_members}

    explicit_codes, malformed_order = order_authority
    if malformed_order or len(explicit_codes) > 1:
        blocking.append(ValidationIssue(
            code="AMBIGUOUS_ORDER",
            message="Provide one valid order reference for this workflow.",
            field="delivery_record.order_code",
        ))

    reported_quantity, ambiguous_quantity = quantity_authority
    for code in explicit_codes:
        if code not in orders_by_code:
            blocking.append(
                ValidationIssue(
                    code="ORDER_NOT_FOUND",
                    message=f"Explicitly referenced order '{code}' was not found in this demo session.",
                    field="delivery_record.order_code",
                )
            )

    normalized_plan = plan.model_copy(deep=True)
    auth_order: Order | None = None
    auth_customer: Customer | None = None

    if normalized_plan.delivery_record is not None:
        dr = normalized_plan.delivery_record
        if require_delivery_evidence and (not explicit_codes or (reported_quantity is None and not ambiguous_quantity)):
            blocking.append(ValidationIssue(
                code="UNVERIFIED_RECOGNITION",
                message="State the exact order code and delivered quantity so they can be verified before approval.",
                field="delivery_record",
            ))
        if ambiguous_quantity:
            blocking.append(ValidationIssue(
                code="AMBIGUOUS_QUANTITY",
                message="State the delivered quantity explicitly. Include any damaged or missing quantities separately.",
                field="delivery_record.delivered_quantity",
            ))
        reported_units, reported_condition = described_delivery or (set(), None)
        if reported_condition is not None and reported_condition != dr.condition.value:
            blocking.append(ValidationIssue(
                code="REPORTED_CONDITION_MISMATCH",
                message="Confirm the delivery condition. The proposed condition differs from the original report.",
                field="delivery_record.condition",
            ))
        auth_order = orders_by_id.get(dr.order_id)
        if auth_order is None:
            blocking.append(
                ValidationIssue(
                    code="ORDER_NOT_FOUND",
                    message=f"Order '{dr.order_id}' does not exist in this demo session.",
                    field="delivery_record.order_id",
                )
            )
        else:
            if reported_units and reported_units != {canonical_delivery_unit(auth_order.unit)}:
                blocking.append(ValidationIssue(
                    code="REPORTED_UNIT_MISMATCH",
                    message=f"Confirm the reported delivery units. {auth_order.order_code} is tracked in {auth_order.unit}.",
                    field="delivery_record.delivered_quantity",
                ))
            norm_dr_code = normalize_order_code(dr.order_code) or dr.order_code.upper()
            if norm_dr_code != auth_order.order_code.upper():
                blocking.append(
                    ValidationIssue(
                        code="ORDER_ID_MISMATCH",
                        message=(
                            f"Delivery record order code '{dr.order_code}' does not match "
                            f"authoritative order '{auth_order.order_code}'."
                        ),
                        field="delivery_record.order_code",
                    )
                )
            for code in explicit_codes:
                if code in orders_by_code and code != auth_order.order_code.upper():
                    blocking.append(
                        ValidationIssue(
                            code="ORDER_ID_MISMATCH",
                            message=(
                                f"Instruction explicitly referenced '{code}', but plan targeted "
                                f"'{auth_order.order_code}'."
                            ),
                            field="delivery_record.order_code",
                        )
                    )

            auth_customer = customers_by_id.get(auth_order.customer_id)
            if dr.customer_id not in customers_by_id or dr.customer_id != auth_order.customer_id:
                blocking.append(
                    ValidationIssue(
                        code="CUSTOMER_MISMATCH",
                        message=(
                            f"Customer '{dr.customer_id}' does not match order "
                            f"'{auth_order.order_code}' customer '{auth_order.customer_id}'."
                        ),
                        field="delivery_record.customer_id",
                    )
                )

            existing_total = delivered_total(auth_order, existing_deliveries)
            remaining = max(0, auth_order.expected_quantity - existing_total)

            if dr.delivered_quantity is None or dr.delivered_quantity < 0:
                blocking.append(
                    ValidationIssue(
                        code="INVALID_QUANTITY",
                        message=(
                            f"Delivered quantity for {auth_order.order_code} is missing or invalid. "
                            f"Please specify a non-negative integer (remaining authorized: {remaining})."
                        ),
                        field="delivery_record.delivered_quantity",
                    )
                )
            else:
                duplicate = check_delivery_duplicate(
                    order=auth_order,
                    delivered_quantity=dr.delivered_quantity,
                    condition=dr.condition,
                    existing_deliveries=existing_deliveries,
                    remaining=remaining,
                )
                if duplicate:
                    warnings.append(f"POSSIBLE DUPLICATE: {duplicate}")
                    blocking.append(ValidationIssue(
                        code="DUPLICATE_DELIVERY", message=duplicate, field="delivery_record"
                    ))
                elif dr.delivered_quantity > remaining:
                    blocking.append(ValidationIssue(
                        code="QUANTITY_EXCEEDS_EXPECTED",
                        message=(
                            f"Delivered quantity ({dr.delivered_quantity}) exceeds remaining "
                            f"authorized quantity ({remaining}) for {auth_order.order_code} "
                            f"(expected {auth_order.expected_quantity}, already delivered {existing_total})."
                        ),
                        field="delivery_record.delivered_quantity",
                    ))

                # Deterministically derive authoritative quantities and status
                dr.expected_quantity = auth_order.expected_quantity
                dr.order_code = auth_order.order_code
                if auth_customer is not None:
                    dr.customer_name = auth_customer.name
                dr.discrepancy_quantity = max(
                    0,
                    auth_order.expected_quantity - (existing_total + dr.delivered_quantity),
                )
                dr.status = derive_delivery_status(
                    delivered_quantity=dr.delivered_quantity,
                    expected_quantity=auth_order.expected_quantity,
                    existing_delivered_total=existing_total,
                    condition=dr.condition,
                )

                policy = delivery_policy(
                    dr.discrepancy_quantity,
                    dr.condition.value,
                    auth_customer.tier.value if auth_customer is not None else "",
                    temperature_exception=temperature_exception,
                )
                if policy.requires_escalation:
                    eligible = escalation_recipients(auth_customer, team_members)
                    eligible_ids = {member.member_id for member in eligible}
                    eligible_names = ", ".join(sorted(member.name for member in eligible))
                    recipient_guidance = (
                        f" Eligible recipients: {eligible_names}."
                        if eligible_names else " This session has no eligible recipient."
                    )
                    if not any(n.recipient_id in eligible_ids for n in normalized_plan.notifications):
                        escalation_error = ValidationIssue(
                            code="POLICY_VIOLATION",
                            message=(
                                f"Policy requires an escalation notification to a Manager or "
                                f"Account Manager for {auth_order.order_code} ({dr.condition.value})."
                                + recipient_guidance
                            ),
                            field="notifications",
                        )
                        if allow_policy_additions and auth_customer is not None:
                            recipient = default_escalation_recipient(auth_customer, eligible)
                            if recipient is not None:
                                pending_escalation = (
                                    NotificationDraft(
                                        recipient_id=recipient.member_id,
                                        severity=NotificationSeverity(policy.severity),
                                        subject=f"Required escalation for {auth_order.order_code}",
                                        message=(
                                            f"{policy.code} applies to {auth_order.order_code}. "
                                            f"{dr.discrepancy_quantity} {auth_order.unit} outstanding. "
                                            f"Delivery condition: {dr.condition.value}."
                                            + (" A temperature exception was reported." if temperature_exception else "")
                                        ),
                                    ),
                                    (
                                        f"Added a mandatory escalation to {recipient.name} under {policy.code}. "
                                        "Review any other proposed recipients separately."
                                    ),
                                )
                            else:
                                question = (
                                    f"Who should receive the mandatory escalation for {auth_order.order_code}? "
                                    "Choose a Manager or the customer's Account Manager." + recipient_guidance
                                )
                                normalized_plan.clarification_needed = True
                                if question not in normalized_plan.clarification_questions:
                                    normalized_plan.clarification_questions.append(question)

    if normalized_plan.delivery_record is not None:
        dr = normalized_plan.delivery_record
        if reported_quantity is not None and dr.delivered_quantity != reported_quantity:
            blocking.append(ValidationIssue(
                code="REPORTED_QUANTITY_MISMATCH",
                message=f"The report says {reported_quantity} delivered. Correct the plan or clarify the report.",
                field="delivery_record.delivered_quantity",
            ))

    if normalized_plan.delivery_record is None and (reported_quantity is not None or ambiguous_quantity):
        blocking.append(ValidationIssue(
            code="MISSING_DELIVERY_RECORD",
            message="The report includes delivery quantities. Clarify the delivery before approving.",
            field="delivery_record",
        ))

    def validate_action_orders(text: str, field: str) -> None:
        allowed_codes = {auth_order.order_code.upper()} if auth_order is not None else set(explicit_codes)
        for code in extract_order_codes_from_text(text):
            if allowed_codes and code not in allowed_codes:
                blocking.append(ValidationIssue(
                    code="ORDER_ID_MISMATCH",
                    message=f"Action references {code}, which conflicts with the order for this workflow.",
                    field=field,
                ))
            elif code not in orders_by_code:
                blocking.append(ValidationIssue(
                    code="ORDER_NOT_FOUND",
                    message=f"Action references {code}, which does not exist in this demo session.",
                    field=field,
                ))

    for idx, task in enumerate(normalized_plan.follow_up_tasks):
        if task.assignee_id not in members_by_id:
            blocking.append(ValidationIssue(
                code="INVALID_REFERENCE",
                message=f"Task #{idx + 1} assignee '{task.assignee_id}' does not exist in this demo session.",
                field=f"follow_up_tasks[{idx}].assignee_id",
            ))
        validate_action_orders(f"{task.title} {task.description}", f"follow_up_tasks[{idx}].title")

    for idx, notif in enumerate(normalized_plan.notifications):
        if notif.recipient_id not in members_by_id:
            blocking.append(ValidationIssue(
                code="INVALID_REFERENCE",
                message=(
                    "Please select a notification recipient."
                    if not notif.recipient_id.strip()
                    else f"Notification #{idx + 1} recipient '{notif.recipient_id}' does not exist in this demo session."
                ),
                field=f"notifications[{idx}].recipient_id",
            ))
        validate_action_orders(f"{notif.subject} {notif.message}", f"notifications[{idx}].subject")

    if escalation_error is not None:
        if pending_escalation is not None and not blocking and not normalized_plan.clarification_needed:
            notification, explanation = pending_escalation
            normalized_plan.notifications.append(notification)
            policy_additions.append(explanation)
        else:
            blocking.append(escalation_error)

    if allow_policy_additions and normalized_plan.notifications:
        requested_channels = notification_channel_intent(operator_reports)
        if len(requested_channels) > 1:
            normalized_plan.clarification_needed = True
            question = "Which notification channel should this workflow use: Slack, in-app, or simulated email?"
            if question not in normalized_plan.clarification_questions:
                normalized_plan.clarification_questions.append(question)
        else:
            requested = next(iter(requested_channels), None)
            for notification in normalized_plan.notifications:
                default_channel = (
                    NotificationChannel.SLACK_SIMULATED
                    if live_slack and notification.recipient_id in eligible_ids
                    else NotificationChannel.IN_APP_ALERT
                )
                notification.channel = requested or default_channel

    if not (normalized_plan.delivery_record or normalized_plan.follow_up_tasks or normalized_plan.notifications):
        blocking.append(ValidationIssue(
            code="NO_ACTIONS",
            message="Add at least one actionable record before approval.",
        ))

    result = ValidationResult(
        valid=len(blocking) == 0,
        blocking_errors=blocking,
        warnings=warnings,
        policy_additions=policy_additions,
    )
    return normalized_plan, result
