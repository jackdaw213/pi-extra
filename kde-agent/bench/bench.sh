#!/bin/bash
# The desktop benchmark: 10 UI tasks run by the KDE agent profile (agent/pi_command.py) with a local model.
# usage: bench.sh <prefix> <N> [think=low] [first_task=01]
#   N picks fresh file names (note<N>.txt, folder<N>). Logs: $WORK/logs/<prefix><task>.*
# Env: KDE_AGENT_ROOT, WORK (default /tmp/cul-test), SKIP (task numbers to skip, e.g. "08").
# Guard: the windows open at start are the operator's. The run stops when one of them is gone
# or when a new window of the same process appears after a task.
# Task 08 opens System Settings; skip it (SKIP=08) when System Settings is already open.
P=$1; N=$2; T=${3:-low}; FROM=${4:-01}
HERE=$(cd "$(dirname "$0")" && pwd); KDE_AGENT_ROOT=${KDE_AGENT_ROOT:-$(dirname "$HERE")}; WORK=${WORK:-/tmp/cul-test}
HR=$KDE_AGENT_ROOT/bin/host-run
mkdir -p "$WORK/logs"; cp "$HERE/form.html" "$WORK/"; cd "$WORK"
timeout 60 node "$HERE/winjson.mjs" > "logs/$P.ops.json" || { echo "cannot list windows"; exit 2; }
task() { case $1 in
01) echo "Start KCalc. In the KCalc window, calculate 123 * 45 with KCalc and read the result from its display.";;
02) echo "Start a new Kate instance: host-run kate -n . In that new Kate window, type the line: hello from strata . Save the document as /tmp/cul-test/note$N.txt.";;
03) echo "Start Dolphin: host-run dolphin --new-window /tmp/cul-test . In that Dolphin window (title starts with cul-test), create a new folder named folder$N.";;
04) echo "In the Dolphin window whose title starts with cul-test, rename the file note$N.txt to done$N.txt.";;
05) echo "In the Kate window that shows note$N.txt or done$N.txt, turn on line numbers (View menu), check that they show, then turn them off again.";;
06) echo "Start a separate test browser: host-run zen-browser --new-instance --profile /tmp/kde-agent/zen-test --private-window https://example.com . Read the page heading and the window title of that new window.";;
07) echo "In the test browser window (the Zen window started with the zen-test profile, showing Example Domain), open file:///tmp/cul-test/form.html (Ctrl+L, type the address, Enter). Fill Name = Ada Lovelace, Email = ada@example.com, Favorite color = green, tick I agree, click Send, and read the line that appears below the form.";;
08) echo "Start System Settings on the cursor page: host-run systemsettings kcm_cursortheme . Read the current cursor theme and cursor size. Change nothing.";;
09) echo "Make the KCalc window active, then the Kate window from this test, then the Dolphin window whose title starts with cul-test. After each switch, check with desktop.focused() which window has focus and report the three results.";;
10) echo "Close only the windows that this test opened: KCalc, the Kate window with note$N.txt/done$N.txt (discard changes if asked), the Dolphin window whose title starts with cul-test, and the test Zen window (zen-test profile, title CUL Test Form). Do not close System Settings. Use Ctrl+Q on the test Zen window: it is a separate instance, so this quits only the test browser. Do not close any other window.";;
esac; }
for i in $(seq -w "$FROM" 10); do
  case " $SKIP " in *" $i "*) continue;; esac
  id=$P$i
  KDE_AGENT_ROOT=$KDE_AGENT_ROOT THINK=$T WORK=$WORK "$HERE/run-agent.sh" "$id" "$(task "$i")" > "logs/$id.show" 2>&1
  head -1 "logs/$id.show"
  python3 "$HERE/summ.py" "logs/$id.jsonl" > "logs/$id.summ"
  timeout 60 node "$HERE/winjson.mjs" > "logs/$id.windows"
  case $i in 01) W=KCalc;; 05) W=Kate;; 06) W=Example;; 07) W="CUL Test";; 08) W="System Settings";; 03|04) W=cul-test;; *) W=;; esac
  [ -n "$W" ] && LEN=400000 timeout 90 node "$HERE/mcpcall.mjs" "[[\"get_app_state\",{\"window_id\":\"\$W:$W\"}]]" > "logs/$id.state" 2>&1
  python3 - "logs/$P.ops.json" "logs/$id.windows" <<'PYG' || { echo "GUARD STOP after $id"; exit 3; }
import json,sys
ops=json.load(open(sys.argv[1])); w=json.load(open(sys.argv[2]))
ids={x['id'] for x in w}; opids={x['id'] for x in ops}; pids={x['pid'] for x in ops}
missing=[x['title'] for x in ops if x['id'] not in ids]
stray=[x['title'] for x in w if x['pid'] in pids and x['id'] not in opids]
if missing or stray: print("missing",missing,"stray",stray); sys.exit(1)
PYG
done
echo "SET $P DONE"
