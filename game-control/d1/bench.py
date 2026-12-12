#!/usr/bin/env python3
"""CPU benchmark for Liquid AI d1 decision models (System One API).

Loads one d1 model on CPU, runs each case as one `system_one` call, and reports
per-option probabilities, argmax, correctness, wall time, RAM peak, and accuracy.

Uses only the API from the official model cards:
    model = AutoModel.from_pretrained(repo, trust_remote_code=True, dtype=torch.float32)
    model.system_one(state, {name: question}, images=[PIL image])

Run example (no GPU, so use CPU only):
    HF_HOME=~/.cache/huggingface ~/.cache/game-control/d1-venv/bin/python \
        bench.py --model omni --threads 8 --cases cases-desktop.json --warmup 1

Case file: a JSON list (or {"cases": [...]}). Each case:
    {
      "id": "t01-kcalc-visible",          # optional label
      "image": "/absolute/path.png",      # required
      "question": "Is a KCalc window visible?",
      "options": ["Kate", "KCalc"],       # omit or null for a yes/no (noul) question
      "descriptions": {"Kate": "..."},    # optional, option text for the model
      "expected": "yes"                   # "yes"/"no" for yes/no, else an option name
    }
"""

from __future__ import annotations

import argparse
import json
import math
import os
import resource
import statistics
import sys
import time
from pathlib import Path

MODELS = {
    "omni": "LiquidAI/d1-omni-600M",  # 587M, vision + audio. Here: vision only.
    "3b": "LiquidAI/d1-3B",           # 3.1B, vision-language.
}


def parse_args(argv=None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="CPU benchmark for d1 decision models.")
    p.add_argument("--model", required=True,
                   help="'omni' (d1-omni-600M), '3b' (d1-3B), or a Hugging Face repo id or local path")
    p.add_argument("--threads", type=int, default=8, help="torch CPU threads (default 8)")
    p.add_argument("--cases", required=True, type=Path, help="JSON file of cases")
    p.add_argument("--warmup", type=int, default=1,
                   help="untimed calls on the first case before the timed run (default 1)")
    p.add_argument("--dtype", choices=["fp32", "bf16"], default="fp32",
                   help="weights dtype (fp32 = trained precision; bf16 = half the RAM)")
    p.add_argument("--max-side", type=int, default=0,
                   help="shrink each image so its longest side is at most N px (0 = no change)")
    p.add_argument("--out", type=Path, default=None, help="optional JSON file for the full results")
    return p.parse_args(argv)


def load_cases(path: Path) -> list[dict]:
    data = json.loads(path.read_text(encoding="utf-8"))
    cases = data["cases"] if isinstance(data, dict) else data
    if not cases:
        raise SystemExit(f"no cases in {path}")
    for i, c in enumerate(cases):
        cid = c.get("id", f"case{i}")
        img = Path(c["image"])
        if not img.is_absolute():
            raise SystemExit(f"{cid}: image path must be absolute: {img}")
        if not img.is_file():
            raise SystemExit(f"{cid}: image not found: {img}")
        if not c.get("question"):
            raise SystemExit(f"{cid}: missing question")
        opts = c.get("options")
        if opts is not None:
            if len(opts) < 2:
                raise SystemExit(f"{cid}: a choice needs at least two options")
            if c.get("expected") not in opts:
                raise SystemExit(f"{cid}: expected {c.get('expected')!r} is not one of {opts}")
        elif c.get("expected") not in ("yes", "no"):
            raise SystemExit(f"{cid}: a yes/no case needs expected 'yes' or 'no'")
    return cases


def make_question(case: dict) -> dict:
    """Decision Index schema: `noul` for yes/no, `choice` with {name: description} for named options."""
    if case.get("options"):
        desc = case.get("descriptions") or {}
        criteria = {name: desc.get(name, "") for name in case["options"]}
        return {"type": "choice", "instructions": case["question"], "criteria": criteria}
    return {"type": "noul", "instructions": case["question"]}


def per_option_probs(case: dict, answer: dict) -> dict[str, float]:
    """Option name -> probability, in option order.

    choice: the model returns `probabilities` {name: p}.
    noul: the model returns P(yes). P(no) = 1 - P(yes) (the omni model's
    own [yes, no] softmax sums to 1 as well).
    """
    if answer["type"] == "choice":
        return dict(answer["probabilities"])
    p_yes = float(answer["noul"])
    return {"yes": p_yes, "no": 1.0 - p_yes}


