import { AudioLines, Bell, Boxes, ClipboardCheck, ClipboardList, LayoutDashboard, PackageCheck, Plug } from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";
import {
  approveWorkflow,
  clarifyWorkflow,
  dispatchSlackNotification,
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
import { DemoSessionBar, SampleScenarios } from "./components/DemoSessionBar";
import { PlanReviewCard } from "./components/PlanReviewCard";
import { Overview, RecordViewPanel, SlackOperatorPanel, WorkflowActivity } from "./components/RecordsDashboard";
import type { RecordView } from "./components/RecordsDashboard";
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

const NAVIGATION = [
  { id: "overview", title: "Overview", icon: LayoutDashboard },
  { id: "voice", title: "AI Voice Agent", icon: AudioLines },
  { id: "deliveries", title: "Delivery Records", icon: PackageCheck },
  { id: "tasks", title: "Follow-Up Tasks", icon: ClipboardCheck },
  { id: "notifications", title: "Manager Alerts", icon: Bell },
  { id: "audit", title: "Audit Logs", icon: ClipboardList },
  { id: "integrations", title: "Integrations", icon: Plug },
] as const;

type View = (typeof NAVIGATION)[number]["id"];

function currentView(): View {
  return NAVIGATION.find((item) => "#" + item.id === window.location.hash)?.id ?? "overview";
}

export function App() {
  const [view, setView] = useState(currentView);
  const [initializing, setInitializing] = useState(true);
  useEffect(() => {
    const syncView = () => setView(currentView());
    window.addEventListener("hashchange", syncView);
    return () => window.removeEventListener("hashchange", syncView);
  }, []);

  function navigate(next: View) {
    setView(next);
    window.location.hash = next;
  }

  const sessionGeneration = useRef(0);
  const voiceRequest = useRef<AbortController | null>(null);
  const [recorderRevision, setRecorderRevision] = useState(0);
  const [voiceStage, setVoiceStage] = useState<"uploading" | "processing" | null>(null);
  const [voiceTimes, setVoiceTimes] = useState<{
    workflowId: string; recordingMs: number; uploadMs: number | null; requestMs: number; clip: Blob;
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

  const refreshAll = useCallback(async (sessionId: string, generation: number, initialSession?: DemoSession) => {
    const [sess, ref, dels, tks, notifs, auds] = await Promise.all([
      initialSession ?? fetchDemoSession(sessionId),
      initialSession ? fetchReferenceData(sessionId) : null,
      fetchDeliveries(sessionId),
      fetchTasks(sessionId),
      fetchNotifications(sessionId),
      fetchAuditLogs(sessionId),
    ]);
    if (generation !== sessionGeneration.current || sessionId !== getStoredSessionId()) return;
    setSession(sess);
    if (ref) setReference(ref);
    setDeliveries(dels);
    setTasks(tks);
    setNotifications(notifs);
    setAuditLogs(auds);
  }, []);

  useEffect(() => {
    const generation = sessionGeneration.current;
    ensureDemoSession()
      .then((sess) => refreshAll(sess.session_id, generation, sess))
      .catch((err: unknown) => {
        if (generation === sessionGeneration.current) {
          setBanner({ type: "error", text: err instanceof Error ? err.message : "Failed to initialize demo session." });
        }
      })
      .finally(() => setInitializing(false));
    return () => voiceRequest.current?.abort();
  }, [refreshAll]);

  async function runOperation(
    action: (isCurrent: () => boolean) => Promise<void>,
    fallback: string,
    refreshRecords = true,
  ) {
    const sessionId = session?.session_id;
    if (!sessionId || sessionId !== getStoredSessionId() || resetInFlight.current) return false;
    const generation = sessionGeneration.current;
    const isCurrent = () => generation === sessionGeneration.current && sessionId === getStoredSessionId();
    setBusy(true);
    setBanner(null);
    try {
      await action(isCurrent);
      if (refreshRecords && isCurrent()) await refreshAll(sessionId, generation);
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
    const sessionId = session.session_id;
    const controller = new AbortController();
    voiceRequest.current = controller;
    let receivedPlan = false;
    try {
      await runOperation(async (isCurrent) => {
        setVoiceStage("uploading");
        if (!clarification) setActiveWorkflow(null);
        const result = await submitVoiceWorkflow(clip.blob, sessionId, () => {
          if (isCurrent()) setVoiceStage("processing");
        }, controller.signal, clarification);
        if (!isCurrent()) return;
        setVoiceTimes({
          workflowId: result.workflow.workflow_id, recordingMs: clip.recordingMs,
          uploadMs: result.uploadMs, requestMs: result.requestMs, clip: clip.blob,
        });
        setActiveWorkflow((current) => !clarification || (
          current?.workflow_id === clarification.workflow_id
          && current.plan_version === clarification.plan_version
          && current.plan_hash === clarification.plan_hash
        ) ? result.workflow : current);
        setVoiceStage(null);
        receivedPlan = true;
        void fetchDemoSession(sessionId).then((updated) => {
          if (isCurrent()) setSession((current) =>
            current && updated.workflows_used >= current.workflows_used ? updated : current);
        }).catch(() => { /* The next refresh will update the quota display. */ });
      }, "Voice planning failed.", false);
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

  function clearReviewedWorkflow() {
    setActiveWorkflow(null);
    setVoiceTimes(null);
    setVoiceStage(null);
    setRecorderRevision((revision) => revision + 1);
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
      clearReviewedWorkflow();
      const timing = result.approval_ms == null ? "" : " Approval processing: " + result.approval_ms + " ms.";
      setBanner({ type: "success", text: "Executed workflow " + result.workflow_id + "." + timing });
    }, "Execution failed.");
  }

  function handleReject(workflowId: string) {
    return runOperation(async (isCurrent) => {
      await rejectWorkflow(workflowId, "Rejected by operator");
      if (!isCurrent()) return;
      clearReviewedWorkflow();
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
      await refreshAll(replacement.session_id, generation, replacement);
      setBanner({ type: "success", text: "Started a fresh demo session." });
    } catch (err) {
      setBanner({ type: "error", text: err instanceof Error ? err.message : "Reset failed." });
    } finally {
      setResetting(false);
      resetInFlight.current = false;
    }
  }

  const records = { deliveries, tasks, notifications, auditLogs };
  const disabled = busy || resetting || !session;
  const needsClarification = activeWorkflow?.status === "NEEDS_CLARIFICATION";
  const onRefresh = () => void runOperation(() => Promise.resolve(), "Could not refresh records.");

  async function sendSlack(notification: NotificationRecord, csrf: string) {
    if (!session || session.session_id !== getStoredSessionId() || resetting) {
      throw new Error("Demo session changed. Reload the current records.");
    }
    const sessionId = session.session_id;
    const generation = sessionGeneration.current;
    try {
      return await dispatchSlackNotification(sessionId, notification.workflow_id, notification.notification_id, csrf);
    } finally {
      if (generation === sessionGeneration.current && sessionId === getStoredSessionId()) {
        try {
          const updated = await fetchNotifications(sessionId);
          if (generation === sessionGeneration.current && sessionId === getStoredSessionId()) setNotifications(updated);
        } catch {
          if (generation === sessionGeneration.current && sessionId === getStoredSessionId()) {
            setBanner({ type: "error", text: "Could not refresh Slack status. Refresh before attempting another send." });
          }
        }
      }
    }
  }

  return (
    <div className="console-shell min-h-screen text-slate-100">
      <a className="sr-only focus:not-sr-only focus:absolute focus:z-50 focus:bg-slate-950 focus:p-3" href="#main-content" onClick={(event) => { event.preventDefault(); document.getElementById("main-content")?.focus(); }}>Skip to content</a>
      <aside className="console-nav border-b border-slate-800 lg:border-b-0 lg:border-r">
        <div className="flex items-center gap-3 px-4 py-4 lg:px-5 lg:py-6">
          <span className="grid h-10 w-10 place-items-center rounded-xl bg-indigo-500/20 text-indigo-200"><Boxes size={21} aria-hidden="true" /></span>
          <p className="text-sm font-semibold">TaskWeave <span className="text-indigo-200">VoiceOps</span></p>
        </div>
        <nav aria-label="Workspace navigation" className="flex flex-wrap gap-1 px-3 pb-3 lg:block lg:space-y-1">
          {NAVIGATION.map(({ id, title, icon: Icon }) => (
            <a key={id} href={"#" + id} onClick={() => setView(id)} aria-current={view === id ? "page" : undefined}
              className={"nav-link " + (view === id ? "nav-current" : "")}>
              <Icon size={16} aria-hidden="true" /> {title}
            </a>
          ))}
        </nav>
      </aside>

      <main id="main-content" tabIndex={-1} className="min-w-0 px-4 pb-10 pt-5 sm:px-6 lg:px-8">
        <header className="mb-5 flex flex-wrap items-center justify-between gap-3 border-b border-slate-800 pb-4">
          <h1 className="text-xl font-semibold tracking-tight sm:text-2xl">{NAVIGATION.find((item) => item.id === view)?.title}</h1>
          <DemoSessionBar session={session} resetting={resetting} onReset={handleReset} />
        </header>
        {banner && <div role={banner.type === "error" ? "alert" : "status"} className={"mb-4 rounded-xl border p-3 text-sm " +
          (banner.type === "error" ? "border-rose-500/40 bg-rose-500/10 text-rose-200" : "border-emerald-500/40 bg-emerald-500/10 text-emerald-200")}>{banner.text}</div>}
        {initializing ? <p role="status" className="panel p-5">Loading demo session...</p>
          : !session ? <p className="panel p-5">Reload the page to start a demo session.</p>
          : view === "overview" ? <Overview {...records} onVoice={() => navigate("voice")} />
          : view === "voice" ? (
            <div className={"grid min-w-0 items-start gap-6 " + (!activeWorkflow ? "xl:grid-cols-[minmax(0,1fr)_minmax(0,300px)]" : "")}>
              <div className="min-w-0 space-y-5">
                {!needsClarification && <VoiceRecorder key={session.session_id + ":" + recorderRevision} busy={disabled}
                  uploadStage={voiceStage} onSubmitVoice={handleVoice} onSubmitText={handleText} />}
                {activeWorkflow && (
                  <PlanReviewCard
                    key={JSON.stringify([session.session_id, activeWorkflow.workflow_id, activeWorkflow.plan_version, activeWorkflow.plan_hash])}
                    sessionId={session.session_id}
                    workflow={activeWorkflow}
                    voiceTimes={voiceTimes?.workflowId === activeWorkflow.workflow_id ? voiceTimes : null}
                    audioPreview={voiceTimes?.workflowId === activeWorkflow.workflow_id
                      && (needsClarification || activeWorkflow.voice_clarification_received) ? voiceTimes.clip : null}
                    reference={reference} busy={disabled}
                    onApprove={handleApprove} onReject={handleReject} onClarify={handleClarify}
                  />
                )}
                {needsClarification && activeWorkflow && (
                  <VoiceRecorder key={activeWorkflow.workflow_id + ":" + activeWorkflow.plan_version}
                    clarification busy={disabled} uploadStage={voiceStage}
                    onSubmitText={(text) => handleClarify(activeWorkflow.workflow_id, text)}
                    onSubmitVoice={(clip) => handleVoice(clip, activeWorkflow)} />
                )}
              </div>
              <div className="space-y-5">
                <WorkflowActivity workflow={activeWorkflow} stage={voiceStage}
                  execution={auditLogs.find((entry) => entry.action === "PLAN_EXECUTED") ?? null}
                  notifications={notifications} />
                {activeWorkflow
                  ? <details className="panel p-4"><summary className="cursor-pointer font-medium">Sample scenarios</summary>
                      <div className="mt-4"><SampleScenarios busy={disabled} onRunSample={handleText} /></div></details>
                  : <SampleScenarios busy={disabled} onRunSample={handleText} />}
              </div>
            </div>
          ) : view === "integrations" ? <SlackOperatorPanel key={session.session_id} sessionId={session.session_id} notifications={notifications}
              disabled={disabled} onDispatch={sendSlack} onRefresh={onRefresh} />
          : <RecordViewPanel key={view} view={view as RecordView} {...records} reference={reference} busy={disabled} onRefresh={onRefresh} />}
      </main>
    </div>
  );
}

export default App;
