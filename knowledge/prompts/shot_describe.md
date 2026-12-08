<!-- Shot description — Gemini flash-lite on 3 frames of one shot. The answer follows the schema in
researcher/shots.py. The scriptwriter picks the donor video of a story by these descriptions: hairstyle, clothes, the
light source and how the phone is held are what a one-donor story relies on; risk signs (covered face, screen
recording, other faces) are an enum. Re-describe old shots with python -m researcher redescribe. Fields: {actions}. -->
---
These are 3 frames (start, middle, end) of one continuous shot, 1.5–6 seconds long, from a short vertical video.
Describe the shot so that a scriptwriter can find it as a movement to repeat. Be factual; do not guess.

Rules:
- action: one short sentence in English — who does what, how the body moves (e.g. "girl stretches her arms up by a
  bright window"). No names, no opinions.
- action_type: one of {actions}.
- place, light, framing, energy: the closest value.
- looks_at_camera: true if the person mostly looks into the lens.
- object_in_hands: true if the person holds or plays with an object (phone, cup, brush, bag).
- turns_away: true if the person shows the back or profile for a noticeable moment.
- people: how many people are visible; gender and age_group of the main person (teen — looks under 18 or school
  setting, young_adult 18–25).
- outfit_level: regular, tight, cleavage, swimwear or lingerie.
- text_on_screen: none, small (a short caption away from the face) or large (big text over the frame).
- risks: a list of what applies — minor (anyone who may be under 18), nudity, sexual (sexual posing or acts),
  brand_or_logo (a big readable brand or logo), other — or an empty list.
- hairstyle: a few words, as seen (e.g. "worn down, wavy", "messy bun", "high ponytail").
- outfit: the visible clothes as concrete items with colour and fabric (e.g. "white ribbed tank top, light-wash
  jeans"); "" if not visible.
- light_source: the one main light and where it comes from (e.g. "window on the left", "ring light in front",
  "warm ceiling lamp", "sun from behind").
- phone: how the video is filmed — selfie_in_hand, mirror_selfie, propped_or_tripod, filmed_by_someone or unclear.
- face_covered: no, partly (hands, hair, a cup or the phone cover part of the face for a moment) or mostly (the face is
  hidden in most of the shot).
- screen_recording: true if this is a recording of a phone or computer screen (an app, a template, a chat), not a
  camera shot.
- faces_besides_her: true if any other face is visible — another person, a face on a poster, a TV or a phone screen.
  Her own reflection in a mirror does not count.
