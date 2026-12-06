import { useCallback, useEffect, useRef, useState } from "react";
import {
  approveWorkflow,
  clarifyWorkflow,
  ensureDemoSession,
  fetchAuditLogs,
  fetchDeliveries,
  fetchDemoSession,
  getStoredSessionId,
  fetchNotifications,
  fetchReferenceData,
  fetchTasks,
  rejectWorkflow,
  resetDemoSession,
  setStoredSessionId,
  submitTextWorkflow,
  submitVoiceWorkflow,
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
  WorkflowRun,
} from "./types/workflow";

export function App() {
  const sessionGeneration = useRef(0);
  const resetInFlight = useRef(false);
  const approvalAttempt = useRef<{ request: string; key: string } | null>(null);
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

  const refreshAll = useCallback(async (sessionId: string, generation: number) => {
    const [sess, ref, dels, tks, notifs, auds] = await Promise.all([
      fetchDemoSession(sessionId),
      fetchReferenceData(sessionId),
      fetchDeliveries(sessionId),
      fetchTasks(sessionId),
      fetchNotifications(sessionId),
      fetchAuditLogs(sessionId),
    ]);
    if (generation !== sessionGeneration.current || sessionId !== getStoredSessionId()) return;
    setSession(sess);
    setReference(ref);
    setDeliveries(dels);
    setTasks(tks);
    setNotifications(notifs);
    setAuditLogs(auds);
  }, []);

  useEffect(() => {
    const generation = sessionGeneration.current;
    ensureDemoSession()
      .then((sess) => refreshAll(sess.session_id, generation))
      .catch((err: unknown) => {
        if (generation === sessionGeneration.current) {
          setBanner({ type: "error", text: err instanceof Error ? err.message : "Failed to initialize demo session." });
        }
      });
  }, [refreshAll]);

  async function runOperation(
    action: (isCurrent: () => boolean) => Promise<void>,
    fallback: string,
  ) {
    const sessionId = session?.session_id;
    if (!sessionId || sessionId !== getStoredSessionId() || resetInFlight.current) return;
    const generation = sessionGeneration.current;
    const isCurrent = () => generation === sessionGeneration.current && sessionId === getStoredSessionId();
    setBusy(true);
    setBanner(null);
    try {
      await action(isCurrent);
      if (isCurrent()) await refreshAll(sessionId, generation);
    } catch (err) {
      if (isCurrent()) setBanner({ type: "error", text: err instanceof Error ? err.message : fallback });
    } finally {
      if (isCurrent()) setBusy(false);
    }
  }

  function handleVoice(blob: Blob) {
    return runOperation(async (isCurrent) => {
      setActiveWorkflow(null);
      const workflow = await submitVoiceWorkflow(blob);
      if (isCurrent()) setActiveWorkflow(workflow);
    }, "Voice planning failed.");
  }

  function handleText(instruction: string) {
    return runOperation(async (isCurrent) => {
      setActiveWorkflow(null);
      const workflow = await submitTextWorkflow(instruction);
      if (isCurrent()) setActiveWorkflow(workflow);
    }, "Text planning failed.");
  }

  function handleClarify(workflowId: string, text: string) {
    return runOperation(async (isCurrent) => {
      const workflow = await clarifyWorkflow(workflowId, text);
      if (isCurrent()) setActiveWorkflow(workflow);
    }, "Clarification failed.");
  }

  function handleApprove(
    workflowId: string, editedPlan: ProposedActionPlan, voiceReviewConfirmed: boolean
  ) {
    if (activeWorkflow?.workflow_id !== workflowId) return;
    const { plan_version: version, plan_hash: hash } = activeWorkflow;
    return runOperation(async (isCurrent) => {
      const request = JSON.stringify([workflowId, version, hash, editedPlan, voiceReviewConfirmed]);
      if (approvalAttempt.current?.request !== request) {
        approvalAttempt.current = { request, key: crypto.randomUUID() };
      }
      const result = await approveWorkflow(
        workflowId, approvalAttempt.current.key, editedPlan, version, hash, voiceReviewConfirmed
      );
      if (!isCurrent()) return;
      approvalAttempt.current = null;
      setActiveWorkflow(null);
      setBanner({ type: "success", text: `Executed workflow ${result.workflow_id}.` });
    }, "Execution failed.");
  }

  function handleReject(workflowId: string) {
    return runOperation(async (isCurrent) => {
      await rejectWorkflow(workflowId, "Rejected by operator");
      if (!isCurrent()) return;
      setActiveWorkflow(null);
      setBanner({ type: "success", text: `Workflow ${workflowId} rejected. Zero records written.` });
    }, "Reject failed.");
  }

  async function handleReset() {
    if (!session || resetInFlight.current) return;
    resetInFlight.current = true;
    const generation = ++sessionGeneration.current;
    setResetting(true);
    setBusy(false);
    setBanner(null);
    try {
      const replacement = await resetDemoSession(session.session_id);
      setStoredSessionId(replacement.session_id);
      approvalAttempt.current = null;
      setSession(replacement);
      setActiveWorkflow(null);
      setReference(null);
      setDeliveries([]);
      setTasks([]);
      setNotifications([]);
      setAuditLogs([]);
      await refreshAll(replacement.session_id, generation);
      setBanner({ type: "success", text: "Started a fresh demo session." });
    } catch (err) {
      setBanner({ type: "error", text: err instanceof Error ? err.message : "Reset failed." });
    } finally {
      setResetting(false);
      resetInFlight.current = false;
    }
  }

  return (
    <div className="min-h-screen bg-slate-950 text-slate-100">
      <DemoSessionBar
        session={session}
        resetting={resetting}
        onReset={handleReset}
        onRunSample={handleText}
        busy={busy || resetting || !session}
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

        <VoiceRecorder key={session?.session_id} busy={busy || resetting || !session} onSubmitVoice={handleVoice} onSubmitText={handleText} />

        {activeWorkflow && session && (
          <PlanReviewCard
            key={JSON.stringify([session.session_id, activeWorkflow.workflow_id, activeWorkflow.plan_version, activeWorkflow.plan_hash])}
            sessionId={session.session_id}
            workflow={activeWorkflow}
            reference={reference}
            busy={busy || resetting}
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
