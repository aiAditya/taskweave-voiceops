import { connectSlackOperator, disconnectSlackOperator, slackOperatorStatus } from "../api/client";
import { Activity, ArrowUpRight, Bell, CheckCircle2, ClipboardCheck, Package, Plug, Send } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import type { FormEvent, ReactNode } from "react";
import type { AuditLog, DeliveryRecord, FollowUpTask, NotificationRecord, ReferenceData, SlackDispatchResult, WorkflowRun } from "../types/workflow";

export type RecordView = "deliveries" | "tasks" | "notifications" | "audit";

const label: Record<string, string> = {
  deliveries: "Delivery records", tasks: "Follow-up tasks", notifications: "Manager alerts", audit: "Audit logs",
  SENT_SIMULATED: "Simulated", PENDING: "Pending", SENT: "Sent to Slack channel",
  FAILED: "Failed", UNKNOWN: "Unknown", DELIVERED: "Completed",
};

export function Status({ value }: { value: string }) {
  const tone = ["SENT", "DELIVERED", "DONE"].includes(value) ? "bg-emerald-400/10 text-emerald-300"
    : ["FAILED", "DAMAGED", "REFUSED"].includes(value) ? "bg-rose-400/10 text-rose-300"
    : ["PENDING", "UNKNOWN", "PARTIAL", "Sending"].includes(value) ? "bg-amber-400/10 text-amber-200"
    : "bg-indigo-400/10 text-indigo-200";
  return <span className={"inline-flex rounded-full px-2.5 py-1 text-xs font-medium " + tone}>{label[value] ?? value}</span>;
}

interface Records {
  deliveries: DeliveryRecord[];
  tasks: FollowUpTask[];
  notifications: NotificationRecord[];
  auditLogs: AuditLog[];
}

export function Overview({ deliveries, tasks, notifications, auditLogs, onVoice }: Records & { onVoice: () => void }) {
  const metrics = [
    ["Total deliveries", deliveries.length, Package],
    ["Completed deliveries", deliveries.filter((d) => d.status === "DELIVERED").length, CheckCircle2],
    ["Partial deliveries", deliveries.filter((d) => d.status === "PARTIAL").length, Package],
    ["Damaged deliveries", deliveries.filter((d) => d.condition === "DAMAGED").length, Package],
    ["Follow-up tasks", tasks.length, ClipboardCheck],
    ["Manager alerts", notifications.length, Bell],
    ["Executed workflows", new Set(auditLogs.filter((a) => a.action === "PLAN_EXECUTED").map((a) => a.workflow_id)).size, Activity],
  ] as const;
  return <div className="space-y-5">
    <section className="panel voice-panel flex flex-wrap items-center justify-between gap-5 p-6 sm:p-8">
      <div><h2 className="text-2xl font-semibold tracking-tight sm:text-3xl">Manage delivery operations</h2>
        <p className="mt-2 text-sm text-slate-300">Record an update, review the plan, then approve the records for this demo session.</p></div>
      <button className="primary-action" type="button" onClick={onVoice}>Open AI Voice Agent <ArrowUpRight size={16} /></button>
    </section>
    <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
      {metrics.map(([title, value, Icon]) => <section key={title} className="panel p-4 sm:p-5">
        <Icon className="mb-3 text-indigo-300" size={18} aria-hidden="true" />
        <p className="text-2xl font-semibold tabular-nums sm:text-3xl">{value}</p>
        <h2 className="mt-1 text-sm text-slate-300">{title}</h2>
      </section>)}
    </div>
    <section className="panel p-5"><h2 className="text-base font-semibold">Recent activity</h2>
      {auditLogs.length === 0 ? <p className="mt-3 text-sm text-slate-400">Approved workflows will appear here.</p>
        : <ul className="mt-3 divide-y divide-slate-800">{auditLogs.slice(0, 5).map((event) => <li key={event.audit_id}
            className="flex flex-wrap items-center justify-between gap-2 py-3 text-sm">
            <span>{event.action === "PLAN_EXECUTED" ? "Workflow executed" : event.action}<small className="ml-2 text-slate-400">{event.workflow_id}</small></span>
            <time className="text-slate-400" dateTime={event.created_at}>{new Date(event.created_at).toLocaleString()}</time>
          </li>)}</ul>}
    </section>
  </div>;
}

type Row = { id: string; title: string; detail: string; status: string; timestamp: string; extra?: string; pendingSlack?: boolean };

