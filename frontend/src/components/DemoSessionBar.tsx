import { RefreshCw, Sparkles } from "lucide-react";
import type { DemoSession } from "../types/workflow";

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

export function DemoSessionBar({ session, resetting, onReset }: {
  session: DemoSession | null; resetting: boolean; onReset: () => void;
}) {
  return <div className="flex flex-wrap items-center gap-2 text-xs">
    <span className="rounded-full border border-indigo-400/20 bg-indigo-400/10 px-3 py-1.5 text-indigo-200">Synthetic demo</span>
    {session && <span className="rounded-full border border-slate-700 px-3 py-1.5 text-slate-300">
      Planning requests {session.workflows_used}/{session.max_workflows}
    </span>}
    <button type="button" className="secondary-action" disabled={resetting || !session} onClick={onReset}>
      <RefreshCw size={14} aria-hidden="true" /> {resetting ? "Resetting..." : "Reset session"}
    </button>
  </div>;
}

export function SampleScenarios({ busy, onRunSample }: { busy: boolean; onRunSample: (text: string) => void }) {
  return <section className="panel p-5">
    <h2 className="flex items-center gap-2 font-semibold"><Sparkles size={17} aria-hidden="true" className="text-violet-300" /> Sample reports</h2>
    <div className="mt-3 flex flex-wrap gap-2">
      {SAMPLE_SCENARIOS.map((sample) => <button key={sample.label} type="button" className="secondary-action"
        disabled={busy} onClick={() => onRunSample(sample.text)}>{sample.label}</button>)}
    </div>
  </section>;
}
