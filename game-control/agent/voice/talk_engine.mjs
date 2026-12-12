#!/usr/bin/env node
/**
 * talk_engine: one spoken question, transcribed locally (the speech-to-text of `kde-agent talk`).
 *
 * It uses the same engine as Pi Voice (pi-voice's transcribe-cpp build, its catalog model, its Silero
 * voice-activity model, its language detector and its recorder), loaded from the Pi Voice install:
 *
 *   node talk_engine.mjs --npm-root ~/.pi/agent/npm/node_modules --model <gguf> --vad <gguf>
 *       [--langid <gguf>] [--languages en,vi] [--language auto|xx] [--native-detect] [--threads 4]
 *       [--wav FILE | (microphone)] [--silence-ms 1000] [--no-speech-ms 8000] [--max-ms 30000]
 *
 * Language (Pi Voice's rules): --language xx is fixed. On auto, a model whose catalog entry has native
 * detection (--native-detect) decides by itself; otherwise the voxlingua107 detector (--langid) picks
 * one of --languages (the preferred ones the model supports).
 *
 * Input: the default microphone (16 kHz mono through @handy-computer/recorder), or --wav FILE (any
 * format ffmpeg reads, resampled to 16 kHz). Recording ends at the first pause after the speech
 * (Silero VAD: `--silence-ms` of quiet), at `--max-ms`, when nothing is said for `--no-speech-ms`,
 * or when the process gets SIGUSR1 (`kde-agent talk` pressed again). Then the whole take is transcribed.
 * The microphone opens before the models load, and the frames wait in a queue: "listening" means the
 * microphone is recording, and nothing said while the models load is lost.
 *
 * Output: one JSON object per line on stdout:
 *   {"event":"loading"} {"event":"listening"} {"event":"speech"} {"event":"transcribing"}
 *   {"event":"done","text":"...","language":"en","seconds":4.2,"end":"speech-end"|"no-speech"|"max"|"stopped"|"eof"}
 *   {"event":"error","error":"..."}
 * Native logs go to stderr. Exit 0 after "done", 1 after "error".
 */

import { spawn } from "node:child_process";
import { join } from "node:path";
import { pathToFileURL } from "node:url";

export const SAMPLE_RATE = 16000;
export const FRAME = 512;
export const FRAME_MS = (FRAME * 1000) / SAMPLE_RATE;
const DETECT_SECONDS = 7;
const MIN_DETECT_SAMPLES = SAMPLE_RATE / 2;

// SIGUSR1 ends the take (the second `kde-agent talk`). Installed when the module starts: Node's default
// for SIGUSR1 is to open the inspector, and a press during the model load must still end the take.
export const control = { stopRequested: false };
process.on("SIGUSR1", () => {
  control.stopRequested = true;
});

/**
 * Decides when the take ends, from the Silero probability of each 512-sample frame. Pure: no models.
 *
 * push(prob) returns null while the take goes on, or why it ends: "speech-end" (speech, then
 * `silenceMs` of quiet), "no-speech" (nothing voiced for `noSpeechMs`), "max" (`maxMs` of audio).
 */
export class Endpointer {
  constructor({ startProb = 0.5, endProb = 0.35, onsetFrames = 2, silenceMs = 1000, noSpeechMs = 8000, maxMs = 30000 } = {}) {
    this.startProb = startProb;
    this.endProb = endProb;
    this.onsetFrames = onsetFrames;
    this.silenceFrames = Math.ceil(silenceMs / FRAME_MS);
    this.noSpeechMs = noSpeechMs;
    this.maxMs = maxMs;
    this.frames = 0;
    this.onset = 0;
    this.silent = 0;
    this.inSpeech = false;
    this.heard = false;
  }

  get elapsedMs() {
    return this.frames * FRAME_MS;
  }

  push(prob) {
    this.frames += 1;
    if (!this.inSpeech) {
      if (prob >= this.startProb) {
        this.onset += 1;
        if (this.onset >= this.onsetFrames) {
          this.inSpeech = true;
          this.heard = true;
          this.silent = 0;
        }
      } else {
        this.onset = 0;
      }
    } else if (prob < this.endProb) {
      this.silent += 1;
      if (this.silent >= this.silenceFrames) return "speech-end";
    } else {
      this.silent = 0;
    }
    if (!this.inSpeech && this.elapsedMs >= this.noSpeechMs) return "no-speech";
    if (this.elapsedMs >= this.maxMs) return "max";
    return null;
  }
}

