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
Requires the current `X-Demo-Session-Id`. Returns a complete `DemoSession` with a new UUID, which is also the replacement bearer token, a fresh allowance, and fresh synthetic records. Use the new value on subsequent requests.

The old session and its records are retained. In-flight requests scoped to the old session may finish there. The old token remains usable until its original expiration, and the API then denies access. The repository and deployment scripts do not implement physical cleanup of expired session data.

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

Voice responses preserve the original-language transcript in `transcript`. `detected_languages` is the model's language observation (ISO codes or `und` for unknown). `initial_voice_timing` gives server planning and validation milliseconds. A voice plan with ambiguous or conflicting order, quantity, unit or condition can return `NEEDS_CLARIFICATION`. The reviewed revision and explicit voice acknowledgement are still required for approval.

### `POST /api/v1/workflows/text`
Text input uses the same ADK planner as voice. The response retains the original instruction in `raw_instruction` alongside the model-generated `transcript`. Validation uses the original text for explicit order references and delivered quantities. If the reported count conflicts with the proposal, correct the proposal to match or submit an explicit clarification. The system requests clarification for ambiguous order references and quantities.
- **Request Body:**
  ```json
  { "instruction": "Order ORD-1042 delivered to Acme Logistics, 2 pallets damaged, notify Sarah." }
  ```
- **Response `200 OK`:** Same `WorkflowResponse` schema as `/workflows/voice`.

### `POST /api/v1/workflows/{workflow_id}/clarify`
Submits follow-up text while the workflow needs clarification or awaits approval. Clarifications are stored separately and count against the session model-call allowance. The latest clarification with an explicit order replaces the earlier explicit order reference and creates a new plan revision.
- **Request Body:** `{ "clarification_text": "It was order ORD-1042 for Acme Logistics." }`
- **Response `200 OK`:** Updated `WorkflowResponse`.

### Voice clarification

POST /api/v1/workflows/{workflow_id}/clarify/voice uses multipart form fields audio, expected_plan_version and expected_plan_hash. It consumes one planning request, sends the reply through the existing Gemini audio pipeline, retains the original report and appends the new transcript to clarifications. Successful replanning creates a fresh revision. Approval requires voice confirmation when a workflow includes a spoken clarification, including a workflow that began as text. For text clarification, clients can send expected_plan_version and expected_plan_hash together to reject a stale revision.

### Slack operator dispatch

POST /api/v1/workflows/{workflow_id}/notifications/{notification_id}/dispatch requires the owning demo session header and X-Slack-Operator-Token. The route is enabled only in live mode on the restricted smoke service. It returns status, attempts, error_code and next_attempt_at for the approved notification. Live Slack notifications are queued at approval. Simulated alerts do not get outbox jobs. See [Slack demo setup and tests](SLACK_DEMO.md).

### `POST /api/v1/workflows/{workflow_id}/validate`

Validates the exact edited draft for an `AWAITING_APPROVAL` workflow in the current demo session. Use the same reviewed version and hash used for approval.

- **Request body:** `draft_plan` (complete `ProposedActionPlan`), `expected_plan_version`, `expected_plan_hash`.
- **Response `200 OK`:** `normalized_plan` and `validation_result`. Check `validation_result.valid`; an invalid draft also returns 200 so issues can be shown inline. The normalized preview includes current derived delivery status and shortage.
- **Errors:** `404 WORKFLOW_NOT_FOUND`, `409 STALE_PLAN`, `409 INVALID_STATE_TRANSITION`, `422` for invalid request shape or a legacy text workflow missing its original report, and `429 RATE_LIMIT_EXCEEDED`.
- This read-only check does not call Gemini, consume planning quota, save the draft, or approve the workflow. Approval revalidates inside the transaction and still requires voice confirmation when applicable.

After initial planning or clarification, `validation_result.policy_additions` describes mandatory notifications the server added to the proposed plan. Live validation reports any missing escalation in an edited draft so the reviewer can restore or correct it before approving.

### `POST /api/v1/workflows/{workflow_id}/approve`
Human approval gate. Triggers deterministic validation and atomic Firestore execution.
- **Request Body:**
  ```json
  {
    "idempotency_key": "7c9e6679-7425-40de-944b-e07fc1f90ae7",
    "approved_plan": { "...": "Optional edited plan. Omit to use the stored proposal." },
    "expected_plan_version": 1,
    "expected_plan_hash": "9f8d7317098dc22e",
    "voice_review_confirmed": true
  }
  ```
- Voice approval requires explicit confirmation of the recognized details and the reviewed version and hash. All approvals, including edits to typed plans, require the reviewed version and hash.
- Retry an ambiguous approval with the same key and request. A matching retry returns the committed records with `idempotent_replay: true`. Changing the request or workflow with the same key returns `409 IDEMPOTENCY_CONFLICT` within that session.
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
- **Errors:** `404 WORKFLOW_NOT_FOUND`, `409 INVALID_STATE_TRANSITION`, `409 STALE_PLAN`, `409 IDEMPOTENCY_CONFLICT`, `409 DUPLICATE_DELIVERY`, and `422` for invalid plans or missing voice confirmation.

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
- `GET /api/v1/records/notifications` — Lists manager notifications.
- `GET /api/v1/records/audit-logs` — Lists immutable execution audit logs.
