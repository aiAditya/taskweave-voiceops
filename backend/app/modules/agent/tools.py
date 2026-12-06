import time
from typing import Any, Callable

from app.domain.models import ToolTraceEntry
from app.domain.order_codes import normalize_order_code
from app.modules.validation.service import requires_manager_escalation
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

    def lookup_order(
        order_code: str | None = None,
        customer_name: str | None = None,
    ) -> dict[str, Any]:
        """Look up synthetic orders by order code (e.g. ORD-1042) or customer name."""
        t0 = time.perf_counter()
        orders = repo.list_orders(session_id)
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
        customers = repo.list_customers(session_id)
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
        members = repo.list_team_members(session_id)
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
        deliveries = repo.list_deliveries(session_id)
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
        discrepancy_quantity: int,
        condition: str,
        customer_tier: str,
    ) -> dict[str, Any]:
        """Evaluate deterministic company SOPs for discrepancies, damage, and escalations."""
        t0 = time.perf_counter()
        cond = condition.strip().upper()
        tier = customer_tier.strip().upper()

        requires_escalation = requires_manager_escalation(discrepancy_quantity, cond, tier)
        if cond == "REFUSED" or (tier == "ENTERPRISE" and discrepancy_quantity > 0):
            severity = "HIGH"
            policy_code = "SOP-SHORTAGE-ENT-01"
            follow_ups = ["Create replacement/credit review task within 4h Enterprise SLA"]
        elif requires_escalation:
            severity = "WARNING"
            policy_code = "SOP-DISCREPANCY-STD-02"
            follow_ups = ["Create warehouse inspection follow-up task within 24h"]
        else:
            severity = "INFO"
            policy_code = "SOP-STANDARD-DELIVERY"
            follow_ups = []

        trace_sink.append(
            ToolTraceEntry(
                tool="check_delivery_policy",
                args={
                    "discrepancy_quantity": discrepancy_quantity,
                    "condition": condition,
                    "customer_tier": customer_tier,
                },
                duration_ms=int((time.perf_counter() - t0) * 1000),
            )
        )
        return {
            "requires_manager_escalation": requires_escalation,
            "recommended_severity": severity,
            "recommended_follow_ups": follow_ups,
            "policy_code": policy_code,
        }

    return [
        lookup_order,
        lookup_customer,
        list_team_members,
        get_recent_deliveries,
        check_delivery_policy,
    ]
