"""Studio — a character from Characters/<Name>/card.md into the database.

python -m studio import mila                     — card, version, LoRA into the database; a canon card to the owner
python -m studio canon mila                      — after the owner's 👍 write the canon into story_facts
python -m studio account mila tiktok <handle> [active|warming]  — the character's account
python -m studio quota mila tiktok <n>           — videos per day for the character's accounts on a channel
"""

import sys

from core.db import session
from studio import migrate


def main(argv: list[str]) -> None:
    if len(argv) < 2:
        print(__doc__)
        return
    cmd, slug = argv[0], argv[1]
    seed = migrate.load_seed(slug)
    with session() as s:
        if cmd == "import":
            ch = migrate.import_character(s, seed)
            card = migrate.send_canon_card(s, ch, seed.get("canon", []))
            print(f"{ch.name}: in the database, card v{ch.version}, LoRA {ch.active_lora_id}")
            print(f"canon card queued in the panel ({card.id})")
        elif cmd == "canon":
            ch = migrate.import_character(s, seed)
            n = migrate.apply_canon(s, ch, seed.get("canon", []))
            print(f"{ch.name}: new canon facts {n}" if n else "no 👍 on the canon yet — nothing written")
        elif cmd == "account" and len(argv) >= 4:
            ch = migrate.import_character(s, seed)
            acc = migrate.add_account(s, ch, argv[2], argv[3], argv[4] if len(argv) > 4 else "active")
            print(f"account {acc.platform} @{acc.handle}: {acc.status}, windows {acc.posting_windows} ({acc.timezone})")
        elif cmd == "quota" and len(argv) >= 4:
            ch = migrate.import_character(s, seed)
            for acc in migrate.set_quota(s, ch, argv[2], int(argv[3])):
                print(f"account {acc.platform} @{acc.handle}: videos per day {acc.quota_per_day}")
        else:
            print(__doc__)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main(sys.argv[1:])
