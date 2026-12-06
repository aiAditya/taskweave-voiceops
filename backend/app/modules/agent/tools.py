import time
from functools import lru_cache
from typing import Any, Callable

from app.domain.models import Customer, DeliveryRecord, Order, TeamMember, ToolTraceEntry
from app.domain.order_codes import normalize_order_code
from app.modules.validation.policy import delivery_policy, escalation_recipients
from app.modules.validation.service import delivered_total
from app.repositories.firestore_repo import SessionRepository


def build_read_only_tools(
    repo: SessionRepository,
    session_id: str,
    trace_sink: list[ToolTraceEntry],
) -> list[Callable[..., dict[str, Any]]]:
    """
    Constructs strictly read-only ADK tools bound to a specific demo session_id.
    The LLM never supplies session_id and has zero write/mutation capabilities.
    """

    # Share reference reads only within this ADK run. Final validation reads fresh data.
    @lru_cache(maxsize=1)
    def session_orders() -> list[Order]:
        return repo.list_orders(session_id)

    @lru_cache(maxsize=1)
    def session_customers() -> list[Customer]:
        return repo.list_customers(session_id)

    @lru_cache(maxsize=1)
    def session_members() -> list[TeamMember]:
        return repo.list_team_members(session_id)

    @lru_cache(maxsize=1)
    def session_deliveries() -> list[DeliveryRecord]:
        return repo.list_deliveries(session_id)

    def lookup_order(
        order_code: str | None = None,
        customer_name: str | None = None,
    ) -> dict[str, Any]:
        """Look up synthetic orders by order code (e.g. ORD-1042) or customer name."""
        t0 = time.perf_counter()
        orders = session_orders()
        matches = []
        raw_code = (order_code or "").strip()
        norm_code = normalize_order_code(raw_code) if raw_code else None
        cust_q = (customer_name or "").strip().lower()

        for o in orders:
            if raw_code:
                if norm_code and o.order_code.upper() == norm_code.upper():
                    matches.append(o.model_dump(mode="json"))
                elif raw_code.lower() == o.order_code.lower():
                    matches.append(o.model_dump(mode="json"))
            elif cust_q and cust_q in o.customer_name.lower():
                matches.append(o.model_dump(mode="json"))
            elif not raw_code and not cust_q:
                matches.append(o.model_dump(mode="json"))

        trace_sink.append(
            ToolTraceEntry(
                tool="lookup_order",
                args={"order_code": order_code, "normalized_code": norm_code, "customer_name": customer_name},
                duration_ms=int((time.perf_counter() - t0) * 1000),
            )
        )
        if not matches:
            return {
                "found": False,
                "orders": [],
                "message": (
                    f"Order '{norm_code or raw_code or customer_name}' was not found in this demo session. "
                    "Do NOT substitute another order; request clarification."
                ),
            }
        return {"found": True, "orders": matches}

    def lookup_customer(query: str) -> dict[str, Any]:
        """Search enterprise customers in the current demo session by name or ID."""
        t0 = time.perf_counter()
        q = query.strip().lower()
        customers = session_customers()
        matches = [
            c.model_dump(mode="json")
            for c in customers
            if q in c.name.lower() or q in c.customer_id.lower()
        ]
        trace_sink.append(
            ToolTraceEntry(
                tool="lookup_customer",
                args={"query": query},
                duration_ms=int((time.perf_counter() - t0) * 1000),
            )
        )
        if not matches:
            return {"found": False, "customers": [], "message": "No matching customer found."}
        return {"found": True, "customers": matches}

    def list_team_members(role_filter: str | None = None) -> dict[str, Any]:
        """List available staff and managers for task assignment and notifications."""
        t0 = time.perf_counter()
        members = session_members()
        rf = (role_filter or "").strip().upper()
        filtered = [
            m.model_dump(mode="json")
            for m in members
            if not rf or m.role.value == rf
        ]
        trace_sink.append(
            ToolTraceEntry(
                tool="list_team_members",
                args={"role_filter": role_filter},
                duration_ms=int((time.perf_counter() - t0) * 1000),
            )
        )
        return {"team_members": filtered}

    def get_recent_deliveries(
        order_id: str | None = None,
        customer_id: str | None = None,
        limit: int = 5,
    ) -> dict[str, Any]:
        """Fetch recent delivery records for an order or customer in the current session."""
        t0 = time.perf_counter()
        deliveries = session_deliveries()
        filtered = []
        for d in deliveries:
            if order_id and d.order_id != order_id:
                continue
            if customer_id and d.customer_id != customer_id:
                continue
            filtered.append(d.model_dump(mode="json"))
            if len(filtered) >= max(1, min(limit, 20)):
                break

        total_delivered = sum(d.delivered_quantity for d in deliveries if not order_id or d.order_id == order_id)
        trace_sink.append(
            ToolTraceEntry(
                tool="get_recent_deliveries",
                args={"order_id": order_id, "customer_id": customer_id, "limit": limit},
                duration_ms=int((time.perf_counter() - t0) * 1000),
            )
        )
        return {
            "deliveries": filtered,
            "total_delivered_for_order": total_delivered if order_id else None,
        }

    def check_delivery_policy(
        discrepancy_quantity: int | None = None,
        condition: str = "GOOD",
        customer_tier: str | None = None,
        order_id: str | None = None,
        delivered_quantity: int | None = None,
        temperature_exception: bool = False,
    ) -> dict[str, Any]:
        """Retrieve the SOP and eligible escalation recipients for a grounded order.

        Pass order_id, delivered_quantity and condition for a proposed delivery.
        Set temperature_exception only if the report explicitly describes a temperature exception.
        Without an order, the discrepancy and tier describe a generic policy only.
        """
        t0 = time.perf_counter()
        cond = condition.strip().upper()
        tier = (customer_tier or "").strip().upper()
        customer = None
        candidates = []
        if order_id is not None:
            order = next((o for o in session_orders() if o.order_id == order_id), None)
            if order is not None:
                customer = next(
                    (c for c in session_customers() if c.customer_id == order.customer_id), None
                )
            if order is None or customer is None or delivered_quantity is None or delivered_quantity < 0:
                result: dict[str, Any] = {
                    "resolved": False,
                    "message": "The order, customer or delivered quantity could not be grounded. Request clarification.",
                }
            else:
                tier = customer.tier.value
                discrepancy_quantity = max(
                    0, order.expected_quantity - delivered_total(order, session_deliveries())
                    - delivered_quantity,
                )
                candidates = escalation_recipients(customer, session_members())
        if order_id is None or (customer is not None and delivered_quantity is not None and delivered_quantity >= 0):
            policy = delivery_policy(discrepancy_quantity or 0, cond, tier, temperature_exception=temperature_exception)
            result = {
                "resolved": order_id is not None,
                "requires_manager_escalation": policy.requires_escalation,
                "recommended_severity": policy.severity,
                "recommended_follow_ups": list(policy.recommended_follow_ups),
                "policy_code": policy.code,
                "discrepancy_quantity": discrepancy_quantity,
                "eligible_escalation_recipients": [
                    {
                        "member_id": member.member_id,
                        "name": member.name,
                        "role": member.role.value,
                        "is_account_manager": customer is not None and member.member_id == customer.account_manager_id,
                    }
                    for member in candidates
                ],
            }
        trace_sink.append(
            ToolTraceEntry(
                tool="check_delivery_policy",
                args={
                    "order_id": order_id,
                    "delivered_quantity": delivered_quantity,
                    "discrepancy_quantity": discrepancy_quantity,
                    "condition": cond,
                    "customer_tier": tier,
                },
                duration_ms=int((time.perf_counter() - t0) * 1000),
            )
        )
        return result

    return [
        lookup_order,
        lookup_customer,
        list_team_members,
        get_recent_deliveries,
        check_delivery_policy,
    ]
