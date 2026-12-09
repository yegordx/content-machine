# How the brain runs an idea (story experiment)

> The main path is now a repeat of one whole video (`brain/repeat.py`, `knowledge/recipes/video_by_example.yaml`) with
> no idea card. This file describes the story experiment, switched on by `director.remake.ideas`.

Generation by the other instructions is mechanics. The brain's job is to decide **what** to make and **from what**:
find a mechanic that worked, adapt it to the character, pick one donor video and write the script. Money is spent only
after the owner's 👍 on the idea.

```
sources ──► idea + script ──► critic ──► idea card to the owner ──► 👍 ──► story job ──► finished video ──► 👍 ──► package
```

## 1. Sources of ideas

| Source | What it gives | Where in the database |
|---|---|---|
| Breakout videos of competitors (a spike ≥ 3 author medians) | the mechanic: hook, contrast, transition, joke; shots by seconds | `exemplars.semantics.creative` |
| The owner's links (`/ref` — a profile or a video) | what caught the owner; the author's best recent videos | `exemplars.tech.owner_ref` |
| The library | real human motion for the animator; the meaning of every video and shot | `exemplars`, `shots` |
| Trends | a sound or a format that is growing now | `trends`, `trend_members` |
| The character card | series, places, wardrobe, voice, boundaries | `Characters/<Name>/card.md` |
| Formats | story templates with shot counts and editing | `knowledge/formats/*.yaml`, `formats` |

## 2. The idea

An idea is not a retelling of someone else's video but **the original's mechanic in the character's life**:

- **The hook** of the first second: a text or a first movement that makes a stranger stop.
- **The mechanic:** a before/after contrast, a reveal, expectation vs reality, a beat transition, a small confession, a POV.
- **The character's life:** the series from the card, the character's places and things.
- **The channel:** which platform and its dress code.

Never: copy someone's text or caption word for word, a second person in the frame, anything against the card's
boundaries.

## 3. The idea card

The owner decides by the card whether to spend money. It has: the title and the mechanic in one line; the original
(link, author, how many times above their usual views); the donor video and its frame; the shots in order with the
on-screen text; the cost estimate; the caption and hashtags.

👍 — to work. 👎 with a reason — the brain learns from reasons. A text reply — an edit of the idea.

## 4. The donor

One library video for the whole story (no mixes): `brain/donors.py` picks the candidates by hard filters and by
closeness to the concept, and the scriptwriter chooses one (`video/story.md`). The thresholds live in code and settings,
not here.

## 5. Launch

After 👍 the idea becomes a story job: every shot is a child job of its recipe (frame, then video), the montage is a
step of the assembly. The finished video comes to the owner at the gate before posting. Spend caps per provider —
`producer.spend_caps` in settings.
