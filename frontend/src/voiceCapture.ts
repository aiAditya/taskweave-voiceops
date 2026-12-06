export const MAX_RECORDING_MS = 60_000;
export const MAX_AUDIO_BYTES = 5 * 1024 * 1024;
export const DEFAULT_SILENCE_MS = 1_500;
export const DEFAULT_SPEECH_LEVEL = 0.018;

const MONITOR_INTERVAL_MS = 40;
const FORMAT_CANDIDATES = ["audio/webm;codecs=opus", "audio/mp4", "audio/ogg;codecs=opus", "audio/webm"];
const ALLOWED_TYPES = new Set(["audio/webm", "audio/wav", "audio/x-wav", "audio/wave", "audio/mp4",
  "audio/m4a", "audio/mpeg", "audio/mp3", "audio/ogg"]);

export interface VoiceClip {
  blob: Blob;
  recordingMs: number;
}

export interface CaptureSettings {
  silenceMs: number;
  speechLevel: number;
  autoStop: boolean;
}

export type CaptureState =
  | { stage: "idle" | "permission" | "finishing" }
  | { stage: "error"; message: string }
  | { stage: "recording"; elapsedMs: number; waveform: number[]; speechDetected: boolean; monitored: boolean }
  | { stage: "preview"; clip: VoiceClip; monitored: boolean };

export interface AudioMonitor {
  read(): { waveform: number[]; rms: number } | null;
  close(): void;
}

export interface CaptureEnvironment {
  supported(): boolean;
  supportsType(type: string): boolean;
  openMicrophone(): Promise<MediaStream>;
  makeRecorder(stream: MediaStream, mimeType?: string): MediaRecorder;
  monitor(stream: MediaStream): AudioMonitor | null;
  now(): number;
  every(callback: () => void, interval: number): number;
  clear(timer: number): void;
}

export class SpeechGate {
  private noiseFloor = 0.003;
  private loudSince: number | null = null;
  private lastVoice: number | null = null;
  private tickCount = 0;
  private loudMin = 0;
  private loudMax = 0;
  speechDetected = false;

  constructor(private settings: CaptureSettings) {}

  observe(rms: number, now: number): boolean {
    // Learn a steady starting noise floor before using energy to detect speech.
    if (this.tickCount++ < 5) {
      this.noiseFloor = this.tickCount === 1 ? rms : 0.7 * this.noiseFloor + 0.3 * rms;
      return false;
    }
    const threshold = Math.max(this.settings.speechLevel, this.noiseFloor * 2.8 + 0.004);
    if (rms >= threshold) {
      if (this.loudSince === null) {
        this.loudSince = now;
        this.loudMin = this.loudMax = rms;
      }
      this.loudMin = Math.min(this.loudMin, rms);
      this.loudMax = Math.max(this.loudMax, rms);
      if (now - this.loudSince >= 160 && this.loudMax - this.loudMin >= Math.max(0.008, this.loudMax * 0.12)) {
        this.speechDetected = true;
      }
      if (this.speechDetected) this.lastVoice = now;
    } else {
      this.loudSince = null;
      if (!this.speechDetected) this.noiseFloor = this.noiseFloor * 0.95 + rms * 0.05;
    }
    return this.settings.autoStop && this.lastVoice !== null
      && now - this.lastVoice >= this.settings.silenceMs;
  }
}

function openAudioMonitor(stream: MediaStream): AudioMonitor | null {
  const Context = window.AudioContext ?? (window as Window & { webkitAudioContext?: typeof AudioContext }).webkitAudioContext;
  if (!Context) return null;
  let context: AudioContext | undefined;
  try {
    context = new Context();
    const source = context.createMediaStreamSource(stream);
    const analyser = context.createAnalyser();
    analyser.fftSize = 1024;
    const samples = new Float32Array(analyser.fftSize);
    const bytes = new Uint8Array(analyser.fftSize);
    source.connect(analyser);
    void context.resume().catch(() => undefined);
    return {
      read() {
        if (context?.state !== "running") return null;
        if (typeof analyser.getFloatTimeDomainData === "function") {
          analyser.getFloatTimeDomainData(samples);
        } else {
          analyser.getByteTimeDomainData(bytes);
          bytes.forEach((value, index) => { samples[index] = (value - 128) / 128; });
        }
        const waveform = Array<number>(32).fill(0);
        let power = 0;
        samples.forEach((value, index) => {
          power += value * value;
          const bin = Math.floor(index * waveform.length / samples.length);
          waveform[bin] = Math.max(waveform[bin], Math.abs(value));
        });
        return { waveform, rms: Math.sqrt(power / samples.length) };
      },
      close() {
        source.disconnect();
        analyser.disconnect();
        if (context && context.state !== "closed") void context.close().catch(() => undefined);
      },
    };
  } catch {
    if (context && context.state !== "closed") void context.close().catch(() => undefined);
    return null;
  }
}

