"""Character import: card and version, LoRA, canon only after 👍, an account with the channel windows."""

import copy

from sqlalchemy import select
from sqlalchemy.orm import Session

from core.models import Account, CharacterVersion, Decision, Lora, StoryFact, TelegramOutbox
from studio import migrate


def seed() -> dict:
    data = copy.deepcopy(migrate.load_seed("mila"))
    data["id"] = "mila_test"
    return data


def test_import_is_idempotent_and_versions_changes(s: Session) -> None:
    sd = seed()
    ch = migrate.import_character(s, sd)
    assert ch.status == "active" and ch.version == 1 and ch.card["look"]["skin_monk"] == 2
    lora = s.get(Lora, ch.active_lora_id)
    assert lora.file == "YOUR_CHARACTER_LORA.safetensors" and lora.status == "ready"

    migrate.import_character(s, sd)
    assert len(s.scalars(select(CharacterVersion).where(CharacterVersion.character_id == ch.id)).all()) == 1
    assert len(s.scalars(select(Lora).where(Lora.character_id == ch.id)).all()) == 1

    sd["card"]["persona"]["energy"] = "loud"
    ch = migrate.import_character(s, sd)
    assert ch.version == 2
    assert [v.version for v in s.scalars(select(CharacterVersion).where(CharacterVersion.character_id == ch.id))] == [
        1,
        2,
    ]


def test_canon_written_only_after_approval(s: Session) -> None:
    sd = seed()
    ch = migrate.import_character(s, sd)
    card = migrate.send_canon_card(s, ch, sd["canon"])
    assert card.subject_type == "character" and "canon" in card.text and len(card.text) < 4096
    assert migrate.apply_canon(s, ch, sd["canon"]) == 0

    s.add(
        Decision(
            subject_type="character", subject_id=ch.id, gate="canon", verdict="reject", reasons=["other"], text="x"
        )
    )
    s.flush()
    assert migrate.apply_canon(s, ch, sd["canon"]) == 0

    s.add(Decision(subject_type="character", subject_id=ch.id, gate="canon", verdict="approve"))
    s.flush()
    assert migrate.apply_canon(s, ch, sd["canon"]) == len(sd["canon"])
    assert migrate.apply_canon(s, ch, sd["canon"]) == 0
    assert len(s.scalars(select(StoryFact).where(StoryFact.character_id == ch.id)).all()) == len(sd["canon"])


def test_account_takes_channel_windows(s: Session) -> None:
    ch = migrate.import_character(s, seed())
    acc = migrate.add_account(s, ch, "tiktok", "@mila_test_handle", "warming")
    assert acc.handle == "mila_test_handle" and acc.status == "warming"
    assert acc.timezone == "America/New_York"
    assert acc.posting_windows == [{"start": "07:00", "end": "09:00"}, {"start": "12:00", "end": "15:00"}]
    assert migrate.add_account(s, ch, "tiktok", "mila_test_handle").id == acc.id
    assert s.scalars(select(Account).where(Account.character_id == ch.id)).one()


def test_quota_per_channel(s: Session) -> None:
    from brain import plan

    ch = migrate.import_character(s, seed())
    acc = migrate.add_account(s, ch, "tiktok", "mila_test_quota")
    acc.quota_per_day = 1
    assert [a.id for a in migrate.set_quota(s, ch, "tiktok", 2)] == [acc.id]
    assert plan.quota(acc) == 2
    assert migrate.set_quota(s, ch, "instagram", 3) == []


def test_canon_card_has_text_reason(s: Session) -> None:
    ch = migrate.import_character(s, seed())
    card = migrate.send_canon_card(s, ch, [])
    row = s.get(TelegramOutbox, card.id)
    assert [b["text"] for b in row.buttons[0]] == ["👍", "👎"]
