"""独立对照一键复跑：临时 PostgreSQL 16 + 迁移 + 真上传 + 三个 oracle 脚本 + 一条负例。

    python tools/run_oracle.py

做的事（每步都把原始输出打到 stdout，rc 非 0 立即失败）：

1. `initdb` 起一个临时 PostgreSQL 16 实例，`alembic upgrade head` 建表；
2. 用服务本身（MediaService + 真 HTTP 的 S3 替身）上传 `samples/plain_800x600.jpg`，
   得到一条原宽 800 的媒体记录；
3. 依次跑 `tools/seed_usage.py`、`tools/oracle_usage.py`、`tools/oracle_widths.py --self-test`、
   `tools/oracle_widths.py --db`；
4. 负例：把 `site_media.usage_count` 改成 7，`oracle_usage.py` 必须返回 rc=1，
   证明「对账一致」不是脚本恒绿；随后把计数改回正确值；
5. 收尾：`pg_ctl stop -m immediate`、删临时数据目录、停 S3 替身，打印清理结果。

注意：三个 oracle 脚本本身不 import `app/`；本驱动为了造数才调用服务，属于「对照脚本之外的
一次性夹具」，不影响对照结论（oracle 读的是数据库里的真实行）。
"""

from __future__ import annotations

import os
import platform
import re
import subprocess
import sys
from importlib import metadata
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.config import Settings  # noqa: E402
from app.db import build_session_factory, create_engine_from_url  # noqa: E402
from app.service import Actor, MediaService  # noqa: E402
from app.storage import S3Storage  # noqa: E402
from tests.fake_s3 import FakeS3  # noqa: E402
from tools.pg_local import DEFAULT_PG_BIN, PgServer  # noqa: E402


def package_version(name: str) -> str:
    try:
        return metadata.version(name)
    except Exception:  # pragma: no cover - 缺包时 pytest 也会失败
        return "missing"


def pg_banner() -> str:
    """按交付口径只写大版本（PostgreSQL 16），不写小版本号。"""
    exe = DEFAULT_PG_BIN / ("postgres.exe" if os.name == "nt" else "postgres")
    if not exe.exists():
        return f"未找到 {exe}"
    completed = subprocess.run(
        [str(exe), "--version"], capture_output=True, text=True, encoding="utf-8", errors="replace"
    )
    raw = (completed.stdout or completed.stderr).strip()
    match = re.search(r"PostgreSQL\)?\s+(\d+)", raw)
    return f"PostgreSQL {match.group(1)}" if match else raw


def run(args: list[str], env: dict[str, str], *, expect: int = 0) -> int:
    print(f"\n$ {' '.join(args)}", flush=True)
    completed = subprocess.run(args, cwd=ROOT, env=env)
    ok = completed.returncode == expect
    print(f"rc={completed.returncode}" + ("" if ok else f"（预期 {expect}）"), flush=True)
    return 0 if ok else 1


def main() -> int:
    print("S4-SITE-036 · 独立对照脚本实跑记录（三个 oracle 脚本都不 import app/）")
    print(f"环境：{platform.platform()} / Python {platform.python_version()}")
    print(f"数据库：{pg_banner()}")
    print(
        f"依赖：Pillow {package_version('pillow')} / psycopg {package_version('psycopg')} "
        f"/ SQLAlchemy {package_version('sqlalchemy')} / Alembic {package_version('alembic')}"
    )

    server = PgServer(database="media3096_oracle")
    fake: FakeS3 | None = None
    storage: S3Storage | None = None
    engine = None
    failures = 0
    try:
        server.start()
        env = dict(
            os.environ,
            DATABASE_URL=server.sqlalchemy_dsn,
            PYTHONUTF8="1",
            PYTHONIOENCODING="utf-8",
        )
        print(f"\n临时实例：PostgreSQL 16 @ 127.0.0.1:{server.port}（数据目录跑完即删）")

        failures += run([sys.executable, "-m", "alembic", "upgrade", "head"], env)

        fake = FakeS3().start()
        settings = Settings(
            database_url=server.sqlalchemy_dsn,
            s3_endpoint=fake.endpoint,
            s3_bucket=fake.bucket,
            s3_access_key_id=fake.access_key_id,
            s3_secret_access_key=fake.secret_access_key,
            s3_region=fake.region,
            media_public_base_url="https://www.member-space.test",
        )
        engine = create_engine_from_url(server.sqlalchemy_dsn)
        factory = build_session_factory(engine)
        storage = S3Storage(
            endpoint=settings.s3_endpoint,
            bucket=settings.s3_bucket,
            access_key_id=settings.s3_access_key_id,
            secret_access_key=settings.s3_secret_access_key,
            region=settings.s3_region,
            timeout=settings.storage_timeout_seconds,
        )
        service = MediaService(settings, storage)
        actor = Actor(
            org_id=settings.default_org_id,
            site_id=settings.default_site_id,
            actor="oracle.driver",
        )
        raw = (ROOT / "samples" / "plain_800x600.jpg").read_bytes()
        with factory() as session:
            media, deduplicated = service.upload(
                session,
                actor=actor,
                raw=raw,
                file_name="plain_800x600.jpg",
                declared_content_type="image/jpeg",
                alt_text="独立对照样图",
                crop=None,
            )
            media_id = str(media.id)
            widths = [variant.width for variant in media.variants]
            print(
                f"\n上传 samples/plain_800x600.jpg → 原宽={media.width} 派生宽度={widths} "
                f"deduplicated={deduplicated}"
            )

        oracle = [sys.executable, "tools/oracle_usage.py", "--media", media_id]
        failures += run(
            [
                sys.executable,
                "tools/seed_usage.py",
                "--media",
                media_id,
                "--pages",
                "samples/pages.json",
            ],
            env,
        )
        failures += run(oracle, env)
        failures += run([sys.executable, "tools/oracle_widths.py", "--self-test"], env)
        failures += run([sys.executable, "tools/oracle_widths.py", "--db"], env)

        print("\n负例：把 site_media.usage_count 改成 7，再跑一次 oracle_usage（预期 rc=1）", flush=True)
        import psycopg

        with psycopg.connect(server.dsn) as conn:
            conn.execute("UPDATE site_media SET usage_count = 7 WHERE id = %s::uuid", (media_id,))
            conn.commit()
        failures += run(oracle, env, expect=1)
        with psycopg.connect(server.dsn) as conn:
            conn.execute(
                "UPDATE site_media m SET usage_count = ("
                " SELECT count(*) FROM site_media_usage u"
                " WHERE u.media_id = m.id AND u.deleted_at IS NULL)"
                " WHERE m.id = %s::uuid",
                (media_id,),
            )
            conn.commit()
        failures += run(oracle, env)
    finally:
        if storage is not None:
            storage.close()
        if fake is not None:
            fake.stop()
        if engine is not None:
            engine.dispose()
        data_dir_exists = server.data_dir.exists()
        server.stop()
        print(f"\n清理：临时实例已 pg_ctl stop -m immediate；数据目录已删={not server.data_dir.exists()}；"
              f"清理前存在={data_dir_exists}")
        print(f"清理后 var 目录内容={sorted(p.name for p in (ROOT / 'var').glob('*')) if (ROOT / 'var').exists() else []}")

    if failures:
        print(f"\n失败 {failures} 项")
        return 1
    print("\n全部对照通过（含 1 条预期失败的负例）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
