import re
from dataclasses import dataclass

from app.domain.models import Customer, CustomerTier, DeliveryCondition, NotificationChannel, TeamMember, TeamRole


@dataclass(frozen=True)
class DeliveryPolicy:
    code: str
    requires_escalation: bool
    severity: str
    recommended_follow_ups: tuple[str, ...] = ()


CHANNEL_REFERENCES = {
    NotificationChannel.IN_APP_ALERT: re.compile(r"\bin[ -]+app\b", re.I),
    NotificationChannel.EMAIL_SIMULATED: re.compile(r"\be[ -]?mail\b", re.I),
    NotificationChannel.SLACK_SIMULATED: re.compile(r"\bslack\b", re.I),
}
CHANNEL_EXCLUSION = re.compile(
    r"\b(?:not|no|avoid|without|instead of|rather than|except)"
    r"(?:\s+(?:via|on|to|over|by|using|use|send|post|an?|the))*\s*$",
    re.I,
)
TEMPERATURE_EXCEPTION = re.compile(
    r"\btemperature\s+(?:excursions?|warnings?|alarms?|(?:has\s+)?exceeded(?:\s+the)?\s+(?:safe\s+)?limits?"
    r"|(?:was\s+)?(?:above|below|outside)\s+(?:the\s+)?(?:safe|allowed|acceptable)\s+range)\b",
    re.I,
)


def notification_channel_intent(reports: tuple[str, ...]) -> set[NotificationChannel]:
    """Use the latest report with an affirmative channel reference."""
    for report in reversed(reports):
        channels = {
            channel for channel, pattern in CHANNEL_REFERENCES.items()
            if any(not CHANNEL_EXCLUSION.search(report[:match.start()]) for match in pattern.finditer(report))
        }
        if channels:
            return channels
        if any(pattern.search(report) for pattern in CHANNEL_REFERENCES.values()):
            # An excluded channel is not permission to use the environment default.
            return {NotificationChannel.IN_APP_ALERT}
    return set()


TEMPERATURE_NEGATION = re.compile(r"\b(?:no|not|without)(?:\s+(?:any|an?|the))?\s*$", re.I)


def temperature_exception_reported(reports: tuple[str, ...]) -> bool:
    for report in reversed(reports):
        matches = list(TEMPERATURE_EXCEPTION.finditer(report))
        if matches:
            return any(not TEMPERATURE_NEGATION.search(report[:match.start()]) for match in matches)
    return False


def delivery_policy(
    shortage: int, condition: str, customer_tier: str, *, temperature_exception: bool = False,
) -> DeliveryPolicy:
    if temperature_exception:
        return DeliveryPolicy(
            "SOP-TEMPERATURE-EXCEPTION", True, "CRITICAL",
            ("Verify cold-chain handling and route the shipment for QA review.",),
        )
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
