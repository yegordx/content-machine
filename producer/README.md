# producer — the job engine

`python -m producer run`. A job is a recipe: steps run one by one, a step is a **generator** (paid, on a provider), a
**tool** (local code, free), a **gate** (a check or your 👍), a **fanout** (one child job per shot) or a **join**.

A repeat (`knowledge/recipes/video_by_example.yaml`, the main path): trim the best 15 s → best frame → Gemini prep →
Krea frame → **the frame gate: your 👍/👎** → Wan on the whole segment → video checks (length, stretch, sideways,
sound, face) → final 1080×1920 → **the result gate: your 👍/👎**.

A story (experiment, `engine.STORY_STEPS`): for every donor shot a child job `shot_frame` → the frames gate
(automatic checks) → per shot `shot_video` (clip → Wan) → montage cut like the donor, texts burned in → the result
gate.

| Path | What |
|---|---|
| `engine.py` | steps, retries ("retry later" vs "broken"), redo of named shots, dropping a failed shot, cancel on a step boundary, `retry`/`cancel` commands |
| `generators.py` | a generator is a card in `knowledge/tools/`; the adapter is chosen by `provider.kind` |
| `adapters/runninghub.py` | upload → create task (field values of your workflow) → poll → download; balance check |
| `adapters/gemini_api.py` | Gemini image as a generator (frame prep) |
| `adapters/base.py` | the card's `fields` → the run values (`input.*`, `param.*`, `calc.*`) |
| `tools/` | trim, best frame, video checks, the final 1080×1920, the clip for Wan, the montage (ffmpeg) |
| `inputs.py`, `prompter.py` | the character snapshot for a job; the Krea prompt addition (pose, light, outfit, makeup) |

Spending: every paid step goes through `core/paid.py`; caps in `knowledge/settings.yaml` → `producer.spend_caps`.
How to connect your workflows — [docs/runninghub.md](../docs/runninghub.md).
