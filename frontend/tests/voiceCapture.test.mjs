import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";
import ts from "typescript";

const source = await readFile(new URL("../src/voiceCapture.ts", import.meta.url), "utf8");
const { outputText } = ts.transpileModule(source, {
  compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.ESNext },
});
const { VoiceCapture, SpeechGate, RecordingAnalysis, MAX_RECORDING_MS, MAX_AUDIO_BYTES, DEFAULT_SILENCE_MS } = await import(
  "data:text/javascript;base64," + Buffer.from(outputText).toString("base64")
);

const defaults = { autoStop: true, silenceMs: 2000, speechLevel: 0.018 };

function harness({ permission, withMonitor = true, mime = "audio/webm", audioBytes = 4,
                   supported = true, emitStop = true } = {}) {
  const states = [];
  const timers = new Map();
  const state = { now: 0, rms: 0.004, micCalls: 0, stoppedTracks: 0,
    monitorClosed: 0, recorderStops: 0 };
  const stream = { getTracks: () => [{ stop: () => { state.stoppedTracks++; } }] };
  const recorder = {
    state: "inactive", mimeType: mime,
    start() { this.state = "recording"; },
    stop() {
      state.recorderStops++;
      this.state = "inactive";
      if (emitStop) {
        this.ondataavailable?.({ data: new Blob([new Uint8Array(audioBytes)], { type: mime }) });
        this.onstop?.();
      }
    },
  };
  let nextTimer = 0;
  const capture = new VoiceCapture((status) => states.push(status), {
    supported: () => supported,
    supportsType: () => false,
    openMicrophone: () => {
      state.micCalls++;
      return permission ? permission(stream) : Promise.resolve(stream);
    },
    makeRecorder: () => recorder,
    monitor: () => withMonitor ? {
      read: () => ({ rms: state.rms, waveform: [state.rms] }),
      close: () => { state.monitorClosed++; },
    } : null,
    now: () => state.now,
    every: (callback) => { timers.set(++nextTimer, callback); return nextTimer; },
    clear: (timer) => { timers.delete(timer); },
  });
  const step = (time, rms) => {
    state.now = time;
    state.rms = rms;
    for (const callback of [...timers.values()]) callback();
  };
  return { capture, states, timers, step, state, recorder };
}

test("speech gate does not auto-stop during initial silence or steady background noise", () => {
  const gate = new SpeechGate(defaults);
  for (let time = 0; time < 5000; time += 40) {
    assert.equal(gate.observe(0.04, time), false);
  }
  assert.equal(gate.speechDetected, false);
});

test("speech gate honors the configured silence duration and resumes on speech", () => {
  const gate = new SpeechGate({ ...defaults, silenceMs: 3000 });
  for (let time = 0; time < 240; time += 40) gate.observe(0.004, time);
  for (let time = 240; time <= 440; time += 40) gate.observe(time % 80 === 0 ? 0.12 : 0.07, time);
  assert.equal(gate.speechDetected, true);
  assert.equal(gate.observe(0.004, 3300), false);
  assert.equal(gate.observe(0.11, 3350), false);
  assert.equal(gate.observe(0.004, 6349), false);
  assert.equal(gate.observe(0.004, 6350), true);
});

test("silence ends recording at a preview after sustained speech", async () => {
  const harnessed = harness();
  await harnessed.capture.start(defaults);
  for (let time = 40; time < 240; time += 40) harnessed.step(time, 0.004);
  for (let time = 240; time <= 440; time += 40) harnessed.step(time, time % 80 === 0 ? 0.12 : 0.07);
  for (let time = 480; time < 2440; time += 40) harnessed.step(time, 0.004);
  assert.equal(harnessed.states.at(-1).stage, "recording");
  harnessed.step(2440, 0.004);
  assert.equal(harnessed.states.at(-1).stage, "preview");
  assert.equal(harnessed.states.at(-1).clip.recordingMs, 2440);
  assert.equal(harnessed.state.stoppedTracks, 1);
  assert.equal(harnessed.state.monitorClosed, 1);
  assert.equal(harnessed.timers.size, 0);
});

test("cancellation during a permission prompt disposes the later stream and avoids duplicate requests", async () => {
  let allow;
  const harnessed = harness({ permission: (stream) => new Promise((resolve) => { allow = () => resolve(stream); }) });
  const pending = harnessed.capture.start(defaults);
  await harnessed.capture.start(defaults);
  assert.equal(harnessed.state.micCalls, 1);
  harnessed.capture.cancel();
  allow();
  await pending;
  assert.equal(harnessed.state.stoppedTracks, 1);
  assert.equal(harnessed.states.at(-1).stage, "idle");
  assert.equal(harnessed.timers.size, 0);
});

test("cancelling an active recording drops buffered audio and releases resources", async () => {
  const harnessed = harness();
  await harnessed.capture.start(defaults);
  harnessed.recorder.ondataavailable({ data: new Blob(["buffered"]) });
  harnessed.capture.cancel();
  assert.equal(harnessed.states.at(-1).stage, "idle");
  assert.equal(harnessed.states.some((item) => item.stage === "preview"), false);
  assert.equal(harnessed.state.stoppedTracks, 1);
  assert.equal(harnessed.state.monitorClosed, 1);
  assert.equal(harnessed.timers.size, 0);
});

