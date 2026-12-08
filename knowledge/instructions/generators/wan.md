# Wan 2.2 Animate — the animator: motion from a video onto our frame

Card: `knowledge/tools/wan_soft.yaml` · capability `video_by_example` · RunningHub (your workflow id in
`RUNNINGHUB_WAN_WORKFLOW_ID`, a 48 GB "plus" instance).

**What it does.** Animates a still frame: it takes the pose skeleton and the face motion from the donor clip and moves
the person of the frame by them. **The scene, clothes and light come from the frame, not from the clip** — only the
reference, the pose and the face are wired into the graph (node 270), not the clip's background or mask.

| | |
|---|---|
| Input | the character frame (the Krea result) + the donor clip with the motion |
| Output | a 720×1280 video, no sound (the montage scales it to 1080×1920) |
| Price | ≈ $0.026 per second |
| Time | ≈ 80 s of work per second of video; blocks of ≈ 5 s |
| Length | up to 20 s per pass; in stories a shot is ≤ 5 s — one block, no seams and no light drift |

## Donor clip requirements

One person, the face visible, no cuts, vertical, at least 720×1280, an almost still camera (jerk ≤ 0.14), nothing in
the hands, no strong motion blur on the hands, a hairstyle close to the character's.

## The main rule

**The pose in the frame must match the donor's pose at the start of the clip.** Wan puts the person of the frame into
the donor's poses: if the frame shows them sitting and the donor stands, the body warps. That is why the frame for the
animator is made from a frame of the same donor (`photo/by_reference.md`).

## Weak spots

- Hair breaks when the donor's hairstyle is very different.
- Blurred hands of the donor give blurred hands.
- A shaky handheld camera does not transfer — such clips are filtered out by the Researcher.
