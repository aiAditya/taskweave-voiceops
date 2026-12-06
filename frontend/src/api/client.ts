import {
  AuditLog,
  DeliveryRecord,
  DemoSession,
  ExecutionResult,
  FollowUpTask,
  NotificationRecord,
  PlanValidationPreview,
  ProposedActionPlan,
  ReferenceData,
  SlackDispatchResult,
  WorkflowRun,
} from "../types/workflow";

const SESSION_STORAGE_KEY = "taskweave_demo_session_id";
const API_BASE = "/api/v1";

export function getStoredSessionId(): string | null {
  return localStorage.getItem(SESSION_STORAGE_KEY);
}

export function setStoredSessionId(sessionId: string): void {
  localStorage.setItem(SESSION_STORAGE_KEY, sessionId);
}

async function apiFetch<T>(path: string, init: RequestInit = {}, sid = getStoredSessionId()): Promise<T> {
  const headers = new Headers(init.headers);
  if (sid) {
    headers.set("X-Demo-Session-Id", sid);
  }
  if (!(init.body instanceof FormData) && !headers.has("Content-Type")) {
    headers.set("Content-Type", "application/json");
  }

  const res = await fetch(`${API_BASE}${path}`, { ...init, headers });
  if (!res.ok) {
    let msg = `Request failed (${res.status})`;
    try {
      const errBody = await res.json();
      msg = errBody?.error?.message || errBody?.detail?.[0]?.msg || msg;
    } catch {
      // ignore parse failure
    }
    throw new Error(msg);
  }
  return (await res.json()) as T;
}

let sessionInitialization: Promise<DemoSession> | undefined;

export function ensureDemoSession(): Promise<DemoSession> {
  sessionInitialization ??= initializeDemoSession().finally(() => { sessionInitialization = undefined; });
  return sessionInitialization;
}

async function initializeDemoSession(): Promise<DemoSession> {
  const existing = getStoredSessionId();
  if (existing) {
    try {
      return await apiFetch<DemoSession>("/demo-sessions/current");
    } catch {
      // Expired or unknown — provision a fresh session
    }
  }
  const created = await apiFetch<DemoSession>("/demo-sessions", { method: "POST" });
  setStoredSessionId(created.session_id);
  return created;
}

export async function resetDemoSession(sessionId: string): Promise<DemoSession> {
  return apiFetch<DemoSession>("/demo-sessions/reset", { method: "POST" }, sessionId);
}

export async function fetchDemoSession(sessionId: string): Promise<DemoSession> {
  return apiFetch<DemoSession>("/demo-sessions/current", {}, sessionId);
}

export async function fetchReferenceData(sessionId: string): Promise<ReferenceData> {
  return apiFetch<ReferenceData>("/records/reference", {}, sessionId);
}

export interface VoiceUploadResult {
  workflow: WorkflowRun;
  uploadMs: number | null;
  requestMs: number;
}

export function submitVoiceWorkflow(
  audio: Blob, sessionId: string, onUploaded: () => void, signal: AbortSignal,
  clarification?: { workflow_id: string; plan_version: number; plan_hash: string },
): Promise<VoiceUploadResult> {
  const form = new FormData();
  const ext = audio.type.includes("mp4") ? "mp4" : audio.type.includes("ogg") ? "ogg" : "webm";
  form.append("audio", audio, `recording.${ext}`);
  if (clarification) {
    form.append("expected_plan_version", String(clarification.plan_version));
    form.append("expected_plan_hash", clarification.plan_hash);
  }
  const route = clarification
    ? "/workflows/" + encodeURIComponent(clarification.workflow_id) + "/clarify/voice"
    : "/workflows/voice";
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    let uploadMs: number | null = null;
    const abort = () => xhr.abort();
    if (signal.aborted) {
      reject(new DOMException("Audio upload cancelled", "AbortError"));
      return;
    }
    xhr.open("POST", API_BASE + route);
    xhr.timeout = 120_000;
    xhr.setRequestHeader("X-Demo-Session-Id", sessionId);
    xhr.responseType = "json";
    xhr.upload.onload = () => {
      uploadMs = Math.round(performance.now() - started);
      onUploaded();
    };
    xhr.onload = () => {
      if (xhr.status < 200 || xhr.status >= 300 || !xhr.response?.workflow_id) {
        reject(new Error(xhr.response?.error?.message ?? `Voice request failed (${xhr.status}).`));
        return;
      }
      resolve({ workflow: xhr.response as WorkflowRun, uploadMs, requestMs: Math.round(performance.now() - started) });
    };
    xhr.onerror = () => reject(new Error("Audio upload failed. Retry the recording preview."));
    xhr.ontimeout = () => reject(new Error("The audio request timed out. Retry the recording preview."));
    xhr.onabort = () => reject(new DOMException("Audio upload cancelled", "AbortError"));
    xhr.onloadend = () => signal.removeEventListener("abort", abort);
    signal.addEventListener("abort", abort, { once: true });
    const started = performance.now();
    xhr.send(form);
  });
}

