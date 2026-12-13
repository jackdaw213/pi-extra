// The talk engine's pure parts (agent/voice/talk_engine.mjs): the endpointer that ends a take,
// the argument parser and the language policy. No models, no microphone, no ffmpeg.
import { test } from "node:test";
import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { mkdirSync, mkdtempSync, writeFileSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { Endpointer, languagePolicy, parseArgs, FRAME_MS } from "../agent/voice/talk_engine.mjs";

// Frames of 32 ms: `n` frames with probability p.
function frames(p, n) {
  return Array.from({ length: n }, () => p);
}

function run(endpointer, probs) {
  for (const prob of probs) {
    const verdict = endpointer.push(prob);
    if (verdict) return { verdict, frame: endpointer.frames };
  }
  return { verdict: null, frame: endpointer.frames };
}

test("the take ends after a pause that follows speech", () => {
  const e = new Endpointer({ silenceMs: 1000 });
  const silenceFrames = Math.ceil(1000 / FRAME_MS);
  const result = run(e, [...frames(0.02, 5), ...frames(0.9, 20), ...frames(0.02, silenceFrames + 2)]);
  assert.equal(result.verdict, "speech-end");
  assert.equal(result.frame, 5 + 20 + silenceFrames);
});

test("a short pause inside the speech does not end the take", () => {
  const e = new Endpointer({ silenceMs: 1000 });
  const result = run(e, [...frames(0.9, 10), ...frames(0.02, 10), ...frames(0.9, 10), ...frames(0.02, 3)]);
  assert.equal(result.verdict, null);
});

test("one voiced frame is not speech; two in a row are", () => {
  const e = new Endpointer({ silenceMs: 1000 });
  assert.equal(e.push(0.9), null);
  assert.equal(e.inSpeech, false);
  e.push(0.02);
  assert.equal(e.inSpeech, false);
  e.push(0.9);
  e.push(0.9);
  assert.equal(e.inSpeech, true);
});

test("nothing said for the no-speech time ends the take", () => {
  const e = new Endpointer({ noSpeechMs: 1000 });
  const result = run(e, frames(0.01, 100));
  assert.equal(result.verdict, "no-speech");
  assert.ok(result.frame * FRAME_MS >= 1000);
});

test("the maximum length ends the take even while speaking", () => {
  const e = new Endpointer({ maxMs: 500 });
  const result = run(e, frames(0.95, 100));
  assert.equal(result.verdict, "max");
});

test("arguments: defaults, numbers, lists and the detection flag", () => {
  const options = parseArgs([
    "--npm-root", "/npm", "--model", "/m.gguf", "--vad", "/v.gguf",
    "--languages", "en, vi", "--language", "auto", "--native-detect",
    "--threads", "3", "--silence-ms", "900", "--wav", "/tmp/q.wav",
  ]);
  assert.deepEqual(options.languages, ["en", "vi"]);
  assert.equal(options.threads, 3);
  assert.equal(options.silenceMs, 900);
  assert.equal(options.nativeDetect, true);
  assert.equal(options.wav, "/tmp/q.wav");
  assert.equal(options.maxMs, 30000);
});

test("arguments: a missing model and an unknown flag are errors", () => {
  assert.throws(() => parseArgs(["--npm-root", "/npm", "--model", "/m"]), /required/);
  assert.throws(() => parseArgs(["--npm-root", "/npm", "--model", "/m", "--vad", "/v", "--bogus"]), /unknown option/);
  assert.throws(() => parseArgs(["--npm-root", "/npm", "--model", "/m", "--vad", "/v", "--threads", "0"]), /positive/);
});

test("language policy follows Pi Voice: fixed, native, one supported, detect among the preferred", () => {
  assert.deepEqual(languagePolicy({ language: "vi", supportsNativeDetection: false, supported: ["en"], hasDetector: true }), { kind: "fixed", language: "vi" });
  assert.deepEqual(languagePolicy({ language: "auto", supportsNativeDetection: true, supported: ["en", "vi"], hasDetector: true }), { kind: "native" });
  assert.deepEqual(languagePolicy({ language: "auto", supportsNativeDetection: false, supported: ["en"], hasDetector: true }), { kind: "fixed", language: "en" });
  assert.deepEqual(languagePolicy({ language: "auto", supportsNativeDetection: false, supported: ["en", "vi"], hasDetector: true }), { kind: "detect", languages: ["en", "vi"] });
  assert.deepEqual(languagePolicy({ language: "auto", supportsNativeDetection: false, supported: ["en", "vi"], hasDetector: false }), { kind: "none" });
});

// -- The microphone path, with fake Pi Voice packages (no model, no microphone) ----------------
// The engine loads transcribe-cpp and the recorder from --npm-root. These fakes print their own
// events on stdout, so the order of the engine's events is the order of the calls.

const HERE = dirname(fileURLToPath(import.meta.url));
const ENGINE = join(HERE, "..", "agent", "voice", "talk_engine.mjs");

const FAKE_RECORDER = `
// Chunks of 512 samples every 5 ms until stop(). Silent (FAKE_MIC=silent) or speech (FAKE_MIC=speech, keep).
export const Recorder = {
  async open(options) {
    let timer = null;
    let samples = [];
    return {
      start() {
        timer = setInterval(() => {
          const chunk = new Float32Array(512);
          samples.push(chunk);
          options.onChunk({ samples: chunk });
        }, 5);
      },
      async stop() {
        clearInterval(timer);
        const total = new Float32Array(samples.length * 512);
        samples.forEach((chunk, i) => total.set(chunk, i * 512));
        return { samples: total };
      },
      async close() {
        clearInterval(timer);
      },
    };
  },
};
`;

const FAKE_TRANSCRIBE = `
// The VAD says speech for the first ten frames (speech mode), silence after; "keep" mode says speech for ever.
// Loading a model prints an event, so the test sees when the models load.
export function setLogHandler() {}
export function getAvailableBackends() {
  return [{ deviceType: "cpu" }];
}
export const TranscribeModel = {
  async load(path) {
    process.stdout.write(JSON.stringify({ event: "model-loaded", model: path.split("/").pop() }) + "\\n");
    await new Promise((resolve) => setTimeout(resolve, 150));
    return {
      capabilities: { languages: ["en"] },
      createVadSession() {
        let calls = 0;
        const mode = process.env.FAKE_MIC || "speech";
        return {
          async streamFeed() {
            calls += 1;
            let prob = 0;
            if (mode === "keep") prob = 0.9;
            else if (mode === "speech" && calls <= 10) prob = 0.9;
            return { probs: [prob] };
          },
          dispose() {},
        };
      },
      createSession() {
        return {
          async run() {
            return { text: "hello there", language: "en" };
          },
          dispose() {},
        };
      },
    };
  },
};
`;

function fakeNpmRoot() {
  const root = mkdtempSync(join(tmpdir(), "gc-talk-npm-"));
  mkdirSync(join(root, "transcribe-cpp", "dist"), { recursive: true });
  mkdirSync(join(root, "@handy-computer", "recorder"), { recursive: true });
  writeFileSync(join(root, "transcribe-cpp", "dist", "index.js"), FAKE_TRANSCRIBE);
  writeFileSync(join(root, "@handy-computer", "recorder", "index.js"), FAKE_RECORDER);
  return { root, cleanup: () => rmSync(root, { recursive: true, force: true }) };
}

/** Run the engine on the fake microphone. `onLine` may send a signal once it has read an event. */
function runEngine(npm, { mic = "speech", extra = [], onLine = () => {} } = {}) {
  return new Promise((resolve, reject) => {
    const child = spawn(process.execPath, [
      ENGINE, "--npm-root", npm.root, "--model", "/fake/model.gguf", "--vad", "/fake/vad.gguf",
      "--languages", "en", "--language", "auto", "--no-speech-ms", "400", ...extra,
    ], { env: { ...process.env, FAKE_MIC: mic }, stdio: ["ignore", "pipe", "pipe"] });
    const events = [];
    let buffer = "";
    let stderr = "";
    child.stderr.on("data", (chunk) => {
      stderr += chunk;
    });
    child.stdout.setEncoding("utf8");
    child.stdout.on("data", (chunk) => {
      buffer += chunk;
      let at = buffer.indexOf("\n");
      while (at >= 0) {
        const event = JSON.parse(buffer.slice(0, at));
        buffer = buffer.slice(at + 1);
        events.push(event);
        onLine(event, child);
        at = buffer.indexOf("\n");
      }
    });
    child.on("error", reject);
    child.on("close", (code) => resolve({ code, events, stderr }));
  });
}

test("the microphone opens before the models load, so the take starts at once", async () => {
  const npm = fakeNpmRoot();
  try {
    const { code, events, stderr } = await runEngine(npm);
    assert.equal(code, 0, stderr);
    const names = events.map((e) => e.event);
    assert.equal(names[0], "loading");
    assert.equal(names[1], "listening", "the microphone is recording before any model loads");
    assert.ok(names.indexOf("model-loaded") > names.indexOf("listening"));
    // The frames queued while the models loaded are not lost: speech is heard, then the pause ends the take.
    assert.ok(names.includes("speech"));
    const done = events.at(-1);
    assert.deepEqual([done.event, done.text, done.end], ["done", "hello there", "speech-end"]);
    assert.ok(names.indexOf("speech") < names.indexOf("transcribing"));
  } finally {
    npm.cleanup();
  }
});

test("a take with no speech is done with no text", async () => {
  const npm = fakeNpmRoot();
  try {
    const { code, events } = await runEngine(npm, { mic: "silent" });
    assert.equal(code, 0);
    const done = events.at(-1);
    assert.deepEqual([done.event, done.text, done.end], ["done", "", "no-speech"]);
  } finally {
    npm.cleanup();
  }
});

test("SIGUSR1 (a second press) keeps the take: it is transcribed at once", async () => {
  const npm = fakeNpmRoot();
  try {
    const { code, events } = await runEngine(npm, {
      mic: "keep",
      onLine: (event, child) => {
        if (event.event === "speech") child.kill("SIGUSR1");
      },
    });
    assert.equal(code, 0);
    const done = events.at(-1);
    assert.deepEqual([done.event, done.text, done.end], ["done", "hello there", "stopped"]);
  } finally {
    npm.cleanup();
  }
});

test("by default a 1.5 s pause inside a sentence does not end the take; 2 s does", () => {
  const e = new Endpointer();
  const pause = Math.floor(1500 / FRAME_MS);
  const middle = run(e, [...frames(0.9, 20), ...frames(0.02, pause), ...frames(0.9, 10)]);
  assert.equal(middle.verdict, null, "a 1.5 s pause ended the take");
  const end = run(e, frames(0.02, Math.ceil(2000 / FRAME_MS)));
  assert.equal(end.verdict, "speech-end");
  assert.equal(parseArgs(["--npm-root", "/n", "--model", "/m", "--vad", "/v"]).silenceMs, 2000);
});
