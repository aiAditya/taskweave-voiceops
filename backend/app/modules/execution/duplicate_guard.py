from app.domain.models import DeliveryCondition, DeliveryRecord, Order


def delivery_lock_id(
    order_id: str,
    delivered_quantity: int,
    condition: DeliveryCondition,
) -> str:
    return f"{order_id}__{delivered_quantity}__{condition.value}"


def check_delivery_duplicate(
    order: Order,
    delivered_quantity: int,
    condition: DeliveryCondition,
    existing_deliveries: list[DeliveryRecord],
) -> str | None:
    """
    Deterministic business-level duplicate & over-delivery check.
    Returns a human-readable reason string if blocked, or None if valid.
    Allows legitimate subsequent partial deliveries and replacement deliveries
    as long as cumulative delivered quantity does not exceed expected_quantity
    and the exact non-GOOD event has not already been recorded.
    """
    order_deliveries = [d for d in existing_deliveries if d.order_id == order.order_id]
    existing_total = max(
        order.delivered_total,
        sum(d.delivered_quantity for d in order_deliveries),
    )

    for d in order_deliveries:
        if d.delivered_quantity == delivered_quantity and d.condition == condition:
            if condition != DeliveryCondition.GOOD:
                return (
                    f"Duplicate delivery detected: Order {order.order_code} already has a "
                    f"{condition.value} delivery record ({d.delivery_id}) for "
                    f"{delivered_quantity}/{order.expected_quantity} {order.unit}."
                )
            if existing_total + delivered_quantity > order.expected_quantity:
                return (
                    f"Duplicate delivery detected: Order {order.order_code} already has "
                    f"{existing_total}/{order.expected_quantity} {order.unit} recorded "
                    f"({d.delivery_id}); adding {delivered_quantity} would exceed expected quantity."
                )

    if existing_total + delivered_quantity > order.expected_quantity:
        return (
            f"Over-delivery or duplicate detected: Order {order.order_code} already has "
            f"{existing_total}/{order.expected_quantity} {order.unit} recorded; "
            f"adding {delivered_quantity} would exceed expected quantity."
        )

    return None
