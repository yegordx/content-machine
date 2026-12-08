# Krea 2 + LoRA — the character's face and body on a ready frame

Card: `knowledge/tools/krea_swap.yaml` · capability `photo_by_example` · RunningHub (your workflow id in
`RUNNINGHUB_KREA_WORKFLOW_ID`).

**What it does.** Takes any photo with one person and paints the character in their place: face, hair, skin, body — by
the character LoRA (set in your RunningHub workflow) and the traits from the card (`production.krea_traits`). The pose,
clothes, place, light and angle stay from the input photo. This is the main likeness tool: the character's face in
every video is held by this frame.

| | |
|---|---|
| Input | a photo (a donor frame after Gemini prep) + the character traits |
| Output | a PNG of the same size and framing |
| Time | ≈ 2–3 min per frame |
| Settings | Krea 2 Turbo img2img, LoRA 1.0, denoise 0.58 → Z-Image Turbo denoise 0.15 |
| Likeness levers | only the LoRA strength and the denoise — do not add extra passes |

## Good when

- A medium shot: the face takes 12.5–35 % of the frame height.
- Daylight or even light, a sharp source, one person, the face visible.

## Weak spots

- Pupils get lost in dark scenes; name a light iris colour right in the traits.
- The light and the background repeat the source; the system prompt of the built-in LLM tells it to keep the light
  exactly as in the photo.
- An extreme close-up (half a face) gives a mosaic — such shots are filtered out (a face above 35 % of the height).
- Very dark hair on a light source may drift to ash — that is why Gemini prepares the hair before Krea.

## License

Krea 2 — check the Krea 2 Community License for commercial use.
