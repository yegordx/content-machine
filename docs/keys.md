# Keys and ids — what goes where

All secrets live in **one file, `.env`**, in the project root. Copy `.env.example` to `.env` and fill it in. `.env` is
in `.gitignore` and `.dockerignore` — it never leaves your computer. Nothing else in the repository holds a secret.

| Line in `.env` | Needed for | Where to get it | Without it |
|---|---|---|---|
| `POSTGRES_USER`, `POSTGRES_PASSWORD`, `POSTGRES_DB` | the local database | make them up (any password) | nothing works |
| `POSTGRES_PORT` | the database port on your computer | any free port, `5433` by default | — |
| `DATABASE_URL`, `TEST_DATABASE_URL` | python on the host (tests, scripts) | the same user/password/db and `POSTGRES_PORT` | only host runs fail; docker sets its own |
| `TELEGRAM_BOT_TOKEN` | your control panel | Telegram → [@BotFather](https://t.me/BotFather) → `/newbot` → the token | no cards, no 👍 — the machine cannot ask you |
| `TELEGRAM_OWNER_CHAT_ID` | optional | empty: the first person who sends `/start` to the bot becomes the owner | — |
| `GEMINI_API_KEY` | video meaning, breakdowns, scripts, critic, frame prep | [Google AI Studio](https://aistudio.google.com/apikey) → Create API key (enable billing for the image model and higher limits) | no analysis, no ideas |
| `GEMINI_API_KEY_RESEARCHER` | optional | a second key (another project) — video analysis gets its own quota | the Researcher uses the main key |
| `SCRAPECREATORS_API_KEY` | TikTok / Instagram search, feeds, video details | [ScrapeCreators](https://scrapecreators.com) → sign up → API key (pay per request credits) | no collection: only your own links |
| `RUNNINGHUB_API_KEY` | frame and video generation | [RunningHub](https://www.runninghub.ai) → your account → API key (top up the wallet) | no generation |
| `RUNNINGHUB_KREA_WORKFLOW_ID` | the character frame workflow | the id of **your** workflow — [runninghub.md](runninghub.md) | no frames |
| `RUNNINGHUB_WAN_WORKFLOW_ID` | the motion transfer workflow | the id of **your** workflow — [runninghub.md](runninghub.md) | no videos |
| `CHARACTER_ID` | which character the machine works for | the `id` in `Characters/<Name>/card.md` | `mila`, the demo |

`make check` (or `docker compose run --rm cli python -m core check`) shows which keys are set and what is off
without the missing ones — it never prints the values.

## Start small

You can bring the machine up in stages:

1. **Database only** → `make demo`, `make test`.
2. **+ Telegram + Gemini + ScrapeCreators** → the Researcher fills the library, the brain sends idea cards. No
   generation money is spent: an idea waits for your 👍, and without RunningHub the job fails with a clear message.
3. **+ RunningHub** → full videos.

## Spending limits

Money is capped in `knowledge/settings.yaml`, not in `.env`:

- `researcher.limits_usd_per_day` — ScrapeCreators and Gemini per day for the Researcher;
- `producer.spend_caps` — a hard cap per provider since a date (raise it or move `since` after a top-up);
- `safeguards` — fuses: a spending spike or a stuck task pauses the part and alerts you in Telegram;
- every generator card has `min_balance_usd`: with a lower RunningHub balance tasks wait instead of failing.

## If a key leaks

Revoke it at the provider and put a new one into `.env`, then `docker compose restart`. The repository has a
[gitleaks](https://github.com/gitleaks/gitleaks) pre-commit hook (`.pre-commit-config.yaml`) and a CI check against
committing secrets by accident.
