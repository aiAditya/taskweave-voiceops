from dataclasses import dataclass

from app.domain.models import Customer, CustomerTier, DeliveryCondition, TeamMember, TeamRole


@dataclass(frozen=True)
class DeliveryPolicy:
    code: str
    requires_escalation: bool
    severity: str
    recommended_follow_ups: tuple[str, ...] = ()


def delivery_policy(shortage: int, condition: str, customer_tier: str) -> DeliveryPolicy:
    enterprise = customer_tier == CustomerTier.ENTERPRISE.value
    if condition == DeliveryCondition.REFUSED.value or (enterprise and shortage > 0):
        return DeliveryPolicy(
            "SOP-SHORTAGE-ENT-01", True, "HIGH",
            (
                "Track delivery of the outstanding quantity at the operator's stated time."
                if condition == DeliveryCondition.GOOD.value
                else "Review whether replacement or credit is appropriate for damaged or refused goods.",
            ),
        )
    if condition == DeliveryCondition.DAMAGED.value or (enterprise and condition != DeliveryCondition.GOOD.value):
        return DeliveryPolicy(
            "SOP-DISCREPANCY-STD-02", True, "WARNING",
            ("Create a warehouse inspection follow-up within 24 hours.",),
        )
    return DeliveryPolicy("SOP-STANDARD-DELIVERY", False, "INFO")


def escalation_recipients(customer: Customer | None, members: list[TeamMember]) -> list[TeamMember]:
    account_manager_id = customer.account_manager_id if customer else None
    return [
        member for member in members
        if member.role == TeamRole.MANAGER or member.member_id == account_manager_id
    ]


def default_escalation_recipient(
    customer: Customer, eligible: list[TeamMember],
) -> TeamMember | None:
    account_manager = next(
        (member for member in eligible if member.member_id == customer.account_manager_id), None
    )
    return account_manager or (eligible[0] if len(eligible) == 1 else None)
