# A frame from a reference — someone's good frame with the character in it

Recipe base: `photo_by_example` (`krea_swap`), prep — `gemini_prep`.

**Idea.** Take a good post of another creator — a frame of a TikTok video — and make the same photo with the character
in it: the same pose, clothes, place, light, angle. Only the person changes. The original is never posted — a new,
repainted frame is.

## Steps

1. **Reference.** The best frame of the video (`best_frame`).
2. **Prep — Gemini** (`gemini_prep`, $0.039): the character's hair and eye colour, remove what covers the face; the
   script's outfit when asked. A filter refusal — go on without prep.
3. **Krea + LoRA** (`krea_swap`, ≈ $0.05, ≈ 3 min): the character's face and body.
4. **Check** — the frame gate (frames of production jobs pass by code checks; the finished video goes to the owner).

## A good reference

- One person, an adult, the face visible and taking 12.5–35 % of the frame height.
- A look compatible with the character: the same or an adjacent build, a similar hair length (matching computes
  `compatibility` from the card).
- A sharp source without a strong beauty filter, not AI-generated (the Researcher shelves those).
- No text over the face and hands.

## Careful

The background and the light stay from the source.
