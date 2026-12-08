# Content Machine

A self-hosted machine that runs a short-video channel for a **synthetic AI character**. It finds videos that work on
TikTok and Instagram, turns one real video into a script for your character, asks you in Telegram, generates the
video only after your 👍, asks you again, and prepares a ready-to-post package.

You stay in control with two taps per video: **👍 on the idea** (before any money is spent) and **👍 on the finished
video** (before anything is posted).

> The repository ships with **Mila**, a fictional demo character. Replace her with your own — see
> [docs/character.md](docs/character.md).

## About this project

I built this machine to run the channel of my own synthetic character end to end: from finding what works to a
ready-to-post video, with a person approving only twice. It ran live on real TikTok / Instagram data and real
generation; this repository is a cleaned public copy of it.

- **~18,800 lines of Python** (4,600 of them tests), **7 long-running services** + a Telegram control panel, one
  Docker Compose file.
- **Postgres + pgvector**: the library of videos and shots with text and image vectors, Alembic migrations, a job
  queue with retries, fuses and spending caps.
- **AI**: Gemini for video understanding, scripts and a critic; **ComfyUI workflows** (Krea 2 + a character LoRA,
  Wan 2.2 Animate) run on RunningHub; local computer vision (YuNet, SFace, MediaPipe, SigLIP 2, BGE-M3) on CPU.
- **Engineering**: 240+ tests against a real Postgres with fake providers, CI with lint and a secret scan
  (gitleaks), all behavior in plain-language instructions and YAML instead of code.
