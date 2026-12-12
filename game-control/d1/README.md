# d1 decision models: CPU benchmark

Status: prepared. No inference ran. No model was loaded into RAM.

## 1. What d1 is

d1 is a set of decision models from Liquid AI.
A decision model reads a state. The state is text, JSON, or an image.
It also reads one or more named questions with a fixed answer set.
It returns a probability for each allowed answer.
It does this in one forward pass. It writes no text.

This folder tests d1 as a fast screen check for a desktop or game agent.

Two models are in scope:

| Name | Hugging Face repo | Parameters | Inputs used here |
|---|---|---|---|
| d1-omni-600M | LiquidAI/d1-omni-600M | 587M | image (audio not used) |
| d1-3B | LiquidAI/d1-3B | 3.1B | image |

## 2. Facts from the model cards and code

Sources are listed in section 9.

### 2.1 Runtime

- Runtime: PyTorch with Hugging Face transformers. Both models need `trust_remote_code=True`.
- Official install line (omni): `transformers>=5.15`, `torch`, `torchvision`, `pillow`, `soundfile`.
- Official install line (3B): `transformers>=5.14`, `torch`, `torchvision`, `pillow`.
- No llama.cpp or GGUF build is published. No ONNX build is published.
- The omni vision path imports `torchvision.transforms.v2`. Install torchvision.
- Installed here: Python 3.14.10, transformers 5.27.1, torch 2.15.0+cpu, torchvision 0.29.2+cpu, pillow 13.0.0.

### 2.2 Input schema

One call takes:

- `state`: a string, any JSON value, or `None`. Use `None` when the image is the whole state.
- `questions`: a dict of named questions. Each question has:
  - `type`: `noul` (yes or no), `choice` (one of named options), or `score` (2 to 10 ordered levels).
  - `instructions`: the question text.
  - `criteria`: for `choice`, a dict `{name: description}` with at least two entries. For `noul`, optional `{"true": "...", "false": "..."}`.
- `images`: a PIL image, or a list of them. The omni card also allows audio. A request cannot carry images and audio together.

Official call (both models):

```python
model = AutoModel.from_pretrained("LiquidAI/d1-omni-600M", trust_remote_code=True, dtype=torch.float32).to("cpu")
model.system_one(None, {"cats": cats_question}, images=[image])
```

### 2.3 Output schema

Each call returns:

```json
{"answers": {"<name>": <answer>}, "usage": {"input_tokens": 2800, "output_tokens": 0}}
```

- `noul` answer: `{"type": "noul", "noul": P(yes)}`.
- `choice` answer: `{"type": "choice", "choice": "<name>", "confidence": p, "probabilities": {name: p, ...}}`.
- `score` answer: `score` (expected level), `confidence`, `probabilities`, `legend`.
- `usage.output_tokens` is always 0.
- The omni model also has `probabilities(state, questions, images)`. It returns the raw distributions. The 3B model does not expose this method on the model class. bench.py uses `system_one` for both models. It takes P(no) as 1 - P(yes) for yes/no questions.

### 2.4 Image input size

- Omni: a large image is cut into up to 10 tiles of 512 px, plus one thumbnail. Each crop gives at most 256 positions. Several images join in order. With images, the state and question text is cut to 896 tokens.
- 3B: each image is capped to 1,048,576 pixels before the processor. The processor then tiles it (up to 10 tiles of 512 px, plus a thumbnail). Each tile gives at most 256 positions.
- For a 3440 x 1440 screenshot, both models give about 2,800 image positions. This number is computed from the code, not measured.
  - Omni: layout grid 5 x 2 tiles plus a 320 x 768 thumbnail.
  - 3B: image capped to 1582 x 662, then 10 tiles plus a 20 x 48 patch thumbnail.
- Context limits: omni 16,384 tokens. 3B 32,768 tokens.

### 2.5 Calibration

- Text answers in omni use per-type temperatures in `config.json`.
- Image answers use the softmax as trained. The code applies no temperature to image rows.

### 2.6 License

Both models use the LFM Open License v1.0 (`license: other`, `license_name: lfm1.0`).

