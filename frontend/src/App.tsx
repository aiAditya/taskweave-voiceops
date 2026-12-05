import { useCallback, useEffect, useState } from "react";
import {
  approveWorkflow,
  clarifyWorkflow,
  ensureDemoSession,
  fetchAuditLogs,
  fetchDeliveries,
  fetchNotifications,
  fetchReferenceData,
  fetchTasks,
  rejectWorkflow,
  resetDemoSession,
  submitTextWorkflow,
  submitVoiceWorkflow,
  updateTaskStatus,
} from "./api/client";
import { DemoSessionBar } from "./components/DemoSessionBar";
import { PlanReviewCard } from "./components/PlanReviewCard";
import { RecordsDashboard } from "./components/RecordsDashboard";
import { VoiceRecorder } from "./components/VoiceRecorder";
import {
  AuditLog,
  DeliveryRecord,
  DemoSession,
  FollowUpTask,
  NotificationRecord,
  ProposedActionPlan,
  ReferenceData,
  TaskStatus,
  WorkflowRun,
} from "./types/workflow";

export function App() {
  const [session, setSession] = useState<DemoSession | null>(null);
  const [reference, setReference] = useState<ReferenceData | null>(null);
  const [activeWorkflow, setActiveWorkflow] = useState<WorkflowRun | null>(null);
  const [deliveries, setDeliveries] = useState<DeliveryRecord[]>([]);
  const [tasks, setTasks] = useState<FollowUpTask[]>([]);
  const [notifications, setNotifications] = useState<NotificationRecord[]>([]);
  const [auditLogs, setAuditLogs] = useState<AuditLog[]>([]);
  const [busy, setBusy] = useState(false);
  const [resetting, setResetting] = useState(false);
  const [banner, setBanner] = useState<{ type: "error" | "success"; text: string } | null>(null);

  const refreshAll = useCallback(async () => {
    const sess = await ensureDemoSession();
    const [ref, dels, tks, notifs, auds] = await Promise.all([
      fetchReferenceData(),
      fetchDeliveries(),
      fetchTasks(),
      fetchNotifications(),
      fetchAuditLogs(),
    ]);
    setSession(sess);
    setReference(ref);
    setDeliveries(dels);
    setTasks(tks);
    setNotifications(notifs);
    setAuditLogs(auds);
  }, []);

  useEffect(() => {
    refreshAll().catch((err) => {
      setBanner({ type: "error", text: err instanceof Error ? err.message : "Failed to initialize demo session." });
    });
  }, [refreshAll]);

  async function handleVoice(blob: Blob) {
    setBusy(true);
    setBanner(null);
    setActiveWorkflow(null);
    try {
      const wf = await submitVoiceWorkflow(blob);
      setActiveWorkflow(wf);
      await refreshAll();
    } catch (err) {
      setBanner({ type: "error", text: err instanceof Error ? err.message : "Voice planning failed." });
    } finally {
      setBusy(false);
    }
  }

  async function handleText(instruction: string) {
    setBusy(true);
    setBanner(null);
    setActiveWorkflow(null);
    try {
      const wf = await submitTextWorkflow(instruction);
      setActiveWorkflow(wf);
      await refreshAll();
    } catch (err) {
      setBanner({ type: "error", text: err instanceof Error ? err.message : "Text planning failed." });
    } finally {
      setBusy(false);
    }
  }

  async function handleClarify(workflowId: string, text: string) {
    setBusy(true);
    setBanner(null);
    try {
      const wf = await clarifyWorkflow(workflowId, text);
      setActiveWorkflow(wf);
      await refreshAll();
    } catch (err) {
      setBanner({ type: "error", text: err instanceof Error ? err.message : "Clarification failed." });
    } finally {
      setBusy(false);
    }
  }

  async function handleApprove(workflowId: string, editedPlan: ProposedActionPlan) {
    setBusy(true);
    setBanner(null);
    try {
      const idemKey = crypto.randomUUID();
      const res = await approveWorkflow(
        workflowId,
        idemKey,
        editedPlan,
        activeWorkflow?.plan_version,
        activeWorkflow?.plan_hash
      );
      setActiveWorkflow(null);
      await refreshAll();
      setBanner({
        type: "success",
        text: `Executed workflow ${res.workflow_id}: committed ${res.created_records.delivery_id ? "1 delivery, " : ""}${res.created_records.task_ids.length} task(s), and ${res.created_records.notification_ids.length} alert(s).`,
      });
    } catch (err) {
      setBanner({ type: "error", text: err instanceof Error ? err.message : "Execution failed." });
    } finally {
      setBusy(false);
    }
  }

  async function handleReject(workflowId: string) {
    setBusy(true);
    setBanner(null);
    try {
      await rejectWorkflow(workflowId, "Rejected by operator");
      setActiveWorkflow(null);
      setBanner({ type: "success", text: `Workflow ${workflowId} rejected. Zero records written.` });
    } catch (err) {
      setBanner({ type: "error", text: err instanceof Error ? err.message : "Reject failed." });
    } finally {
      setBusy(false);
    }
  }

  async function handleReset() {
    setResetting(true);
    setBanner(null);
    try {
      await resetDemoSession();
      setActiveWorkflow(null);
      await refreshAll();
      setBanner({ type: "success", text: "Demo session reset with fresh synthetic enterprise data." });
    } catch (err) {
      setBanner({ type: "error", text: err instanceof Error ? err.message : "Reset failed." });
    } finally {
      setResetting(false);
    }
  }

  async function handleToggleTask(taskId: string, status: TaskStatus) {
    try {
      await updateTaskStatus(taskId, status);
      setTasks(await fetchTasks());
    } catch (err) {
      setBanner({ type: "error", text: err instanceof Error ? err.message : "Task update failed." });
    }
  }

  return (
    <div className="min-h-screen bg-slate-950 text-slate-100">
      <DemoSessionBar
        session={session}
        resetting={resetting}
        onReset={handleReset}
        onRunSample={handleText}
        busy={busy}
      />

      <main className="mx-auto max-w-7xl space-y-6 px-4 py-6">
        {banner && (
          <div
            className={`rounded-xl border px-4 py-3 text-sm ${
              banner.type === "error"
                ? "border-rose-500/40 bg-rose-500/10 text-rose-200"
                : "border-emerald-500/40 bg-emerald-500/10 text-emerald-200"
            }`}
          >
            {banner.text}
          </div>
        )}

        <VoiceRecorder busy={busy} onSubmitVoice={handleVoice} onSubmitText={handleText} />

        {activeWorkflow && (
          <PlanReviewCard
            workflow={activeWorkflow}
            reference={reference}
            busy={busy}
            onApprove={handleApprove}
            onReject={handleReject}
            onClarify={handleClarify}
          />
        )}

        <RecordsDashboard
          deliveries={deliveries}
          tasks={tasks}
          notifications={notifications}
          auditLogs={auditLogs}
          reference={reference}
          onToggleTask={handleToggleTask}
        />

        {reference && (
          <section className="rounded-2xl border border-slate-800/80 bg-slate-900/40 p-4 text-xs text-slate-400">
            <span className="font-semibold text-slate-300">Seeded Synthetic Orders in Session:</span>{" "}
            {reference.orders
              .map((o) => `${o.order_code} (${o.customer_name}: ${o.expected_quantity} ${o.unit})`)
              .join(" · ")}
          </section>
        )}
      </main>
    </div>
  );
}

export default App;
