# High-Level Design (HLD) — TaskWeave VoiceOps

**Project:** TaskWeave VoiceOps  
**Team:** Team Griddy  
**Hackathon:** Build with Google Gemini  
**Problem Statement:** Voice-Driven Agentic Workflow Automation  
**Target Prototype Deadline:** 6 December 2026  
**Cloud Budget:** $100 Google Cloud Credits  

---

## 1. Executive Summary

**TaskWeave VoiceOps** is a voice-first enterprise operations agent that converts natural spoken field/warehouse/logistics instructions into:
1. **Validated Delivery Records** (e.g., delivered quantity, condition, recipient sign-off, discrepancies),
2. **Follow-Up Tasks** (e.g., damaged-item replacement, invoice adjustment, warehouse restock), and
3. **Manager Notifications** (e.g., escalation alerts for short-shipments, SLA breaches, or damaged cargo).

To guarantee enterprise reliability and prevent unverified AI mutations, TaskWeave VoiceOps enforces a strict **Plan-Approve-Execute** boundary:
- **One Intelligent Planning Agent** (Google ADK + Gemini on Vertex AI) with **strictly read-only tools** interprets spoken audio (or text fallback), queries synthetic enterprise context, validates business rules, and produces a structured `ProposedActionPlan`.
- **Human-in-the-Loop (HITL) Approval** lets the operator inspect, edit, approve, or reject the proposed plan in a low-friction UI.
- **Deterministic Backend Execution Service** (pure Python/FastAPI) performs all Firestore writes atomically only after explicit human approval.

---

## 2. Architectural Principles & Scope Guardrails

1. **Modular Monolith First:** Single FastAPI backend service + React/Vite SPA served from one Cloud Run container. Zero microservices, zero message brokers, zero Kubernetes.
2. **Read-Only AI, Deterministic Writes:** The Google ADK agent has **zero write tools**. All state mutations happen in deterministic Python services inside an atomic Firestore transaction.
3. **Voice-First with Text Fallback:** Primary input is browser-recorded audio (`audio/webm` or `audio/wav`) sent directly to Gemini multimodal on Vertex AI for native speech understanding + intent extraction in one hop (with Web Speech / text input fallback for noisy environments or automated testing).
4. **Zero-Registration Public Demo Isolation:** Hackathon reviewers land directly in an isolated `demo_session_id` pre-seeded with synthetic enterprise data, ensuring concurrent reviewers never collide.
5. **Budget-Conscious ($100 GCP Credits):** Scale-to-zero Cloud Run, Firestore Native free-tier/pay-as-you-go, and Flash-tier Gemini model (`gemini-3.5-flash-lite`) with per-session rate limits.

---

## 3. System Architecture Diagram

```mermaid
flowchart TB
    subgraph Client["Browser (React + TypeScript + Vite + Tailwind)"]
        UI["VoiceOps Dashboard & Approval UI"]
        Recorder["MediaRecorder API (WebM/WAV) + Text Fallback"]
        SessionStore["localStorage: demo_session_id"]
    end

    subgraph CloudRun["Google Cloud Run (Single Modular Monolith Container)"]
        Static["FastAPI Static Files (Built React SPA)"]
        API["FastAPI REST API (/api/v1/*)"]
        
        subgraph Modules["Backend Internal Modules"]
            SessionMod["DemoSessionModule\n(Provisioning & Synthetic Seeding)"]
            VoiceMod["VoiceIngestModule\n(Audio Validation & Normalization)"]
            AgentMod["PlanningAgentModule\n(Google ADK Runner + Read-Only Tools)"]
            WorkflowMod["WorkflowStateModule\n(State Machine & Plan Versioning)"]
            ExecMod["ExecutionService\n(Deterministic Validation & Atomic Writes)"]
        end
    end

    subgraph GCP["Google Cloud Managed Services"]
        Vertex["Vertex AI\n(Gemini 2.5 Flash - Audio + Structured Output)"]
        Firestore["Cloud Firestore (Native Mode)\ndemo_sessions/{session_id}/*"]
    end

    Recorder -->|"POST /workflows/voice (multipart audio)"| API
    UI -->|"GET/POST /workflows/{id}/approve|reject"| API
    SessionStore -->|"X-Demo-Session-Id header"| API
    UI --- Static

    API --> SessionMod
    API --> VoiceMod
    VoiceMod --> AgentMod
    AgentMod <-->|"Read-only tool calls\n& multimodal inference"| Vertex
    AgentMod -->|"Read-only queries"| Firestore
    AgentMod --> WorkflowMod
    WorkflowMod --> Firestore
    API -->|"After human approval"| ExecMod
    ExecMod -->|"Atomic batch/transaction writes"| Firestore
```

---

## 4. End-to-End Sequence Diagram

