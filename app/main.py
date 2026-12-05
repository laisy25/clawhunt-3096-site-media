"""进程入口。

    python -m app.main            # 读取环境变量并起服务
    uvicorn app.main:build_app --factory --host 127.0.0.1 --port 8080
"""

from __future__ import annotations

import logging

import uvicorn
from fastapi import FastAPI

from .api import create_app
from .config import Settings
from .db import build_session_factory, create_engine_from_url
from .storage import S3Storage


def build_app() -> FastAPI:
    settings = Settings.from_env()
    engine = create_engine_from_url(settings.database_url)
    storage = S3Storage(
        endpoint=settings.s3_endpoint,
        bucket=settings.s3_bucket,
        access_key_id=settings.s3_access_key_id,
        secret_access_key=settings.s3_secret_access_key,
        region=settings.s3_region,
        session_token=settings.s3_session_token,
        timeout=settings.storage_timeout_seconds,
    )
    return create_app(settings, build_session_factory(engine), storage)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    uvicorn.run(build_app(), host="0.0.0.0", port=8080)


if __name__ == "__main__":
    main()
