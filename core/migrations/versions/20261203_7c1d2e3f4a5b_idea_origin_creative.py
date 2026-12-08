"""An idea from a competitor's creative breakdown: ideas.origin += creative.

Revision ID: 7c1d2e3f4a5b
Revises: 538b61e873e9
Create Date: 2026-12-03
"""

from alembic import op

revision = "7c1d2e3f4a5b"
down_revision = "538b61e873e9"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.drop_constraint(op.f("ck_ideas_origin"), "ideas", type_="check")
    op.create_check_constraint(op.f("ck_ideas_origin"), "ideas", "origin IN ('trend', 'story', 'owner', 'creative')")


def downgrade() -> None:
    op.drop_constraint(op.f("ck_ideas_origin"), "ideas", type_="check")
    op.create_check_constraint(op.f("ck_ideas_origin"), "ideas", "origin IN ('trend', 'story', 'owner')")
