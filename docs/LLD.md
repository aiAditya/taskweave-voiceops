# Low-Level Design (LLD) — TaskWeave VoiceOps

This document details the internal module responsibilities, workflow state machine, deterministic execution pipeline, frontend component architecture, and error-handling contracts for **TaskWeave VoiceOps**.

---

## 1. Backend Module Architecture (Modular Monolith)

All backend code lives under `backend/app/` and follows strict dependency direction:
`api -> modules -> domain / repositories`.  
Modules communicate through typed Python interfaces (Pydantic models), never bypassing `ExecutionService` for business writes.

```mermaid
flowchart LR
    API["api/v1/*\n(HTTP & Validation)"] --> DemoMod["modules/demo_session"]
    API --> VoiceMod["modules/voice"]
    API --> WorkflowMod["modules/workflow"]
    API --> ExecMod["modules/execution"]
    
    VoiceMod --> AgentMod["modules/agent"]
    WorkflowMod --> AgentMod
    WorkflowMod --> Repo["repositories/firestore_repo"]
    AgentMod -->|"Read-only queries only"| Repo
    ExecMod -->|"Atomic transaction writes"| Repo
    DemoMod -->|"Seed & reset"| Repo
```

### 1.1 Module Responsibilities

| Module | Path | Responsibility |
|---|---|---|
| **DemoSessionModule** | `app/modules/demo_session/` | Generates UUIDv4 `demo_session_id`, seeds synthetic enterprise dataset (`customers`, `orders`, `team_members`, `policies`), starts a fresh session on reset, and enforces API expiry without physically deleting old records. |
| **VoiceIngestModule** | `app/modules/voice/` | Validates uploaded audio (`Content-Type`, magic bytes/extension, ≤ 5 MB), normalizes audio payload for Vertex AI inline `Part.from_bytes(...)`, and handles text-input fallback. |
| **PlanningAgentModule** | `app/modules/agent/` | Configures the single Google ADK `LlmAgent` with Gemini on Vertex AI, injects `session_id`-bound read-only tools, enforces structured output (`ProposedActionPlan`), and extracts tool-call audit trace. |
| **WorkflowModule** | `app/modules/workflow/` | Manages workflow lifecycle (`PLANNING -> AWAITING_APPROVAL / NEEDS_CLARIFICATION -> APPROVED -> EXECUTED / REJECTED / FAILED`), stores plan versions, and enforces state transition guards. |
| **ExecutionService** | `app/modules/execution/` | **Deterministic write engine.** Validates approved plan against live Firestore entities, checks `idempotency_key`, executes atomic Firestore transaction to create `delivery_records`, `follow_up_tasks`, `notifications`, and `audit_logs`. |
| **FirestoreRepository** | `app/repositories/firestore_repo.py` | Single data-access gateway. Every method requires `session_id: str` and scopes all paths to `demo_sessions/{session_id}/...`. |

---

## 2. Workflow State Machine

Every voice or text instruction creates a `WorkflowRun` document in Firestore. Transitions are strictly enforced in `app/domain/state_machine.py`.

```mermaid
stateDiagram-v2
    [*] --> PLANNING : Voice/Text submitted
    PLANNING --> AWAITING_APPROVAL : Valid ProposedActionPlan generated
    PLANNING --> NEEDS_CLARIFICATION : Ambiguous entity or missing required info
    PLANNING --> FAILED : Agent timeout / Vertex AI error
    
    NEEDS_CLARIFICATION --> PLANNING : User submits follow-up voice/text
    NEEDS_CLARIFICATION --> REJECTED : User cancels workflow
    
    AWAITING_APPROVAL --> APPROVED : User clicks Approve & Execute
    AWAITING_APPROVAL --> REJECTED : User clicks Reject / Discard
    
    APPROVED --> EXECUTED : ExecutionService atomic commit succeeds
    APPROVED --> FAILED : Validation or Firestore transaction error
    
    EXECUTED --> [*]
    REJECTED --> [*]
    FAILED --> [*]
```

### 2.1 State Transition Rules

| From State | To State | Trigger | Guard / Invariant |
|---|---|---|---|
| `(none)` | `PLANNING` | `POST /workflows/voice` or `/text` | Valid `demo_session_id`, session workflow count < 25 |
| `PLANNING` | `AWAITING_APPROVAL` | Agent returns valid plan | `proposed_plan` passes Pydantic schema check |
| `PLANNING` | `NEEDS_CLARIFICATION` | Agent flags `clarification_needed=true` | `clarification_questions` non-empty |
| `PLANNING` | `FAILED` | Unhandled agent/API error | Error code & message recorded |
| `NEEDS_CLARIFICATION` | `PLANNING` | `POST /workflows/{id}/clarify` | Appends user clarification to context |
| `AWAITING_APPROVAL` | `APPROVED` | `POST /workflows/{id}/approve` | `idempotency_key` provided; optional user edits validated |
| `AWAITING_APPROVAL` | `REJECTED` | `POST /workflows/{id}/reject` | Zero business records written |
| `APPROVED` | `EXECUTED` | `ExecutionService.execute()` | Atomic Firestore transaction commits all records |
| `APPROVED` | `FAILED` | `ExecutionService.execute()` error | Transaction rolled back; zero partial writes |

