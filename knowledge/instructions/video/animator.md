# Video by the animator — a real person's motion on our frame

Generator: `wan_soft` (Wan 2.2 Animate). Recipes: `video_by_example` (a single video), `shot_video` (a story shot).

**Idea.** The motion and the facial expression come from a real person in the library (the donor clip); who, where and
in what — from our frame. **The scene comes from the frame**, so the frame is made from a frame of the same donor:
the person is replaced by the character, the scene and the motion come from one video and match by themselves.

## Steps (a single video)

1. `best_frame` → `gemini_prep` → `krea_swap` — the first frame with the character.
2. `wan_soft`: frame + clip → video; `video_checks`.
3. The finished video goes to the owner's gate.

Price ≈ $0.026 per second + ≈ $0.05 per frame (Gemini prep + Krea): a 15 s video ≈ $0.40–0.50.

## When to choose it

- Precise live body language is needed: lip sync, a slow dance, poses, an outfit check, a POV with a reaction.
- The library has a donor with this motion (picked by `brain/donors.py`: hard filters, then closeness).

## When not to

- The poses of the frame and the donor do not match — the body warps.
- A shaky handheld camera, objects in the hands, blurred hands in the donor.
