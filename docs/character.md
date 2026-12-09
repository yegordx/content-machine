# Your character

Everything about a character lives in one folder: `Characters/<Name>/card.md`. The YAML at the top of the file is the
single source of truth; `make init` writes it into the database (a changed card becomes a new version).

The repository ships with **Mila** (`Characters/Mila/card.md`) — a fictional demo character. Read her card first:
every field has a comment.

## Make your own

1. Copy the folder: `Characters/Mila/` → `Characters/Ava/` (any name).
2. In `card.md` set `id: ava`, `name: Ava` and rewrite the card (below — what each part is for).
3. In `.env` set `CHARACTER_ID=ava`.
4. Set your LoRA and trigger word in your RunningHub frame workflow ([runninghub.md](runninghub.md)) and in the card
   (`production.trigger_word`, `lora`).
5. `make init`, then 👍 the canon card in Telegram, then add the account:
   `docker compose run --rm cli python -m studio account ava tiktok <handle>`.
6. Only for the story experiment: rewrite the brain's instructions for your character and channels —
   `knowledge/instructions/` (the scriptwriter reads them before every script; the repeat path does not).

## The minimum for the repeat path

The main path needs only these parts of the card: `look` (the pick compares it with the person in each library video),
`production.*` (frame prep, the Krea traits and eyes, identity) and `lora`. You write the caption yourself in the post
package. Everything else — `persona`, `world`, `categories`, `story`, `canon` — is used by the story experiment; you
can leave Mila's text there until you try it.

## What each part does

| Part | Used by | Write |
|---|---|---|
| `look` (gender, age, hair, build, `skin_monk`, eyes) | **repeat**: the Researcher and the pick — does a library video fit this look | the real look of your character; `skin_monk` — the Monk skin tone scale 1–10 |
| `look.description` | **repeat**: prompts | one sentence, adult, concrete |
| `persona.summary`, `traits`, `voice`, `caption_examples` | story: the scriptwriter — ideas and caption voice | who she is, how she writes captions (with examples) |
| `persona.series` | story: the brain rotates them for "life" ideas | 3–6 recurring rubrics, "name: what happens" |
| `persona.boundaries` | story: the scriptwriter and the critic | what the character never does |
| `world.wardrobe`, `world.places`, `world.makeup` | story: the scriptwriter takes the outfit and the place name from here | concrete items (colour, fabric, cut) — the same in every video |
| `categories` | story: which kinds of videos suit her (0–1) | names from `knowledge/taxonomy.yaml`; missing ones count 0.1 |
| `story`, `canon` | story: continuity — facts the story never breaks | the canon goes to the database after your 👍 |
| `production.frame_prep` | **repeat**: Gemini frame prep — the donor's hair and eyes become hers | hair, eyes, skin in plain words |
| `production.krea_traits`, `krea_eyes` | **repeat**: sent into the Krea workflow with every frame | the face and body in plain words |
| `production.identity_en`, `style` | **repeat**: checks and prompts | one line each |
| `lora` | **repeat**: the record of the LoRA in the database | the file name and trigger word you use on RunningHub |
| `reference_images` | likeness checks (optional) | a clean face reference next to the card |

## Rules

- **Synthetic and clearly adult.** Write the age (21+) and keep the look adult. The Researcher and the repeat pick
  drop videos of minors, and you see every frame before a video is made.
- **No nudity, no sexual content** — a repeat keeps the donor's clothes, so the pick takes only outfits the channel's
  dress code allows (`knowledge/channels/*.yaml` → `dress_code`, levels in `knowledge/taxonomy.yaml`); in the story
  experiment `persona.boundaries` and the critic do the same.
- **Never pass the character off as a real person.** Every post carries the AI label; mention it in the bio too.

## Dress code

Each channel has a dress code — `casual`, `fitted` or `bold` (`knowledge/taxonomy.yaml` defines what each allows).
The first posts of a new account use a softer code (`knowledge/settings.yaml` → `brain.first_posts`). A donor whose
outfit is bolder than allowed gets an everyday outfit from the character's wardrobe.

## One character per machine

The machine runs for one character (`CHARACTER_ID`). The database is built for several characters and accounts, but
the brain, the plan and the cards currently serve one.
