from __future__ import annotations

import copy
import threading
import uuid
from datetime import datetime, timezone
from typing import Any, Protocol

from google.cloud import firestore

from app.domain.exceptions import (
    DuplicateDeliveryError,
    SessionNotFoundError,
    WorkflowNotFoundError,
)
from app.domain.models import (
    AuditLog,
    Customer,
    DeliveryCondition,
    DeliveryRecord,
    DemoSession,
    ExecutionResult,
    FollowUpTask,
    NotificationRecord,
    Order,
    TaskStatus,
    TeamMember,
    WorkflowRun,
)
from app.modules.execution.duplicate_guard import (
    check_delivery_duplicate,
    delivery_lock_id,
)


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _validate_session_id(session_id: str) -> str:
    try:
        parsed = uuid.UUID(session_id, version=4)
    except ValueError as exc:
        raise SessionNotFoundError(session_id) from exc
    return str(parsed)


class SessionRepository(Protocol):
    def create_session(
        self,
        session: DemoSession,
        customers: list[Customer],
        orders: list[Order],
        team_members: list[TeamMember],
    ) -> DemoSession: ...

    def get_session(self, session_id: str) -> DemoSession: ...

    def reset_session(
        self,
        session_id: str,
        customers: list[Customer],
        orders: list[Order],
        team_members: list[TeamMember],
    ) -> DemoSession: ...

    def increment_workflow_count(self, session_id: str) -> None: ...

    def list_customers(self, session_id: str) -> list[Customer]: ...

    def list_orders(self, session_id: str) -> list[Order]: ...

    def list_team_members(self, session_id: str) -> list[TeamMember]: ...

    def save_workflow(self, session_id: str, workflow: WorkflowRun) -> WorkflowRun: ...

    def get_workflow(self, session_id: str, workflow_id: str) -> WorkflowRun: ...

    def list_workflows(self, session_id: str) -> list[WorkflowRun]: ...

    def list_deliveries(self, session_id: str) -> list[DeliveryRecord]: ...

    def list_tasks(self, session_id: str) -> list[FollowUpTask]: ...

    def update_task_status(
        self, session_id: str, task_id: str, status: TaskStatus
    ) -> FollowUpTask: ...

    def list_notifications(self, session_id: str) -> list[NotificationRecord]: ...

    def list_audit_logs(self, session_id: str) -> list[AuditLog]: ...

    def get_idempotency_result(
        self, session_id: str, idempotency_key: str
    ) -> ExecutionResult | None: ...

    def commit_execution(
        self,
        session_id: str,
        workflow: WorkflowRun,
        delivery: DeliveryRecord | None,
        tasks: list[FollowUpTask],
        notifications: list[NotificationRecord],
        audit_log: AuditLog,
        idempotency_key: str,
        result: ExecutionResult,
    ) -> None: ...