```mermaid
sequenceDiagram
    autonumber
    actor User as Reviewer / Operator
    participant FE as React SPA
    participant API as FastAPI + WorkflowModule
    participant ADK as Google ADK Planning Agent
    participant Gemini as Vertex AI (Gemini)
    participant DB as Firestore (Session-Scoped)
    participant Exec as Deterministic ExecutionService

    User->>FE: Opens app (no login)
    FE->>API: POST /api/v1/demo-sessions
    API->>DB: Create demo_sessions/{sid} + seed synthetic customers/orders/staff
    API-->>FE: 201 Created { session_id, expires_at }

    User->>FE: Speaks instruction ("Order ORD-1042 delivered to Acme, 2 pallets short, notify Sarah")
    FE->>API: POST /api/v1/workflows/voice (audio blob + X-Demo-Session-Id)
    API->>DB: Create workflow (status = PLANNING)
    API->>ADK: Run PlanningAgent(audio_bytes, session_id)
    
    ADK->>Gemini: Multimodal prompt + audio + read-only tool declarations
    Gemini-->>ADK: ToolCall: lookup_order(order_code="ORD-1042")
    ADK->>DB: Read demo_sessions/{sid}/orders
    DB-->>ADK: Order + Customer + Policy data
    ADK->>Gemini: ToolResponse + list_team_members()
    Gemini-->>ADK: Structured JSON: ProposedActionPlan + transcript + confidence

    ADK-->>API: ProposedActionPlan
    API->>DB: Save plan & transition workflow -> AWAITING_APPROVAL
    API-->>FE: 200 OK { workflow_id, transcript, proposed_plan, warnings }

    User->>FE: Reviews plan, optionally edits task due date, clicks "Approve & Execute"
    FE->>API: POST /api/v1/workflows/{id}/approve (with edited_plan + idempotency_key)
    API->>Exec: execute_plan(session_id, workflow_id, approved_plan, idempotency_key)
    Exec->>Exec: Deterministic schema & business rule validation
    Exec->>DB: Firestore Transaction: write delivery_record, follow_up_tasks, notifications, audit_log; status -> EXECUTED
    DB-->>Exec: Commit OK
    Exec-->>API: ExecutionResult (created IDs)
    API-->>FE: 200 OK { status: "EXECUTED", created_records }
```

---

## 5. Repository Structure

```text
taskweave-voiceops/
├── README.md
├── AGENTS.md
├── docs/
│   ├── HLD.md
│   ├── LLD.md
│   ├── AGENT_DESIGN.md
│   ├── API_CONTRACTS.md
│   └── DATABASE_SCHEMA.md
├── backend/
│   ├── pyproject.toml
│   ├── Dockerfile
│   ├── app/
│   │   ├── main.py                  # FastAPI entrypoint + SPA static mount
│   │   ├── config.py                # Pydantic Settings (Vertex AI, Firestore, limits)
│   │   ├── dependencies.py          # Session extraction, rate-limit, DI
│   │   ├── domain/
│   │   │   ├── models.py            # Core Pydantic models & enums
│   │   │   ├── state_machine.py     # Workflow state transitions & guards
│   │   │   └── exceptions.py        # Domain error types
│   │   ├── modules/
│   │   │   ├── demo_session/        # Session provisioning, synthetic seeding, reset
│   │   │   ├── voice/               # Audio MIME/size validation & preprocessing
│   │   │   ├── agent/               # Google ADK agent, system prompt, read-only tools
│   │   │   ├── workflow/            # Workflow lifecycle orchestration
│   │   │   └── execution/           # Deterministic validator + atomic Firestore writer
│   │   ├── repositories/
│   │   │   └── firestore_repo.py    # Session-scoped Firestore data access layer
│   │   └── api/
│   │       └── v1/
│   │           ├── health.py
│   │           ├── demo_sessions.py
│   │           ├── workflows.py
│   │           └── records.py       # Read-only endpoints for deliveries, tasks, alerts
│   └── tests/
│       ├── unit/
│       └── integration/
└── frontend/
    ├── package.json
    ├── vite.config.ts
    ├── tailwind.config.js
    ├── index.html
    └── src/
        ├── App.tsx
        ├── api/                     # Typed fetch client + session header injection
        ├── components/
        │   ├── VoiceRecorder.tsx    # Mic capture, waveform/timer, text fallback
        │   ├── PlanReviewCard.tsx   # Editable delivery, tasks, notifications review
        │   ├── RecordsDashboard.tsx # Live tabs: Deliveries, Tasks, Notifications, Audit
        │   └── DemoSessionBar.tsx   # Session ID badge, Reset Demo button, sample prompts
        └── types/
            └── workflow.ts
```

---

## 6. Deployment Strategy & $100 GCP Budget Plan