const browserEnvironment: CaptureEnvironment = {
  supported: () => typeof navigator.mediaDevices?.getUserMedia === "function" && typeof MediaRecorder !== "undefined",
  supportsType: (type) => typeof MediaRecorder.isTypeSupported === "function" && MediaRecorder.isTypeSupported(type),
  openMicrophone: () => navigator.mediaDevices.getUserMedia({
    audio: { channelCount: { ideal: 1 }, echoCancellation: true, noiseSuppression: true, autoGainControl: true },
  }),
  makeRecorder: (stream, mimeType) => new MediaRecorder(stream, { mimeType, audioBitsPerSecond: 48_000 }),
  monitor: openAudioMonitor,
  now: () => performance.now(),
  every: (callback, interval) => window.setInterval(callback, interval),
  clear: (timer) => window.clearInterval(timer),
};

interface CaptureAttempt {
  stream?: MediaStream;
  recorder?: MediaRecorder;
  monitor?: AudioMonitor | null;
  timer?: number;
  started?: number;
  stoppedAt?: number;
  chunks: Blob[];
  bytes: number;
  gate: SpeechGate;
  hasSignal: boolean;
}

export class VoiceCapture {
  private active: CaptureAttempt | null = null;

  constructor(
    private update: (state: CaptureState) => void,
    private env: CaptureEnvironment = browserEnvironment,
  ) {}

  async start(settings: CaptureSettings): Promise<void> {
    if (this.active) return;
    if (!this.env.supported()) {
      this.update({ stage: "error", message: "Microphone recording is unavailable in this browser. You can type the report below." });
      return;
    }
    const attempt: CaptureAttempt = { chunks: [], bytes: 0, gate: new SpeechGate(settings), hasSignal: false };
    this.active = attempt;
    this.update({ stage: "permission" });
    try {
      const stream = await this.env.openMicrophone();
      if (this.active !== attempt) {
        stream.getTracks().forEach((track) => track.stop());
        return;
      }
      attempt.stream = stream;
      const mimeType = FORMAT_CANDIDATES.find((type) => this.env.supportsType(type));
      const recorder = this.env.makeRecorder(stream, mimeType);
      attempt.recorder = recorder;
      attempt.monitor = this.env.monitor(stream);
      recorder.ondataavailable = ({ data }) => {
        if (this.active !== attempt || !data.size) return;
        attempt.bytes += data.size;
        if (attempt.bytes > MAX_AUDIO_BYTES) {
          this.fail(attempt, "The recording exceeds 5 MB. Record a shorter report.");
        } else {
          attempt.chunks.push(data);
        }
      };
      recorder.onstop = () => this.finish(attempt);
      recorder.onerror = () => this.fail(attempt, "Recording was interrupted. Try again or type the report.");
      recorder.start(250);
      attempt.started = this.env.now();
      this.tick(attempt);
      if (this.active === attempt) attempt.timer = this.env.every(() => this.tick(attempt), MONITOR_INTERVAL_MS);
    } catch (error) {
      const name = (error as { name?: string } | null)?.name;
      this.fail(attempt, name === "NotAllowedError" || name === "SecurityError"
        ? "Microphone permission was denied. Allow microphone access or type the report below."
        : "The microphone or recording format is unavailable. Try another browser or type the report.");
    }
  }