function stamp(value: string) { return new Date(value).toLocaleString(); }

export function RecordViewPanel({
  view, deliveries, tasks, notifications, auditLogs, reference, busy, onRefresh,
}: Records & { view: RecordView; reference: ReferenceData | null; busy: boolean; onRefresh: () => void }) {
  const [query, setQuery] = useState("");
  const [filter, setFilter] = useState("");
  const people = new Map(reference?.team_members.map((m) => [m.member_id, m.name]));
  const orders = new Map(deliveries.map((d) => [d.workflow_id, d.order_code]));
  const rows: Record<RecordView, Row[]> = {
    deliveries: deliveries.map((d) => ({
      id: d.delivery_id, title: d.order_code + " · " + d.customer_name, status: d.status,
      detail: d.delivered_quantity + "/" + d.expected_quantity + " delivered · " + d.discrepancy_quantity + " short · " + d.condition,
      timestamp: d.created_at, extra: d.notes,
    })),
    tasks: tasks.map((t) => ({
      id: t.task_id, title: t.title, status: t.status, timestamp: t.created_at,
      detail: [orders.get(t.workflow_id), people.get(t.assignee_id) ?? t.assignee_id, t.priority, "Due " + stamp(t.due_at)].filter(Boolean).join(" · "),
      extra: t.description,
    })),
    notifications: notifications.map((n) => ({
      id: n.notification_id, title: n.subject, status: n.status, timestamp: n.created_at,
      pendingSlack: n.channel === "SLACK" && n.status === "PENDING",
      detail: [orders.get(n.workflow_id), {
        SLACK: "Slack channel", SLACK_SIMULATED: "Slack (simulated)",
        EMAIL_SIMULATED: "Email (simulated)", IN_APP_ALERT: "In-app alert",
      }[n.channel],
        "Plan recipient: " + (people.get(n.recipient_id) ?? n.recipient_id), n.severity].filter(Boolean).join(" · "),
      extra: n.message,
    })),
    audit: auditLogs.map((a) => ({
      id: a.audit_id, title: a.action, status: a.action, timestamp: a.created_at,
      detail: [orders.get(a.workflow_id), a.workflow_id, a.actor].filter(Boolean).join(" · "),
    })),
  };
  const collection = rows[view];
  const shown = collection.filter((row) => (!filter || row.status === filter)
    && [row.title, row.detail, row.extra, row.id].join(" ").toLowerCase().includes(query.trim().toLowerCase()));
  return <section className="panel p-5" aria-busy={busy}>
    <div className="flex flex-wrap items-center justify-between gap-3">
      <h2 className="font-semibold">{label[view]} <span className="ml-1 text-sm font-normal text-slate-400">{collection.length}</span></h2>
      <button type="button" className="secondary-action" disabled={busy} onClick={onRefresh}>{busy ? "Refreshing..." : "Refresh records"}</button>
    </div>
    <div className="my-4 flex flex-col gap-2 sm:flex-row">
      <input type="search" aria-label={"Search " + label[view]} placeholder={"Search " + label[view].toLowerCase()} value={query} onChange={(e) => setQuery(e.target.value)} className="console-input flex-1" />
      <select aria-label="Filter status" value={filter} onChange={(e) => setFilter(e.target.value)} className="console-input">
        <option value="">All statuses</option>
        {[...new Set(collection.map((row) => row.status))].sort().map((status) =>
          <option key={status} value={status}>{label[status] ?? status}</option>)}
      </select>
    </div>
    {shown.length === 0 ? <p role="status" className="rounded-xl border border-dashed border-slate-700 p-5 text-sm text-slate-400">
      {busy ? "Loading records..." : collection.length ? "No records match these filters." : "No committed records in this session."}</p>
      : <ul className="space-y-2">{shown.map((row) => <li key={row.id} className="rounded-xl border border-slate-800 bg-slate-950/50 p-4">
        <div className="flex flex-wrap items-start justify-between gap-2"><h3 className="min-w-0 break-words text-sm font-semibold">{row.title}</h3><Status value={row.status} /></div>
        <p className="mt-1 text-sm text-slate-300">{row.detail}</p>
        {row.extra && <p className="mt-1 whitespace-pre-wrap break-words text-sm text-slate-400">{row.extra}</p>}
        <time className="mt-2 block text-xs text-slate-400" dateTime={row.timestamp}>{stamp(row.timestamp)}</time>
        {row.pendingSlack && <a href="#integrations" className="secondary-action mt-3">Open Slack Integrations</a>}
      </li>)}</ul>}
  </section>;
}

