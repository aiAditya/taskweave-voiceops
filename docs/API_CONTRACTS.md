# API Contracts — TaskWeave VoiceOps

**Base URL:** `/api/v1`  
**Content-Type:** `application/json` (except `/workflows/voice` which uses `multipart/form-data`)  
**Session Header:** All session-scoped endpoints require `X-Demo-Session-Id: <uuid-v4>`.

---

## 1. Standard Error Envelope

All `4xx` and `5xx` responses return a consistent JSON structure:

```json
{
  "error": {
    "code": "INVALID_STATE_TRANSITION",
    "message": "Workflow wf_123 is already EXECUTED and cannot be approved again.",
    "details": { "current_status": "EXECUTED" }
  },
  "request_id": "req_8f92a1b0"
}
```

---

## 2. Health & Demo Session Endpoints

### `GET /api/v1/health`
Liveness/readiness check for Cloud Run.
- **Response `200 OK`:**
  ```json
  { "status": "ok", "service": "taskweave-voiceops", "vertex_ai_enabled": true }
  ```

### `POST /api/v1/demo-sessions`
Creates a new isolated public demo session and seeds synthetic data.
- **Request Body:** `{}` (optional)
- **Response `201 Created`:**
  ```json
  {
    "session_id": "550e8400-e29b-41d4-a716-446655440000",
    "created_at": "2026-12-05T12:00:00Z",
    "expires_at": "2026-12-06T12:00:00Z",
    "max_workflows": 25,
    "workflows_used": 0
  }
  ```

### `GET /api/v1/demo-sessions/current`
Returns metadata and quota for the active `X-Demo-Session-Id`.
- **Response `200 OK`:** Same schema as `201 Created` above.
- **Errors:** `404 SESSION_NOT_FOUND` if expired or invalid.

### `POST /api/v1/demo-sessions/reset`
Clears all workflows, deliveries, tasks, notifications, and audit logs for the current session and re-seeds fresh synthetic data.
- **Response `200 OK`:** `{ "session_id": "...", "reset": true, "workflows_used": 0 }`

---

## 3. Workflow & Voice Planning Endpoints

### `POST /api/v1/workflows/voice`
Accepts a spoken audio recording, runs the Google ADK planning agent, and returns a proposed plan for human review.
- **Headers:** `X-Demo-Session-Id: <uuid-v4>`
- **Request (`multipart/form-data`):**
  - `audio`: File (`audio/webm`, `audio/wav`, `audio/mp4`, `audio/mpeg`, max `5 MB`)
- **Response `200 OK`:**
  ```json
  {
    "workflow_id": "wf_01JEC9A...",
    "status": "AWAITING_APPROVAL",
    "transcript": "Order ORD-1042 delivered to Acme, 2 pallets short...",
    "confidence_score": 0.94,
    "clarification_needed": false,
    "clarification_questions": [],
    "validation_warnings": ["2 pallets short of expected 10 pallets on ORD-1042."],
    "proposed_plan": { "...": "ProposedActionPlan object" },
    "tool_trace": [
      { "tool": "lookup_order", "args": { "order_code": "ORD-1042" }, "duration_ms": 42 }
    ],
    "created_at": "2026-12-05T12:05:00Z"
  }
  ```
- **Errors:** `400 INVALID_AUDIO`, `413 PAYLOAD_TOO_LARGE`, `429 SESSION_QUOTA_EXCEEDED`, `502 AGENT_UPSTREAM_ERROR`.

### `POST /api/v1/workflows/text`
Text-input fallback (or one-click sample scenario) using the exact same ADK planning pipeline.
- **Request Body:**
  ```json
  { "instruction": "Order ORD-1042 delivered to Acme Logistics, 2 pallets damaged, notify Sarah." }
  ```
- **Response `200 OK`:** Same `WorkflowResponse` schema as `/workflows/voice`.

### `POST /api/v1/workflows/{workflow_id}/clarify`
Submits follow-up text (or audio) when `status == "NEEDS_CLARIFICATION"`.
- **Request Body:** `{ "clarification_text": "It was order ORD-1042 for Acme Logistics." }`
- **Response `200 OK`:** Updated `WorkflowResponse`.

### `POST /api/v1/workflows/{workflow_id}/approve`
Human approval gate. Triggers deterministic validation and atomic Firestore execution.
- **Request Body:**
  ```json
  {
    "idempotency_key": "7c9e6679-7425-40de-944b-e07fc1f90ae7",
    "approved_plan": { "...": "Optional user-edited ProposedActionPlan; defaults to stored proposed_plan if omitted" }
  }
  ```
- **Response `200 OK`:**
  ```json
  {
    "workflow_id": "wf_01JEC9A...",
    "status": "EXECUTED",
    "idempotent_replay": false,
    "created_records": {
      "delivery_id": "del_01JEC9B...",
      "task_ids": ["task_01JEC9B..."],
      "notification_ids": ["notif_01JEC9B..."],
      "audit_log_id": "aud_01JEC9B..."
    },
    "executed_at": "2026-12-05T12:06:10Z"
  }
  ```
- **Errors:** `404 WORKFLOW_NOT_FOUND`, `409 INVALID_STATE_TRANSITION`, `422 PLAN_VALIDATION_FAILED`.

### `POST /api/v1/workflows/{workflow_id}/reject`
Rejects a proposed plan without writing any business records.
- **Request Body:** `{ "reason": "Wrong order number" }` (optional)
- **Response `200 OK`:** `{ "workflow_id": "wf_01JEC9A...", "status": "REJECTED" }`

### `GET /api/v1/workflows` & `GET /api/v1/workflows/{workflow_id}`
Lists or retrieves workflow runs for the active demo session.

---

## 4. Session Records & Reference Endpoints

All endpoints below are scoped to `X-Demo-Session-Id`:

- `GET /api/v1/records/reference` — Returns seeded `customers`, `orders`, and `team_members` (used by UI dropdowns and sample prompt hints).
- `GET /api/v1/records/deliveries` — Lists validated delivery records.
- `GET /api/v1/records/tasks` — Lists follow-up tasks.
- `PATCH /api/v1/records/tasks/{task_id}` — Updates task status (`OPEN` | `IN_PROGRESS` | `DONE`) deterministically.
- `GET /api/v1/records/notifications` — Lists manager notifications.
- `GET /api/v1/records/audit-logs` — Lists immutable execution audit logs.
