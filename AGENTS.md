# AGENTS.md — TaskWeave VoiceOps

Guidelines for AI coding agents and Team Griddy engineers working in this repository.

---

## 1. Non-Negotiable Architectural Invariants

1. **Modular Monolith Only:** Keep the backend as a single FastAPI application under `backend/app/`. Do not introduce microservices, Celery, Redis, or message queues.
2. **Read-Only AI Agent Boundary:** The Google ADK planning agent (`backend/app/modules/agent/`) MUST ONLY have read-only tools. **Never** give the agent tools that write to Firestore, send real emails/webhooks, or mutate state.
3. **Deterministic Execution Boundary:** All business writes (`delivery_records`, `follow_up_tasks`, `notifications`, `audit_logs`) MUST flow through `ExecutionService` (`backend/app/modules/execution/`) after explicit human approval (`POST /api/v1/workflows/{id}/approve`) with idempotency checking and an atomic Firestore transaction.
4. **Strict Demo Session Isolation:** Every Firestore read and write MUST go through `FirestoreRepository` (`backend/app/repositories/firestore_repo.py`) and be scoped to `demo_sessions/{session_id}/...`. Never query across sessions.
5. **Synthetic Data Only:** Never commit real customer names, real emails, API keys, or GCP service account JSON files.

---

## 2. Tech Stack

- **Frontend:** React, TypeScript, Vite, Tailwind CSS (`frontend/`)
- **Backend:** Python 3.12, FastAPI, Pydantic v2 (`backend/`)
- **Agent & AI:** Google ADK (`google-adk`) + Gemini via Vertex AI (`GOOGLE_GENAI_USE_VERTEXAI=TRUE`, `gemini-3.5-flash-lite`, `GOOGLE_CLOUD_LOCATION=global`)
- **Database:** Cloud Firestore (Native Mode)
- **Deployment:** Single Cloud Run container (`backend/Dockerfile` building frontend + backend)

---

## 3. Coding & Testing Conventions

- **Type Safety:** Python code must use full type hints and Pydantic v2 models. TypeScript must compile with `tsc --noEmit` cleanly.
- **State Machine:** Always use `app/domain/state_machine.py` to validate workflow status transitions.
- **Testing:**
  - Unit tests (`backend/tests/unit/`) must mock Vertex AI and Firestore so they run fast and offline.
  - Key invariants to test: state machine transitions, `ExecutionService` idempotency, referential integrity rejection, and read-only agent tool isolation.
- **Keep It Lean:** Prioritize end-to-end working demo reliability over premature abstractions.
