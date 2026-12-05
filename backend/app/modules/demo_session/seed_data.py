from app.domain.models import (
    Customer,
    CustomerTier,
    Order,
    TeamMember,
    TeamRole,
)


def get_seed_customers() -> list[Customer]:
    return [
        Customer(
            customer_id="cust_acme",
            name="Acme Logistics Corp",
            tier=CustomerTier.ENTERPRISE,
            account_manager_id="tm_sarah",
            sla_hours=4,
        ),
        Customer(
            customer_id="cust_northstar",
            name="Northstar Retail",
            tier=CustomerTier.ENTERPRISE,
            account_manager_id="tm_sarah",
            sla_hours=4,
        ),
        Customer(
            customer_id="cust_bluewave",
            name="BlueWave Pharma",
            tier=CustomerTier.ENTERPRISE,
            account_manager_id="tm_priya",
            sla_hours=2,
        ),
        Customer(
            customer_id="cust_metro",
            name="Metro Hardware",
            tier=CustomerTier.STANDARD,
            account_manager_id="tm_david",
            sla_hours=24,
        ),
    ]


def get_seed_orders() -> list[Order]:
    return [
        Order(
            order_id="ord_1042",
            order_code="ORD-1042",
            customer_id="cust_acme",
            customer_name="Acme Logistics Corp",
            expected_quantity=10,
            unit="pallets",
            item_summary="Industrial Cooling Units",
            scheduled_date="2026-12-06",
            status="IN_TRANSIT",
        ),
        Order(
            order_id="ord_1043",
            order_code="ORD-1043",
            customer_id="cust_northstar",
            customer_name="Northstar Retail",
            expected_quantity=24,
            unit="crates",
            item_summary="Smart POS Terminals",
            scheduled_date="2026-12-06",
            status="IN_TRANSIT",
        ),
        Order(
            order_id="ord_1044",
            order_code="ORD-1044",
            customer_id="cust_bluewave",
            customer_name="BlueWave Pharma",
            expected_quantity=6,
            unit="thermal containers",
            item_summary="Cold-Chain Vaccine Packs",
            scheduled_date="2026-12-06",
            status="IN_TRANSIT",
        ),
        Order(
            order_id="ord_1045",
            order_code="ORD-1045",
            customer_id="cust_metro",
            customer_name="Metro Hardware",
            expected_quantity=15,
            unit="boxes",
            item_summary="Heavy-Duty Fasteners",
            scheduled_date="2026-12-06",
            status="IN_TRANSIT",
        ),
        Order(
            order_id="ord_1046",
            order_code="ORD-1046",
            customer_id="cust_acme",
            customer_name="Acme Logistics Corp",
            expected_quantity=8,
            unit="pallets",
            item_summary="Backup Battery Arrays",
            scheduled_date="2026-12-06",
            status="IN_TRANSIT",
        ),
    ]


def get_seed_team_members() -> list[TeamMember]:
    return [
        TeamMember(
            member_id="tm_sarah",
            name="Sarah Chen",
            role=TeamRole.MANAGER,
            department="Operations",
            email="sarah.chen@taskweave.demo",
        ),
        TeamMember(
            member_id="tm_marcus",
            name="Marcus Vance",
            role=TeamRole.WAREHOUSE,
            department="Fulfillment",
            email="marcus.vance@taskweave.demo",
        ),
        TeamMember(
            member_id="tm_priya",
            name="Priya Nair",
            role=TeamRole.SUPPORT,
            department="Enterprise Support",
            email="priya.nair@taskweave.demo",
        ),
        TeamMember(
            member_id="tm_david",
            name="David Kim",
            role=TeamRole.DISPATCHER,
            department="Fleet Dispatch",
            email="david.kim@taskweave.demo",
        ),
    ]
