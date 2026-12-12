# Print the kde-agent pi-bolt argv (from a game-control checkout), switched to -p --mode json.
import json, sys
sys.path.insert(0, sys.argv[1] + "/agent")
import pi_command as pc
paths = pc.default_paths()
miss = pc.missing_files(paths)
if miss: sys.exit("missing: " + ", ".join(miss))
home = pc.prepare_agent_home(paths)
argv = pc.pi_argv(paths)
i = argv.index("--mode"); argv[i:i+2] = ["-p", "--mode", "json"]
think = sys.argv[2] if len(sys.argv) > 2 else None
if think: argv[argv.index("--thinking") + 1] = think
# Benchmark runs are not kept: they must not show up in `kde-agent sessions`.
if "--session-dir" in argv:
    i = argv.index("--session-dir"); argv[i:i+2] = ["--no-session"]
print(json.dumps({"home": home, "argv": argv}))
