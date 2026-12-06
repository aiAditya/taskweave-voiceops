from __future__ import annotations

import copy
import hashlib
import threading
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Protocol

from google.cloud import firestore

from app.domain.exceptions import (
    DomainError,
    QuotaExceededError,
    SessionNotFoundError,
    WorkflowNotFoundError,
)
from app.domain.models import (
    AuditLog,
    Customer,
    DeliveryRecord,
    DemoSession,
    ExecutionResult,
    FollowUpTask,
    NotificationRecord,
    Order,
    SlackOutboxJob,
    TeamMember,
    WorkflowRun,
)
@dataclass(frozen=True)
class ExecutionSnapshot:
    workflow: WorkflowRun
    orders: list[Order]
    customers: list[Customer]
    team_members: list[TeamMember]
    deliveries: list[DeliveryRecord]


@dataclass(frozen=True)
class ExecutionWrite:
    workflow: WorkflowRun
    order: Order | None
    delivery: DeliveryRecord | None
    tasks: list[FollowUpTask]
    notifications: list[NotificationRecord]
    audit_log: AuditLog
    result: ExecutionResult
    slack_jobs: list[SlackOutboxJob]


class ApprovalReceipt(ExecutionResult):
    request_hash: str = ""


def _replay(
    receipt: ApprovalReceipt, workflow_id: str, request_hash: str
) -> ExecutionResult:
    if receipt.workflow_id != workflow_id or receipt.request_hash != request_hash:
        raise DomainError(
            "IDEMPOTENCY_CONFLICT",
            "This idempotency key is already bound to a different approval or a legacy receipt.",
            status_code=409,
        )
    return ExecutionResult.model_validate(
        receipt.model_dump(exclude={"request_hash"}) | {"idempotent_replay": True}
    )


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _notification_delivery_fields(job: SlackOutboxJob) -> dict[str, Any]:
    return {
        "status": job.status.value,
        "dispatch_attempts": job.attempts,
        "delivery_updated_at": _utc_now().isoformat(),
        "next_attempt_at": job.next_attempt_at.isoformat() if job.next_attempt_at else None,
        "sending_since": job.claimed_at.isoformat() if job.claim_id and job.claimed_at else None,
    }


