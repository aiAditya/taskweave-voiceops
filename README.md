# TaskWeave VoiceOps

**Team:** Team Griddy  
**Hackathon:** Build with Google Gemini  
**Problem Statement:** Voice-Driven Agentic Workflow Automation  

TaskWeave VoiceOps is a voice-first enterprise operations agent that converts natural spoken field instructions into **validated delivery records**, **follow-up tasks**, and **manager notifications**—using **Google ADK** and **Gemini on Vertex AI** for read-only intelligent planning, paired with a **human-in-the-loop approval gate** and a **deterministic FastAPI + Firestore execution service**.

---

## Key Features

- **Voice-First Multimodal Planning:** Speak naturally (e.g., *"Order ORD-1042 delivered to Acme Logistics, 2 pallets were damaged so only 8 accepted, notify Sarah"*); Gemini on Vertex AI transcribes, queries synthetic enterprise context via read-only ADK tools, and proposes a structured action plan.
- **Strict Plan-Approve-Execute Safety:** The AI agent cannot mutate business data. Operators review and optionally edit the proposed delivery record, tasks, and alerts before clicking **Approve & Execute**.
- **Atomic & Idempotent Execution:** Approved plans are validated deterministically and committed in a single Firestore transaction with full audit logging.
- **Zero-Registration Public Demo:** Reviewers automatically receive an isolated `demo_session_id` pre-seeded with synthetic customers, orders, and team members—plus one-click sample scenarios, per-session workflow quotas, and per-IP rate limiting.

---

## Architecture Documentation

- [High-Level Design (HLD)](docs/HLD.md) — System architecture, sequence diagram, repository layout, Cloud Run deployment, and \$100 GCP budget plan.
- [Low-Level Design (LLD)](docs/LLD.md) — Module responsibilities, workflow state machine, deterministic execution service, and UI components.
- [Agent Design](docs/AGENT_DESIGN.md) — Google ADK `voiceops_planner` agent, read-only tool contracts, structured output schema, and guardrails.
- [API Contracts](docs/API_CONTRACTS.md) — REST & multipart voice endpoints, request/response schemas, and error codes.
- [Database Schema](docs/DATABASE_SCHEMA.md) — Firestore subcollection hierarchy, document schemas, TTL, and synthetic seed dataset.
- [Agent & Engineering Guidelines](AGENTS.md) — Repository invariants and development conventions.

---

## Local Development

### Backend (FastAPI + Google ADK)
```bash
cd backend
python -m venv .venv
source .venv/bin/activate  # Windows: .venv\Scripts\activate
pip install -e ".[dev]"
cp .env.example .env       # Set STORAGE_BACKEND=memory for offline dev
uvicorn app.main:app --reload --port 8000
```

### Frontend (React + TypeScript + Vite + Tailwind)
```bash
cd frontend
npm install
npm run dev
```

### Tests & Build Verification
```bash
pytest backend/tests -v
npm run build --prefix frontend
```

---

## Cloud Run Deployment (Google Cloud Shell + Artifact Registry)

Target configuration:
- **GCP Project:** `taskweave-voiceops`
- **Cloud Run Region:** `asia-south1`
- **Artifact Registry:** `asia-south1-docker.pkg.dev/taskweave-voiceops/taskweave/taskweave-voiceops`
- **Runtime Service Account:** `taskweave-runtime@taskweave-voiceops.iam.gserviceaccount.com` (uses Application Default Credentials)
- **Vertex AI Location:** `global` (configurable via `GOOGLE_CLOUD_LOCATION`)
- **Model:** `gemini-3.5-flash-lite` (configurable via `GEMINI_MODEL`)

Use the [authenticated smoke and production promotion runbook](docs/RELEASE_RUNBOOK.md). It builds only committed source, deploys the candidate to the separate IAM-restricted smoke service, and records the tested image digest.