class InMemorySessionRepository:
    """Thread-safe in-memory repository mirroring Firestore subcollection isolation."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._sessions: dict[str, dict[str, Any]] = {}

    def _get_store(self, session_id: str) -> dict[str, Any]:
        sid = _validate_session_id(session_id)
        store = self._sessions.get(sid)
        if not store:
            raise SessionNotFoundError(sid)
        session: DemoSession = store["meta"]
        if session.expires_at <= _utc_now():
            raise SessionNotFoundError(sid)
        return store

    def create_session(
        self,
        session: DemoSession,
        customers: list[Customer],
        orders: list[Order],
        team_members: list[TeamMember],
    ) -> DemoSession:
        sid = _validate_session_id(session.session_id)
        with self._lock:
            self._sessions[sid] = {
                "meta": session,
                "customers": {c.customer_id: c for c in customers},
                "orders": {o.order_id: o for o in orders},
                "team_members": {m.member_id: m for m in team_members},
                "workflows": {},
                "delivery_records": {},
                "delivery_locks": {},
                "follow_up_tasks": {},
                "notifications": {},
                "audit_logs": {},
                "idempotency_keys": {},
            }
        return session

    def get_session(self, session_id: str) -> DemoSession:
        with self._lock:
            return copy.deepcopy(self._get_store(session_id)["meta"])

    def reset_session(
        self,
        session_id: str,
        customers: list[Customer],
        orders: list[Order],
        team_members: list[TeamMember],
    ) -> DemoSession:
        with self._lock:
            store = self._get_store(session_id)
            meta: DemoSession = store["meta"]
            meta.workflows_used = 0
            store["customers"] = {c.customer_id: c for c in customers}
            store["orders"] = {o.order_id: o for o in orders}
            store["team_members"] = {m.member_id: m for m in team_members}
            for col in (
                "workflows",
                "delivery_records",
                "delivery_locks",
                "follow_up_tasks",
                "notifications",
                "audit_logs",
                "idempotency_keys",
            ):
                store[col] = {}
            return copy.deepcopy(meta)

    def increment_workflow_count(self, session_id: str) -> None:
        with self._lock:
            store = self._get_store(session_id)
            store["meta"].workflows_used += 1

    def list_customers(self, session_id: str) -> list[Customer]:
        with self._lock:
            return [copy.deepcopy(c) for c in self._get_store(session_id)["customers"].values()]

    def list_orders(self, session_id: str) -> list[Order]:
        with self._lock:
            return [copy.deepcopy(o) for o in self._get_store(session_id)["orders"].values()]

    def list_team_members(self, session_id: str) -> list[TeamMember]:
        with self._lock:
            return [copy.deepcopy(m) for m in self._get_store(session_id)["team_members"].values()]

    def save_workflow(self, session_id: str, workflow: WorkflowRun) -> WorkflowRun:
        with self._lock:
            store = self._get_store(session_id)
            store["workflows"][workflow.workflow_id] = copy.deepcopy(workflow)
            return copy.deepcopy(workflow)

    def get_workflow(self, session_id: str, workflow_id: str) -> WorkflowRun:
        with self._lock:
            store = self._get_store(session_id)
            wf = store["workflows"].get(workflow_id)
            if not wf:
                raise WorkflowNotFoundError(workflow_id)
            return copy.deepcopy(wf)

    def list_workflows(self, session_id: str) -> list[WorkflowRun]:
        with self._lock:
            items = list(self._get_store(session_id)["workflows"].values())
            return sorted(
                [copy.deepcopy(i) for i in items],
                key=lambda x: x.created_at,
                reverse=True,
            )

    def list_deliveries(self, session_id: str) -> list[DeliveryRecord]:
        with self._lock:
            items = list(self._get_store(session_id)["delivery_records"].values())
            return sorted(
                [copy.deepcopy(i) for i in items],
                key=lambda x: x.created_at,
                reverse=True,
            )

    def list_tasks(self, session_id: str) -> list[FollowUpTask]:
        with self._lock:
            items = list(self._get_store(session_id)["follow_up_tasks"].values())
            return sorted(
                [copy.deepcopy(i) for i in items],
                key=lambda x: x.created_at,
                reverse=True,
            )

    def update_task_status(
        self, session_id: str, task_id: str, status: TaskStatus
    ) -> FollowUpTask:
        with self._lock:
            store = self._get_store(session_id)
            task = store["follow_up_tasks"].get(task_id)
            if not task:
                raise WorkflowNotFoundError(task_id)
            task.status = status
            return copy.deepcopy(task)

    def list_notifications(self, session_id: str) -> list[NotificationRecord]:
        with self._lock:
            items = list(self._get_store(session_id)["notifications"].values())
            return sorted(
                [copy.deepcopy(i) for i in items],
                key=lambda x: x.created_at,
                reverse=True,
            )

    def list_audit_logs(self, session_id: str) -> list[AuditLog]:
        with self._lock:
            items = list(self._get_store(session_id)["audit_logs"].values())
            return sorted(
                [copy.deepcopy(i) for i in items],
                key=lambda x: x.created_at,
                reverse=True,
            )

    def get_idempotency_result(
        self, session_id: str, idempotency_key: str
    ) -> ExecutionResult | None:
        with self._lock:
            store = self._get_store(session_id)
            res = store["idempotency_keys"].get(idempotency_key)
            return copy.deepcopy(res) if res else None

    def commit_execution(
        self,
        session_id: str,
        workflow: WorkflowRun,
        delivery: DeliveryRecord | None,
        tasks: list[FollowUpTask],
        notifications: list[NotificationRecord],
        audit_log: AuditLog,
        idempotency_key: str,
        result: ExecutionResult,
    ) -> None:
        with self._lock:
            store = self._get_store(session_id)
            if delivery:
                order = store["orders"].get(delivery.order_id)
                if order:
                    existing_deliveries = list(store["delivery_records"].values())
                    dup_reason = check_delivery_duplicate(
                        order=order,
                        delivered_quantity=delivery.delivered_quantity,
                        condition=delivery.condition,
                        existing_deliveries=existing_deliveries,
                    )
                    if dup_reason:
                        raise DuplicateDeliveryError(
                            dup_reason,
                            details={
                                "order_id": delivery.order_id,
                                "order_code": delivery.order_code,
                            },
                        )
                    lock_key = delivery_lock_id(
                        delivery.order_id,
                        delivery.delivered_quantity,
                        delivery.condition,
                    )
                    if (
                        delivery.condition != DeliveryCondition.GOOD
                        and lock_key in store["delivery_locks"]
                    ):
                        raise DuplicateDeliveryError(
                            f"Duplicate delivery lock already exists for {delivery.order_code}.",
                            details={"order_id": delivery.order_id},
                        )

            store["workflows"][workflow.workflow_id] = copy.deepcopy(workflow)
            if delivery:
                store["delivery_records"][delivery.delivery_id] = copy.deepcopy(delivery)
                order = store["orders"].get(delivery.order_id)
                if order:
                    order.status = delivery.status.value
                    order.delivered_total += delivery.delivered_quantity
                if delivery.condition != DeliveryCondition.GOOD:
                    lock_key = delivery_lock_id(
                        delivery.order_id,
                        delivery.delivered_quantity,
                        delivery.condition,
                    )
                    store["delivery_locks"][lock_key] = delivery.delivery_id
            for task in tasks:
                store["follow_up_tasks"][task.task_id] = copy.deepcopy(task)
            for notif in notifications:
                store["notifications"][notif.notification_id] = copy.deepcopy(notif)
            store["audit_logs"][audit_log.audit_id] = copy.deepcopy(audit_log)
            store["idempotency_keys"][idempotency_key] = copy.deepcopy(result)


class FirestoreSessionRepository:
    """Cloud Firestore Native repository strictly partitioned under demo_sessions/{session_id}."""

    def __init__(self, project: str | None = None, database: str = "(default)") -> None:
        self._client = firestore.Client(project=project or None, database=database)

    def _session_ref(self, session_id: str) -> firestore.DocumentReference:
        sid = _validate_session_id(session_id)
        return self._client.collection("demo_sessions").document(sid)

    def _ensure_session(self, session_id: str) -> DemoSession:
        doc = self._session_ref(session_id).get()
        if not doc.exists:
            raise SessionNotFoundError(session_id)
        session = DemoSession.model_validate(doc.to_dict())
        if session.expires_at <= _utc_now():
            raise SessionNotFoundError(session_id)
        return session

    def create_session(
        self,
        session: DemoSession,
        customers: list[Customer],
        orders: list[Order],
        team_members: list[TeamMember],
    ) -> DemoSession:
        ref = self._session_ref(session.session_id)
        batch = self._client.batch()
        batch.set(ref, session.model_dump(mode="json"))
        for c in customers:
            batch.set(ref.collection("customers").document(c.customer_id), c.model_dump(mode="json"))
        for o in orders:
            batch.set(ref.collection("orders").document(o.order_id), o.model_dump(mode="json"))
        for m in team_members:
            batch.set(ref.collection("team_members").document(m.member_id), m.model_dump(mode="json"))
        batch.commit()
        return session

    def get_session(self, session_id: str) -> DemoSession:
        return self._ensure_session(session_id)

    def reset_session(
        self,
        session_id: str,
        customers: list[Customer],
        orders: list[Order],
        team_members: list[TeamMember],
    ) -> DemoSession:
        session = self._ensure_session(session_id)
        ref = self._session_ref(session_id)
        for col in (
            "customers",
            "orders",
            "team_members",
            "workflows",
            "delivery_records",
            "delivery_locks",
            "follow_up_tasks",
            "notifications",
            "audit_logs",
            "idempotency_keys",
        ):
            docs = list(ref.collection(col).stream())
            for i in range(0, len(docs), 400):
                batch = self._client.batch()
                for d in docs[i : i + 400]:
                    batch.delete(d.reference)
                batch.commit()

        session.workflows_used = 0
        return self.create_session(session, customers, orders, team_members)

    def increment_workflow_count(self, session_id: str) -> None:
        self._ensure_session(session_id)
        self._session_ref(session_id).update({"workflows_used": firestore.Increment(1)})

    def list_customers(self, session_id: str) -> list[Customer]:
        self._ensure_session(session_id)
        docs = self._session_ref(session_id).collection("customers").stream()
        return [Customer.model_validate(d.to_dict()) for d in docs]

    def list_orders(self, session_id: str) -> list[Order]:
        self._ensure_session(session_id)
        docs = self._session_ref(session_id).collection("orders").stream()
        return [Order.model_validate(d.to_dict()) for d in docs]

    def list_team_members(self, session_id: str) -> list[TeamMember]:
        self._ensure_session(session_id)
        docs = self._session_ref(session_id).collection("team_members").stream()
        return [TeamMember.model_validate(d.to_dict()) for d in docs]

    def save_workflow(self, session_id: str, workflow: WorkflowRun) -> WorkflowRun:
        self._ensure_session(session_id)
        self._session_ref(session_id).collection("workflows").document(
            workflow.workflow_id
        ).set(workflow.model_dump(mode="json"))
        return workflow

    def get_workflow(self, session_id: str, workflow_id: str) -> WorkflowRun:
        self._ensure_session(session_id)
        doc = self._session_ref(session_id).collection("workflows").document(workflow_id).get()
        if not doc.exists:
            raise WorkflowNotFoundError(workflow_id)
        return WorkflowRun.model_validate(doc.to_dict())

    def list_workflows(self, session_id: str) -> list[WorkflowRun]:
        self._ensure_session(session_id)
        docs = (
            self._session_ref(session_id)
            .collection("workflows")
            .order_by("created_at", direction=firestore.Query.DESCENDING)
            .stream()
        )
        return [WorkflowRun.model_validate(d.to_dict()) for d in docs]

    def list_deliveries(self, session_id: str) -> list[DeliveryRecord]:
        self._ensure_session(session_id)
        docs = (
            self._session_ref(session_id)
            .collection("delivery_records")
            .order_by("created_at", direction=firestore.Query.DESCENDING)
            .stream()
        )
        return [DeliveryRecord.model_validate(d.to_dict()) for d in docs]

    def list_tasks(self, session_id: str) -> list[FollowUpTask]:
        self._ensure_session(session_id)
        docs = (
            self._session_ref(session_id)
            .collection("follow_up_tasks")
            .order_by("created_at", direction=firestore.Query.DESCENDING)
            .stream()
        )
        return [FollowUpTask.model_validate(d.to_dict()) for d in docs]

    def update_task_status(
        self, session_id: str, task_id: str, status: TaskStatus
    ) -> FollowUpTask:
        self._ensure_session(session_id)
        ref = self._session_ref(session_id).collection("follow_up_tasks").document(task_id)
        doc = ref.get()
        if not doc.exists:
            raise WorkflowNotFoundError(task_id)
        ref.update({"status": status.value})
        updated = doc.to_dict()
        updated["status"] = status.value
        return FollowUpTask.model_validate(updated)

    def list_notifications(self, session_id: str) -> list[NotificationRecord]:
        self._ensure_session(session_id)
        docs = (
            self._session_ref(session_id)
            .collection("notifications")
            .order_by("created_at", direction=firestore.Query.DESCENDING)
            .stream()
        )
        return [NotificationRecord.model_validate(d.to_dict()) for d in docs]

    def list_audit_logs(self, session_id: str) -> list[AuditLog]:
        self._ensure_session(session_id)
        docs = (
            self._session_ref(session_id)
            .collection("audit_logs")
            .order_by("created_at", direction=firestore.Query.DESCENDING)
            .stream()
        )
        return [AuditLog.model_validate(d.to_dict()) for d in docs]

    def get_idempotency_result(
        self, session_id: str, idempotency_key: str
    ) -> ExecutionResult | None:
        self._ensure_session(session_id)
        doc = (
            self._session_ref(session_id)
            .collection("idempotency_keys")
            .document(idempotency_key)
            .get()
        )
        if not doc.exists:
            return None
        return ExecutionResult.model_validate(doc.to_dict())

    def commit_execution(
        self,
        session_id: str,
        workflow: WorkflowRun,
        delivery: DeliveryRecord | None,
        tasks: list[FollowUpTask],
        notifications: list[NotificationRecord],
        audit_log: AuditLog,
        idempotency_key: str,
        result: ExecutionResult,
    ) -> None:
        self._ensure_session(session_id)
        ref = self._session_ref(session_id)
        transaction = self._client.transaction()

        @firestore.transactional
        def _txn(txn: firestore.Transaction) -> None:
            new_delivered_total: int | None = None
            lock_ref: firestore.DocumentReference | None = None

            if delivery:
                order_ref = ref.collection("orders").document(delivery.order_id)
                order_snap = order_ref.get(transaction=txn)
                if order_snap.exists:
                    order_obj = Order.model_validate(order_snap.to_dict())
                    if (
                        order_obj.delivered_total + delivery.delivered_quantity
                        > order_obj.expected_quantity
                    ):
                        raise DuplicateDeliveryError(
                            f"Over-delivery or duplicate detected: Order {order_obj.order_code} "
                            f"already has {order_obj.delivered_total}/{order_obj.expected_quantity} "
                            f"{order_obj.unit} recorded; adding {delivery.delivered_quantity} "
                            "would exceed expected quantity.",
                            details={
                                "order_id": delivery.order_id,
                                "order_code": order_obj.order_code,
                            },
                        )
                    new_delivered_total = (
                        order_obj.delivered_total + delivery.delivered_quantity
                    )

                if delivery.condition != DeliveryCondition.GOOD:
                    lock_key = delivery_lock_id(
                        delivery.order_id,
                        delivery.delivered_quantity,
                        delivery.condition,
                    )
                    lock_ref = ref.collection("delivery_locks").document(lock_key)
                    lock_snap = lock_ref.get(transaction=txn)
                    if lock_snap.exists:
                        raise DuplicateDeliveryError(
                            f"Duplicate delivery detected: Order {delivery.order_code} already "
                            f"has a committed {delivery.condition.value} delivery for "
                            f"{delivery.delivered_quantity} units.",
                            details={
                                "order_id": delivery.order_id,
                                "order_code": delivery.order_code,
                            },
                        )

            txn.set(
                ref.collection("workflows").document(workflow.workflow_id),
                workflow.model_dump(mode="json"),
            )
            if delivery:
                txn.set(
                    ref.collection("delivery_records").document(delivery.delivery_id),
                    delivery.model_dump(mode="json"),
                )
                order_update: dict[str, Any] = {"status": delivery.status.value}
                if new_delivered_total is not None:
                    order_update["delivered_total"] = new_delivered_total
                txn.update(
                    ref.collection("orders").document(delivery.order_id),
                    order_update,
                )
                if lock_ref is not None:
                    txn.set(
                        lock_ref,
                        {
                            "delivery_id": delivery.delivery_id,
                            "workflow_id": workflow.workflow_id,
                            "order_id": delivery.order_id,
                            "created_at": delivery.created_at.isoformat(),
                        },
                    )
            for task in tasks:
                txn.set(
                    ref.collection("follow_up_tasks").document(task.task_id),
                    task.model_dump(mode="json"),
                )
            for notif in notifications:
                txn.set(
                    ref.collection("notifications").document(notif.notification_id),
                    notif.model_dump(mode="json"),
                )
            txn.set(
                ref.collection("audit_logs").document(audit_log.audit_id),
                audit_log.model_dump(mode="json"),
            )
            txn.set(
                ref.collection("idempotency_keys").document(idempotency_key),
                result.model_dump(mode="json"),
            )

        _txn(transaction)
