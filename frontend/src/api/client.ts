import {
  AuditLog,
  DeliveryRecord,
  DemoSession,
  ExecutionResult,
  FollowUpTask,
  NotificationRecord,
  ProposedActionPlan,
  ReferenceData,
  TaskStatus,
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

async function apiFetch<T>(path: string, init: RequestInit = {}): Promise<T> {
  const sid = getStoredSessionId();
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
      msg = errBody?.error?.message || msg;
    } catch {
      // ignore parse failure
    }
    throw new Error(msg);
  }
  return (await res.json()) as T;
}

export async function ensureDemoSession(): Promise<DemoSession> {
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

export async function resetDemoSession(): Promise<DemoSession> {
  await apiFetch("/demo-sessions/reset", { method: "POST" });
  return await apiFetch<DemoSession>("/demo-sessions/current");
}

export async function fetchReferenceData(): Promise<ReferenceData> {
  return apiFetch<ReferenceData>("/records/reference");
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

export async function approveWorkflow(
  workflowId: string,
  idempotencyKey: string,
  approvedPlan: ProposedActionPlan,
  expectedPlanVersion?: number,
  expectedPlanHash?: string
): Promise<ExecutionResult> {
  return apiFetch<ExecutionResult>(`/workflows/${workflowId}/approve`, {
    method: "POST",
    body: JSON.stringify({
      idempotency_key: idempotencyKey,
      approved_plan: approvedPlan,
      expected_plan_version: expectedPlanVersion,
      expected_plan_hash: expectedPlanHash,
    }),
  });
}

export async function rejectWorkflow(workflowId: string, reason?: string): Promise<void> {
  await apiFetch(`/workflows/${workflowId}/reject`, {
    method: "POST",
    body: JSON.stringify({ reason }),
  });
}

export async function fetchDeliveries(): Promise<DeliveryRecord[]> {
  return apiFetch<DeliveryRecord[]>("/records/deliveries");
}

export async function fetchTasks(): Promise<FollowUpTask[]> {
  return apiFetch<FollowUpTask[]>("/records/tasks");
}

export async function updateTaskStatus(taskId: string, status: TaskStatus): Promise<FollowUpTask> {
  return apiFetch<FollowUpTask>(`/records/tasks/${taskId}`, {
    method: "PATCH",
    body: JSON.stringify({ status }),
  });
}

export async function fetchNotifications(): Promise<NotificationRecord[]> {
  return apiFetch<NotificationRecord[]>("/records/notifications");
}

export async function fetchAuditLogs(): Promise<AuditLog[]> {
  return apiFetch<AuditLog[]>("/records/audit-logs");
}
