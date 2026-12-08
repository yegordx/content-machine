# A story from one donor

Job `story_one_donor` (`producer/engine.py: story_job`): the shots of one donor video → a donor frame → prep → Krea →
Wan → montage of motion windows → the video gate.

**Idea.** The mechanic of someone's breakout video, played by the character in its world: one donor gives all the
shots — one place, one light, one shoot; so the story never falls apart into "four worlds in 10 seconds".

## How the donor is chosen

1. Candidates — `brain/donors.py`: hard filters on shot fields (one person, an adult woman, the shot fits Wan and has
   no cut inside, the look is close, the video was not used for 30 days), then closeness of the description (BGE-M3).
   The scriptwriter sees `director.remake.donor_candidates` candidates and chooses one.
2. The script by fields: per video — outfit, world, light, makeup; per shot — the on-screen text.
3. The critic — 8 yes/no questions; a "no" — one retry for the scriptwriter, a second "no" — the idea is dropped.

## How it is built

- Every donor shot — a donor frame → frame prep (motion blur is kept) → Krea with the character LoRA (the script's
  makeup as an extra line) → Wan on RunningHub with the motion of this shot.
- Montage: the shots in order, each as long as the script says, 1080×1920, 30 fps, the text burned in; no sound.
- The owner adds the sound by the package: the donor's sound by link, from the start second of the first shot
  (`sound.txt`).

## What makes a story interesting

The original's mechanic, not a retelling: a hook in the first second, a contrast or a reveal between shots, an ending
clear without sound. Something dull ("they sit and smile") is not made — the critic answers "no" to the first-second
question.