export function WorkflowActivity({ workflow, stage, execution, notifications }: {
  workflow: WorkflowRun | null; stage: "uploading" | "processing" | null;
  execution: AuditLog | null; notifications: NotificationRecord[];
}) {
  const events: ReactNode[] = [];
  if (stage === "uploading") events.push("Uploading voice recording");
  if (stage === "processing") events.push("Audio uploaded · awaiting plan");
  if (workflow) {
    if (workflow.initial_voice_timing) events.push("Voice received");
    if (workflow.proposed_plan) events.push("Gemini returned a proposed plan");
    if (workflow.tool_trace.length) events.push("ADK context retrieval · " + workflow.tool_trace.length + " read-only tool calls");
    if (workflow.validation_result) events.push(workflow.validation_result.valid ? "Deterministic policy validation passed" : "Deterministic checks flagged issues");
    if (workflow.status === "NEEDS_CLARIFICATION") events.push("Operator clarification requested");
    if (workflow.status === "AWAITING_APPROVAL") events.push("Awaiting human approval");
  } else if (execution && !stage) {
    events.push("Execution committed · " + execution.workflow_id);
    const linked = notifications.filter((n) => n.workflow_id === execution.workflow_id);
    if (linked.some((n) => n.status === "PENDING")) events.push("Slack notification queued");
    if (linked.some((n) => n.channel === "SLACK" && n.status === "SENT")) events.push("Notification sent to Slack channel");
    if (linked.some((n) => n.status === "SENT_SIMULATED")) events.push("Simulated notification recorded");
  }
  return <section className="panel p-5">
    <h2 className="flex items-center gap-2 font-semibold"><Activity size={17} className="text-indigo-300" aria-hidden="true" /> Workflow activity</h2>
    {events.length ? <ol className="ml-2 mt-4 space-y-3 border-l border-indigo-400/30 pl-4 text-sm text-slate-300">
      {events.map((event, index) => <li key={index}>{event}</li>)}</ol>
      : <p className="mt-3 text-sm text-slate-400">Activity will appear after you submit a report.</p>}
  </section>;
}