def is_correct(case: dict, pred: str) -> bool:
    return pred == case["expected"]


def percentile_nearest_rank(values: list[float], pct: float) -> float:
    s = sorted(values)
    return s[max(0, math.ceil(pct / 100.0 * len(s)) - 1)]


def peak_rss_mb() -> float:
    # ru_maxrss is KiB on Linux.
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024.0


def main(argv=None) -> int:
    args = parse_args(argv)
    cases = load_cases(args.cases)

    # Heavy imports after argument checks, so --help and bad case files stay fast.
    import torch
    from transformers import AutoModel
    from transformers.image_utils import load_image

    torch.set_num_threads(args.threads)
    repo = MODELS.get(args.model, args.model)

    t0 = time.perf_counter()
    # Official call, CPU device. The model card says float32 is the trained precision.
    dtype = torch.bfloat16 if args.dtype == "bf16" else torch.float32
    model = AutoModel.from_pretrained(repo, trust_remote_code=True, dtype=dtype).to("cpu")
    load_s = time.perf_counter() - t0
    rss_after_load = peak_rss_mb()

    def run_case(case: dict) -> tuple[dict, float]:
        question = make_question(case)
        start = time.perf_counter()
        with torch.inference_mode():
            image = load_image(case["image"])
            if args.max_side and max(image.size) > args.max_side:
                image = image.copy()
                image.thumbnail((args.max_side, args.max_side))
            out = model.system_one(None, {"q": question}, images=[image])
        elapsed = time.perf_counter() - start
        return out, elapsed

    for _ in range(max(0, args.warmup)):
        run_case(cases[0])

    results = []
    for i, case in enumerate(cases):
        out, elapsed = run_case(case)
        probs = per_option_probs(case, out["answers"]["q"])
        pred = max(probs, key=probs.get)
        results.append({
            "id": case.get("id", f"case{i}"),
            "image": case["image"],
            "question": case["question"],
            "options": case.get("options") or ["yes", "no"],
            "expected": case["expected"],
            "probabilities": probs,
            "predicted": pred,
            "correct": is_correct(case, pred),
            "seconds": elapsed,
            "input_tokens": out["usage"]["input_tokens"],
        })

    latencies = [r["seconds"] for r in results]
    n_correct = sum(r["correct"] for r in results)
    rss_peak = peak_rss_mb()

    print(f"model: {repo}")
    print(f"threads: {args.threads}  dtype: {args.dtype}  max_side: {args.max_side}  device: cpu  torch: {torch.__version__}")
    print(f"load_s: {load_s:.2f}")
    print(f"ram_peak_mb (ru_maxrss): {rss_peak:.0f}  (after load: {rss_after_load:.0f})")
    print()
    print(f"{'id':<28} {'expect':<12} {'pred':<12} {'ok':<3} {'p(pred)':>8} {'ms':>9} {'tok':>6}")
    for r in results:
        p_pred = r["probabilities"][r["predicted"]]
        print(f"{r['id']:<28} {r['expected']:<12} {r['predicted']:<12} "
              f"{'Y' if r['correct'] else 'N':<3} {p_pred:>8.3f} {r['seconds'] * 1000:>9.1f} "
              f"{r['input_tokens']:>6}")
    print()
    print(f"cases: {len(results)}  correct: {n_correct}  accuracy: {n_correct / len(results):.3f}")
    print(f"latency_ms: median {statistics.median(latencies) * 1000:.1f}  "
          f"p90 {percentile_nearest_rank(latencies, 90) * 1000:.1f}  "
          f"mean {statistics.mean(latencies) * 1000:.1f}  "
          f"min {min(latencies) * 1000:.1f}  max {max(latencies) * 1000:.1f}")

    if args.out:
        payload = {
            "model": repo, "threads": args.threads, "dtype": args.dtype, "max_side": args.max_side, "device": "cpu",
            "torch": torch.__version__, "load_s": load_s, "ram_peak_mb": rss_peak,
            "warmup": args.warmup, "accuracy": n_correct / len(results),
            "latency_median_s": statistics.median(latencies),
            "latency_p90_s": percentile_nearest_rank(latencies, 90),
            "results": results,
        }
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        print(f"wrote {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