test("manual-only fallback still stops at the maximum recording duration", async () => {
  const harnessed = harness({ withMonitor: false });
  await harnessed.capture.start({ ...defaults, autoStop: false });
  harnessed.step(MAX_RECORDING_MS - 41, 0);
  assert.equal(harnessed.states.at(-1).stage, "recording");
  harnessed.step(MAX_RECORDING_MS, 0);
  const preview = harnessed.states.at(-1);
  assert.equal(preview.stage, "preview");
  assert.equal(preview.monitored, false);
  assert.equal(preview.clip.recordingMs, MAX_RECORDING_MS);
  assert.equal(harnessed.state.recorderStops, 1);
});

test("empty, non-speech, and unsupported recordings cannot be previewed for upload", async (t) => {
  for (const [options, message] of [
    [{ audioBytes: 0, withMonitor: false }, /No speech/],
    [{}, /No speech/],
    [{ mime: "video/webm", withMonitor: false }, /unsupported audio/],
  ]) {
    await t.test(String(message), async () => {
      const harnessed = harness(options);
      await harnessed.capture.start(defaults);
      harnessed.step(240, 0.004);
      harnessed.capture.stop();
      assert.equal(harnessed.states.at(-1).stage, "error");
      assert.match(harnessed.states.at(-1).message, message);
      assert.equal(harnessed.state.stoppedTracks, 1);
    });
  }
});

test("oversized recordings are dropped and resources are released", async () => {
  const harnessed = harness({ withMonitor: false, audioBytes: MAX_AUDIO_BYTES + 1 });
  await harnessed.capture.start(defaults);
  harnessed.capture.stop();
  assert.equal(harnessed.states.at(-1).stage, "error");
  assert.match(harnessed.states.at(-1).message, /exceeds 5 MB/);
  assert.equal(harnessed.state.stoppedTracks, 1);
});

test("permission denial and unsupported browsers offer the text fallback", async () => {
  const denied = harness({ permission: async () => { throw new DOMException("denied", "NotAllowedError"); } });
  await denied.capture.start(defaults);
  assert.match(denied.states.at(-1).message, /permission was denied.*type/i);
  assert.equal(denied.timers.size, 0);
  const unsupported = harness({ supported: false });
  await unsupported.capture.start(defaults);
  assert.match(unsupported.states.at(-1).message, /browser.*type/i);
  assert.equal(unsupported.state.micCalls, 0);
});

test("a recorder missing its final event releases the mic and fails instead of hanging", async () => {
  const harnessed = harness({ emitStop: false });
  await harnessed.capture.start(defaults);
  harnessed.capture.stop();
  assert.equal(harnessed.state.stoppedTracks, 1);
  harnessed.step(2000, 0);
  assert.equal(harnessed.states.at(-1).stage, "error");
  assert.equal(harnessed.timers.size, 0);
});



test("a throttled browser cannot preview a clip that overran the duration limit", async () => {
  const harnessed = harness({ withMonitor: false });
  await harnessed.capture.start(defaults);
  harnessed.step(MAX_RECORDING_MS + 1, 0);
  assert.equal(harnessed.states.at(-1).stage, "error");
  assert.match(harnessed.states.at(-1).message, /60-second limit/);
  assert.equal(harnessed.state.stoppedTracks, 1);
});

test("steady loud noise from startup or after a quiet interval never auto-stops as speech", () => {
  for (const startsLoud of [true, false]) {
    const gate = new SpeechGate(defaults);
    for (let time = 0; time < 5000; time += 40) {
      assert.equal(gate.observe(startsLoud || time >= 500 ? 0.15 : 0.004, time), false);
    }
    assert.equal(gate.speechDetected, false);
  }
});

test("automatic finalized audio submits once across duplicate events and permits deliberate retry", async () => {
  const analysis = new RecordingAnalysis();
  const clip = { blob: new Blob(["test"], { type: "audio/webm" }), recordingMs: 2000 };
  let calls = 0;
  let release;
  const analyze = async () => { calls++; return new Promise((resolve) => { release = resolve; }); };
  const first = analysis.submit(clip, true, false, analyze);
  assert.equal(await analysis.submit(clip, true, false, analyze), false);
  assert.equal(await analysis.submit(clip, true, true, analyze), false);
  release(false);
  assert.equal(await first, false);
  assert.equal(await analysis.submit(clip, true, false, analyze), false);
  assert.equal(await analysis.submit(clip, true, true, async () => { calls++; return true; }), true);
  assert.equal(calls, 2);
});

test("unmonitored and empty audio cannot be analyzed automatically", async () => {
  const analysis = new RecordingAnalysis();
  const callback = () => { assert.fail("Unexpected analysis"); };
  assert.equal(await analysis.submit({ blob: new Blob(["noise"]), recordingMs: 20 }, false, false, callback), false);
  assert.equal(await analysis.submit({ blob: new Blob(), recordingMs: 20 }, true, false, callback), false);
});

test("the faster default silence window still starts only after confirmed speech", () => {
  const gate = new SpeechGate({ ...defaults, silenceMs: DEFAULT_SILENCE_MS });
  for (let time = 0; time < 240; time += 40) assert.equal(gate.observe(0.004, time), false);
  for (let time = 240; time <= 440; time += 40) gate.observe(time % 80 === 0 ? 0.12 : 0.07, time);
  assert.equal(gate.speechDetected, true);
  assert.equal(gate.observe(0.004, 1939), false);
  assert.equal(gate.observe(0.004, 1940), true);
});