export function SlackOperatorPanel({ sessionId, notifications, disabled, onDispatch, onRefresh }: {
  sessionId: string; notifications: NotificationRecord[]; disabled: boolean; onRefresh: () => void;
  onDispatch: (notification: NotificationRecord, csrf: string) => Promise<SlackDispatchResult>;
}) {
  const [active, setActive] = useState<string | null>(null);
  const lock = useRef(false);
  const [feedback, setFeedback] = useState<{ error: boolean; text: string } | null>(null);
  const live = notifications.filter((n) => n.channel === "SLACK");

  const [authorization, setAuthorization] = useState<{ available: boolean; csrf_token: string | null } | null>(null);
  const [authBusy, setAuthBusy] = useState(false);
  const csrf = authorization?.csrf_token;

  useEffect(() => {
    let current = true;
    slackOperatorStatus(sessionId).then((status) => {
      if (current) setAuthorization(status);
    }).catch(() => {
      if (current) setFeedback({ error: true, text: "Could not check Slack operator access." });
    });
    return () => { current = false; };
  }, [sessionId]);

  async function changeConnection(event?: FormEvent<HTMLFormElement>) {
    event?.preventDefault();
    if (disabled || lock.current) return;
    const input = event?.currentTarget.elements.namedItem("operatorCredential");
    const token = input instanceof HTMLInputElement ? input.value : null;
    if (input instanceof HTMLInputElement) input.value = "";
    lock.current = true;
    setAuthBusy(true);
    setFeedback(null);
    try {
      if (token) {
        const connected = await connectSlackOperator(sessionId, token);
        setAuthorization({ available: true, csrf_token: connected.csrf_token });
      } else if (csrf) {
        await disconnectSlackOperator(sessionId, csrf);
        setAuthorization({ available: true, csrf_token: null });
      }
    } catch (error) {
      setFeedback({ error: true, text: error instanceof Error ? error.message : "Could not update Slack operator access." });
      try { setAuthorization(await slackOperatorStatus(sessionId)); } catch { /* Keep previous status if offline. */ }
    } finally {
      setAuthBusy(false);
      lock.current = false;
    }
  }

  async function send(notification: NotificationRecord) {
    if (disabled || lock.current || !csrf) return;
    lock.current = true;
    setActive(notification.notification_id);
    setFeedback(null);
    try {
      const outcome = await onDispatch(notification, csrf);
      setFeedback({ error: outcome.status === "FAILED" || outcome.status === "UNKNOWN", text:
        outcome.status === "UNKNOWN" ? "Delivery uncertain. Reconcile by notification ID in Slack."
          : outcome.status === "FAILED" ? "Slack delivery failed."
          : outcome.status === "SENT" ? "Sent to the configured Slack channel."
          : outcome.next_attempt_at ? "Pending until " + stamp(outcome.next_attempt_at) + "." : "Already being dispatched." });
    } catch (error) {
      setFeedback({ error: true, text: error instanceof Error ? error.message : "Could not dispatch Slack notification." });
      try { setAuthorization(await slackOperatorStatus(sessionId)); } catch { /* Keep previous status if offline. */ }
    } finally {
      lock.current = false;
      setActive(null);
    }
  }

  return <section className="panel p-5">
    <div className="flex flex-wrap items-center justify-between gap-3">
      <h2 className="flex items-center gap-2 font-semibold"><Plug size={18} className="text-indigo-300" aria-hidden="true" /> Slack operator dispatch</h2>
      <button type="button" className="secondary-action" disabled={disabled || !!active} onClick={onRefresh}>Refresh status</button>
    </div>
    <p className="mt-2 text-sm text-slate-400">Approved live notifications go to the configured Slack channel.</p>
    <div className="mt-4">
      {authorization?.available ? csrf ? (
        <div className="flex flex-wrap items-center gap-4">
          <span role="status" className="text-sm font-medium text-emerald-300">Operator connected</span>
          <button type="button" className="secondary-action" disabled={disabled || authBusy || !!active}
            onClick={() => void changeConnection()}>Disconnect</button>
        </div>
      ) : (
        <form autoComplete="off" className="flex flex-wrap gap-4" onSubmit={(event) => void changeConnection(event)}>
          <input type="password" autoComplete="off" name="operatorCredential" aria-label="Slack operator credential"
            placeholder="Operator credential" required className="console-input" disabled={disabled || authBusy} />
          <button type="submit" className="primary-action" disabled={disabled || authBusy}>Connect operator access</button>
        </form>
      ) : authorization && <p className="text-sm text-slate-400">Slack delivery is simulated in this environment.</p>}
    </div>
    {feedback && <p role={feedback.error ? "alert" : "status"} className={feedback.error ? "mt-3 text-rose-300" : "mt-3 text-slate-200"}>{feedback.text}</p>}
    {!live.length && <p className="mt-4 rounded-xl border border-dashed border-slate-700 p-4 text-sm text-slate-400">No Slack notifications are queued for this session. Approved Slack alerts appear here in live mode and require an operator to send them.</p>}
    <div className="mt-4 space-y-3">{live.map((notice) => <article key={notice.notification_id} className="rounded-xl border border-slate-800 bg-slate-950/50 p-4">
      <div className="flex flex-wrap justify-between gap-2"><h3 className="font-semibold">{notice.subject}</h3>
        <Status value={active === notice.notification_id || (notice.sending_since && Date.now() - Date.parse(notice.sending_since) < 45_000)
          ? "Sending" : notice.status} /></div>
      <p className="mt-1 break-all text-xs text-slate-400">{notice.workflow_id} · {notice.notification_id}</p>
      <p className="mt-2 text-sm text-slate-300">Approved {stamp(notice.created_at)}
        {notice.dispatch_attempts != null ? " · Attempts: " + notice.dispatch_attempts : ""}
        {notice.delivery_updated_at ? " · Updated " + stamp(notice.delivery_updated_at) : ""}</p>
      {notice.next_attempt_at && notice.status === "PENDING" && <p className="mt-1 text-sm text-amber-200">Retry after {stamp(notice.next_attempt_at)}</p>}
      {notice.status === "PENDING" && <button type="button" className="primary-action mt-4"
        disabled={disabled || !!active || authBusy || !csrf} onClick={() => void send(notice)}>
        <Send size={15} aria-hidden="true" /> Send to Slack
      </button>}
    </article>)}</div>
  </section>;
}
