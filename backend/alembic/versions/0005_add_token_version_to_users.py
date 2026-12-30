"""add token_version to users

Tokens are stateless, so changing a password used to leave every token issued
before it working until it expired: whoever stole a session kept it. Each
token now carries the version it was issued under, and a password change
moves the account to the next one. Tokens minted before this migration have
no version and count as 0, the value every existing row gets, so deploying
signs nobody out.

Revision ID: 0005
Revises: 0004
"""

import sqlalchemy as sa
from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "users",
        sa.Column("token_version", sa.Integer(), nullable=False, server_default="0"),
    )


def downgrade() -> None:
    op.drop_column("users", "token_version")
