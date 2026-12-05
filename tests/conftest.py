"""测试夹具：真 PostgreSQL 16 + 真 HTTP 的 S3 兼容端点替身，不用 SQLite / mock 冒充。"""

from __future__ import annotations

import io
import os
import re
import sys
from dataclasses import dataclass
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.api import create_app  # noqa: E402
from app.config import DEFAULT_ORG_ID, DEFAULT_SITE_ID, Settings  # noqa: E402
from app.db import bootstrap, build_session_factory, reset_schema  # noqa: E402
from app.service import Actor, MediaService  # noqa: E402
from app.storage import S3Storage  # noqa: E402
from tests.fake_s3 import FakeS3  # noqa: E402
from tools.pg_local import DEFAULT_PG_BIN, PgServer  # noqa: E402

GPS_IFD_TAG = 0x8825


def initdb_path() -> Path:
    return DEFAULT_PG_BIN / ("initdb.exe" if os.name == "nt" else "initdb")


# --------------------------------------------------------------------- 数据库
@dataclass(frozen=True)
class PgInfo:
    sqlalchemy_dsn: str
    admin_dsn: str
    version: str

    def server_version(self) -> str:
        return self.version


@pytest.fixture(scope="session")
def pg_server():
    external = os.environ.get("PG_TEST_DSN")
    if external:
        sqlalchemy_dsn = external
        if external.startswith("postgresql://"):
            sqlalchemy_dsn = external.replace("postgresql://", "postgresql+psycopg://", 1)
        admin_dsn = re.sub(r"/[^/]+$", "/postgres", external)
        yield PgInfo(sqlalchemy_dsn=sqlalchemy_dsn, admin_dsn=admin_dsn, version="external")
        return
    if not initdb_path().exists():
        pytest.skip(f"找不到 initdb：{DEFAULT_PG_BIN}（用 PG_BIN 指定 PostgreSQL bin）")
    server = PgServer()
    server.start()
    try:
        yield PgInfo(
            sqlalchemy_dsn=server.sqlalchemy_dsn,
            admin_dsn=server.admin_dsn,
            version=server.server_version(),
        )
    finally:
        server.stop()


@pytest.fixture(scope="session")
def pg_version(pg_server) -> str:
    return pg_server.server_version()


@pytest.fixture()
def engine(pg_server):
    engine = create_engine(pg_server.sqlalchemy_dsn, future=True)
    reset_schema(engine)
    bootstrap(engine)
    try:
        yield engine
    finally:
        engine.dispose()


@pytest.fixture()
def session_factory(engine) -> sessionmaker[Session]:
    return build_session_factory(engine)


@pytest.fixture()
def session(session_factory) -> Session:
    session = session_factory()
    try:
        yield session
    finally:
        session.rollback()
        session.close()


# --------------------------------------------------------------------- 对象存储
@pytest.fixture(scope="session")
def fake_s3():
    server = FakeS3().start()
    try:
        yield server
    finally:
        server.stop()


@pytest.fixture()
def clean_objects(fake_s3):
    fake_s3.reset()
    return fake_s3


@pytest.fixture()
def settings(fake_s3) -> Settings:
    return Settings(
        database_url="postgresql+psycopg://postgres@127.0.0.1/postgres",
        s3_endpoint=fake_s3.endpoint,
        s3_bucket=fake_s3.bucket,
        s3_access_key_id=fake_s3.access_key_id,
        s3_secret_access_key=fake_s3.secret_access_key,
        s3_region=fake_s3.region,
        media_public_base_url="https://www.member-space.test",
        storage_timeout_seconds=5.0,
    )


@pytest.fixture()
def storage(settings) -> S3Storage:
    client = S3Storage(
        endpoint=settings.s3_endpoint,
        bucket=settings.s3_bucket,
        access_key_id=settings.s3_access_key_id,
        secret_access_key=settings.s3_secret_access_key,
        region=settings.s3_region,
        timeout=settings.storage_timeout_seconds,
    )
    try:
        yield client
    finally:
        client.close()


