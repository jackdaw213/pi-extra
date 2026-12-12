// The talk engine's pure parts (agent/voice/talk_engine.mjs): the endpointer that ends a take,
// the argument parser and the language policy. No models, no microphone, no ffmpeg.
import { test } from "node:test";
import assert from "node:assert/strict";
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
