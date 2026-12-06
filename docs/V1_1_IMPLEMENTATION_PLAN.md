# TaskWeave VoiceOps v1.1 implementation plan

## 1. Current architecture

React and Vite serve through one FastAPI application on Cloud Run. Workflows are scoped to Firestore demo sessions. The Google ADK planner uses Gemini through Vertex AI and exposes read-only tools. WorkflowService stores a versioned proposal. ExecutionService revalidates the approved draft and commits the workflow, records, audit and idempotency receipt atomically. The release runbook uses an IAM-restricted smoke service before digest-based production promotion.

## 2. Escalation root cause

ORD-1043 has 24 expected crates and an enterprise customer. Delivering 20 creates a four-crate shortage and requires a Manager or the order customer's account manager. The legacy ADK policy tool accepted inferred discrepancy, condition and tier values and returned a boolean plus severity. Team lookup returned operational assignees alongside escalation candidates. Gemini picked a dispatcher, which the final validator correctly rejected. The edit screen used saved planning errors and treated any draft edit as enough to try approval.

## 3. Affected files

- Backend policy resolution, ADK planning instructions/tools, shared validation, WorkflowService, approval API, workflow models and offline regression tests.
- Frontend API client, workflow types, and PlanReviewCard.
- API and agent documentation plus this plan.

## 4. Proposed architecture

Share escalation eligibility between ADK's order-aware policy tool, planning normalization and deterministic validation. Compute policy inputs from the scoped order, customer and delivery history. When mandatory escalation is absent from an otherwise valid proposal, add a distinct reviewable alert for the known account manager or the sole eligible manager. Preserve existing drafts, including explicit recipients and task assignments. Ask for clarification if no safe recipient can be chosen. Reuse existing planning snapshots and preserve transactional approval as the authority on current data.

## 5. API contract

Add POST /api/v1/workflows/{workflow_id}/validate. It accepts the edited plan and reviewed plan version/hash. It returns blocking issues, warnings and a normalized preview against current session data. Missing or stale revision and non-reviewable states follow existing API error conventions. The route does not reserve a planning quota slot. The workflow response may include server-authored policy additions for review.

## 6. Frontend

Debounce checks on the serialized editable draft, abort superseded calls, and only apply results keyed to the current session, workflow, revision and draft. Show pending, error and retry states. Gate approval on the latest successful validation and voice confirmation when applicable. Bind confirmation to the exact draft. Show policy additions separately from model-generated warnings and keep them editable.

## 7. Dependencies and sequencing

Implement backend policy resolution before wiring the read-only validation endpoint, then integrate the existing review card. Use the existing React, Fetch, FastAPI, Firestore, ADK and Gemini stack. Phases 3 and 4 were authorized after the local Phase 1 and 2 checkpoint. Phase 5 and later remain separate.

## 8. Security implications

ADK tools expose only session-scoped reference data and remain read-only. Draft validation uses the same session header as workflow review, performs no business mutation, and cannot bypass transactional approval. Approval checks plan revision, idempotency, voice confirmation and authoritative data inside execution. Server-authored policy additions are proposed simulated notifications only.

## 9. Testing

Keep the existing offline suite. Reproduce the ORD-1043 Dispatcher draft, verify its new mandatory recipient, and test missing or ambiguous eligible recipients. Check edits that break and restore eligibility or references, stale revisions, cross-session access, quota and write isolation, and final approval revalidation. Build the frontend and manually exercise rapid edits, fetch failures, and voice confirmation in the restricted smoke service after approval.

## 10. Performance measurement

Later work should capture browser startup and upload timing, server context retrieval, ADK elapsed time, provider timing where exposed, validation, Firestore commit and end-to-end timing. Compare cold and warm samples with the same scenarios, environment and audio fixtures before optimization. Track planning requests separately from Gemini turns. Phase 2 edits introduce no Gemini calls; measure live latency before setting budgets or making claims.

## 11. Rollback

Keep production traffic unchanged during development. After authorized smoke verification, follow the release runbook and promote by immutable digest. Restore the captured revision weights on rollback. Firestore writes already committed remain. The new workflow metadata is additive and has a default for earlier documents.

## 12. Acceptance by phase

| Phase | Acceptance |
|---|---|
| 1. Policy-aware planning | ORD-1043 routes mandatory escalation to an eligible member based on business data. Original intent is visible. No safe recipient produces clarification. |
| 2. Live validation | Structured edits invoke only deterministic validation. Superseded responses cannot enable approval. Current valid drafts and confirmed voice reviews remain approvable. |
| 3. Multilingual voice | Preserve original multilingual transcripts and confirm entities, counts and actions against real audio fixtures before claiming support. |
| 4. Recording | Test permission handling, waveform, speech and silence detection, preview, cancellation and resource cleanup across desktop and mobile. |
| 5. Clarification | Voice and text turns retain workflow context and enforce quota and revision checks. Spoken output is optional and can be muted. |
| 6. Performance | Report measured cold and warm before/after timings. Preserve isolation and execution guarantees. |
| 7. UI/UX | Preserve the dark theme and verify keyboard operation, mobile layout, progress and actionable error states. |
| 8. Analytics | Derive session-scoped metrics from committed records with explicit denominators, compatible units and simulated-data labels. |


## 13. Phase 3 and 4 implementation

Gemini handles native audio through the existing ADK pipeline. It returns the verbatim transcript and a language observation, alongside English business drafts. Deterministic transcript checks handle Unicode digits and a bounded vocabulary of regional counts and spoken order IDs. When explicit recognition cannot be grounded, or a recognized order, count, unit or condition conflicts with the draft, the workflow requests clarification. The original audio transcript stays visible after text clarification. The final approval transaction rechecks recognized evidence, policy, revision and explicit voice confirmation.

MediaRecorder collects a local clip. Web Audio supplies a waveform and an adaptive energy gate. Silence only stops the recording after sustained speech has been detected. The browser presents a preview and waits for Analyze recording. If monitoring is unavailable, manual stop and preview still work. The nominal cap remains 60 seconds with 5 MB maximum upload size. A recording that overruns 60 seconds because a browser throttles timers is discarded.

The browser measures recording and upload duration, plus elapsed time from sending audio to receiving the plan response. The backend measures planning and deterministic validation separately; validation includes session reference reads. These timings are observations per request. They are not benchmark or language verification results. See [voice evaluation](VOICE_EVALUATION.md) for the manual audio cases.
