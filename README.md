# Content Machine

A self-hosted machine that runs a short-video channel for a **synthetic AI character**. It finds videos that work on
TikTok and Instagram, picks the ones your character can repeat, makes a character frame, asks you in Telegram,
transfers the whole video onto your character only after your 👍, asks you again, and prepares a ready-to-post
package.

You stay in control with two taps per video: **👍 on the frame** (before the video money is spent, ≈ $0.05 so far)
and **👍 on the finished video** (before anything is posted).

> The repository ships with **Mila**, a fictional demo character. Replace her with your own — see
> [docs/character.md](docs/character.md).

## About this project

I built this machine to run the channel of my own synthetic character end to end: from finding what works to a
ready-to-post video, with a person approving only twice. It ran live on real TikTok / Instagram data and real
generation; this repository is a cleaned public copy of it.

- **~19,000 lines of Python** (4,800 of them tests), **7 long-running services** + a Telegram control panel, one
  Docker Compose file.
- **Postgres + pgvector**: the library of videos and shots with text and image vectors, Alembic migrations, a job
  queue with retries, fuses and spending caps.
- **AI**: Gemini for video understanding and frame prep; **ComfyUI workflows** (Krea 2 + a character LoRA, Wan 2.2
  Animate) run on RunningHub; local computer vision (YuNet, SFace, MediaPipe, SigLIP 2, BGE-M3) on CPU.
- **Engineering**: 249 tests against a real Postgres with fake providers, CI with lint and a secret scan
  (gitleaks), all behavior in plain-language instructions and YAML instead of code.
