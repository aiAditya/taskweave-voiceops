import { Bell, CheckSquare, ClipboardList, PackageCheck } from "lucide-react";
import { useState } from "react";
import {
  AuditLog,
  DeliveryRecord,
  FollowUpTask,
  NotificationRecord,
  ReferenceData,
} from "../types/workflow";

interface Props {
  deliveries: DeliveryRecord[];
  tasks: FollowUpTask[];
  notifications: NotificationRecord[];
  refreshing: boolean;
  onRefresh: () => void;
  auditLogs: AuditLog[];
  reference: ReferenceData | null;
}

type TabKey = "deliveries" | "tasks" | "notifications" | "audit";

export function RecordsDashboard({
  deliveries,
  tasks,
  notifications,
  refreshing,
  onRefresh,
  auditLogs,
  reference,
}: Props) {
  const [tab, setTab] = useState<TabKey>("deliveries");
  const memberName = (id: string) =>
    reference?.team_members.find((m) => m.member_id === id)?.name ?? id;

  const tabs: { key: TabKey; label: string; count: number; icon: React.ReactNode }[] = [
    { key: "deliveries", label: "Deliveries", count: deliveries.length, icon: <PackageCheck className="h-4 w-4" /> },
    { key: "tasks", label: "Follow-Up Tasks", count: tasks.length, icon: <CheckSquare className="h-4 w-4" /> },
    { key: "notifications", label: "Manager Alerts", count: notifications.length, icon: <Bell className="h-4 w-4" /> },
    { key: "audit", label: "Audit Log", count: auditLogs.length, icon: <ClipboardList className="h-4 w-4" /> },
  ];

  return (
    <section className="rounded-2xl border border-slate-800 bg-slate-900/70 p-5 shadow-xl">
      <div className="flex flex-wrap items-center justify-between gap-3 border-b border-slate-800 pb-3">
        <h2 className="text-base font-semibold text-white">
          3. Committed Session Records (Deterministic Store)
        </h2>
        <div className="flex flex-wrap gap-1.5">
          {tabs.map((t) => (
            <button
              key={t.key}
              type="button"
              onClick={() => setTab(t.key)}
              className={`inline-flex items-center gap-1.5 rounded-lg px-3 py-1.5 text-xs font-medium transition ${
                tab === t.key
                  ? "bg-indigo-600 text-white"
                  : "bg-slate-800/80 text-slate-300 hover:bg-slate-700"
              }`}
            >
              {t.icon}
              {t.label}
              <span className="rounded-full bg-black/25 px-1.5 py-0.5 text-[10px]">
                {t.count}
              </span>
            </button>
          ))}
        </div>
      </div>

      <div className="mt-4">
        {tab === "deliveries" && (
          <div className="space-y-2.5">
            {deliveries.length === 0 && (
              <p className="text-xs text-slate-500">
                No committed delivery records yet. Approve a plan above to commit records.
              </p>
            )}
            {deliveries.map((d) => (
              <div
                key={d.delivery_id}
                className="flex flex-col justify-between gap-2 rounded-xl border border-slate-800 bg-slate-950/60 p-3.5 text-xs sm:flex-row sm:items-center"
              >
                <div>
                  <div className="flex items-center gap-2">
                    <span className="font-semibold text-white">{d.order_code}</span>
                    <span className="text-slate-400">· {d.customer_name}</span>
                    <span className="rounded-full bg-indigo-500/20 px-2 py-0.5 text-[11px] font-medium text-indigo-300">
                      {d.status}
                    </span>
                  </div>
                  <p className="mt-1 text-slate-400">{d.notes}</p>
                </div>
                <div className="text-right font-mono text-slate-300">
                  {d.delivered_quantity}/{d.expected_quantity} delivered
                  {d.discrepancy_quantity > 0 && (
                    <span className="ml-2 text-amber-400">({d.discrepancy_quantity} short)</span>
                  )}
                </div>
              </div>
            ))}
          </div>
        )}

        {tab === "tasks" && (
          <div className="space-y-2.5">
            {tasks.length === 0 && (
              <p className="text-xs text-slate-500">No follow-up tasks created yet.</p>
            )}
            {tasks.map((t) => (
              <div
                key={t.task_id}
                className="flex flex-col justify-between gap-2 rounded-xl border border-slate-800 bg-slate-950/60 p-3.5 text-xs sm:flex-row sm:items-center"
              >
                <div>
                  <div className="flex items-center gap-2">
                    <span className="font-semibold text-white">{t.title}</span>
                    <span className="rounded bg-slate-800 px-1.5 py-0.5 text-[10px] text-amber-300">
                      {t.priority}
                    </span>
                  </div>
                  <p className="mt-1 text-slate-400">
                    Assignee: {memberName(t.assignee_id)} · Due:{" "}
                    {new Date(t.due_at).toLocaleString()}
                  </p>
                </div>
                <span className="text-xs text-slate-300">{t.status}</span>
              </div>
            ))}
          </div>
        )}

        {tab === "notifications" && (
          <div className="space-y-2.5">
            <button type="button" disabled={refreshing} onClick={onRefresh}
              className="rounded-lg border border-slate-700 px-3 py-1.5 text-xs text-slate-200 disabled:opacity-50">
              Refresh delivery status
            </button>
            {notifications.length === 0 && (
              <p className="text-xs text-slate-500">No approved notifications yet.</p>
            )}
            {notifications.map((n) => (
              <div
                key={n.notification_id}
                className="rounded-xl border border-slate-800 bg-slate-950/60 p-3.5 text-xs"
              >
                <div className="flex items-center justify-between">
                  <span className="font-semibold text-white">{n.subject}</span>
                  <span className="rounded-full bg-emerald-500/15 px-2 py-0.5 text-[10px] text-emerald-300">
                    {n.channel === "SLACK" ? "Slack live" : n.channel === "SLACK_SIMULATED" ? "Slack simulated" : n.channel} · {n.severity}
                  </span>
                </div>
                <p className="mt-1 text-slate-300">{n.message}</p>
                <p className="mt-1 text-[11px] text-slate-500">
                  {n.channel === "SLACK" ? "Plan recipient" : "To"}: {memberName(n.recipient_id)} · Status: {n.status === "SENT_SIMULATED" ? "Simulated"
                    : n.status === "PENDING" ? "Pending operator dispatch"
                    : n.status === "SENT" ? "Delivered to Slack"
                    : n.status === "UNKNOWN" ? "Delivery uncertain"
                    : n.status === "FAILED" ? "Delivery failed" : n.status}
                </p>
              </div>
            ))}
          </div>
        )}

        {tab === "audit" && (
          <div className="space-y-2">
            {auditLogs.length === 0 && (
              <p className="text-xs text-slate-500">No audit events recorded yet.</p>
            )}
            {auditLogs.map((a) => (
              <div
                key={a.audit_id}
                className="flex flex-col justify-between gap-1 rounded-xl border border-slate-800 bg-slate-950/60 p-3 font-mono text-[11px] text-slate-300 sm:flex-row sm:items-center"
              >
                <span>
                  <span className="text-emerald-400">{a.action}</span> · workflow={a.workflow_id} · actor={a.actor}
                </span>
                <span className="text-slate-500">
                  {new Date(a.created_at).toLocaleTimeString()}
                </span>
              </div>
            ))}
          </div>
        )}
      </div>
    </section>
  );
}
