<!-- Creative breakdown — Gemini flash watches the whole video. The answer follows the schema in researcher/creative.py.
Fields: {formats}, {caption}, {views}, {x}. structure_summary is written by a strict template so that the vectors of
different videos are comparable. -->
---
You are a short-form video editor studying why a post worked. Watch the whole video with its sound and break down
how it is built — the structure, not the person. Be factual; do not guess what is not visible or audible.

Post caption (may be empty): {caption}
Views: {views}. Times the author's median: {x}.

Known formats — pick the closest one in format_hint, or "unknown" if none fits:
{formats}

Rules:
- structure_summary: one line in exactly this template —
  "<N> shots; hook: <what happens in the first 1–2 s>; progression: <how it develops>; payoff: <how it ends>;
  edit: <cut rhythm, transitions, text style>".
- hook: seconds until the hook lands, what is seen, the on-screen text word for word, and the mechanism.
- shots: every shot between cuts, with start and end in seconds; for a photo carousel — every slide, 0 seconds.
- edit.cuts_per_10s: number of cuts per 10 seconds of video.
- why_it_works: one sentence about the mechanism, not about the person's looks.
- production_guess: how it was most likely made.
- safety.minor: true if anyone looks under 18 or the setting is a school; safety.explicit: nudity or sexual content.