---

## 3. Deterministic Execution Service (`ExecutionService`)

The `ExecutionService` is the **only** component allowed to write business entities. It never trusts LLM output blindly; it re-validates everything deterministically.

### 3.1 Execution Pipeline
1. **Idempotency Check:** Check `demo_sessions/{sid}/idempotency_keys/{key}`. If already committed, return the cached `ExecutionResult` (`200 OK`, `idempotent_replay=true`).
2. **State Guard:** Verify `workflow.status == AWAITING_APPROVAL`. (If `EXECUTED` with same key, return replay; if any other state, raise `409 Conflict`).
3. **Entity & Referential Integrity Validation:**
   - Verify `order_id` (if provided) exists in `demo_sessions/{sid}/orders`.
   - Verify `customer_id` exists in `demo_sessions/{sid}/customers`.
   - Verify every `assignee_id` in `follow_up_tasks` and `recipient_id` in `notifications` exists in `demo_sessions/{sid}/team_members`.
   - Validate numeric bounds (`delivered_quantity >= 0`, `discrepancy_quantity >= 0`).
4. **Atomic Firestore Transaction:**
   - Update `workflow.status = "EXECUTED"`, `approved_plan`, `executed_at`.
   - Create `delivery_records/{del_id}` (if `proposed_plan.delivery_record` is present).
   - Create `follow_up_tasks/{task_id}` for each task in `proposed_plan.follow_up_tasks`.
   - Create `notifications/{notif_id}` for each notification in `proposed_plan.notifications` (status: `"SENT_SIMULATED"` for hackathon demo, with timestamp and channel).
   - Create `audit_logs/{log_id}` capturing `workflow_id`, `actor="demo_operator"`, `action="PLAN_EXECUTED"`, `tool_calls_count`, and `created_entity_ids`.
   - Write `idempotency_keys/{key}` pointing to `ExecutionResult`.
5. **Failure Handling:** If any step inside the transaction fails, Firestore aborts the entire transaction—guaranteeing **zero partial writes**.

---

## 4. Frontend Component Design (`frontend/src/`)

The UI is a clean, single-page operations console designed for a 3-minute hackathon demo:

1. **`DemoSessionBar`:**
   - Displays active `demo_session_id` (short badge), model-call allowance (`3 / 25`), and a **"Reset Demo Data"** button (`POST /api/v1/demo-sessions/reset`).
   - Includes **One-Click Sample Voice/Text Scenarios** (e.g., *"Damaged Shipment"*, *"Partial Delivery + Escalation"*, *"Standard Sign-off"*) so reviewers without a microphone can test immediately.
2. **`VoiceRecorder`:**
   - Uses browser `MediaRecorder` API (`audio/webm;codecs=opus` fallback to `audio/mp4` for Safari).
   - Shows live recording timer, simple audio level indicator, and **Stop & Analyze** button.
   - Includes an expandable **Type Instruction** fallback input.
3. **`PlanReviewCard` (Human-in-the-Loop Gate):**
   - Displays the Gemini-generated **Transcript** and **Agent Reasoning / Tool Trace** (collapsible).
   - Displays **Validation Warnings** (e.g., `"Order ORD-1042 originally had 10 pallets; 8 reported delivered"`).
   - Renders editable form cards for:
     - **Delivery Record** (Customer, Order, Status, Delivered Qty, Discrepancy, Notes)
     - **Follow-Up Tasks** (Title, Assignee dropdown from synthetic team, Priority, Due Date, Add/Remove)
     - **Manager Notifications** (Recipient, Channel, Severity, Message)
   - Primary actions: **Approve & Execute** (generates UUID `idempotency_key`) and **Reject Plan**.
4. **`RecordsDashboard`:**
   - Tabbed live view of the isolated session's Firestore state:
     - **Deliveries**
     - **Follow-Up Tasks** (with status toggle)
     - **Notifications** (simulated Slack/Email/In-App alert feed)
     - **Audit Log** (immutable trail showing AI plan vs. approved execution)

---

## 5. Error Handling & Resilience

| Failure Scenario | Handling Strategy |
|---|---|
| Microphone permission denied | UI gracefully surfaces message and focuses the Text Instruction fallback box. |
| Audio > 5 MB or > 90s | Client stops recording at 60s automatically; backend enforces 5 MB hard cap (`413 Payload Too Large`). |
| Vertex AI timeout / 429 | Single bounded retry (1s backoff) on transient 429/503; if still failing, workflow transitions to `FAILED` with clear retry option. |
| Agent outputs invalid JSON | ADK/Gemini structured output schema + Pydantic validation catches mismatch; returns `422` or transitions to `NEEDS_CLARIFICATION`. |
| Duplicate approve click | Frontend disables button while in-flight + backend `idempotency_key` guarantees exactly-once execution. |
