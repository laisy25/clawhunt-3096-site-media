"""site_media / site_media_variant / site_media_usage 建表。

Revision ID: 0001_site_media
Revises:
Create Date: 2026-12-05
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0001_site_media"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "site_media",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True),
        sa.Column("org_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("site_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("file_name", sa.String(255), nullable=False),
        sa.Column("mime_type", sa.String(64), nullable=False),
        sa.Column("size_bytes", sa.BigInteger(), nullable=False),
        sa.Column("width", sa.Integer(), nullable=False),
        sa.Column("height", sa.Integer(), nullable=False),
        sa.Column("alt_text", sa.Text(), nullable=False),
        sa.Column("checksum_sha256", sa.String(64), nullable=False),
        sa.Column("original_key", sa.String(512), nullable=False),
        sa.Column("usage_count", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("cleanup_pending", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_by", sa.String(64), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_by", sa.String(64), nullable=False),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("ix_site_media_site_created", "site_media", ["site_id", "created_at"])
    op.create_index("ix_site_media_file_name", "site_media", ["file_name"])
    op.create_index("ix_site_media_mime", "site_media", ["mime_type"])
    op.create_index(
        "uq_site_media_checksum_active",
        "site_media",
        ["org_id", "site_id", "checksum_sha256"],
        unique=True,
        postgresql_where=sa.text("deleted_at IS NULL"),
    )

    op.create_table(
        "site_media_variant",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True),
        sa.Column("org_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("site_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column(
            "media_id",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("site_media.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("width", sa.Integer(), nullable=False),
        sa.Column("height", sa.Integer(), nullable=False),
        sa.Column("format", sa.String(16), nullable=False),
        sa.Column("size_bytes", sa.BigInteger(), nullable=False),
        sa.Column("storage_key", sa.String(512), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_by", sa.String(64), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint("media_id", "width", name="uq_site_media_variant_width"),
    )

    op.create_table(
        "site_media_usage",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True),
        sa.Column("org_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("site_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column(
            "media_id",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("site_media.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("page_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("page_slug", sa.String(255), nullable=False),
        sa.Column("page_title", sa.String(255), nullable=False),
        sa.Column("block_key", sa.String(64), nullable=False),
        sa.Column("first_seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_by", sa.String(64), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_by", sa.String(64), nullable=False),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("ix_site_media_usage_media", "site_media_usage", ["media_id"])
    op.create_index(
        "uq_site_media_usage_active",
        "site_media_usage",
        ["media_id", "page_id", "block_key"],
        unique=True,
        postgresql_where=sa.text("deleted_at IS NULL"),
    )


def downgrade() -> None:
    op.drop_index("uq_site_media_usage_active", table_name="site_media_usage")
    op.drop_index("ix_site_media_usage_media", table_name="site_media_usage")
    op.drop_table("site_media_usage")
    op.drop_table("site_media_variant")
    op.drop_index("uq_site_media_checksum_active", table_name="site_media")
    op.drop_index("ix_site_media_mime", table_name="site_media")
    op.drop_index("ix_site_media_file_name", table_name="site_media")
    op.drop_index("ix_site_media_site_created", table_name="site_media")
    op.drop_table("site_media")
