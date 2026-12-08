# studio — the character into the database

`Characters/<Name>/card.md` is the source of truth; `python -m core init` (or `python -m studio import <id>`) writes
it into the database as a new version when it changes, together with the LoRA record. The canon (facts the story
never breaks) is written only after your 👍 on the canon card.

```
python -m studio import <id>                         card, version, LoRA; a canon card to Telegram
python -m studio canon <id>                          after 👍 — write the canon
python -m studio account <id> tiktok <handle>        the account the plan posts for
python -m studio quota <id> tiktok <n>               videos per day
```

How to write a card — [docs/character.md](../docs/character.md).