@pytest.fixture()
def service(settings, storage) -> MediaService:
    return MediaService(settings, storage)


@pytest.fixture()
def client(settings, session_factory, storage, clean_objects) -> TestClient:
    app = create_app(settings, session_factory, storage)
    return TestClient(app)


@pytest.fixture()
def actor() -> Actor:
    return Actor(org_id=DEFAULT_ORG_ID, site_id=DEFAULT_SITE_ID, actor="qa.tester")


@pytest.fixture()
def headers() -> dict[str, str]:
    return {
        "X-Org-Id": str(DEFAULT_ORG_ID),
        "X-Site-Id": str(DEFAULT_SITE_ID),
        "X-Actor-Id": "qa.tester",
        "X-Roles": "site_admin",
    }


# --------------------------------------------------------------------- 样例图片
def make_jpeg(
    width: int = 1600,
    height: int = 1200,
    *,
    gps: bool = False,
    orientation: int | None = None,
    camera_tags: bool = True,
) -> bytes:
    image = Image.new("RGB", (width, height), (28, 96, 168))
    draw = ImageDraw.Draw(image)
    draw.rectangle([0, 0, width // 2, height // 3], fill=(240, 200, 60))
    draw.ellipse([width // 4, height // 4, width // 4 * 3, height // 4 * 3], fill=(220, 70, 70))
    exif = Image.Exif()
    if camera_tags:
        exif[0x010F] = "KeepTidyCam"          # Make
        exif[0x0110] = "Model-QA"             # Model
        exif[0x0132] = "2026:01:02 03:04:05"  # DateTime
    if gps:
        exif[GPS_IFD_TAG] = {
            1: "N",
            2: (31.0, 13.0, 0.0),
            3: "E",
            4: (121.0, 47.0, 0.0),
        }
    if orientation is not None:
        exif[0x0112] = orientation
    buffer = io.BytesIO()
    image.save(buffer, "JPEG", quality=90, exif=exif)
    return buffer.getvalue()


def make_png(width: int = 1200, height: int = 900, *, alpha: bool = False) -> bytes:
    mode = "RGBA" if alpha else "RGB"
    color = (20, 140, 90, 255) if alpha else (20, 140, 90)
    image = Image.new(mode, (width, height), color)
    draw = ImageDraw.Draw(image)
    draw.rectangle([0, 0, width // 3, height // 3], fill=(250, 250, 250, 255) if alpha else (250, 250, 250))
    buffer = io.BytesIO()
    image.save(buffer, "PNG")
    return buffer.getvalue()


def make_webp(width: int = 2000, height: int = 1500) -> bytes:
    image = Image.new("RGB", (width, height), (90, 60, 160))
    draw = ImageDraw.Draw(image)
    draw.rectangle([width // 4, height // 4, width // 2, height // 2], fill=(40, 220, 120))
    buffer = io.BytesIO()
    image.save(buffer, "WEBP", quality=90)
    return buffer.getvalue()


@pytest.fixture()
def gps_jpeg() -> bytes:
    return make_jpeg(1600, 1200, gps=True)


@pytest.fixture()
def jpeg_800() -> bytes:
    return make_jpeg(800, 600)


def files_payload(data: bytes, name: str, content_type: str) -> dict[str, tuple[str, bytes, str]]:
    return {"file": (name, data, content_type)}


def exif_tags(payload: bytes) -> dict[int, object]:
    with Image.open(io.BytesIO(payload)) as image:
        return dict(image.getexif())


def gps_ifd(payload: bytes) -> dict[int, object]:
    with Image.open(io.BytesIO(payload)) as image:
        return dict(image.getexif().get_ifd(GPS_IFD_TAG))


def image_size(payload: bytes) -> tuple[int, int]:
    with Image.open(io.BytesIO(payload)) as image:
        return image.size