- Non-commercial and research use has no revenue limit. A qualified non-profit may use the model for non-commercial or research purposes with no threshold.
- Commercial use is licensed only while your legal entity stays below an annual revenue threshold of 10 million US dollars (LICENSE section 5).
- Above that threshold, commercial use is not licensed.
- Read the full text before any commercial use.

### 2.7 File sizes

| Model | Weights file | Stored dtype | Notes |
|---|---|---|---|
| d1-omni-600M | `model.safetensors`, 2,348.8 MB | float32 (1,067 F32 tensors) | repo total about 2.35 GB |
| d1-3B | `model.safetensors`, 6,247.1 MB | bfloat16 (707 BF16 tensors) | repo total about 6.25 GB |

Estimated RAM on CPU, float32 (not measured):

- omni: about 2.4 GB for weights, plus activations.
- 3B: about 12.5 GB for weights (3.12B x 4 bytes), plus activations. The bfloat16 file is converted to float32 for CPU.

### 2.8 Published speed

- d1-omni-600M: the card gives no speed numbers. It says the model is early research.
- d1-3B, Apple M5 Pro, `mps`: 30 ms for one question, 640 ms for a 3.4k-token state, 62 ms for a 384 px image.
- d1-3B, NVIDIA RTX 4090, bf16: 8 ms for one question.
- No x86 CPU numbers are published for either model. Ryzen 7 7700 numbers are unknown until bench.py runs.

### 2.9 Precision

- The omni card says the model was trained in float32. It says bfloat16 changed some top answers.
- The 3B card uses bfloat16 on GPU. The official CPU path uses float32.
- bench.py uses float32 on CPU.

## 3. Install steps done

All steps ran with `nice -n 19`. No model inference ran.

1. Checked tools. `uv` is not installed. Python 3.14.10 has wheels for everything needed. So no older Python was needed.
2. Created the venv:
   ```
   cd ~/.cache/game-control
   python3 -m venv d1-venv
   ```
3. Installed CPU torch and torchvision from the PyTorch CPU index:
   ```
   ./d1-venv/bin/python -m pip install --no-cache-dir --index-url https://download.pytorch.org/whl/cpu torch torchvision
   ```
   Result: torch 2.15.0+cpu, torchvision 0.29.2+cpu. CUDA is not available.
4. Installed transformers and pillow:
   ```
   ./d1-venv/bin/python -m pip install --no-cache-dir "transformers>=5.15" pillow numpy
   ```
   Result: transformers 5.27.1.
5. Downloaded both models to the Hugging Face cache:
   ```
   export HF_HOME=~/.cache/huggingface
   ./d1-venv/bin/python -c "from huggingface_hub import snapshot_download as s; s('LiquidAI/d1-omni-600M'); s('LiquidAI/d1-3B')"
   ```
   Both downloads finished. Both safetensors files parse.
6. Saved the official code for reference in `~/.cache/game-control/d1-src/` (omni and 3b folders).

## 4. Files in this folder

- `bench.py`: the benchmark. Loads one model on CPU. Runs each case as one `system_one` call. Prints per-option probabilities, argmax, correctness, and wall time per case. Prints load time, RAM peak, median and p90 latency, and accuracy.
- `cases-desktop.json`: 23 cases. Each case uses one of the existing screenshots in `/tmp/cul-test/` or `/tmp/cul/`. The expected answers come from a visual read of each image. Check them before you trust the accuracy number.
- `README.md`: this file.

## 5. How to run the benchmark

Run it only when the desktop is idle. Inference uses CPU. A running desktop benchmark gives wrong timings.

Check free RAM first. The 3B model needs about 12.5 GB free. The omni model needs about 3 GB free.

```
cd /home/jackdaw/GitHub/pi-extra/game-control/d1
HF_HOME=$HOME/.cache/huggingface ~/.cache/game-control/d1-venv/bin/python bench.py \
  --model omni --threads 8 --cases cases-desktop.json --warmup 1 \
  --out ~/.cache/game-control/d1-out/omni-t8.json
```

Flags:

