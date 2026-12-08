# RunningHub — your workflows

[RunningHub](https://www.runninghub.ai) runs ComfyUI workflows on cloud GPUs. The machine uses two of them: one makes
the **character frame**, one transfers the **motion** of a donor clip onto that frame. The workflow ids are not in
this repository — the machine runs **your** workflows, and you write their ids into `.env`.

There are two ways:

- **A. Use the reference graphs** from `knowledge/workflows/` (fastest — only the LoRA and trigger word to set).
- **B. Use your own workflow** — then tell the card which node gets which input.

## How the machine talks to a workflow

The RunningHub API cannot change a graph: it only **sets field values of existing nodes** and returns the output
files. So each generator card in `knowledge/tools/` has a `fields` list — "put this input into this field of this
node":

```yaml
provider:
  kind: runninghub
  workflow_id_env: RUNNINGHUB_KREA_WORKFLOW_ID     # the .env line with YOUR workflow id
  reference: knowledge/workflows/krea_swap_runninghub_api.json
  output_prefix: z-image-realism                   # the result file is picked by this name prefix
fields:
- {node: '365', field: image, from: input.frame}     # LoadImage ← the prepared donor frame
- {node: '358', field: seed, from: input.seed}       # sampler seed
- {node: '103', field: strength_model, from: param.lora_strength}
```

`from:` can be:

| Source | Meaning |
|---|---|
| `input.<name>` | a value of the job: `input.frame`, `input.video` (files are uploaded first), `input.seed`, `input.traits` (from the character card), `input.extra_prompt` (outfit, makeup, light from the script) |
| `param.<name>` | a value from the card's `params` (denoise, LoRA strength, system prompt …) |
| `calc.<name>` | computed by the adapter, e.g. `calc.height` from the clip proportions |
| `value: …` | a constant |

The result is the output file whose name starts with `output_prefix` (the `filename_prefix` of your Save node).

## A. The reference graphs

1. On RunningHub, open the ComfyUI editor and **load** `knowledge/workflows/krea_swap_runninghub_api.json`
   (API format).
2. In the **LoRA loader (node 103)** select your character LoRA instead of `YOUR_CHARACTER_LORA.safetensors`
   (upload it to your RunningHub models first).
3. In the **trigger node (370)** replace `YOUR_TRIGGER_WORD` with the LoRA's trigger word.
4. Run it once by hand with any portrait photo to check it works, then **save it as a workflow**. The workflow id is
   in its URL / workflow details — write it into `.env` → `RUNNINGHUB_KREA_WORKFLOW_ID`.
5. Load `knowledge/workflows/wan_animator_soft_sage_api.json`, run it once with any short vertical video and an image,
   save it and write its id into `RUNNINGHUB_WAN_WORKFLOW_ID`.
6. `docker compose restart producer`.

Node ids stay the same when you load a graph, so the cards work as they are.

## B. Your own workflow

Any ComfyUI workflow that does the same job works if you map its nodes:

1. Build and test your workflow on RunningHub. It must have: a **LoadImage** node for the frame (and a
   **LoadVideo** node for the motion workflow), a **seed** you can set, and **one Save node** with a distinct
   `filename_prefix`.
2. Export it in **API format** (ComfyUI → Workflow → Export (API)) and save it as
   `knowledge/workflows/<your_name>.json` — the file documents the graph; the machine only checks that it exists.
3. Copy the card (`knowledge/tools/krea_swap.yaml` or `wan_soft.yaml`) or edit it:
   - `provider.reference` → your JSON file;
   - `provider.workflow_id_env` → the `.env` line with your workflow id (you may add a new line to `.env` and to
     `core/settings.py`, or reuse the existing two);
   - `provider.output_prefix` → the `filename_prefix` of your Save node;
   - `fields` → for every input, the node id and the field name from your API JSON (`"365": {"inputs": {"image": …}}`
     → `{node: '365', field: image, from: input.frame}`); delete the lines your graph does not have;
   - `params` → the values your fields read (`param.denoise` needs `params.denoise`);
   - `price`, `time`, `limits`, `needs` → what your workflow costs and needs (the Researcher filters donors by `needs`).
4. If you made a new card (a new `id`), point the recipes to it: `knowledge/recipes/shot_frame.yaml` /
   `shot_video.yaml` (`tool:`), and set the old card's `state: retired`.
5. `make check` — it validates the card (required fields, the workflow file, references between cards and recipes).
   Then `make init` and `docker compose restart`, and run one idea to see the first frames.

Tips:

- Put your character LoRA and trigger word **inside your workflow**; the machine does not send them.
- If your workflow has an LLM node that writes the prompt from the frame, map its system prompt from the card
  (`param.system_prompt`, as in `krea_swap.yaml`) so you can tune it in one place.
- `min_balance_usd` makes tasks wait when the wallet is low; `instance: plus` asks RunningHub for a 48 GB GPU.

## Another model or provider

- **Another RunningHub model** (a newer video model, another face-swap) → route B: a new card, then the recipe.
  Update `knowledge/instructions/generators/*.md` so the brain knows its strengths and weaknesses.
- **Another provider** (fal, Replicate, a local ComfyUI) → a new adapter in `producer/adapters/` with
  `submit_task(card, inputs) → task_id` and `poll_task(card, task_id, out_dir) → Result | None` (see
  `producer/adapters/runninghub.py` and `base.py`), registered in `ADAPTERS` in `producer/generators.py`, a new
  `provider.kind` in `core/knowledge.py`, and a card.
