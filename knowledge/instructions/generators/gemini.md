# Gemini (Nano Banana Flash) — frame prep

Model `gemini-2.5-flash-image`, the shared key, $0.039 per image, ≈ 20–40 s. Card: `knowledge/tools/gemini_prep.yaml`
(`frame_edit`), prompt: `knowledge/prompts/frame_prep.md`.

**What it does.** Edits the donor frame before Krea: hair and eye colour like the character's
(`production.frame_prep` in the card), removes glasses, caps, a phone in front of the face, hair over the eyes; dresses
the character in the script's outfit when asked. Light, skin, pose, background, framing and motion blur stay.

- A filter refusal (e.g. swimwear) — the frame goes to Krea without prep (`on_refusal: skip`).
- It does not noticeably change skin tone: such donors are filtered out by look compatibility.

## Gemini as the brain (not a generator)

Gemini text models analyze videos (meaning, shots, competitor creatives), write scripts and check them. Prices and
models are in `knowledge/settings.yaml` (`gemini`, `brain`).
