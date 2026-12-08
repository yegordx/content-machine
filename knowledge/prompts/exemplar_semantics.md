<!-- Full exemplar breakdown on the video — Gemini flash, for videos fit for at least one recipe. The answer follows
the schema in researcher/semantics.py (FULL). Fields: {categories}, {actions}, {caption}. -->
---
Watch this short vertical video with its sound and describe it for a content library. Be factual; do not guess what
is not visible or audible.

Post caption (may be empty): {caption}

Rules:
- Everything from the frame rules applies: people, age_group (child under 13, teen — looks under 18 or school setting, young_adult 18–25),
  school_context, explicit (nudity or sexual content only), outfit_level (regular, tight, cleavage, swimwear,
  lingerie), ai_generated, text_on_screen, text_covers_face_or_hands, categories from: {categories}.
- beauty_filter: how strongly a beauty or face filter is applied to the person. none — natural skin texture is
  visible (pores, small marks, natural shine), even with makeup or good light; light — some smoothing, but the face
  keeps real texture and natural proportions; strong — obvious filter: airbrushed skin with no texture, doll-like glow,
  enlarged eyes, slimmed or reshaped face, AR effect. Makeup, lash extensions and lighting are not a filter.
- what_happens: 1–2 sentences. meaning: why it works — the hook. text_verbatim: the overlay text word for word.
- pov: true if the overlay text sets up a POV situation.
- action_type: one of {actions}. energy: low, medium, high. looks_at_camera: true if the person mostly looks into
  the lens.
- audio.kind: speech (the person talks), lipsync (lips move to someone else's audio), singing (the person sings),
  music (music without lip movement), none. audio.language: the language of the words that are spoken, sung or
  lip-synced, as a lowercase English name ("english", "spanish", "korean"); "none" if there are no words.
- turns_away: true if the person turns their back or profile to the camera for a noticeable moment.
- mouth_clear: true if the person's mouth is clearly visible most of the time — face turned toward the camera
  (not half-profile), mouth lit (not in shadow), not covered, and the face close enough to read lip movement.
- object_in_hands: true if the person holds or plays with an object (phone in front of the face, cup, prop).
- hands_blur: low, medium, high — how much the hands are motion-blurred in fast moments.
- risks: short notes about anything that could break platform rules or likeness, or an empty list.
