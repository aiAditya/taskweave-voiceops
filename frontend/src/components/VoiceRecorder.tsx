import { LoaderCircle, Mic, Send, Square } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import {
  DEFAULT_SILENCE_MS,
  DEFAULT_SPEECH_LEVEL,
  MAX_RECORDING_MS,
  VoiceCapture,
  RecordingAnalysis,
} from "../voiceCapture";
import type { CaptureState, VoiceClip } from "../voiceCapture";

interface Props {
  busy: boolean;
  clarification?: boolean;
  uploadStage: "uploading" | "processing" | null;
  onSubmitVoice: (clip: VoiceClip) => Promise<boolean>;
  onSubmitText: (text: string) => void;
}

export function AudioPreview({ blob }: { blob: Blob }) {
  const [url, setUrl] = useState("");
  useEffect(() => {
    const nextUrl = URL.createObjectURL(blob);
    setUrl(nextUrl);
    return () => URL.revokeObjectURL(nextUrl);
  }, [blob]);

  return url ? <audio className="w-full max-w-lg" controls src={url} aria-label="Recorded report preview" /> : null;
}

export function VoiceRecorder({ busy, clarification = false, uploadStage, onSubmitVoice, onSubmitText }: Props) {
  const [captureState, setCaptureState] = useState<CaptureState>({ stage: "idle" });
  const [textInput, setTextInput] = useState("");
  const [autoStop, setAutoStop] = useState(true);
  const [silenceMs, setSilenceMs] = useState(DEFAULT_SILENCE_MS);
  const [speechLevel, setSpeechLevel] = useState(DEFAULT_SPEECH_LEVEL);
  const analysis = useRef(new RecordingAnalysis());
  const [attempt, setAttempt] = useState<{ blob: Blob; result: "sending" | "ready" | "failed" } | null>(null);
  const submitRef = useRef(onSubmitVoice);
  submitRef.current = onSubmitVoice;
  const capture = useRef<VoiceCapture | null>(null);
  const mounted = useRef(false);

  useEffect(() => {
    mounted.current = true;
    const controller = new VoiceCapture(setCaptureState);
    capture.current = controller;
    return () => {
      mounted.current = false;
      controller.dispose();
      capture.current = null;
    };
  }, []);

  const stage = captureState.stage;
  const capturing = stage === "permission" || stage === "recording" || stage === "finishing";
  const start = () => { void capture.current?.start({ autoStop, silenceMs, speechLevel }); };

  const preview = captureState.stage === "preview" ? captureState : null;
  const result = attempt?.blob === preview?.clip.blob ? attempt?.result : undefined;

  async function analyzeClip(clip: VoiceClip, monitored: boolean, manual: boolean) {
    await analysis.current.submit(clip, monitored, manual, async (recording) => {
      setAttempt({ blob: recording.blob, result: "sending" });
      let accepted = false;
      try {
        accepted = await submitRef.current(recording);
      } finally {
        if (mounted.current) setAttempt({ blob: recording.blob, result: accepted ? "ready" : "failed" });
      }
      return accepted;
    });
  }

  useEffect(() => {
    if (preview?.monitored && !busy) {
      void analyzeClip(preview.clip, true, false);
    }
  }, [preview, busy]);

  return (
    <section className="panel voice-panel p-4 sm:p-6" aria-labelledby="report-heading">
      <h2 id="report-heading" className="text-xl font-semibold tracking-tight text-white">{clarification ? "Speak or type your clarification" : "Speak or type an operational update"}</h2>
      <p className="mt-1 text-xs text-slate-400">{clarification ? "Answer the questions above. State any corrected order and quantity clearly." : "Include the order code, delivered quantity, condition and requested actions."}</p>

      <div className="mt-6 flex flex-col items-center gap-3 text-center">
        {stage !== "preview" && (
          <button
            type="button"
            aria-label={stage === "recording" ? "Stop recording" : "Start recording"}
            disabled={stage !== "recording" && (busy || capturing)}
            onClick={stage === "recording" ? () => capture.current?.stop() : start}
            className={"mic-control grid h-20 w-20 place-items-center rounded-full text-white transition disabled:opacity-50 " +
              (stage === "recording" ? "bg-rose-600 ring-8 ring-rose-500/20" : "bg-indigo-600 hover:bg-indigo-500")}
          >
            {stage === "recording" ? <Square size={25} fill="currentColor" aria-hidden="true" />
              : capturing ? <LoaderCircle size={29} className="motion-safe:animate-spin" aria-hidden="true" />
              : <Mic size={30} aria-hidden="true" />}
          </button>
        )}
        {(stage === "idle" || stage === "error") && <p className="text-sm text-slate-300">Tap to speak</p>}
        {stage === "recording" && <p className="text-sm text-slate-300">Tap the circle to stop</p>}
        {stage === "preview" && (busy || result === "sending") &&
          <LoaderCircle size={30} className="text-indigo-300 motion-safe:animate-spin" aria-hidden="true" />}
        <p role="status" className="text-sm text-slate-200">
          {uploadStage === "uploading" ? "Uploading audio..."
            : uploadStage === "processing" ? "Listening back and building your plan…"
            : stage === "permission" ? "Waiting for microphone permission..."
            : stage === "finishing" ? "Preparing preview..."
            : stage === "recording" ? (captureState.monitored
              ? captureState.speechDetected ? "Recording speech" : "Listening for speech"
              : "Listening")
            : stage === "preview" ? (result === "ready" ? "Plan ready for review" : result === "failed" ? "Analysis failed. You can retry this clip." : result === "sending" ? "Submitting audio..." : captureState.monitored ? "Preparing analysis..." : "Preview ready")
            : null}
        </p>
        {stage === "recording" && (
          <span className="tabular-nums text-sm text-slate-300" aria-label="Recording duration">
            {Math.floor(captureState.elapsedMs / 1000)}s / {MAX_RECORDING_MS / 1000}s{autoStop && captureState.monitored ? " | Auto-stop on" : ""}
          </span>
        )}
      </div>

      {stage === "recording" && captureState.monitored && (
        <div className="mt-3 flex h-14 items-center justify-center gap-1 overflow-hidden rounded-lg bg-slate-950 px-2" aria-hidden="true">
          {captureState.waveform.map((amplitude, index) => (
            <span key={index} className="max-w-2 flex-1 rounded-full bg-indigo-400"
              style={{ height: `${Math.max(3, Math.min(48, Math.round(amplitude * 115)))}px` }} />
          ))}
        </div>
      )}

      {capturing && (
        <div className="mt-3 flex justify-center">
          <button type="button" onClick={() => capture.current?.cancel()} className="secondary-action">Cancel</button>
        </div>
      )}

      {stage === "preview" && (
        <div className="mt-3 space-y-3">
          {!captureState.monitored && (
            <p className="text-xs text-amber-200">Automatic speech detection is unavailable. Listen to the preview before uploading.</p>
          )}
          {result === "ready" ? (
            <details className="text-sm text-slate-300">
              <summary className="cursor-pointer">Play recording</summary>
              <div className="mt-2"><AudioPreview blob={captureState.clip.blob} /></div>
            </details>
          ) : (!busy && result !== "sending" && <AudioPreview blob={captureState.clip.blob} />)}
          <div className="flex flex-wrap gap-2">
            {(result === "failed" || (!captureState.monitored && !result)) && (
            <button type="button" disabled={busy} onClick={() => void analyzeClip(captureState.clip, captureState.monitored, true)}
              className="rounded-lg bg-indigo-600 px-4 py-2 text-sm font-semibold text-white disabled:opacity-50">
              {result === "failed" ? "Retry analysis" : clarification ? "Submit spoken clarification" : "Analyze recording"}
            </button>
            )}
            <button type="button" disabled={busy} onClick={start} className="rounded-lg border border-slate-700 px-3 py-2 text-sm text-slate-200 disabled:opacity-50">
              Record again
            </button>
            <button type="button" disabled={busy} onClick={() => capture.current?.cancel()}
              className="rounded-lg border border-slate-700 px-3 py-2 text-sm text-slate-200 disabled:opacity-50">
              Discard recording
            </button>
          </div>
        </div>
      )}

      {stage === "error" && <p role="alert" className="mt-3 text-sm text-amber-200">{captureState.message}</p>}

      <details className="mt-3 text-xs text-slate-300">
        <summary className="cursor-pointer">Recording settings</summary>
        <fieldset disabled={capturing || busy} className="mt-2 flex flex-wrap gap-3">
          <label className="flex items-center gap-2">
            <input type="checkbox" checked={autoStop} onChange={(event) => setAutoStop(event.target.checked)} />
            Stop during silence
          </label>
          <label className="flex items-center gap-2">
            Silence duration
            <select className="rounded border border-slate-700 bg-slate-950 p-1" value={silenceMs}
              onChange={(event) => setSilenceMs(Number(event.target.value))}>
              <option value={1500}>1.5 seconds</option>
              <option value={2000}>2 seconds</option>
              <option value={3000}>3 seconds</option>
              <option value={4000}>4 seconds</option>
            </select>
          </label>
          <label className="flex items-center gap-2">
            Speech threshold
            <select className="rounded border border-slate-700 bg-slate-950 p-1" value={speechLevel}
              onChange={(event) => setSpeechLevel(Number(event.target.value))}>
              <option value={0.01}>Low</option>
              <option value={DEFAULT_SPEECH_LEVEL}>Medium</option>
              <option value={0.035}>High</option>
            </select>
          </label>
        </fieldset>
      </details>

      <form className="mt-4 flex flex-col gap-2 sm:flex-row" onSubmit={(event) => {
        event.preventDefault();
        if (busy || capturing || textInput.trim().length < 3) return;
        onSubmitText(textInput.trim());
        setTextInput("");
      }}>
        <label htmlFor="typed-report" className="sr-only">Type an operational report</label>
        <input id="typed-report" value={textInput} disabled={busy || capturing} maxLength={2000}
          onChange={(event) => setTextInput(event.target.value)}
          placeholder="Type a report, e.g. ORD-1042 delivered 8 pallets"
          className="console-input min-w-0 flex-1" />
        <button type="submit" disabled={busy || capturing || textInput.trim().length < 3}
          className="primary-action">
          <Send className="h-4 w-4" aria-hidden="true" /> {clarification ? "Submit clarification" : "Plan"}
        </button>
      </form>
    </section>
  );
}