export async function submitTextWorkflow(instruction: string): Promise<WorkflowRun> {
  return apiFetch<WorkflowRun>("/workflows/text", {
    method: "POST",
    body: JSON.stringify({ instruction }),
  });
}

export async function clarifyWorkflow(
  workflowId: string,
  clarificationText: string,
  version: number,
  hash: string,
): Promise<WorkflowRun> {
  return apiFetch<WorkflowRun>(`/workflows/${workflowId}/clarify`, {
    method: "POST",
    body: JSON.stringify({ clarification_text: clarificationText, expected_plan_version: version, expected_plan_hash: hash }),
  });
}

export function validateWorkflowPlan(
  sessionId: string,
  workflowId: string,
  draft: ProposedActionPlan,
  version: number,
  hash: string,
  signal: AbortSignal,
): Promise<PlanValidationPreview> {
  return apiFetch<PlanValidationPreview>(`/workflows/${workflowId}/validate`, {
    method: "POST",
    signal,
    body: JSON.stringify({
      draft_plan: draft,
      expected_plan_version: version,
      expected_plan_hash: hash,
    }),
  }, sessionId);
}

export async function approveWorkflow(
  workflowId: string,
  idempotencyKey: string,
  approvedPlan: ProposedActionPlan,
  expectedPlanVersion: number,
  expectedPlanHash: string,
  voiceReviewConfirmed = false
): Promise<ExecutionResult> {
  return apiFetch<ExecutionResult>(`/workflows/${workflowId}/approve`, {
    method: "POST",
    body: JSON.stringify({
      idempotency_key: idempotencyKey,
      approved_plan: approvedPlan,
      expected_plan_version: expectedPlanVersion,
      expected_plan_hash: expectedPlanHash,
      voice_review_confirmed: voiceReviewConfirmed,
    }),
  });
}

export async function rejectWorkflow(workflowId: string, reason?: string): Promise<void> {
  await apiFetch(`/workflows/${workflowId}/reject`, {
    method: "POST",
    body: JSON.stringify({ reason }),
  });
}

export async function fetchDeliveries(sessionId: string): Promise<DeliveryRecord[]> {
  return apiFetch<DeliveryRecord[]>("/records/deliveries", {}, sessionId);
}

export async function fetchTasks(sessionId: string): Promise<FollowUpTask[]> {
  return apiFetch<FollowUpTask[]>("/records/tasks", {}, sessionId);
}

export async function fetchNotifications(sessionId: string): Promise<NotificationRecord[]> {
  return apiFetch<NotificationRecord[]>("/records/notifications", {}, sessionId);
}

export async function fetchAuditLogs(sessionId: string): Promise<AuditLog[]> {
  return apiFetch<AuditLog[]>("/records/audit-logs", {}, sessionId);
}

const SLACK_SESSION = "/slack/operator-session";

export function slackOperatorStatus(sessionId: string) {
  return apiFetch<{ available: boolean; csrf_token: string | null }>(SLACK_SESSION, { cache: "no-store" }, sessionId);
}

export function connectSlackOperator(sessionId: string, token: string) {
  return apiFetch<{ csrf_token: string }>(SLACK_SESSION,
    { method: "POST", headers: { "X-Slack-Operator-Token": token }, cache: "no-store" }, sessionId);
}

export function disconnectSlackOperator(sessionId: string, csrf: string) {
  return apiFetch<{ disconnected: boolean }>(SLACK_SESSION,
    { method: "DELETE", headers: { "X-Slack-CSRF": csrf }, cache: "no-store" }, sessionId);
}

export function dispatchSlackNotification(
  sessionId: string, workflowId: string, notificationId: string, csrf: string,
): Promise<SlackDispatchResult> {
  return apiFetch<SlackDispatchResult>(
    "/workflows/" + encodeURIComponent(workflowId) + "/notifications/" + encodeURIComponent(notificationId) + "/dispatch",
    { method: "POST", headers: { "X-Slack-CSRF": csrf }, cache: "no-store" },
    sessionId,
  );
}
