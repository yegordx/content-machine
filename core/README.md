# core — shared ground

Every part of the machine is a separate process; they talk **only through the database** (Postgres + pgvector) and
the file storage (`storage/`). `core` holds what they share.

| File | What |
|---|---|
| `__main__.py` | `python -m core init / check / status / alive` — migrations + knowledge + character into the DB; validation and which .env keys are set; health |
| `settings.py` | secrets and addresses from `.env` (nothing else) |
| `knowledge.py` | loads and validates `knowledge/` (pydantic models for every file kind), keeps versions in `knowledge_docs` |
| `db.py`, `models/`, `migrations/` | SQLAlchemy models and Alembic migrations |
| `status.py`, `statuses.py` | every status change goes through a transition table and is logged in `status_log` |
| `queue.py` | queues are statuses: `FOR UPDATE SKIP LOCKED`, two processes never take the same row |
| `paid.py`, `costs.py` | a paid call writes the task id before waiting (a restart never pays twice); every cost is logged |
| `fuses.py`, `worktime.py`, `heartbeat.py` | spending spikes, stuck tasks, pauses; deadlines count only working time |
| `gemini.py` | Gemini calls: JSON by schema, images, price |
| `vectors.py`, `looks.py` | local SigLIP 2 / BGE-M3 vectors; how close a person in a video is to the character |
| `clock.py` | UTC in the DB, the owner's zone for the owner, the audience's zone for posting |
| `report.py` | the daily report and the 7-day funnel |
| `telegram/` | the panel: outbox/inbox tables, cards with 👍/👎 and reasons, commands (`python -m core.telegram`) |