- `--model`: `omni` (d1-omni-600M), `3b` (d1-3B), or a full repo id or local path.
- `--threads`: CPU threads for torch. Default 8. Try 4, 8, and 16.
- `--cases`: a JSON file. Each case has `image` (absolute path), `question`, `expected`, and optional `options` (for choice questions) and `descriptions`.
- `--warmup`: untimed calls on the first case. Default 1.
- `--out`: optional JSON file with the full results.

Latency in bench.py includes image decoding and the model call. Use the same flags for each run when you compare runs.

Quick check without loading a model:

```
~/.cache/game-control/d1-venv/bin/python bench.py --help
```

## 6. Open risks

1. Speed is unknown. No x86 CPU numbers are published. The 2,800 image positions per screenshot may make CPU latency high. Measure before you plan around it.
2. RAM is tight. At the time of preparation, about 1 GB of RAM was free while the local LLM (strata) ran. The 3B model needs about 12.5 GB as float32 on CPU. Do not load it while strata runs.
3. Omni cost scales with the number of questions. Each question gets its own pass over the image positions. The 3B model shares one pass across questions in its multi-question path. bench.py asks one question per case.
4. Screen text may be too small after resizing. Both processors downscale large images. Small text, such as digits on a calculator display, may fail. Cases that check small text test this.
5. Expected answers are visual reads. They can be wrong. Check `cases-desktop.json` before you trust accuracy.
6. The 3B code (`lfm2_vl.py`, `hybrid.py`) was written for transformers 5.14.1. We installed 5.27.1. The model may behave differently or fail. Test it before use.
7. The official CPU path uses float32. bfloat16 on CPU is not tested. Do not switch dtype without testing answers.
8. The license limits commercial use above 10 million US dollars annual revenue (section 2.6).
9. Audio input is not tested. The omni model supports it. This benchmark uses images only.
10. Nothing here has been run. The bench has passed syntax, help, and case-file checks only.

## 7. Next steps

1. Check free RAM. Run `free -g`.
2. Run omni with `--threads 8` and `--warmup 1` when the desktop is idle.
3. Record load time, RAM peak, median and p90 latency, and accuracy.
4. Repeat with `--threads 4` and `--threads 16`.
5. Only if RAM allows, run `--model 3b`.

## 8. Notes on the code

- `modeling_d1.py` (omni): `system_one`, `system_one_batch`, `probabilities`, `probabilities_batch`, `_run`, `_forward`.
- `prompt.py` (omni): question rendering, `encode`, `answer`, temperature keys.
- `vision.py` (omni): `layout`, `preprocess`, `Vision.forward`. Tiling and projector.
- `modeling_d1.py` (3B): `D1Model(Lfm2VlForConditionalGeneration)` with `system_one` and `system_one_batch`. Uses `runner.SystemOne`.
- `runner.py` (3B): `cap_pixels` (1 MP cap), `_request`, `_image_inputs` (uses the LFM2-VL processor, pads and cuts patches).

## 9. Sources

- Omni model card: https://huggingface.co/LiquidAI/d1-omni-600M
- 3B model card: https://huggingface.co/LiquidAI/d1-3B
- Hugging Face API (file sizes, license tag): https://huggingface.co/api/models/LiquidAI/d1-omni-600M and https://huggingface.co/api/models/LiquidAI/d1-3B
- Omni code: https://huggingface.co/LiquidAI/d1-omni-600M/resolve/main/modeling_d1.py, `prompt.py`, `vision.py`, `encoder.py`, `audio.py`, `config.json`, `LICENSE`
- 3B code: https://huggingface.co/LiquidAI/d1-3B/resolve/main/modeling_d1.py, `api.py`, `runner.py`, `lfm2_vl.py`, `hybrid.py`, `prompt.py`, `config.json`, `LICENSE`
- Open d1 blog post (linked from both cards): https://www.liquid.ai/blog/open-d1
- PyPI version checks: https://pypi.org/pypi/transformers/json, https://pypi.org/pypi/torch/json
- PyTorch CPU wheel index: https://download.pytorch.org/whl/cpu