- Honest about what is proven: see [Status — what is verified](#status--what-is-verified).

### Examples made by the machine

Videos of my own synthetic character (AI-generated, not a real person), each approved in Telegram. Click a preview
for the full video with sound.

| Motion copy of one real video | Story from one donor video, with captions |
|:---:|:---:|
| [![motion copy](docs/media/motion-full2.gif)](docs/media/motion-full2.mp4) | [![story](docs/media/story-204.gif)](docs/media/story-204.mp4) |
| frame: Krea 2 + character LoRA → video: Wan 2.2 Animate, 18 s, ≈ $0.5 | 2 shots, captions, donor sound under each shot, ≈ $0.32 |

## How it works

```mermaid
flowchart LR
    R[Researcher<br/>collect · filter · analyze] --> L[(Library<br/>videos · shots · breakdowns)]
    L --> B[Brain<br/>scriptwriter + critic]
    B -->|idea card:<br/>original · donor frame · script| T1{{Telegram 👍/👎}}
    T1 -->|👍| P[Producer<br/>frames → videos → montage]
    P -->|finished video| T2{{Telegram 👍/👎}}
    T2 -->|👍| D[Distributor<br/>post package · reminders]
    D --> A[Analytics<br/>views · followers · report]
```

1. **Researcher** collects videos (search phrases, hashtags, sounds, competitors, your links), throws away what does
   not fit (teens, several people, AI content, bad quality), analyzes the rest locally (faces, pose, cuts, camera
   motion) and with Gemini (what happens, outfit, setting), cuts good videos into **shots** and adds them to the
   library. Breakout videos of other authors get a **creative breakdown**: why it worked, its structure, its hook.
2. **Brain** takes a breakout video (or a moment from the character's life), picks **one real donor video** from the
   library, and writes a script on it: the donor's shots in order, the on-screen texts, outfit, makeup, caption.
   A **critic** checks the script against 8 yes/no questions (one return for a rewrite).
3. **Telegram card**: the original video, the donor frame and the script with the price estimate. You tap 👍, 👎 with
   a reason, or reply with text — the idea is rewritten.
4. **Producer** (after 👍): for every shot — a character frame from the donor frame (Gemini prep → Krea + your
   character LoRA on RunningHub), checked automatically; then a video (Wan Animate on RunningHub) that copies the
   donor's motion; then a montage cut like the donor's, with the texts burned in.
5. **Telegram**: the finished video. 👍 → **Distributor** builds a post package (video, caption, hashtags, sound link,
   checklist) in `storage/` and reminds you in the posting window; it finds the post in your feed by itself.
   👎 → a reason, the result is recorded.
6. **Analytics** measures views and followers on a schedule and sends a daily report with the funnel and the real
   price of an approved video (including waste).

## Quick start

You need: [Docker Desktop](https://www.docker.com/products/docker-desktop/), ~15 GB of disk, and the keys from
[docs/keys.md](docs/keys.md). No GPU is needed — the heavy generation runs on RunningHub.

**0. Look first, no keys needed** — the pipeline on fakes, it prints the Telegram messages you would get:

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

Ideas start arriving after the Researcher has filled the library (hours on the first day). `/status` in Telegram or
`make status` shows what is going on.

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
| ideas right now | `docker compose run --rm cli python -m brain ideas 3` |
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
| the order of steps of a video | `knowledge/recipes/*.yaml`, `producer/engine.py` → `STORY_STEPS` | |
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
| video meaning, breakdowns, scripts, critic | Gemini (models in `knowledge/settings.yaml`) | Gemini API |
| frame prep (hair, eyes, clean frame) | Gemini image | Gemini API |
| character frame | Krea 2 img2img + your character LoRA, Z-Image refine | your RunningHub workflow |
| motion transfer | Wan 2.2 Animate | your RunningHub workflow |
| face / pose / segmentation, vectors | YuNet, SFace, MediaPipe, SigLIP 2, BGE-M3 | locally, CPU ([docs/models.md](docs/models.md)) |

The RunningHub workflow ids are **not** in the repository — you need **your own** workflows on RunningHub (the
reference graphs are in `knowledge/workflows/`, with the LoRA and trigger word left as placeholders).
[docs/runninghub.md](docs/runninghub.md) explains how to upload them or adapt the machine to a workflow of your own.
Other providers (fal, Replicate, a local ComfyUI) need a new adapter in `producer/adapters/`.

## Costs

You pay the providers directly: ScrapeCreators credits (collection), Gemini (analysis and scripts — a few cents per
video), RunningHub (≈ $0.5–1 per 8–10 s video before retries; every idea card shows its estimate, and the daily
report shows the real price of an approved video including rejected attempts). Spending is capped per day
and per provider in `knowledge/settings.yaml` (`researcher.limits_usd_per_day`, `producer.spend_caps`); fuses pause a
part on a spending spike and alert you in Telegram.

## Status — what is verified

| Part | State |
|---|---|
| Researcher: collection, filters, local + Gemini analysis, library, shots, breakdowns | run live on real TikTok / Instagram data |
| Brain: ideas on one donor, critic, Telegram cards, edits by reply | run live |
| Producer: frames (Krea) and videos (Wan) on RunningHub, montage, gates | run live |
| Distributor: post packages | run live (packages built and checked by hand) |
| Distributor: finding the post in the feed; Analytics; the daily report on real numbers | code and tests ready, not yet run on real posts |
| Docker Compose setup | new in this public version (the original ran under a Windows supervisor) |

Everything is covered by the test suite (`make test`, 240+ tests on fake providers against a real Postgres).

## Ethics

- The character is **synthetic and clearly adult**. No nudity and no sexual content — prompts, filters and the critic
  enforce it.
- Someone else's video is **never reposted**: it gives the motion, the place and the idea; the person is always
  repainted into the character, the text is your own.
- Every post is **labeled as AI-generated** (the post checklist includes the platform's AI label).
- Never present the character as a real person.
- Respect the platforms' terms and the licenses of the models you use (each generator card in `knowledge/tools/`
  lists its license parts).

## Project layout

| Folder | What | README |
|---|---|---|
| `core/` | database, knowledge loader, settings, Telegram panel, fuses, costs, vectors | [core/README.md](core/README.md) |
| `researcher/` | collection, filters, analysis, library, shots, competitors | [researcher/README.md](researcher/README.md) |
| `brain/` | posting plan, ideas, scriptwriter, critic, dispatcher | [brain/README.md](brain/README.md) |
| `producer/` | job engine, RunningHub / Gemini adapters, local tools (frames, clips, montage) | [producer/README.md](producer/README.md) |
| `studio/` | the character card into the database, accounts | [studio/README.md](studio/README.md) |
| `distributor/` | post packages, reminders, post detection | [distributor/README.md](distributor/README.md) |
| `analytics/` | measurements and reports | [analytics/README.md](analytics/README.md) |
| `knowledge/` | instructions, prompts, generator cards, recipes, formats, settings | [knowledge/instructions/README.md](knowledge/instructions/README.md) |
| `Characters/` | character cards | [docs/character.md](docs/character.md) |
| `tests/` | the test suite | |

## License

[MIT](LICENSE). Third-party models and fonts keep their own licenses (see `knowledge/tools/*.yaml` and
`knowledge/fonts/`).
