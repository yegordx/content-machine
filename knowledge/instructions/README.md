# Instructions for the brain

The third store of the machine is knowledge. This folder holds instructions in words: what the machine can make, with
which tools and where it goes. **The main path (a repeat of one whole video) does not read them** — it runs on the
recipe `knowledge/recipes/video_by_example.yaml`, the generator cards and `brain/repeat.py`; these files are for the
story experiment and for you. The brain reads them when it writes ideas and scripts (the scriptwriter gets the files
listed in `DIGEST` in `brain/script.py`). Exact numbers and generator settings live in the cards
`knowledge/tools/*.yaml` and `knowledge/recipes/*.yaml` — the instructions point to them and never contradict them.

**Edit these files for your own character and channels.** They are written for a neutral demo character; replace the
examples with your character's world, your channels and what you learned about your generators.

The three stores:

| Store | Where | What is there |
|---|---|---|
| Characters | `Characters/<Name>/` | the card `card.md` (look, persona, world, production settings) |
| Database | Postgres (+ files in `storage/`) | the library of videos and shots, competitor breakdowns, vectors, ideas, jobs, results, owner decisions |
| Knowledge | `knowledge/` | these instructions + generator cards, recipes, formats, prompts, settings |

## Map

| Folder | About |
|---|---|
| `channels/` | per social network: what, how much and when to post |
| `generators/` | each generator on its own — the bricks everything else is built from |
| `photo/` | how a character frame is made from a reference frame |
| `video/` | how a video is made: the animator (motion from a real video) and a story from one donor |
| `brain/` | how the brain runs an idea: sources, the idea card, the script, the launch |

## What the machine makes

| Kind | How |
|---|---|
| Character frame | a donor frame → Gemini prep → Krea + the character LoRA (RunningHub) |
| Video by motion | the character frame + the donor clip → Wan Animate (RunningHub) |
| Story from one donor | script → every donor shot becomes a frame and a clip → montage with text |

## General rules

- The character is synthetic and always clearly adult (21+). No nudity and no sexual content anywhere.
- Someone else's video or photo is never posted as is. A repeat (the main path) keeps its motion, room, outfit and
  sound — by default only music, a lip-synced sound or none, never a person's own voice (`brain.repeat.audio`); the
  person is always repainted into the character. A story (the experiment) takes the idea, the motion and the place.
- Every post is labeled as AI-generated.
- Money on video is spent only after the owner's 👍 on the frame (a repeat) or on the idea (a story).