- Honest about what is proven: see [Status — what is verified](#status--what-is-verified) and
  [What we tried](#what-we-tried).

### Examples made by the machine

Videos of my own synthetic character (AI-generated, not a real person), each approved in Telegram. Each one is a
repeat of one real TikTok video: the person is repainted into the character, the motion and the sound stay. Click a
preview for the full video with sound.

| | | | |
|:---:|:---:|:---:|:---:|
| [![repeat](docs/media/motion-full2.gif)](docs/media/motion-full2.mp4) | [![repeat](docs/media/repeat-242.gif)](docs/media/repeat-242.mp4) | [![repeat](docs/media/repeat-246.gif)](docs/media/repeat-246.mp4) | [![repeat](docs/media/repeat-251.gif)](docs/media/repeat-251.mp4) |
| 18 s, ≈ $0.52 | 15 s, ≈ $0.39 | 15 s, ≈ $0.47 | 14 s, ≈ $0.38 |

## How it works

```mermaid
flowchart LR
    R[Researcher<br/>collect · filter · analyze] --> L[(Library<br/>videos · breakdowns)]
    L --> B[Brain<br/>pick a video for the character]
    B --> F[Producer<br/>best 15 s → character frame]
    F -->|frame card:<br/>source · its frame · character frame| T1{{Telegram 👍/👎}}
    T1 -->|👍| V[Producer<br/>Wan on the whole segment → checks → 1080×1920]
    V -->|finished video| T2{{Telegram 👍/👎}}
    T2 -->|👍| D[Distributor<br/>post package · reminders]
    D --> A[Analytics<br/>views · followers · report]
```

1. **Researcher** collects videos (search phrases, hashtags, sounds, competitors, your links), throws away what does
   not fit (teens, several people, AI content, bad quality) and analyzes the rest: locally (faces, pose, cuts, camera
   motion) and with Gemini (who is in it, hair, build, outfit, what happens, on-screen text, speech language). It
   marks which videos the recipe can make: one person, the face visible, 6–20 s, no cuts, a still camera, upright.
2. **Brain** picks the video your character can repeat best ([brain/repeat.py](brain/repeat.py)): the person is
   close to the character (gender and skin tone must match; hair length, hair tone and build lower the score), the
   speech is in the channel language or there are no words (the donor sound stays in the video), no on-screen text,
   no mirror, upright, with sound, never used before. It fills the day's posting slots — no idea card.
3. **Producer** takes the best 15 s of the video, its best frame with a face, and makes a **character frame**:
   Gemini adjusts hair and eyes (≈ $0.04), then Krea 2 + your character LoRA on RunningHub (≈ $0.01–0.02).
4. **Telegram, card 1 — the frame**: the source, its frame and the character frame. 👍 → transfer it; 👎 with a frame
   reason → a new frame (up to twice); 👎 with a source reason → the next video.
5. **Producer** runs **Wan 2.2 Animate** on the whole segment in one go (≈ $0.35–0.45): one frame and one run — no
   seams, the timing matches the original, the donor sound stays on the lips. Code checks fail a bad result before
   you see it: shorter or stretched than the source, sideways, sound lost, too little face. Then the final
   1080×1920 file.
6. **Telegram, card 2 — the finished video** next to the source. 👍 → **Distributor** builds a post package (video,
   caption, hashtags, sound link, checklist) in `storage/` and reminds you in the posting window; it finds the post in
   your feed by itself. 👎 → a reason, the slot takes the next video.
7. **Analytics** measures views and followers on a schedule and sends a daily report with the funnel and the real
   price of an approved video (including waste).

## Quick start

You need: [Docker Desktop](https://www.docker.com/products/docker-desktop/), ~15 GB of disk, and the keys from
[docs/keys.md](docs/keys.md). No GPU is needed — the heavy generation runs on RunningHub.

**0. Look first, no keys needed** — the whole repeat path on fake generators (library video → frame card → video
card → final 1080×1920 file); it prints the Telegram cards you would get:

```bash
git clone <this repo> content-machine && cd content-machine
cp .env.example .env            # the database lines are enough for the demo
docker compose build
make demo                       # or: docker compose run --rm cli python -m pytest -q -s tests/test_demo.py
```

**1. Keys.** Fill `.env` — every line is explained in [docs/keys.md](docs/keys.md).

**2. Your generators on RunningHub.** Upload the two reference workflows (or use your own), put your character LoRA
in, and write the two workflow ids into `.env` — [docs/runninghub.md](docs/runninghub.md).

**3. Your character.** Copy `Characters/Mila/` to `Characters/<YourName>/`, rewrite `card.md`, set `CHARACTER_ID` —
[docs/character.md](docs/character.md). (You can start with Mila to see the machine run.)

**4. Init and start:**

```bash
make init                       # models (~3 GB), database, knowledge, the character, radar phrases
make up                         # checks knowledge/ and shows which .env keys are set, then starts the machine
```

Just looking around? `make init small=1` downloads ~30 MB of models instead of ~3 GB (the two vector models are
skipped); run the full `make init` before the Researcher analyzes real videos.

**5. Telegram.** Write `/start` to your bot — you become the owner (or set `TELEGRAM_OWNER_CHAT_ID`). The first card
is the character's canon: 👍. Then add the account the machine plans posts for:

```bash
docker compose run --rm cli python -m studio account mila tiktok your_tiktok_handle
```

Frame cards start arriving after the Researcher has filled the library (hours on the first day). `/status` in
Telegram or `make status` shows what is going on.

### Without `make` (Windows PowerShell or any shell)

Every `make` target is one or two `docker compose` lines:

| make | docker compose |
|---|---|
| `make build` | `docker compose build` |
| `make init` | `docker compose run --rm cli sh scripts/init.sh` |
| `make init small=1` | `docker compose run --rm cli sh scripts/init.sh --small` |
| `make check` | `docker compose run --rm cli python -m core check` |
| `make up` | `docker compose run --rm cli python -m core check` then `docker compose up -d` |
| `make demo` | `docker compose run --rm cli python -m pytest -q -s tests/test_demo.py` |
| `make test` | `docker compose run --rm cli python -m pytest -q` |
| `make status` | `docker compose run --rm cli python -m core status` |
| `make ps` / `make logs s=producer` | `docker compose ps` / `docker compose logs -f --tail 100 producer` |
| `make down` | `docker compose down` |

If port `5433` is taken on your computer, set another `POSTGRES_PORT` in `.env` (and in the two database URLs there).

## Everyday commands

| What | Command |
|---|---|
| health of every part | `make ps` |
| logs (all / one part) | `make logs` / `make logs s=producer` |
| heartbeats, queues, today's spending | `make status` or `/status` in Telegram |
| validate `knowledge/` after an edit | `make check` |
| pause / resume a part | `/pause producer`, `/resume producer` in Telegram |
| retry a failed job | `docker compose run --rm cli python -m producer retry <job_id>` |
| a repeat right now (a frame card follows) | `docker compose run --rm cli python -m brain repeat 1` |
| tests | `make test` |
| stop | `make down` (data stays in the `pgdata` volume) |

Telegram commands: `/status`, `/pause <part>`, `/resume <part>`, `/posted <link>`, `/find <query>`,
`/source <handle or link>`, `/ref <links>`, `/drop <handle>`, or just send a TikTok/Instagram link — it is analyzed
out of turn. `/help` lists them.

## Where things live

| You want to change… | Edit | Notes |
|---|---|---|
| the character: look, persona, voice, wardrobe, places, boundaries | `Characters/<Name>/card.md` | [docs/character.md](docs/character.md) |
| what the brain knows about channels, generators, how a video is made | `knowledge/instructions/` | plain-language instructions the scriptwriter reads ([map](knowledge/instructions/README.md)) |
| posting per social network: windows, quota, dress code, AI label | `knowledge/channels/<channel>.yaml` + `knowledge/instructions/channels/<channel>.md` | the YAML has the numbers, the .md the rules in words |
| posting slots and the daily plan | `knowledge/settings.yaml` → `brain`, `knowledge/channels/*.yaml` → windows | windows are in the audience's time zone |
| prompts of every Gemini call | `knowledge/prompts/*.md` | scriptwriter `remake_script.md`, critic `script_critic.md`, video meaning `exemplar_semantics.md`, frame prep `frame_prep.md` … |
| generators: which workflow, which node gets what, price, limits | `knowledge/tools/*.yaml` | [docs/runninghub.md](docs/runninghub.md) |
| the order of steps of a video | `knowledge/recipes/video_by_example.yaml` | the main path; stories (experiment) — `producer/engine.py` → `STORY_STEPS` |
| which videos are taken for a repeat | `brain/repeat.py`, `knowledge/settings.yaml` → `brain.repeat` | |
| video formats the brain may use | `knowledge/formats/*.yaml` | |
| categories, outfit levels, dress codes | `knowledge/taxonomy.yaml` | |
| 👎 reasons on the buttons | `knowledge/reasons.yaml` | |
| every number: limits, budgets, thresholds, schedules | `knowledge/settings.yaml` | each key is used by the code (a test checks it) |
| search phrases for the radar, starting competitors | `researcher/seed.yaml` | |
| secrets and ids | `.env` | [docs/keys.md](docs/keys.md) |

After editing `knowledge/` run `make check`, then `make init` (writes the new versions to the database) and
`docker compose restart`.

## Important: a fixed model pool

The machine currently works with **one fixed set of models**, all called through **RunningHub** and the **Gemini
API**:

| Step | Model | Where |
|---|---|---|
| video meaning and breakdowns (scripts and critic — the story experiment) | Gemini (models in `knowledge/settings.yaml`) | Gemini API |
| frame prep (hair, eyes, clean frame) | Gemini image | Gemini API |
| character frame | Krea 2 img2img + your character LoRA, Z-Image refine | your RunningHub workflow |
| motion transfer | Wan 2.2 Animate | your RunningHub workflow |
| face / pose / segmentation, vectors | YuNet, SFace, MediaPipe, SigLIP 2, BGE-M3 | locally, CPU ([docs/models.md](docs/models.md)) |

The RunningHub workflow ids are **not** in the repository — you need **your own** workflows on RunningHub (the
reference graphs are in `knowledge/workflows/`, with the LoRA and trigger word left as placeholders).
[docs/runninghub.md](docs/runninghub.md) explains how to upload them or adapt the machine to a workflow of your own.
Other providers (fal, Replicate, a local ComfyUI) need a new adapter in `producer/adapters/`.

## Costs

You pay the providers directly: ScrapeCreators credits (collection), Gemini (analysis and frame prep — a few cents
per video), RunningHub (a character frame ≈ $0.01–0.02 — with the Gemini prep ≈ $0.05, a 15 s Wan video ≈ $0.35–0.45). The frame card comes before the
video money, so a frame you reject costs cents. In a live run of 10 videos, 3 were approved for posting, so an
approved video cost ≈ $1.2 including the rejected ones; the daily report shows this real price. Spending is capped
per day and per provider in `knowledge/settings.yaml` (`researcher.limits_usd_per_day`, `producer.spend_caps`); fuses
pause a part on a spending spike and alert you in Telegram.

## Status — what is verified

| Part | State |
|---|---|
| Researcher: collection, filters, local + Gemini analysis, library, shots, breakdowns | run live on real TikTok / Instagram data |
| Repeat path: frame (Krea) and whole-video Wan on RunningHub, checks, both cards | run live: 10 videos, 3 approved for posting (the examples above) |
| Brain: picking the video for the character, slots | run live; the "no idea card" mode is new in this version |
| Distributor: post packages | run live (packages built and checked by hand) |
| Distributor: finding the post in the feed; Analytics; the daily report on real numbers | code and tests ready, not yet run on real posts |
| Docker Compose setup | new in this public version (the original ran under a Windows supervisor) |

Everything is covered by the test suite (`make test`, 249 tests on fake providers against a real Postgres).

## What we tried

The machine went through several ways of making a video; the code of the ones that lost stays, switched off, so you
can try them yourself.

| Approach | Result |
|---|---|
| **Repeat of one whole video** (the main path) | the best so far. In a live run of 10 library videos: 3 approved for posting, 1 almost. The main defect is the hair (4 of 10 looked plastic or unnatural in motion — the analysis does not record hair texture yet); a slow-motion source and a moving camera also fail |
| **Story from one donor video**: a scriptwriter writes a short story on the donor's shots, a critic checks it, every shot gets its own frame and Wan run, a montage cuts it like the donor and burns in captions (`director.remake.ideas`) | technically works, but the result is weaker: a new frame and a new Wan run per shot give visible seams, the motion windows cut gestures in half, and the character looks the same in every "scene" of the script. One story of ~10 was approved ([this one](docs/media/story-204.mp4)) |
| **Plain repeat cut into shots** (the same shots, no script) | rejected: short jerky fragments with no point |
| **Mixing shots of several donors** | dropped early: different rooms and light in one video read as AI |
| **Another motion model** (MAGI-2 via a gateway) on the same frames | Wan 2.2 Animate was better on every video |

## Ethics

- The character is **synthetic and clearly adult**. No nudity and no sexual content.
- **What a repeat takes from the original video**: the motion, the room, the outfit and the sound. The person is
  always repainted into your character; nothing is reposted as is. Repeat what you have the right to repeat and
  follow the platform's terms on reused content.
- **The sound is on the safe side by default**: a repeat keeps the donor sound, so only videos with music, a
  lip-synced (trending) sound or no words are taken — never a person's own speech or singing
  (`knowledge/settings.yaml` → `brain.repeat.audio`; widen it only if you have the right to reuse the voice).
- **What actually guards the content** in the repeat path:
  - the Researcher drops videos with minors, a school setting or explicit content before analysis and switches off a
    source that keeps bringing teens;
  - the repeat pick (`brain/repeat.py` → `donor_ok`) takes only adults (`age_group`), nothing explicit, no school
    setting and an outfit the channel's dress code allows (`knowledge/channels/*.yaml` → `dress_code`), because the
    donor's clothes stay;
  - **your 👍 on the frame and on the finished video** — nothing is generated beyond a frame and nothing is posted
    without you.
  The scriptwriter's critic works only in the story experiment, which is switched off.
- Every post is **labeled as AI-generated** (the post checklist includes the platform's AI label).
- Never present the character as a real person.
- Respect the platforms' terms and the licenses of the models you use (each generator card in `knowledge/tools/`
  lists its license parts).

## Project layout

| Folder | What | README |
|---|---|---|
| `core/` | database, knowledge loader, settings, Telegram panel, fuses, costs, vectors | [core/README.md](core/README.md) |
| `researcher/` | collection, filters, analysis, library, shots, competitors | [researcher/README.md](researcher/README.md) |
| `brain/` | posting plan, the repeat pick, dispatcher; scriptwriter and critic (story experiment) | [brain/README.md](brain/README.md) |
| `producer/` | job engine, RunningHub / Gemini adapters, local tools (trim, frames, checks, final render, montage) | [producer/README.md](producer/README.md) |
| `studio/` | the character card into the database, accounts | [studio/README.md](studio/README.md) |
| `distributor/` | post packages, reminders, post detection | [distributor/README.md](distributor/README.md) |
| `analytics/` | measurements and reports | [analytics/README.md](analytics/README.md) |
| `knowledge/` | instructions, prompts, generator cards, recipes, formats, settings | [knowledge/instructions/README.md](knowledge/instructions/README.md) |
| `Characters/` | character cards | [docs/character.md](docs/character.md) |
| `tests/` | the test suite | |

## License

[MIT](LICENSE). Third-party models and fonts keep their own licenses (see `knowledge/tools/*.yaml` and
`knowledge/fonts/`).
