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

import type { VoiceClip } from "./voiceCapture";

export function App() {
  const sessionGeneration = useRef(0);
  const voiceRequest = useRef<AbortController | null>(null);
  const [voiceStage, setVoiceStage] = useState<"uploading" | "processing" | null>(null);
  const [voiceTimes, setVoiceTimes] = useState<{
    workflowId: string; recordingMs: number; uploadMs: number | null; requestMs: number;
  } | null>(null);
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
    return () => voiceRequest.current?.abort();
  }, [refreshAll]);

  async function runOperation(
    action: (isCurrent: () => boolean) => Promise<void>,
    fallback: string,
  ) {
    const sessionId = session?.session_id;
    if (!sessionId || sessionId !== getStoredSessionId() || resetInFlight.current) return false;
    const generation = sessionGeneration.current;
    const isCurrent = () => generation === sessionGeneration.current && sessionId === getStoredSessionId();
    setBusy(true);
    setBanner(null);
    try {
      await action(isCurrent);
      if (isCurrent()) await refreshAll(sessionId, generation);
      return isCurrent();
    } catch (err) {
      if (isCurrent()) setBanner({ type: "error", text: err instanceof Error ? err.message : fallback });
      return false;
    } finally {
      if (isCurrent()) setBusy(false);
    }
  }

  async function handleVoice(clip: VoiceClip, clarification?: WorkflowRun): Promise<boolean> {
    if (!session || voiceRequest.current) return false;
    const controller = new AbortController();
    voiceRequest.current = controller;
    let receivedPlan = false;
    try {
      await runOperation(async (isCurrent) => {
        setVoiceStage("uploading");
        if (!clarification) setActiveWorkflow(null);
        const result = await submitVoiceWorkflow(clip.blob, session.session_id, () => {
          if (isCurrent()) setVoiceStage("processing");
        }, controller.signal, clarification);
        if (!isCurrent()) return;
        setVoiceTimes({
          workflowId: result.workflow.workflow_id, recordingMs: clip.recordingMs,
          uploadMs: result.uploadMs, requestMs: result.requestMs,
        });
        setActiveWorkflow((current) => !clarification || (
          current?.workflow_id === clarification.workflow_id
          && current.plan_version === clarification.plan_version
          && current.plan_hash === clarification.plan_hash
        ) ? result.workflow : current);
        setVoiceStage(null);
        receivedPlan = true;
      }, "Voice planning failed.");
      return receivedPlan && !controller.signal.aborted;
    } finally {
      if (voiceRequest.current === controller) {
        voiceRequest.current = null;
        setVoiceStage(null);
      }
    }
  }

  function handleText(instruction: string) {
    return runOperation(async (isCurrent) => {
      setActiveWorkflow(null);
      const workflow = await submitTextWorkflow(instruction);
      if (isCurrent()) setActiveWorkflow(workflow);
    }, "Text planning failed.");
  }

  function handleClarify(workflowId: string, text: string) {
    if (activeWorkflow?.workflow_id !== workflowId) return;
    const { plan_version: version, plan_hash: hash } = activeWorkflow;
    return runOperation(async (isCurrent) => {
      const workflow = await clarifyWorkflow(workflowId, text, version, hash);
      if (isCurrent()) setActiveWorkflow((current) => (
        current?.workflow_id === workflowId && current.plan_version === version && current.plan_hash === hash
          ? workflow : current
      ));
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
      const timing = result.approval_ms == null ? "" : " Approval processing: " + result.approval_ms + " ms.";
      setBanner({ type: "success", text: "Executed workflow " + result.workflow_id + "." + timing });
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
    voiceRequest.current?.abort();
    voiceRequest.current = null;
    setVoiceStage(null);
    setVoiceTimes(null);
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

        {activeWorkflow?.status !== "NEEDS_CLARIFICATION" && (
          <VoiceRecorder key={session?.session_id} busy={busy || resetting || !session}
            uploadStage={voiceStage} onSubmitVoice={handleVoice} onSubmitText={handleText} />
        )}

        {activeWorkflow && session && (
          <PlanReviewCard
            key={JSON.stringify([session.session_id, activeWorkflow.workflow_id, activeWorkflow.plan_version, activeWorkflow.plan_hash])}
            sessionId={session.session_id}
            workflow={activeWorkflow}
            voiceTimes={voiceTimes?.workflowId === activeWorkflow.workflow_id ? voiceTimes : null}
            reference={reference}
            busy={busy || resetting}
            onApprove={handleApprove}
            onReject={handleReject}
            onClarify={handleClarify}
          />
        )}

        {activeWorkflow?.status === "NEEDS_CLARIFICATION" && (
          <VoiceRecorder key={activeWorkflow.workflow_id + ":" + activeWorkflow.plan_version}
            clarification busy={busy || resetting || !session} uploadStage={voiceStage}
            onSubmitText={(text) => handleClarify(activeWorkflow.workflow_id, text)}
            onSubmitVoice={(clip) => handleVoice(clip, activeWorkflow)} />
        )}

        <RecordsDashboard
          refreshing={busy || resetting || !session}
          onRefresh={() => void runOperation(() => Promise.resolve(), "Could not refresh records.")}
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
