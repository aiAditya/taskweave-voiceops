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

export async function submitVoiceWorkflow(audioBlob: Blob): Promise<WorkflowRun> {
  const form = new FormData();
  const ext = audioBlob.type.includes("mp4") ? "mp4" : "webm";
  form.append("audio", audioBlob, `recording.${ext}`);
  return apiFetch<WorkflowRun>("/workflows/voice", {
    method: "POST",
    body: form,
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
  clarificationText: string
): Promise<WorkflowRun> {
  return apiFetch<WorkflowRun>(`/workflows/${workflowId}/clarify`, {
    method: "POST",
    body: JSON.stringify({ clarification_text: clarificationText }),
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