  stop(): void {
    const attempt = this.active;
    if (!attempt || attempt.recorder?.state !== "recording") return;
    attempt.stoppedAt = this.env.now();
    this.stopMonitoring(attempt);
    this.update({ stage: "finishing" });
    try {
      attempt.recorder.stop();
      if (this.active === attempt) {
        this.stopTracks(attempt);
        attempt.timer = this.env.every(() => this.fail(attempt, "The recording could not be finished. Try again."), 2000);
      }
    } catch {
      this.fail(attempt, "The recording could not be finished. Try again.");
    }
  }

  cancel(): void {
    this.dispose();
    this.update({ stage: "idle" });
  }

  dispose(): void {
    const attempt = this.active;
    if (!attempt) return;
    this.active = null;
    this.release(attempt);
  }

  private tick(attempt: CaptureAttempt): void {
    if (this.active !== attempt || attempt.started === undefined) return;
    const now = this.env.now();
    const elapsedMs = Math.min(now - attempt.started, MAX_RECORDING_MS);
    let sample: ReturnType<AudioMonitor["read"]> = null;
    try {
      sample = attempt.monitor?.read() ?? null;
    } catch {
      attempt.monitor?.close();
      attempt.monitor = null;
    }
    if (sample) attempt.hasSignal = true;
    const silent = sample ? attempt.gate.observe(sample.rms, now) : false;
    if (elapsedMs >= MAX_RECORDING_MS - MONITOR_INTERVAL_MS || silent) {
      this.stop();
      return;
    }
    this.update({
      stage: "recording", elapsedMs, waveform: sample?.waveform ?? [],
      speechDetected: attempt.gate.speechDetected, monitored: sample !== null,
    });
  }

  private finish(attempt: CaptureAttempt): void {
    if (this.active !== attempt) return;
    const mime = attempt.recorder?.mimeType || attempt.chunks.find((chunk) => chunk.type)?.type || "";
    const blob = new Blob(attempt.chunks, { type: mime });
    const elapsed = (attempt.stoppedAt ?? this.env.now()) - (attempt.started ?? this.env.now());
    const monitored = attempt.hasSignal;
    this.dispose();
    if (elapsed > MAX_RECORDING_MS) {
      this.update({ stage: "error", message: "The browser could not stop at the 60-second limit. Please record again." });
    } else if (!blob.size || (monitored && !attempt.gate.speechDetected)) {
      this.update({ stage: "error", message: "No speech was detected. Try again closer to the microphone or type the report." });
    } else if (!ALLOWED_TYPES.has(blob.type.split(";")[0])) {
      this.update({ stage: "error", message: "This browser produced an unsupported audio format. Type the report or try another browser." });
    } else {
      this.update({ stage: "preview", clip: { blob, recordingMs: Math.round(elapsed) }, monitored });
    }
  }

  private fail(attempt: CaptureAttempt, message: string): void {
    if (this.active !== attempt) return;
    this.dispose();
    this.update({ stage: "error", message });
  }

  private stopMonitoring(attempt: CaptureAttempt): void {
    if (attempt.timer !== undefined) this.env.clear(attempt.timer);
    attempt.timer = undefined;
    attempt.monitor?.close();
    attempt.monitor = null;
  }

  private release(attempt: CaptureAttempt): void {
    this.stopMonitoring(attempt);
    const recorder = attempt.recorder;
    if (recorder) {
      recorder.ondataavailable = null;
      recorder.onstop = null;
      recorder.onerror = null;
      if (recorder.state !== "inactive") {
        try { recorder.stop(); } catch { /* MediaRecorder already stopped. */ }
      }
    }
    this.stopTracks(attempt);
  }

  private stopTracks(attempt: CaptureAttempt): void {
    attempt.stream?.getTracks().forEach((track) => track.stop());
    attempt.stream = undefined;
  }
}


/** Claims a finalized clip once. Only a deliberate retry may submit it again. */
export class RecordingAnalysis {
  private attempted = new WeakSet<Blob>();
  private active = false;

  async submit(
    clip: VoiceClip, monitored: boolean, manual: boolean,
    analyze: (clip: VoiceClip) => Promise<boolean>,
  ): Promise<boolean> {
    if (!clip.blob.size || this.active || (!manual && (!monitored || this.attempted.has(clip.blob)))) {
      return false;
    }
    this.attempted.add(clip.blob);
    this.active = true;
    try {
      return await analyze(clip);
    } finally {
      this.active = false;
    }
  }
}