/** Parse the command line. Unknown flags are an error; the defaults are the ones in the header. */
export function parseArgs(argv) {
  const options = {
    npmRoot: "",
    model: "",
    vad: "",
    langid: "",
    languages: ["en"],
    language: "auto",
    nativeDetect: false,
    threads: 4,
    wav: "",
    silenceMs: 1000,
    noSpeechMs: 8000,
    maxMs: 30000,
    ffmpeg: process.env.GAME_CONTROL_FFMPEG || "ffmpeg",
  };
  const numbers = { "--threads": "threads", "--silence-ms": "silenceMs", "--no-speech-ms": "noSpeechMs", "--max-ms": "maxMs" };
  const strings = { "--npm-root": "npmRoot", "--model": "model", "--vad": "vad", "--langid": "langid", "--language": "language", "--wav": "wav" };
  for (let i = 0; i < argv.length; i += 1) {
    const flag = argv[i];
    if (flag === "--native-detect") {
      options.nativeDetect = true;
    } else if (flag === "--languages") {
      options.languages = String(argv[++i] ?? "").split(",").map((s) => s.trim()).filter(Boolean);
    } else if (numbers[flag]) {
      const value = Number(argv[++i]);
      if (!Number.isFinite(value) || value <= 0) throw new Error(`${flag} needs a positive number`);
      options[numbers[flag]] = value;
    } else if (strings[flag]) {
      options[strings[flag]] = String(argv[++i] ?? "");
    } else {
      throw new Error(`unknown option ${flag}`);
    }
  }
  if (!options.npmRoot || !options.model || !options.vad) throw new Error("--npm-root, --model and --vad are required");
  return options;
}

/** The language policy of Pi Voice (language-detection-policy.ts), reduced to what this engine needs. */
export function languagePolicy({ language, supportsNativeDetection, supported, hasDetector }) {
  if (language && language !== "auto") return { kind: "fixed", language };
  if (supportsNativeDetection) return { kind: "native" };
  if (supported.length === 1) return { kind: "fixed", language: supported[0] };
  if (supported.length >= 2 && hasDetector) return { kind: "detect", languages: supported };
  return { kind: "none" };
}

function emit(record) {
  process.stdout.write(`${JSON.stringify(record)}\n`);
}

function logLine(text) {
  process.stderr.write(`talk_engine: ${text}\n`);
}

async function importPiVoiceModule(npmRoot, ...parts) {
  return import(pathToFileURL(join(npmRoot, ...parts)).href);
}

/** The whole file as 16 kHz mono float32, decoded by ffmpeg (as Pi Voice decodes files). */
export function decodeWithFfmpeg(ffmpeg, path) {
  const args = [
    "-hide_banner", "-loglevel", "error", "-nostdin", "-protocol_whitelist", "file,pipe",
    "-i", path, "-map", "0:a:0", "-vn", "-sn", "-ac", "1", "-ar", String(SAMPLE_RATE), "-f", "f32le", "-",
  ];
  return new Promise((resolve, reject) => {
    const child = spawn(ffmpeg, args, { stdio: ["ignore", "pipe", "pipe"] });
    const chunks = [];
    let errors = "";
    child.stdout.on("data", (chunk) => chunks.push(chunk));
    child.stderr.on("data", (chunk) => {
      errors = (errors + chunk).slice(-2000);
    });
    child.on("error", (err) => reject(new Error(`ffmpeg did not start: ${err.message}`)));
    child.on("close", (code) => {
      if (code !== 0) return reject(new Error(`ffmpeg could not read ${path}: ${errors.trim() || `exit ${code}`}`));
      const bytes = Buffer.concat(chunks);
      const samples = new Float32Array(Math.floor(bytes.length / 4));
      for (let i = 0; i < samples.length; i += 1) samples[i] = bytes.readFloatLE(i * 4);
      resolve(samples);
    });
  });
}

/** Silero probabilities for a stream of frames, one call per frame, in order. */
async function scoreFrame(vad, frame) {
  let padded = frame;
  if (frame.length !== FRAME) {
    padded = new Float32Array(FRAME);
    padded.set(frame.subarray(0, FRAME));
  }
  const { probs } = await vad.streamFeed(padded);
  return probs;
}

async function transcribe(asr, pcm, language, threads) {
  const session = asr.createSession({ nThreads: threads });
  try {
    const result = await session.run(pcm, { timestamps: "none", ...(language ? { language } : {}) });
    return { text: String(result.text ?? "").trim(), language: String(result.language ?? "") };
  } finally {
    session.dispose();
  }
}

async function detectLanguage(langid, pcm, allowed, device) {
  if (pcm.length < MIN_DETECT_SAMPLES) return allowed[0];
  const session = langid.createLangIdSession({ nThreads: 1 });
  try {
    const result = await session.run(pcm.subarray(0, DETECT_SECONDS * SAMPLE_RATE), { allowed });
    const code = allowed.includes(result.code) ? result.code : allowed[0];
    const scores = (result.candidates ?? []).slice(0, 3).map((c) => `${c.code} ${(c.p * 100).toFixed(1)}%`).join(", ");
    logLine(`language ${code} (${scores || "no scores"}) on ${device}`);
    return code;
  } finally {
    session.dispose();
  }
}

/** Feed the take's frames to the VAD in order until the endpointer ends it. */
async function listenToFrames(vad, endpointer, nextFrame, shouldStop) {
  for (;;) {
    if (shouldStop()) return "stopped";
    const frame = await nextFrame();
    if (frame === null) return "eof";
    const probs = await scoreFrame(vad, frame);
    for (const prob of probs) {
      const before = endpointer.inSpeech;
      const verdict = endpointer.push(prob);
      if (!before && endpointer.inSpeech) emit({ event: "speech" });
      if (verdict) return verdict;
    }
    if (shouldStop()) return "stopped";
  }
}

