#!/bin/bash
# One task with the kde-agent profile. usage: run-agent.sh <id> "<task text>"
# Env: KDE_AGENT_ROOT (kde-agent checkout, default: this repo), THINK (default low), WORK (default /tmp/cul-test).
id=$1; task=$2
HERE=$(cd "$(dirname "$0")" && pwd)
KDE_AGENT_ROOT=${KDE_AGENT_ROOT:-$(dirname "$HERE")}; WORK=${WORK:-/tmp/cul-test}; cd "$WORK"
spec=$(python3 "$HERE/agentargv.py" "$KDE_AGENT_ROOT" "${THINK:-low}") || { echo "$id argv failed: $spec"; exit 2; }
home=$(python3 -c 'import json,sys;print(json.loads(sys.argv[1])["home"])' "$spec")
mapfile -t ARGV < <(python3 -c 'import json,sys;[print(a) for a in json.loads(sys.argv[1])["argv"]]' "$spec")
start=$(date +%s)
(cd "$home" && KDE_AGENT_MODE=1 timeout 900 "${ARGV[@]}" --append-system-prompt "$(cat "$HERE/rules.txt")" "$task") > "$WORK/logs/$id.jsonl" 2> "$WORK/logs/$id.err"
code=$?
end=$(date +%s)
tools=$(grep -c '"type":"tool_execution_start"' "$WORK/logs/$id.jsonl")
echo "$id exit=$code secs=$((end-start)) tool_calls=$tools" | tee -a "$WORK/logs/summary.txt"
python3 "$HERE/show.py" "$WORK/logs/$id.jsonl" | tail -25
