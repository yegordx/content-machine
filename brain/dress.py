"""Dress code of a post: how bold the outfit may be.

Each channel has a dress code (`knowledge/channels/<channel>.yaml`, field `dress_code`); the order of codes and the
outfit level each one allows live in `knowledge/taxonomy.yaml`. While an account has fewer than
`brain.first_posts.count` posted videos, the softer `brain.first_posts.dress_code` applies — the audience is only
meeting the character. Used by the scriptwriter (one prompt line) and by the outfit check of a script."""

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from core.knowledge import knowledge
from core.models import Account, Publication


def level(s: Session, acc: Account | None) -> str:
    k = knowledge()
    order = k.taxonomy.dress_code_order
    if acc is None:
        return order[0]
    base = k.channels[acc.channel].dress_code
    first = k.settings.brain.get("first_posts") or {}
    soft = first.get("dress_code")
    if not soft or order.index(soft) >= order.index(base):
        return base
    posted = s.scalar(
        select(func.count())
        .select_from(Publication)
        .where(Publication.account_id == acc.id, Publication.status == "posted")
    )
    return soft if (posted or 0) < int(first.get("count", 0)) else base


def main_account(s: Session, character_id: str) -> Account | None:
    """The character's TikTok account (the active one first)."""
    return s.scalar(
        select(Account)
        .where(Account.character_id == character_id, Account.platform == "tiktok")
        .order_by(Account.status != "active", Account.id)
    )


def rule(s: Session, character_id: str) -> str:
    """One line for the scriptwriter: what the character may wear at the current dress code."""
    rules = knowledge().taxonomy.dress_code_rules
    lvl = level(s, main_account(s, character_id))
    return rules.get(lvl) or f"Dress code `{lvl}`."
