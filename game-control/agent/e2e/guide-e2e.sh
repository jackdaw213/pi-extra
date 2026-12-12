#!/bin/bash
# End-to-end check of the guide helper (WP3b) without the operator. It uses the real agent (pi-bolt,
# the strata model), the real search (yt-dlp), the real stream resolution, and the real Pi Voice speech
# model on a WAV. Nothing is recorded from a microphone, nothing is played, no overlay starts:
#
#   GAME_CONTROL_DRY_RUN=1   the picture-in-picture is recorded, never sent to a player
#   GAME_CONTROL_OVERLAY=off no overlay process
#   pill_recorder.py         stands in for the overlay (datagrams written to a file, nothing drawn)
#
# Turn 1 is spoken (a WAV made with Piper; the talk path is the same as the hotkey's). Turn 2 is text.
# Usage: guide-e2e.sh [E2E_DIR]   (default /tmp/gc-guide-e2e). Needs strata running (kde-agent ask fails otherwise).
set -euo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)
AGENT=$(cd "$HERE/.." && pwd)
KDE="$AGENT/bin/kde-agent"
E2E=${1:-/tmp/gc-guide-e2e}
QUESTION="find a guide for building a nether portal in minecraft"
PIPER_PY=$HOME/.cache/game-control/tts/piper/venv/bin/python   # makes the question WAV only (a fixture, not speech output)

rm -rf "$E2E"
mkdir -p "$E2E/pills"
chmod 700 "$E2E/pills"

# 1. The spoken question as a WAV (Piper, a test fixture: it is only the input of the check).
"$PIPER_PY" - "$E2E/question.wav" "$QUESTION" <<'PY'
import json, sys, wave
from pathlib import Path
from piper_tts.voice import PiperVoice
from piper_tts.config import PiperConfig
from piper_tts.phonemize_espeak import ESPEAK_DATA_DIR
import onnxruntime as ort
out, text = sys.argv[1], sys.argv[2]
models = Path.home() / ".cache/game-control/tts/piper/models"
name = "en_GB-alan-medium"
options = ort.SessionOptions()
options.intra_op_num_threads = 2
session = ort.InferenceSession(str(models / f"{name}.onnx"), sess_options=options, providers=["CPUExecutionProvider"])
voice = PiperVoice(config=PiperConfig.from_dict(json.loads((models / f"{name}.onnx.json").read_text())),
                   session=session, espeak_data_dir=Path(ESPEAK_DATA_DIR), download_dir=models)
with wave.open(out, "wb") as wav:
    voice.synthesize_wav(text, wav)
print("question WAV:", out)
PY

# 2. The stand-in overlay: a datagram recorder on the pill socket.
export GAME_CONTROL_PILL_DIR="$E2E/pills"
export GAME_CONTROL_OVERLAY=off
export GAME_CONTROL_DRY_RUN=1
export GAME_CONTROL_MEMORY="$E2E/memory.json"
export GAME_CONTROL_STATE_DIR="$E2E/state"
export GAME_CONTROL_TAKEOVER=off
export GAME_CONTROL_LAUNCHER=off
python3 "$HERE/pill_recorder.py" "$E2E/pills/pill.sock" "$E2E/pills/recorded.jsonl" &
RECORDER=$!
trap 'kill $RECORDER 2>/dev/null || true; "$KDE" quit >/dev/null 2>&1 || true' EXIT
sleep 0.5

echo "== turn 1: spoken ($QUESTION)"
time "$KDE" talk --wav "$E2E/question.wav"

echo "== status after turn 1"
"$KDE" status | tee "$E2E/status1.json"

echo "== turn 2: text 'video two'"
"$KDE" ask "video two"

echo "== status after turn 2"
"$KDE" status | tee "$E2E/status2.json"

echo "== pill datagrams (kinds and states)"
python3 - "$E2E/pills/recorded.jsonl" <<'PY'
import json, sys
rows = [json.loads(line) for line in open(sys.argv[1], encoding="utf-8") if line.strip()]
for row in rows:
    kind = row.get("kind")
    detail = row.get("state") or ""
    if kind == "step":
        detail = row.get("text", "")
    elif kind == "cards":
        detail = f"{row.get('state')} {len(row.get('items') or [])} items"
    elif kind == "pip":
        detail = f"{row.get('state')} {row.get('corner') or ''} {row.get('text') or ''}".strip()
    print(f"{kind:8} {detail}")
PY
echo "== daemon log"
tail -n 12 "$E2E/pills/agentd.log"