### 6.1 Target GCP Topology (Single Region: `us-central1`)
- **Cloud Run Service (`taskweave-voiceops`)**:
  - Single container built via multi-stage `Dockerfile` (Node 20 builds `frontend/dist`, Python 3.12 runs `uvicorn app.main:app`).
  - `min-instances=0` (scale to zero when idle), `max-instances=3`, `memory=1Gi`, `cpu=1`, `concurrency=20`.
  - Unauthenticated public access (`--allow-unauthenticated`) for hackathon reviewer access, protected at app layer by session isolation and rate limiting.
- **Vertex AI**:
  - Uses Cloud Run default or dedicated least-privilege service account with `roles/aiplatform.user`.
  - Model: `gemini-3.5-flash-lite` (fast multimodal audio + structured JSON, ~10x–20x cheaper than Pro).
- **Cloud Firestore (Native Mode)**:
  - Located in `nam5` or `us-central1`.
  - Service account granted `roles/datastore.user`.
  - API access expires after 24 hours by default. Reset starts a new session. Physical cleanup of expired data is not configured.

### 6.2 Estimated Hackathon Cost Breakdown ($100 Credit Budget)
| Resource | Expected Usage (Hackathon + Judging) | Estimated Cost |
|---|---|---|
| Cloud Run (`us-central1`, scale-to-zero) | ~20–50 active hours, <100k requests | \$0 – \$3 |
| Vertex AI (`gemini-3.5-flash-lite`, audio + text) | ~1,000–2,000 voice workflows (~2k tokens avg) | \$1 – \$5 |
| Cloud Firestore (Native) | <50k reads/day, <20k writes/day (within free tier) | \$0 – \$1 |
| Artifact Registry & Cloud Build | <2 GB container images, ~20 builds | \$0 – \$2 |
| **Total Estimated Spend** | **Well within \$100 credits** | **< \$15** |

### 6.3 Budget & Abuse Guardrails
- Max audio upload size: **5 MB** (~60–90 seconds of WebM/Opus audio).
- Maximum model invocations per demo session: **25**, including clarifications. The repository reserves each invocation atomically before calling the planner.
- Vertex AI `max_output_tokens=2048` and strict timeout (`25s`).
- Billing alert configured at **\$25**, **\$50**, and **\$80** in GCP Billing Console.

---

## 7. Security Controls Summary

1. **Read-Only Agent Sandbox:** ADK agent tools only expose `GET`/read operations scoped to `demo_session_id`. Even if prompt-injected via audio/text, the agent cannot mutate Firestore or send notifications.
2. **Deterministic Execution Gate:** `ExecutionService` validates every field type, enum, foreign key (`order_id`, `customer_id`, `assignee_id`), and state transition (`AWAITING_APPROVAL -> EXECUTED`) before writing.
3. **Tenant / Demo Session Isolation:** Every Firestore read/write is rooted at `demo_sessions/{session_id}/...`. `session_id` is validated as a strict UUIDv4; cross-session access is structurally impossible.
4. **No Real Customer PII:** All seeded data is synthetic (fictional companies, synthetic emails like `sarah.chen@taskweave.demo`).
5. **Input & Upload Hardening:** Strict audio MIME whitelist (`audio/webm`, `audio/wav`, `audio/mp4`, `audio/mpeg`), size cap (5 MB), and Pydantic validation on all JSON payloads.

---

## 8. Acceptance Criteria (Prototype Readiness)

- [ ] **AC-1 (Zero-Friction Demo):** Opening the deployed Cloud Run URL automatically provisions an isolated `demo_session_id` with synthetic customers, orders, and team members without login.
- [ ] **AC-2 (Voice-to-Plan):** Speaking a natural 5–20 second operational update produces an accurate transcript and a structured `ProposedActionPlan` (delivery record + ≥1 follow-up task + ≥1 manager notification) in `< 8 seconds` p95.
- [ ] **AC-3 (No Unapproved Writes):** Before clicking "Approve & Execute", zero records exist in `deliveries`, `tasks`, or `notifications` for that workflow.
- [ ] **AC-4 (Editable Approval & Atomic Execution):** Editing a proposed field (e.g., task priority or delivery notes) and approving writes all resulting records atomically and updates the dashboard immediately.
- [ ] **AC-5 (Idempotency):** Double-clicking "Approve & Execute" or retrying with the same `idempotency_key` never creates duplicate records.
- [ ] **AC-6 (Clarification / Rejection Flow):** Ambiguous voice input (e.g., unknown order ID) surfaces clear validation warnings/questions instead of guessing; rejecting a plan transitions it cleanly to `REJECTED` with zero side effects.
- [ ] **AC-7 (Session Isolation):** Two browser tabs with different `demo_session_id` values cannot see each other's workflows or records.