async function runWav(options, state) {
  const pcm = await decodeWithFfmpeg(options.ffmpeg, options.wav);
  emit({ event: "listening" });
  let index = 0;
  const frameAt = () => {
    if (index * FRAME >= pcm.length) return null;
    const frame = pcm.subarray(index * FRAME, Math.min(pcm.length, (index + 1) * FRAME));
    index += 1;
    return frame;
  };
  const end = await listenToFrames(state.vad, state.endpointer, async () => frameAt(), () => control.stopRequested);
  return { pcm: pcm.subarray(0, Math.min(pcm.length, index * FRAME)), end };
}

/**
 * The microphone, open and recording. It opens before the models load: the frames wait in the queue
 * until the take reads them, so the start of a sentence is not lost while the models load.
 */
async function openMicrophone(npmRoot) {
  const recorderModule = await importPiVoiceModule(npmRoot, "@handy-computer", "recorder", "index.js");
  const mic = { queued: [], failure: null, recorder: null };
  mic.recorder = await recorderModule.Recorder.open({
    sampleRate: SAMPLE_RATE,
    channels: "mono",
    framesPerChunk: FRAME,
    onChunk: ({ samples }) => mic.queued.push(samples),
    onFailure: (error) => {
      mic.failure = error;
    },
  });
  mic.recorder.start();
  return mic;
}

/** The take from an open microphone: frames to the VAD until the pause (or SIGUSR1), then the whole recording. */
async function takeFromMicrophone(mic, state) {
  const nextFrame = async () => {
    for (;;) {
      if (mic.failure) throw mic.failure;
      if (mic.queued.length > 0) return mic.queued.shift();
      if (control.stopRequested) return null;
      await new Promise((resolve) => setTimeout(resolve, 10));
    }
  };
  const end = await listenToFrames(state.vad, state.endpointer, nextFrame, () => control.stopRequested);
  const recording = await mic.recorder.stop();
  return { pcm: recording.samples, end };
}

export async function main(argv = process.argv.slice(2)) {
  const options = parseArgs(argv);
  emit({ event: "loading" });
  // The microphone opens first, so "listening" is true at once. The models load while it records.
  const mic = options.wav ? null : await openMicrophone(options.npmRoot);
  if (mic) emit({ event: "listening" });
  try {
    const tc = await importPiVoiceModule(options.npmRoot, "transcribe-cpp", "dist", "index.js");
    tc.setLogHandler?.((level, message) => {
      if (level >= 2) process.stderr.write(`transcribe-cpp: ${message}\n`);
    });
    const cpu = tc.getAvailableBackends().find((device) => device.deviceType === "cpu");
    if (!cpu) throw new Error("no CPU backend is available for transcribe-cpp");
    const asr = await tc.TranscribeModel.load(options.model, { device: cpu });
    const vadModel = await tc.TranscribeModel.load(options.vad, { device: cpu });
    const vad = vadModel.createVadSession({ nThreads: 1 });
    const supported = options.languages.filter((code) => asr.capabilities.languages.includes(code));
    const policy = languagePolicy({
      language: options.language,
      supportsNativeDetection: options.nativeDetect,
      supported,
      hasDetector: options.langid !== "",
    });
    if (policy.kind === "fixed" && !asr.capabilities.languages.includes(policy.language)) {
      throw new Error(`language ${policy.language} is not supported by this model`);
    }
    const langid = policy.kind === "detect" ? await tc.TranscribeModel.load(options.langid, { device: cpu }) : null;

    const state = {
      vad,
      endpointer: new Endpointer({ silenceMs: options.silenceMs, noSpeechMs: options.noSpeechMs, maxMs: options.maxMs }),
    };

    const taken = mic ? await takeFromMicrophone(mic, state) : await runWav(options, state);
    const seconds = taken.pcm.length / SAMPLE_RATE;
    if (taken.end === "no-speech" || taken.pcm.length === 0) {
      emit({ event: "done", text: "", language: "", seconds, end: taken.end });
      vad.dispose();
      return 0;
    }
    let language;
    if (policy.kind === "fixed") language = policy.language;
    else if (policy.kind === "detect") language = await detectLanguage(langid, taken.pcm, policy.languages, "the take");
    emit({ event: "transcribing" });
    const { text, language: spoken } = await transcribe(asr, taken.pcm, language, options.threads);
    emit({ event: "done", text, language: language ?? spoken, seconds, end: taken.end });
    vad.dispose();
    return 0;
  } finally {
    if (mic) await mic.recorder.close().catch(() => undefined);
  }
}

const invokedDirectly = process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href;
if (invokedDirectly) {
  main().then(
    (code) => process.exit(code),
    (error) => {
      emit({ event: "error", error: String(error?.message ?? error) });
      process.exit(1);
    },
  );
}
