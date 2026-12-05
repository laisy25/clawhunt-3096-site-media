"""数据库会话与建表。"""

from __future__ import annotations

from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import Session, sessionmaker

from .models import Base


def create_engine_from_url(url: str) -> Engine:
    return create_engine(url, pool_pre_ping=True, pool_size=5, max_overflow=5, future=True)


def build_session_factory(engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(bind=engine, expire_on_commit=False, autoflush=False, future=True)


def bootstrap(engine: Engine) -> None:
    """按模型建表。生产环境用 Alembic（alembic upgrade head），这里给测试与本地起服务用。"""
    Base.metadata.create_all(engine)


def reset_schema(engine: Engine) -> None:
    Base.metadata.drop_all(engine)
