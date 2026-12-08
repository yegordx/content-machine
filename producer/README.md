# producer — the job engine

`python -m producer run`. A job is a recipe: steps run one by one, a step is a **generator** (paid, on a provider), a
**tool** (local code, free), a **gate** (a check or your 👍), a **fanout** (one child job per shot) or a **join**.

A story (`engine.STORY_STEPS`): for every donor shot a child job `shot_frame` (best frame → Gemini prep → Krea frame)
→ the frames gate (automatic checks) → per shot `shot_video` (clip → Wan) → montage cut like the donor, texts burned
in → **the result gate: your 👍/👎**.

| Path | What |
|---|---|
| `engine.py` | steps, retries ("retry later" vs "broken"), redo of named shots, dropping a failed shot, cancel on a step boundary, `retry`/`cancel` commands |
| `generators.py` | a generator is a card in `knowledge/tools/`; the adapter is chosen by `provider.kind` |
| `adapters/runninghub.py` | upload → create task (field values of your workflow) → poll → download; balance check |
| `adapters/gemini_api.py` | Gemini image as a generator (frame prep) |
| `adapters/base.py` | the card's `fields` → the run values (`input.*`, `param.*`, `calc.*`) |
| `tools/` | best frame, video checks, the clip for Wan, the montage (ffmpeg) |
| `inputs.py`, `prompter.py` | the character snapshot for a job; the Krea prompt addition (pose, light, outfit, makeup) |

Spending: every paid step goes through `core/paid.py`; caps in `knowledge/settings.yaml` → `producer.spend_caps`.
How to connect your workflows — [docs/runninghub.md](../docs/runninghub.md).
