from app.domain.models import DeliveryCondition, DeliveryRecord, Order


def check_delivery_duplicate(
    order: Order,
    delivered_quantity: int,
    condition: DeliveryCondition,
    existing_deliveries: list[DeliveryRecord],
    remaining: int,
) -> str | None:
    # A matching positive shipment that fits can be a legitimate subsequent shipment.
    # Per-workflow approval receipts handle retries without relying on this heuristic.
    if 0 < delivered_quantity <= remaining:
        return None
    for delivery in existing_deliveries:
        if (
            delivery.order_id == order.order_id
            and delivery.delivered_quantity == delivered_quantity
            and delivery.condition == condition
        ):
            return (
                f"Duplicate delivery detected: {order.order_code} already has a "
                f"{condition.value} delivery of {delivered_quantity} {order.unit} "
                f"({delivery.delivery_id})."
            )
    return None
