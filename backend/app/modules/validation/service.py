import hashlib

from app.domain.order_codes import extract_order_codes_from_text, normalize_order_code
from app.domain.models import (
    Customer,
    CustomerTier,
    DeliveryCondition,
    DeliveryRecord,
    DeliveryStatus,
    Order,
    ProposedActionPlan,
    TeamMember,
    TeamRole,
    ValidationIssue,
    ValidationResult,
)
from app.modules.execution.duplicate_guard import check_delivery_duplicate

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


def requires_manager_escalation(
    discrepancy_quantity: int, condition: str, customer_tier: str
) -> bool:
    return condition in {DeliveryCondition.DAMAGED.value, DeliveryCondition.REFUSED.value} or (
        customer_tier == CustomerTier.ENTERPRISE.value
        and (discrepancy_quantity > 0 or condition != DeliveryCondition.GOOD.value)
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
) -> tuple[ProposedActionPlan, ValidationResult]:
    """
    Centralized deterministic business validation used across all 3 stages:
    1. Post-planning (after Gemini proposes a plan)
    2. Inside the approval transaction (against authoritative records)
    """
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
        if ambiguous_quantity:
            blocking.append(ValidationIssue(
                code="AMBIGUOUS_QUANTITY",
                message="State the delivered quantity explicitly. Include any damaged or missing quantities separately.",
                field="delivery_record.delivered_quantity",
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

            existing_total = max(
                auth_order.delivered_total,
                sum(
                    d.delivered_quantity
                    for d in existing_deliveries
                    if d.order_id == auth_order.order_id
                ),
            )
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

                # Mandatory policy escalation check
                if requires_manager_escalation(
                    dr.discrepancy_quantity,
                    dr.condition.value,
                    auth_customer.tier.value if auth_customer is not None else "",
                ):
                    has_manager_alert = any(
                        n.recipient_id in members_by_id
                        and (
                            members_by_id[n.recipient_id].role == TeamRole.MANAGER
                            or (
                                auth_customer is not None
                                and n.recipient_id == auth_customer.account_manager_id
                            )
                        )
                        for n in normalized_plan.notifications
                    )
                    if not has_manager_alert:
                        blocking.append(
                            ValidationIssue(
                                code="POLICY_VIOLATION",
                                message=(
                                    f"Policy requires an escalation notification to a Manager or "
                                    f"Account Manager for {auth_order.order_code} ({dr.condition.value})."
                                ),
                                field="notifications",
                            )
                        )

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
                message=f"Notification #{idx + 1} recipient '{notif.recipient_id}' does not exist in this demo session.",
                field=f"notifications[{idx}].recipient_id",
            ))
        validate_action_orders(f"{notif.subject} {notif.message}", f"notifications[{idx}].subject")

    result = ValidationResult(
        valid=len(blocking) == 0,
        blocking_errors=blocking,
        warnings=warnings,
    )
    return normalized_plan, result