def _validate_session_id(session_id: str) -> str:
    try:
        parsed = uuid.UUID(session_id)
    except ValueError as exc:
        raise SessionNotFoundError(session_id) from exc
    if parsed.version != 4:
        raise SessionNotFoundError(session_id)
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

    def start_planning(self, session_id: str, workflow: WorkflowRun) -> WorkflowRun: ...

    def list_customers(self, session_id: str) -> list[Customer]: ...

    def list_orders(self, session_id: str) -> list[Order]: ...

    def list_team_members(self, session_id: str) -> list[TeamMember]: ...

    def save_workflow(self, session_id: str, workflow: WorkflowRun) -> WorkflowRun: ...

    def get_workflow(self, session_id: str, workflow_id: str) -> WorkflowRun: ...

    def list_workflows(self, session_id: str) -> list[WorkflowRun]: ...

    def list_deliveries(self, session_id: str) -> list[DeliveryRecord]: ...

    def list_tasks(self, session_id: str) -> list[FollowUpTask]: ...

    def list_notifications(self, session_id: str) -> list[NotificationRecord]: ...

    def list_audit_logs(self, session_id: str) -> list[AuditLog]: ...

    def update_slack_job(
        self, session_id: str, workflow_id: str, notification_id: str,
        change: Callable[[SlackOutboxJob], SlackOutboxJob],
    ) -> SlackOutboxJob: ...

    def update_workflow(
        self, session_id: str, workflow_id: str, change: Callable[[WorkflowRun], WorkflowRun],
        *, count_invocation: bool = False,
    ) -> WorkflowRun: ...

    def commit_execution(
        self,
        session_id: str,
        workflow_id: str,
        idempotency_key: str,
        request_hash: str,
        prepare: Callable[[ExecutionSnapshot], ExecutionWrite],
    ) -> ExecutionResult: ...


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
                "follow_up_tasks": {},
                "notifications": {},
                "notification_outbox": {},
                "audit_logs": {},
                "idempotency_keys": {},
            }
        return session

    def get_session(self, session_id: str) -> DemoSession:
        with self._lock:
            return copy.deepcopy(self._get_store(session_id)["meta"])

    @staticmethod
    def _charge_invocation(session: DemoSession) -> None:
        if session.workflows_used >= session.max_workflows:
            raise QuotaExceededError(session.max_workflows)
        session.workflows_used += 1

    def start_planning(self, session_id: str, workflow: WorkflowRun) -> WorkflowRun:
        with self._lock:
            store = self._get_store(session_id)
            self._charge_invocation(store["meta"])
            store["workflows"][workflow.workflow_id] = copy.deepcopy(workflow)
            return workflow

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

    def update_slack_job(
        self, session_id: str, workflow_id: str, notification_id: str,
        change: Callable[[SlackOutboxJob], SlackOutboxJob],
    ) -> SlackOutboxJob:
        with self._lock:
            store = self._get_store(session_id)
            job = store["notification_outbox"].get(notification_id)
            if job is None or job.workflow_id != workflow_id:
                raise DomainError("SLACK_JOB_NOT_FOUND", "Slack notification was not found.", 404)
            updated = change(copy.deepcopy(job))
            if updated != job:
                store["notification_outbox"][notification_id] = copy.deepcopy(updated)
                notification = store["notifications"][notification_id]
                store["notifications"][notification_id] = NotificationRecord.model_validate(
                    notification.model_dump() | _notification_delivery_fields(updated)
                )
            return updated

    def update_workflow(
        self, session_id: str, workflow_id: str, change: Callable[[WorkflowRun], WorkflowRun],
        *, count_invocation: bool = False,
    ) -> WorkflowRun:
        with self._lock:
            store = self._get_store(session_id)
            updated = change(self.get_workflow(session_id, workflow_id))
            if count_invocation:
                self._charge_invocation(store["meta"])
            store["workflows"][workflow_id] = copy.deepcopy(updated)
            return updated

    def commit_execution(
        self,
        session_id: str,
        workflow_id: str,
        idempotency_key: str,
        request_hash: str,
        prepare: Callable[[ExecutionSnapshot], ExecutionWrite],
    ) -> ExecutionResult:
        with self._lock:
            store = self._get_store(session_id)
            receipt = store["idempotency_keys"].get(idempotency_key)
            if receipt is not None:
                return _replay(receipt, workflow_id, request_hash)
            write = prepare(ExecutionSnapshot(
                workflow=self.get_workflow(session_id, workflow_id),
                orders=self.list_orders(session_id),
                customers=self.list_customers(session_id),
                team_members=self.list_team_members(session_id),
                deliveries=self.list_deliveries(session_id),
            ))
            store["workflows"][workflow_id] = copy.deepcopy(write.workflow)
            if write.delivery is not None and write.order is not None:
                store["delivery_records"][write.delivery.delivery_id] = copy.deepcopy(write.delivery)
                store["orders"][write.order.order_id] = copy.deepcopy(write.order)
            for task in write.tasks:
                store["follow_up_tasks"][task.task_id] = copy.deepcopy(task)
            for notification in write.notifications:
                store["notifications"][notification.notification_id] = copy.deepcopy(notification)
            for job in write.slack_jobs:
                store["notification_outbox"][job.notification_id] = copy.deepcopy(job)
            store["audit_logs"][write.audit_log.audit_id] = copy.deepcopy(write.audit_log)
            store["idempotency_keys"][idempotency_key] = ApprovalReceipt(
                **write.result.model_dump(), request_hash=request_hash
            )
            return write.result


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

    @staticmethod
    def _charge_invocation(
        ref: firestore.DocumentReference, session: DemoSession, txn: firestore.Transaction
    ) -> None:
        if session.workflows_used >= session.max_workflows:
            raise QuotaExceededError(session.max_workflows)
        txn.update(ref, {"workflows_used": session.workflows_used + 1})

    def start_planning(self, session_id: str, workflow: WorkflowRun) -> WorkflowRun:
        ref = self._session_ref(session_id)

        @firestore.transactional
        def start(txn: firestore.Transaction) -> WorkflowRun:
            session = self._transaction_session(ref, session_id, txn)
            self._charge_invocation(ref, session, txn)
            txn.create(ref.collection("workflows").document(workflow.workflow_id), workflow.model_dump(mode="json"))
            return workflow

        return start(self._client.transaction())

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

    @staticmethod
    def _transaction_workflow(
        ref: firestore.DocumentReference, workflow_id: str, txn: firestore.Transaction
    ) -> WorkflowRun:
        snapshot = ref.collection("workflows").document(workflow_id).get(transaction=txn)
        if not snapshot.exists:
            raise WorkflowNotFoundError(workflow_id)
        return WorkflowRun.model_validate(snapshot.to_dict())

    @staticmethod
    def _transaction_session(
        ref: firestore.DocumentReference, session_id: str, txn: firestore.Transaction
    ) -> DemoSession:
        snapshot = ref.get(transaction=txn)
        if not snapshot.exists:
            raise SessionNotFoundError(session_id)
        session = DemoSession.model_validate(snapshot.to_dict())
        if session.expires_at <= _utc_now():
            raise SessionNotFoundError(session_id)
        return session

    def update_slack_job(
        self, session_id: str, workflow_id: str, notification_id: str,
        change: Callable[[SlackOutboxJob], SlackOutboxJob],
    ) -> SlackOutboxJob:
        ref = self._session_ref(session_id)
        job_ref = ref.collection("notification_outbox").document(notification_id)

        @firestore.transactional
        def update(txn: firestore.Transaction) -> SlackOutboxJob:
            self._transaction_session(ref, session_id, txn)
            snapshot = job_ref.get(transaction=txn)
            if not snapshot.exists:
                raise DomainError("SLACK_JOB_NOT_FOUND", "Slack notification was not found.", 404)
            job = SlackOutboxJob.model_validate(snapshot.to_dict())
            if job.workflow_id != workflow_id:
                raise DomainError("SLACK_JOB_NOT_FOUND", "Slack notification was not found.", 404)
            updated = change(job)
            if updated != job:
                txn.set(job_ref, updated.model_dump(mode="json"))
                txn.update(ref.collection("notifications").document(notification_id), _notification_delivery_fields(updated))
            return updated

        return update(self._client.transaction())

    def update_workflow(
        self, session_id: str, workflow_id: str, change: Callable[[WorkflowRun], WorkflowRun],
        *, count_invocation: bool = False,
    ) -> WorkflowRun:
        ref = self._session_ref(session_id)

        @firestore.transactional
        def update(txn: firestore.Transaction) -> WorkflowRun:
            session = self._transaction_session(ref, session_id, txn)
            current = self._transaction_workflow(ref, workflow_id, txn)
            updated = change(current)
            if count_invocation:
                self._charge_invocation(ref, session, txn)
            txn.set(ref.collection("workflows").document(workflow_id), updated.model_dump(mode="json"))
            return updated

        return update(self._client.transaction())

    def commit_execution(
        self,
        session_id: str,
        workflow_id: str,
        idempotency_key: str,
        request_hash: str,
        prepare: Callable[[ExecutionSnapshot], ExecutionWrite],
    ) -> ExecutionResult:
        ref = self._session_ref(session_id)
        keys = ref.collection("idempotency_keys")
        # Hash client keys for a safe, fixed-length Firestore document ID.
        key_ref = keys.document("v2_" + hashlib.sha256(idempotency_key.encode()).hexdigest())

        @firestore.transactional
        def execute(txn: firestore.Transaction) -> ExecutionResult:
            self._transaction_session(ref, session_id, txn)
            receipt = key_ref.get(transaction=txn)
            if receipt.exists:
                return _replay(ApprovalReceipt.model_validate(receipt.to_dict()), workflow_id, request_hash)
            if (
                "/" not in idempotency_key
                and idempotency_key not in {".", ".."}
                and not (idempotency_key.startswith("__") and idempotency_key.endswith("__"))
            ):
                legacy = keys.document(idempotency_key).get(transaction=txn)
                if legacy.exists and "request_hash" not in (legacy.to_dict() or {}):
                    return _replay(ApprovalReceipt.model_validate(legacy.to_dict()), workflow_id, request_hash)

            write = prepare(ExecutionSnapshot(
                workflow=self._transaction_workflow(ref, workflow_id, txn),
                orders=[Order.model_validate(doc.to_dict())
                        for doc in ref.collection("orders").stream(transaction=txn)],
                customers=[Customer.model_validate(doc.to_dict())
                           for doc in ref.collection("customers").stream(transaction=txn)],
                team_members=[TeamMember.model_validate(doc.to_dict())
                              for doc in ref.collection("team_members").stream(transaction=txn)],
                deliveries=[DeliveryRecord.model_validate(doc.to_dict())
                            for doc in ref.collection("delivery_records").stream(transaction=txn)],
            ))
            txn.set(ref.collection("workflows").document(workflow_id), write.workflow.model_dump(mode="json"))
            if write.delivery is not None and write.order is not None:
                txn.set(ref.collection("delivery_records").document(write.delivery.delivery_id),
                        write.delivery.model_dump(mode="json"))
                txn.set(ref.collection("orders").document(write.order.order_id), write.order.model_dump(mode="json"))
            for task in write.tasks:
                txn.set(ref.collection("follow_up_tasks").document(task.task_id), task.model_dump(mode="json"))
            for notification in write.notifications:
                txn.set(ref.collection("notifications").document(notification.notification_id),
                        notification.model_dump(mode="json"))
            for job in write.slack_jobs:
                txn.create(ref.collection("notification_outbox").document(job.notification_id),
                           job.model_dump(mode="json"))
            txn.set(ref.collection("audit_logs").document(write.audit_log.audit_id),
                    write.audit_log.model_dump(mode="json"))
            receipt_data = ApprovalReceipt(**write.result.model_dump(), request_hash=request_hash)
            txn.set(key_ref, receipt_data.model_dump(mode="json"))
            return write.result

        return execute(self._client.transaction())
