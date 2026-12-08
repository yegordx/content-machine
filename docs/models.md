# Models — what runs where

The machine uses three kinds of models. Only the local ones are downloaded; the rest are called through APIs.

## 1. Local models (downloaded by `make init` into `models/`)

`scripts/get_models.py` fetches them once (files already there are skipped). They run on the CPU inside docker.

| File | What it does | Used in |
|---|---|---|
| `face_detection_yunet_2023mar.onnx` | face detection (OpenCV YuNet) | Researcher analysis, frame picking |
| `face_recognition_sface_2021dec.onnx` | face embeddings (OpenCV SFace): same person across frames | Researcher analysis |
| `face_landmarker.task` | face landmarks (MediaPipe): mouth, eyes, head turn | frame picking, lip-sync checks |
| `pose_landmarker_full.task` | body pose (MediaPipe): people count, framing, hands | Researcher analysis, frames |
| `selfie_segmenter.tflite`, `selfie_multiclass_256x256.tflite` | person / hair / clothes masks (MediaPipe) | Researcher analysis |
| `hf/` → `google/siglip2-base-patch16-384` | image vectors: how close a frame is to the character's look | library, donor matching |
| `hf/` → `BAAI/bge-m3` | text vectors: ideas, shot descriptions, breakdowns | donor search, repeat check |

The two vector models are named in `knowledge/settings.yaml` → `vectors` (with `device: cpu`; put `cuda` there only if
you run on a host with a free NVIDIA GPU and a CUDA build of torch). `python scripts/get_models.py --small` skips them
(≈ 30 MB instead of ≈ 3 GB) — enough for tests and the demo.

## 2. Gemini (API, `GEMINI_API_KEY`)

| Task | Model (in `knowledge/`) |
|---|---|
| quick look at 3 frames of every collected video | `settings.yaml` → `gemini.lite_model` |
| full video meaning for the videos that may become donors | `settings.yaml` → `gemini.full_model` |
| creative breakdowns, shot descriptions | `settings.yaml` (sections `director`, `researcher`) |
| scriptwriter and critic | `settings.yaml` → `brain.ideas.model` |
| frame prep (hair, eyes, clean frame) | `tools/gemini_prep.yaml` → `provider.model` (Gemini image) |

The `*-latest` aliases follow Google's current models. Prices for the spending estimate are in
`settings.yaml` → `gemini.prices`.

## 3. Generators on RunningHub (API, your workflows)

| Step | Reference workflow | Card |
|---|---|---|
| character frame: Krea 2 img2img + **your character LoRA** + Z-Image refine | `knowledge/workflows/krea_swap_runninghub_api.json` | `knowledge/tools/krea_swap.yaml` |
| motion transfer: Wan 2.2 Animate | `knowledge/workflows/wan_animator_soft_sage_api.json` | `knowledge/tools/wan_soft.yaml` |

These run on RunningHub's GPUs, so you need no GPU. How to set them up — [runninghub.md](runninghub.md).

## The character LoRA

The frame generator needs a LoRA of **your** character for Krea 2 (the machine does not train it). Train it on
RunningHub, fal or locally with any Krea/Flux LoRA trainer on 20–40 consistent images of the character, upload the
`.safetensors` to RunningHub and select it in the LoRA loader of your frame workflow. Put its trigger word into your
workflow (the trigger node) and into `Characters/<Name>/card.md` → `production.trigger_word` and `lora`. Only use
images you have the rights to; the character must be synthetic and adult.

## Why a fixed pool

Each generator card describes exactly one workflow: which node gets which input, the price, the limits, what a donor
video must have (`needs`, checked by the Researcher), and known weaknesses. The recipes, the Researcher's filters and
the instructions are tuned to these two generators. Another model means a new card (and, for another provider, a new
adapter in `producer/adapters/`) — see [runninghub.md](runninghub.md#another-model-or-provider).
