"""Alembic 迁移在真 PostgreSQL 16 上可升可降，且表结构与模型约定一致。"""

from __future__ import annotations

import os
import uuid

import psycopg
import pytest
from alembic import command
from alembic.config import Config

from tests.conftest import ROOT


def _admin_dsn(admin_dsn: str, database: str) -> str:
    head, _, _ = admin_dsn.rpartition("/")
    return f"{head}/{database}"


@pytest.fixture()
def migration_dsn(pg_server):
    database = f"media3096_mig_{uuid.uuid4().hex[:8]}"
    with psycopg.connect(pg_server.admin_dsn, autocommit=True) as conn:
        conn.execute(f'CREATE DATABASE "{database}"')
    dsn = _admin_dsn(pg_server.admin_dsn, database)
    try:
        yield dsn
    finally:
        with psycopg.connect(pg_server.admin_dsn, autocommit=True) as conn:
            conn.execute(
                "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = %s AND pid <> pg_backend_pid()",
                (database,),
            )
            conn.execute(f'DROP DATABASE IF EXISTS "{database}"')


def _alembic_config(dsn: str) -> Config:
    config = Config(str(ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(ROOT / "alembic"))
    config.set_main_option("sqlalchemy.url", dsn)
    return config


def test_upgrade_head_creates_site_media_schema(migration_dsn):
    previous = os.environ.get("DATABASE_URL")
    os.environ["DATABASE_URL"] = migration_dsn
    try:
        command.upgrade(_alembic_config(migration_dsn), "head")
    finally:
        if previous is None:
            os.environ.pop("DATABASE_URL", None)
        else:
            os.environ["DATABASE_URL"] = previous

    with psycopg.connect(migration_dsn) as conn:
        tables = {
            row[0]
            for row in conn.execute(
                "SELECT tablename FROM pg_tables WHERE schemaname = 'public'"
            ).fetchall()
        }
        assert {"site_media", "site_media_variant", "site_media_usage"} <= tables
        assert "alembic_version" in tables

        columns = {
            row[0]
            for row in conn.execute(
                "SELECT column_name FROM information_schema.columns WHERE table_name = 'site_media'"
            ).fetchall()
        }
        required = {
            "id",
            "org_id",
            "site_id",
            "file_name",
            "mime_type",
            "size_bytes",
            "width",
            "height",
            "alt_text",
            "checksum_sha256",
            "original_key",
            "usage_count",
            "cleanup_pending",
            "created_at",
            "created_by",
            "updated_at",
            "deleted_at",
        }
        assert required <= columns

        indexes = {
            row[0]: row[1]
            for row in conn.execute(
                "SELECT indexname, indexdef FROM pg_indexes WHERE tablename = 'site_media'"
            ).fetchall()
        }
        assert "uq_site_media_checksum_active" in indexes
        assert "UNIQUE" in indexes["uq_site_media_checksum_active"].upper()
        assert "deleted_at IS NULL" in indexes["uq_site_media_checksum_active"]

        # 迁移出来的表能真的写入
        conn.execute(
            """
            INSERT INTO site_media
                (id, org_id, site_id, file_name, mime_type, size_bytes, width, height,
                 alt_text, checksum_sha256, original_key, usage_count, cleanup_pending,
                 created_at, created_by, updated_at, updated_by)
            VALUES
                (%s, %s, %s, 'probe.jpg', 'image/jpeg', 1024, 800, 600,
                 '迁移自检', %s, 'media/probe/original.jpg', 0, false,
                 now(), 'migration-test', now(), 'migration-test')
            """,
            (uuid.uuid4(), uuid.uuid4(), uuid.uuid4(), "a" * 64),
        )
        conn.commit()
        assert conn.execute("SELECT count(*) FROM site_media").fetchone()[0] == 1


def test_downgrade_base_drops_everything(migration_dsn):
    previous = os.environ.get("DATABASE_URL")
    os.environ["DATABASE_URL"] = migration_dsn
    try:
        config = _alembic_config(migration_dsn)
        command.upgrade(config, "head")
        command.downgrade(config, "base")
    finally:
        if previous is None:
            os.environ.pop("DATABASE_URL", None)
        else:
            os.environ["DATABASE_URL"] = previous

    with psycopg.connect(migration_dsn) as conn:
        tables = {
            row[0]
            for row in conn.execute(
                "SELECT tablename FROM pg_tables WHERE schemaname = 'public'"
            ).fetchall()
        }
    assert "site_media" not in tables
    assert "site_media_variant" not in tables
    assert "site_media_usage" not in tables
