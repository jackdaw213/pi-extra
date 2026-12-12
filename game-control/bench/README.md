# Desktop benchmark

Ten UI tasks (KCalc, Kate, Dolphin, a test Zen browser, System Settings) that the KDE agent profile
(`agent/pi_command.py`: its system prompt, tools and extensions) runs with the local model. Use it to
measure a prompt or helper change: time, tool calls, errors, and a check of each result.

    game-control/bench/bench.sh p4 10 low          # prefix p4, file names note10.txt, folder10
    SKIP=08 game-control/bench/bench.sh p4 10 low  # skip task 08 when System Settings is already open

- Work folder: `/tmp/cul-test` (`WORK`). Logs: `logs/<prefix><task>.jsonl` (Pi events), `.show`, `.summ`, `.windows`, `.state`.
- The model gets `rules.txt` appended to the agent's system prompt.
- Guard: the windows open at the start count as the operator's. The run stops when one of them closes
  or when a new window of the same process appears.
- Check the results yourself: the files (`note<N>.txt` gone, `done<N>.txt` = `hello from strata\n`,
  `folder<N>`), the form line in `.state` of task 07, the page heading of task 06, and the window list.
- `show.py <log>` prints the steps of one run; `summ.py <log>` counts tool calls and errors.
