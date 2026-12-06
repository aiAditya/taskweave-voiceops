import { RefreshCw, ShieldCheck, Sparkles } from "lucide-react";
import { DemoSession } from "../types/workflow";

interface Props {
  session: DemoSession | null;
  resetting: boolean;
  onReset: () => void;
  onRunSample: (instruction: string) => void;
  busy: boolean;
}

const SAMPLE_SCENARIOS = [
  {
    label: "Damaged Partial Delivery (ORD-1042)",
    text: "Order ORD-1042 delivered to Acme Logistics Corp. Only 8 of 10 pallets were accepted because 2 pallets were damaged. Assign a replacement inspection to Marcus and notify Sarah.",
  },
  {
    label: "Cold-Chain Urgent Alert (ORD-1044)",
    text: "BlueWave Pharma order ORD-1044 arrived. Received 6 thermal containers. One showed a temperature warning. Escalate to Priya immediately and create an urgent QA task.",
  },
  {
    label: "Clean Standard Delivery (ORD-1045)",
    text: "Order ORD-1045 for Metro Hardware delivered in full, all 15 boxes in good condition, signed off at dock 3.",
  },
];

export function DemoSessionBar({ session, resetting, onReset, onRunSample, busy }: Props) {
  return (
    <header className="border-b border-slate-800 bg-slate-900/80 backdrop-blur">
      <div className="mx-auto flex max-w-7xl flex-col gap-3 px-4 py-4 sm:flex-row sm:items-center sm:justify-between">
        <div className="flex items-center gap-3">
          <div className="flex h-10 w-10 items-center justify-center rounded-xl bg-indigo-600 font-bold text-white shadow-lg shadow-indigo-500/20">
            TW
          </div>
          <div>
            <div className="flex items-center gap-2">
              <h1 className="text-lg font-semibold tracking-tight text-white">
                TaskWeave VoiceOps
              </h1>
              <span className="inline-flex items-center gap-1 rounded-full border border-emerald-500/30 bg-emerald-500/10 px-2 py-0.5 text-xs font-medium text-emerald-300">
                <ShieldCheck className="h-3 w-3" />
                Read-Only Agent + HITL Gate
              </span>
            </div>
            <p className="text-xs text-slate-400">
              Team Griddy · Build with Google Gemini · Vertex AI + Google ADK + Firestore
            </p>
          </div>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          {session && (
            <div className="rounded-lg border border-slate-700 bg-slate-800/70 px-3 py-1.5 text-xs text-slate-300">
              <span className="text-slate-400">Demo Session:</span>{" "}
              <code className="font-mono text-indigo-300">
                {session.session_id.slice(0, 8)}
              </code>
              <span className="mx-2 text-slate-600">|</span>
              <span className="text-slate-400">Planning requests:</span>{" "}
              <span className="font-medium text-white">
                {session.workflows_used}/{session.max_workflows}
              </span>
            </div>
          )}
          <button
            type="button"
            onClick={onReset}
            disabled={resetting || !session}
            className="inline-flex items-center gap-1.5 rounded-lg border border-slate-700 bg-slate-800 px-3 py-1.5 text-xs font-medium text-slate-200 transition hover:bg-slate-700 disabled:opacity-50"
          >
            <RefreshCw className={`h-3.5 w-3.5 ${resetting ? "animate-spin" : ""}`} />
            Reset Demo
          </button>
        </div>
      </div>

      <div className="mx-auto flex max-w-7xl flex-wrap items-center gap-2 border-t border-slate-800/70 px-4 py-2.5">
        <span className="inline-flex items-center gap-1 text-xs font-medium text-slate-400">
          <Sparkles className="h-3.5 w-3.5 text-amber-400" />
          One-Click Sample Scenarios:
        </span>
        {SAMPLE_SCENARIOS.map((s) => (
          <button
            key={s.label}
            type="button"
            disabled={busy}
            onClick={() => onRunSample(s.text)}
            className="rounded-md border border-slate-700/80 bg-slate-800/60 px-2.5 py-1 text-xs text-slate-300 transition hover:border-indigo-500/60 hover:bg-indigo-500/10 hover:text-indigo-200 disabled:opacity-50"
          >
            {s.label}
          </button>
        ))}
      </div>
    </header>
  );
}
