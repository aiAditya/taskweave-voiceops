import { AlertTriangle, CheckCircle2, HelpCircle, Trash2, Wrench, XCircle } from "lucide-react";
import { useEffect, useState } from "react";
import { getStoredSessionId, validateWorkflowPlan } from "../api/client";
import { AudioPreview } from "./VoiceRecorder";
import {
  DeliveryCondition,
  NotificationChannel,
  NotificationSeverity,
  PlanValidationPreview,
  ProposedActionPlan,
  ReferenceData,
  TaskPriority,
  WorkflowRun,
} from "../types/workflow";

interface Props {
  sessionId: string;
  workflow: WorkflowRun;
  audioPreview: Blob | null;
  voiceTimes: { recordingMs: number; uploadMs: number | null; requestMs: number } | null;
  reference: ReferenceData | null;
  busy: boolean;
  onApprove: (workflowId: string, editedPlan: ProposedActionPlan, voiceReviewConfirmed: boolean) => void;
  onReject: (workflowId: string) => void;
  onClarify: (workflowId: string, text: string) => void;
}

export function PlanReviewCard({
  sessionId,
  workflow,
  audioPreview,
  voiceTimes,
  reference,
  busy,
  onApprove,
  onReject,
  onClarify,
}: Props) {
  const [plan, setDraft] = useState<ProposedActionPlan | null>(workflow.proposed_plan);
  const [clarifyText, setClarifyText] = useState("");
  const [confirmedRevision, setConfirmedRevision] = useState<string | null>(null);
  const [showTrace, setShowTrace] = useState(false);

  const [validation, setValidation] = useState<{
    key: string;
    result?: PlanValidationPreview;
    error?: string;
  } | null>(null);
  const [validationAttempt, setValidationAttempt] = useState(0);
  const { workflow_id: workflowId, plan_version: version, plan_hash: hash, status } = workflow;
  const legacyTextPlan = workflow.input_type === "TEXT" && workflow.raw_instruction === null;
  const reviewRevision = JSON.stringify([sessionId, workflowId, version, hash, plan]);
  const validationKey = JSON.stringify([reviewRevision, validationAttempt]);
  const initialVoiceValidation = (workflow.input_type === "VOICE" || workflow.voice_clarification_received)
    && validationAttempt === 0 && status === "AWAITING_APPROVAL" ? workflow.validation_result : null;
  const currentValidation = validation?.key === validationKey
    ? validation
    : initialVoiceValidation && plan
      ? { result: { normalized_plan: plan, validation_result: initialVoiceValidation }, error: undefined }
      : null;

  useEffect(() => {
    if (status !== "AWAITING_APPROVAL" || !plan || legacyTextPlan || initialVoiceValidation) return;
    const controller = new AbortController();
    const isCurrent = () => !controller.signal.aborted && getStoredSessionId() === sessionId;
    const timer = window.setTimeout(() => {
      validateWorkflowPlan(sessionId, workflowId, plan, version, hash, controller.signal)
        .then((result) => {
          if (isCurrent()) setValidation({ key: validationKey, result });
        })
        .catch((error: unknown) => {
          if (isCurrent()) {
            setValidation({
              key: validationKey,
              error: error instanceof Error ? error.message : "Plan validation failed.",
            });
          }
        });
    }, 300);
    return () => {
      window.clearTimeout(timer);
      controller.abort();
    };
  }, [sessionId, workflowId, version, hash, status, plan, validationKey, legacyTextPlan, initialVoiceValidation]);

  function setPlan(next: ProposedActionPlan) {
    setDraft(next);
    setValidationAttempt((attempt) => attempt + 1);
    setConfirmedRevision(null);
  }

  const members = reference?.team_members ?? [];

  const languageNames = { en: "English", hi: "Hindi", mr: "Marathi", kn: "Kannada", te: "Telugu", und: "Unknown" };
  const languages = workflow.detected_languages ?? [];
  const detected = languages.length === 2 && languages.includes("en") && languages.includes("hi")
    ? "Hindi + English (Hinglish)"
    : languages.map((language) => languageNames[language]).join(" + ");
  const orderUnit = reference?.orders.find((order) => order.order_id === plan?.delivery_record?.order_id)?.unit;
  const voiceDetails = (workflow.input_type === "VOICE" || workflow.voice_clarification_received) && (
    <div className="mt-2 text-xs text-slate-300">
      <p>Model-detected language: {detected || "Unknown"}</p>
      {audioPreview && <details className="mt-2">
        <summary className="cursor-pointer">Play last analyzed recording</summary>
        <AudioPreview blob={audioPreview} />
      </details>}
      {(voiceTimes || workflow.initial_voice_timing) && (
        <details className="mt-1">
          <summary className="cursor-pointer">Initial voice timing</summary>
          <dl className="mt-1 grid grid-cols-1 gap-x-2 gap-y-1 sm:grid-cols-2">
            {voiceTimes && <>
              <div><dt className="inline">Recording: </dt><dd className="inline">{voiceTimes.recordingMs} ms</dd></div>
              <div><dt className="inline">Audio upload: </dt><dd className="inline">{voiceTimes.uploadMs === null ? "Unavailable" : `${voiceTimes.uploadMs} ms`}</dd></div>
              <div><dt className="inline">Total, send to plan response: </dt><dd className="inline">{voiceTimes.requestMs} ms</dd></div>
            </>}
            {workflow.initial_voice_timing && <>
              <div><dt className="inline">Agent planning: </dt><dd className="inline">{workflow.initial_voice_timing.planning_ms} ms</dd></div>
              <div><dt className="inline">Deterministic validation: </dt><dd className="inline">{workflow.initial_voice_timing.validation_ms} ms</dd></div>
            </>}
          </dl>
        </details>
      )}
    </div>
  );

  const clarificationHistory = workflow.clarifications.length > 0 && (
    <details className="mt-2 text-xs text-slate-300" open={workflow.clarifications.length === 1}>
      <summary className="cursor-pointer">Operator clarifications</summary>
      <ol className="mt-1 list-decimal space-y-1 pl-5">
        {workflow.clarifications.map((reply, index) => (
          <li key={index}>{reply || "Audio could not be transcribed"}</li>
        ))}
      </ol>
    </details>
  );

  if (workflow.status === "NEEDS_CLARIFICATION") {
    return (
      <section className="rounded-2xl border border-amber-500/40 bg-amber-950/20 p-5 shadow-xl">
        <div className="flex items-start gap-3">
          <HelpCircle className="mt-0.5 h-5 w-5 text-amber-400" />
          <div className="flex-1">
            <h3 className="text-base font-semibold text-amber-200">
              Clarification Needed Before Planning
            </h3>
            <p className="mt-1 text-xs text-slate-300">
              {workflow.input_type === "VOICE" ? "Original transcript" : "Transcript"}: <span className="italic">"{workflow.transcript}"</span>
            </p>
            {voiceDetails}
            {clarificationHistory}
            <ul className="mt-3 list-disc space-y-1 pl-5 text-sm text-amber-100">
              {workflow.clarification_questions.map((q, i) => (
                <li key={i}>{q}</li>
              ))}
            </ul>
            <button type="button" disabled={busy} onClick={() => onReject(workflow.workflow_id)}
              className="mt-3 rounded-lg border border-slate-700 px-3 py-2 text-sm text-slate-200 disabled:opacity-50">
              Reject plan
            </button>
          </div>
        </div>
      </section>
    );
  }

  if (workflow.status !== "AWAITING_APPROVAL" || !plan) {
    return null;
  }

  const updateDelivery = (patch: Partial<NonNullable<ProposedActionPlan["delivery_record"]>>) => {
    if (!plan.delivery_record) return;
    setPlan({ ...plan, delivery_record: { ...plan.delivery_record, ...patch } });
  };

  const liveResult = currentValidation?.result;
  const blockingErrors = liveResult?.validation_result.blocking_errors ?? [];
  const reviewErrors = blockingErrors.filter((error) => {
    const recipient = /^notifications\[(\d+)\]\.recipient_id$/.exec(error.field ?? "");
    return !recipient || Boolean(plan?.notifications[Number(recipient[1])]?.recipient_id.trim());
  });
  const warnings = liveResult?.validation_result.warnings ?? [];
  const policyAdditions = workflow.validation_result?.policy_additions ?? [];
  const impact = liveResult?.normalized_plan.delivery_record;
  const isVoice = workflow.input_type === "VOICE" || workflow.voice_clarification_received;
  const voiceReviewConfirmed = isVoice && confirmedRevision === reviewRevision;
  const expected = impact?.expected_quantity ?? plan.delivery_record?.expected_quantity;
  const delivered = plan.delivery_record?.delivered_quantity;
  const completion = expected && delivered != null && delivered >= 0 && delivered <= expected
    ? Math.round(delivered / expected * 100)
    : null;
  const canApprove = plan.notifications.every((notification) => Boolean(notification.recipient_id.trim()))
    && liveResult?.validation_result.valid === true
    && getStoredSessionId() === sessionId
    && (!isVoice || voiceReviewConfirmed);

  function addNotification() {
    if (!plan) return;
    setPlan({
      ...plan,
      notifications: [...plan.notifications, {
        recipient_id: "",
        channel: "IN_APP_ALERT",
        severity: "INFO",
        subject: plan.delivery_record
          ? `Delivery update for ${plan.delivery_record.order_code}`
          : "Workflow update",
        message: "Please review this update.",
      }],
    });
  }

  return (
    <section className="plan-review panel p-4 sm:p-6">
      <div className="flex flex-col gap-2 border-b border-slate-800 pb-4 sm:flex-row sm:items-center sm:justify-between">
        <div>
          <div className="flex flex-wrap items-center gap-2">
            <h2 className="text-base font-semibold text-white">
              Review proposed workflow
            </h2>
            <span className="text-xs text-slate-300" role="status" aria-live="polite">
              {legacyTextPlan ? "Original instruction required"
                : currentValidation?.error ? "Validation unavailable"
                : !liveResult ? "Checking draft…"
                : liveResult.validation_result.valid ? "Draft validated"
                : "Changes required"}
            </span>
          </div>
          <p className="mt-1 text-xs text-slate-300">
            {workflow.input_type === "VOICE" ? "Original transcript" : "Transcript"}: <span className="italic text-slate-200">"{workflow.transcript}"</span>
          </p>
          {voiceDetails}
          {clarificationHistory}
        </div>

        <button
          type="button"
          onClick={() => setShowTrace(!showTrace)}
          className="inline-flex items-center gap-1.5 self-start rounded-lg border border-slate-700 bg-slate-800 px-2.5 py-1 text-xs text-slate-300 hover:bg-slate-700"
        >
          <Wrench className="h-3.5 w-3.5" />
          {showTrace ? "Hide" : "Show"} Read-Only Tool Trace ({workflow.tool_trace.length})
        </button>
      </div>

      {workflow.raw_instruction && workflow.raw_instruction !== workflow.transcript && (
        <p className="mt-3 text-xs text-slate-300">Original instruction · {workflow.raw_instruction}</p>
      )}


      {showTrace && (
        <div className="mt-3 rounded-xl border border-slate-800 bg-slate-950/80 p-3 text-xs">
          {workflow.tool_trace.map((t, idx) => (
            <div key={idx} className="flex items-center justify-between py-1 font-mono text-slate-400">
              <span>
                <span className="text-emerald-400">READ</span> {t.tool}({JSON.stringify(t.args)})
              </span>
              <span>{t.duration_ms}ms</span>
            </div>
          ))}
        </div>
      )}

      {currentValidation?.error && (
        <div className="mt-4 rounded-xl border border-rose-500/40 p-3 text-sm text-rose-200" role="alert">
          <p>{currentValidation.error}</p>
          <button type="button" onClick={() => setValidationAttempt((attempt) => attempt + 1)}
            className="mt-2 rounded-lg bg-slate-800 px-3 py-1.5 text-slate-100">
            Retry validation
          </button>
        </div>
      )}

      {reviewErrors.length > 0 && (
        <div className="mt-4 rounded-xl border border-rose-500/40 bg-rose-500/10 p-3" role="alert">
          <h3 className="text-xs font-semibold text-rose-300">Resolve before approval</h3>
          <ul className="mt-1.5 list-disc space-y-1 pl-5 text-xs text-rose-200">
            {reviewErrors.map((error, index) => <li key={index}>{error.message}</li>)}
          </ul>
        </div>
      )}

      {(policyAdditions.length > 0 || warnings.length > 0) && (
        <div className="mt-4 rounded-xl border border-amber-500/30 bg-amber-500/10 p-3">
          <h3 className="flex items-center gap-2 text-xs font-semibold text-amber-300">
            <AlertTriangle className="h-4 w-4" /> Policy and validation notes
          </h3>
          <ul className="mt-1.5 list-disc space-y-1 pl-5 text-xs text-amber-200">
            {policyAdditions.map((note) => <li key={note}>Original proposal: {note}</li>)}
            {warnings.map((warning, index) => <li key={index}>{warning}</li>)}
          </ul>
        </div>
      )}

      <fieldset disabled={busy} className="mt-4 min-w-0">
        <div className="plan-fields">
        {plan.delivery_record && (
          <section aria-label="Delivery summary" className="review-delivery rounded-xl border border-indigo-400/20 bg-indigo-400/5 p-4">
            <h3 className="break-words text-lg font-semibold text-indigo-100">{plan.delivery_record.order_code}<span className="ml-2 text-sm font-medium text-slate-300">{plan.delivery_record.customer_name}</span></h3>
            <dl className="review-metrics mt-4 text-sm">
              <div><dt className="text-xs text-slate-400">Expected</dt><dd>{impact?.expected_quantity ?? plan.delivery_record.expected_quantity} {orderUnit}</dd></div>
              <div><dt className="text-xs text-slate-400">Delivered</dt><dd>{plan.delivery_record.delivered_quantity ?? "Unspecified"} {orderUnit}</dd></div>
              <div><dt className="text-xs text-slate-400">Shortage</dt><dd>{impact?.discrepancy_quantity ?? "Pending check"}</dd></div>
              <div><dt className="text-xs text-slate-400">Condition</dt><dd>{plan.delivery_record.condition}</dd></div>
            </dl>
            {completion !== null && (
              <label className="mt-4 block text-xs text-slate-300">
                Delivery completion · {completion}%
                <progress className="mt-2 block h-2 w-full accent-indigo-400" max={100} value={completion} />
              </label>
            )}
          </section>
        )}

          {/* Delivery Record */}
          <div className="review-delivery rounded-xl border border-slate-800 bg-slate-950/60 p-4">
            <h3 className="text-xs font-semibold uppercase tracking-wider text-slate-400">
              Delivery Record
            </h3>
            {plan.delivery_record ? (
              <div className="mt-3 space-y-2.5 text-xs">
                <div className="review-fields">
                  <div>
                    <span className="text-slate-400">Derived status</span>
                    <p className="mt-1 rounded-lg border border-slate-800 px-2 py-1.5 text-slate-200">
                      {impact && liveResult?.validation_result.valid ? impact.status : "Pending validation"}
                    </p>
                  </div>
                  <label className="block">
                    <span className="text-slate-400">Condition</span>
                    <select
                      value={plan.delivery_record.condition}
                      onChange={(e) =>
                        updateDelivery({ condition: e.target.value as DeliveryCondition })
                      }
                      className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-900 px-2 py-1.5 text-white"
                    >
                      <option value="GOOD">GOOD</option>
                      <option value="DAMAGED">DAMAGED</option>
                      <option value="PARTIAL">PARTIAL</option>
                      <option value="REFUSED">REFUSED</option>
                    </select>
                  </label>
                </div>
                <div className="review-fields">
                  <label className="block">
                    <span className="text-slate-400">Delivered {orderUnit ? `(${orderUnit})` : ""}</span>
                    <input
                      type="number"
                      min={0}
                      value={plan.delivery_record.delivered_quantity ?? ""}
                      onChange={(e) =>
                        updateDelivery({
                          delivered_quantity: e.target.value === "" ? null : Number(e.target.value),
                        })
                      }
                      className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-900 px-2 py-1.5 text-white"
                    />
                  </label>
                  <div className="block">
                    <span className="text-slate-400">Expected / Short</span>
                    <div className="mt-1 rounded-lg border border-slate-800 bg-slate-900/50 px-2 py-1.5 text-slate-300">
                      {plan.delivery_record.expected_quantity} /{" "}
                      <span className="text-amber-300">
                        {impact && liveResult?.validation_result.valid ? `${impact.discrepancy_quantity} short` : "Checking shortage"}
                      </span>
                    </div>
                  </div>
                </div>
                <label className="block">
                  <span className="text-slate-400">Notes</span>
                  <textarea
                    rows={2}
                    value={plan.delivery_record.notes}
                    onChange={(e) => updateDelivery({ notes: e.target.value })}
                    className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-900 px-2 py-1.5 text-white"
                  />
                </label>
              </div>
            ) : (
              <p className="mt-3 text-xs text-slate-500">No delivery record proposed.</p>
            )}
          </div>

          {/* Follow-Up Tasks */}
          <div className="rounded-xl border border-slate-800 bg-slate-950/60 p-4">
            <h3 className="text-xs font-semibold uppercase tracking-wider text-slate-400">
              Follow-Up Tasks ({plan.follow_up_tasks.length})
            </h3>
            <div className="mt-3 space-y-3">
              {plan.follow_up_tasks.map((task, idx) => (
                <div key={idx} className="space-y-4 rounded-xl border border-slate-800 bg-slate-900/70 p-4 text-xs">
                  <div className="flex items-start justify-between gap-2">
                    <input
                      type="text"
                      value={task.title}
                      onChange={(e) => {
                        const next = [...plan.follow_up_tasks];
                        next[idx] = { ...task, title: e.target.value };
                        setPlan({ ...plan, follow_up_tasks: next });
                      }}
                      className="w-full rounded border border-slate-700 bg-slate-950 px-2 py-1 font-medium text-white"
                    />
                    <button
                      type="button"
                      onClick={() => {
                        const next = plan.follow_up_tasks.filter((_, i) => i !== idx);
                        setPlan({ ...plan, follow_up_tasks: next });
                      }}
                      className="review-delete text-slate-400 hover:text-rose-300"
                      title="Remove task"
                    >
                      <Trash2 className="h-3.5 w-3.5" />
                    </button>
                  </div>
                  <div className="review-fields">
                    <select
                      value={task.assignee_id}
                      onChange={(e) => {
                        const next = [...plan.follow_up_tasks];
                        next[idx] = { ...task, assignee_id: e.target.value };
                        setPlan({ ...plan, follow_up_tasks: next });
                      }}
                      className="rounded border border-slate-700 bg-slate-950 px-2 py-1 text-slate-200"
                    >
                      {members.map((m) => (
                        <option key={m.member_id} value={m.member_id}>
                          {m.name} ({m.role})
                        </option>
                      ))}
                    </select>
                    <select
                      value={task.priority}
                      onChange={(e) => {
                        const next = [...plan.follow_up_tasks];
                        next[idx] = { ...task, priority: e.target.value as TaskPriority };
                        setPlan({ ...plan, follow_up_tasks: next });
                      }}
                      className="rounded border border-slate-700 bg-slate-950 px-2 py-1 text-slate-200"
                    >
                      <option value="LOW">LOW</option>
                      <option value="MEDIUM">MEDIUM</option>
                      <option value="HIGH">HIGH</option>
                      <option value="URGENT">URGENT</option>
                    </select>
                  </div>
                </div>
              ))}
              {plan.follow_up_tasks.length === 0 && (
                <p className="text-xs text-slate-500">No follow-up tasks proposed.</p>
              )}
            </div>
          </div>

          {/* Manager Notifications */}
          <div className="rounded-xl border border-slate-800 bg-slate-950/60 p-4">
            <h3 className="text-xs font-semibold uppercase tracking-wider text-slate-400">
              Manager Notifications ({plan.notifications.length})
            </h3>
            <div className="mt-3 space-y-3">
              {plan.notifications.map((n, idx) => (
                <div key={idx} className="space-y-4 rounded-xl border border-slate-800 bg-slate-900/70 p-4 text-xs">
                  <div className="flex min-w-0 items-center justify-between gap-2">
                    <h4 className="font-semibold text-slate-200">Notification {idx + 1}</h4>
                    <button
                      type="button"
                      aria-label={`Remove notification ${idx + 1}`}
                      onClick={() => {
                        const next = plan.notifications.filter((_, i) => i !== idx);
                        setPlan({ ...plan, notifications: next });
                      }}
                      className="review-delete text-slate-400 hover:text-rose-300"
                    >
                      <Trash2 className="h-3.5 w-3.5" />
                    </button>
                  </div>
                  <div className="review-fields">
                    <label className="min-w-0">
                      Recipient <span className="text-rose-300">(required)</span>
                    <select
                      aria-label={`Recipient for notification ${idx + 1}`}
                      required
                      aria-invalid={!n.recipient_id.trim() || undefined}
                      aria-describedby={!n.recipient_id.trim() ? `recipient-error-${idx}` : undefined}
                      value={n.recipient_id}
                      onChange={(e) => {
                        const next = [...plan.notifications];
                        next[idx] = { ...n, recipient_id: e.target.value };
                        setPlan({ ...plan, notifications: next });
                      }}
                      className="flex-1 rounded border border-slate-700 bg-slate-950 px-2 py-1 text-slate-200"
                    >
                      <option value="" disabled>Select recipient</option>
                      {members.map((m) => (
                        <option key={m.member_id} value={m.member_id}>
                          {m.name} ({m.role})
                        </option>
                      ))}
                    </select>
                    {!n.recipient_id.trim() && <span id={`recipient-error-${idx}`} className="mt-1 block text-rose-300">Please select a notification recipient.</span>}
                    </label>
                    <label className="min-w-0">Priority
                    <select
                      value={n.severity}
                      onChange={(e) => {
                        const next = [...plan.notifications];
                        next[idx] = { ...n, severity: e.target.value as NotificationSeverity };
                        setPlan({ ...plan, notifications: next });
                      }}
                      className="rounded border border-slate-700 bg-slate-950 px-2 py-1 text-slate-200"
                    >
                      <option value="INFO">INFO</option>
                      <option value="WARNING">WARNING</option>
                      <option value="HIGH">HIGH</option>
                      <option value="CRITICAL">CRITICAL</option>
                    </select>
                    </label>
                  </div>
                  <label className="block">Channel
                  <select
                    value={n.channel}
                    onChange={(e) => {
                      const next = [...plan.notifications];
                      next[idx] = { ...n, channel: e.target.value as NotificationChannel };
                      setPlan({ ...plan, notifications: next });
                    }}
                    className="w-full rounded border border-slate-700 bg-slate-950 px-2 py-1 text-slate-300"
                  >
                    <option value="IN_APP_ALERT">In-app alert</option>
                    <option value="EMAIL_SIMULATED">Email (simulated)</option>
                    <option value="SLACK_SIMULATED">
                        {reference?.slack_live_enabled ? "Slack (operator dispatch)" : "Slack (simulated)"}
                      </option>
                  </select>
                  </label>
                  <input
                    type="text"
                    aria-label={`Subject for notification ${idx + 1}`}
                    value={n.subject}
                    onChange={(e) => {
                      const next = [...plan.notifications];
                      next[idx] = { ...n, subject: e.target.value };
                      setPlan({ ...plan, notifications: next });
                    }}
                    className="w-full rounded border border-slate-700 bg-slate-950 px-2 py-1 font-medium text-white"
                  />
                  <textarea
                    rows={2}
                    aria-label={`Message for notification ${idx + 1}`}
                    value={n.message}
                    onChange={(e) => {
                      const next = [...plan.notifications];
                      next[idx] = { ...n, message: e.target.value };
                      setPlan({ ...plan, notifications: next });
                    }}
                    className="w-full rounded border border-slate-700 bg-slate-950 px-2 py-1 text-slate-200"
                  />
                </div>
              ))}
              <button
                type="button"
                disabled={busy}
                onClick={addNotification}
                className="rounded-lg border border-slate-700 px-2.5 py-1.5 text-xs text-slate-200 disabled:opacity-50"
              >
                Add notification
              </button>
            </div>
          </div>
        </div>
      </fieldset>

      {(blockingErrors.length > 0 || legacyTextPlan || isVoice) && (
        <form
          className="mt-4 flex gap-2"
          onSubmit={(event) => {
            event.preventDefault();
            if (clarifyText.trim()) onClarify(workflow.workflow_id, clarifyText.trim());
          }}
        >
          <input
            aria-label="Correct order or delivery details"
            value={clarifyText}
            onChange={(event) => setClarifyText(event.target.value)}
            placeholder={legacyTextPlan ? "Restate the original report" : "Correct the order or delivery details"}
            className="min-w-0 flex-1 rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-sm"
          />
          <button type="submit" disabled={busy || !clarifyText.trim()} className="rounded-lg bg-slate-800 px-3 py-2 text-sm disabled:opacity-50">
            Replan
          </button>
        </form>
      )}

      {isVoice && (
        <label className="mt-4 flex items-start gap-2 text-sm text-slate-200">
          <input
            type="checkbox"
            checked={voiceReviewConfirmed}
            disabled={busy}
            onChange={(event) => setConfirmedRevision(event.target.checked ? reviewRevision : null)}
          />
          {plan.delivery_record
            ? `I verified the recognized order ${plan.delivery_record.order_code} and quantities (${plan.delivery_record.delivered_quantity ?? "unspecified"} delivered, ${plan.delivery_record.expected_quantity} expected).`
            : "I reviewed the voice transcript and confirm this plan contains no delivery quantities."}
        </label>
      )}

      <div className="review-actions mt-6 border-t border-slate-800 pt-4">
        <button
          type="button"
          disabled={busy}
          onClick={() => onReject(workflow.workflow_id)}
          className="inline-flex items-center gap-1.5 rounded-xl border border-slate-700 bg-slate-800 px-4 py-2 text-sm font-medium text-slate-300 transition hover:bg-slate-700 disabled:opacity-50"
        >
          <XCircle className="h-4 w-4 text-rose-400" />
          Reject Plan
        </button>
        <button
          type="button"
          disabled={busy || !canApprove}
          onClick={() => {
            if (canApprove) onApprove(workflow.workflow_id, plan, voiceReviewConfirmed);
          }}
          className="inline-flex items-center gap-1.5 rounded-xl bg-emerald-600 px-5 py-2 text-sm font-semibold text-white shadow-lg shadow-emerald-600/25 transition hover:bg-emerald-500 disabled:opacity-50"
        >
          <CheckCircle2 className="h-4 w-4" />
          {busy ? "Executing..." : "Approve & Execute"}
        </button>
      </div>
    </section>
  );
}
