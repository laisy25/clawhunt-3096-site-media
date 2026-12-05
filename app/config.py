"""运行配置。

约定：数据库地址、对象存储 endpoint / 桶名 / 凭证一律只从环境变量读取，
代码里没有任何默认密钥，也没有任何生产地址硬编码。
缺失必填项时进程直接拒绝启动（抛 ConfigError），不做“静默降级到本地磁盘”。
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Mapping
from uuid import UUID

# 演示/测试用的固定租户与站点（真实部署由 S2-IAM 从登录态解析，不走环境变量）
DEFAULT_ORG_ID = UUID("11111111-1111-4111-8111-111111111111")
DEFAULT_SITE_ID = UUID("22222222-2222-4222-8222-222222222222")


class ConfigError(RuntimeError):
    """必填配置缺失或格式非法。"""


def _uuid(value: str, name: str) -> UUID:
    try:
        return UUID(value)
    except (TypeError, ValueError) as exc:
        raise ConfigError(f"{name} 不是合法 UUID：{value!r}") from exc


def _int(value: str, name: str) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError) as exc:
        raise ConfigError(f"{name} 不是整数：{value!r}") from exc
    if parsed <= 0:
        raise ConfigError(f"{name} 必须为正整数：{value!r}")
    return parsed


@dataclass(frozen=True, slots=True)
class Settings:
    """一个进程的全部外部依赖参数。"""

    database_url: str
    s3_endpoint: str
    s3_bucket: str
    s3_access_key_id: str
    s3_secret_access_key: str
    s3_region: str = "cn-north-1"
    s3_session_token: str | None = None
    media_public_base_url: str = ""
    media_public_prefix: str = "/media"
    max_upload_bytes: int = 5 * 1024 * 1024
    derivative_widths: tuple[int, ...] = (480, 960, 1440, 1920)
    alt_text_max_chars: int = 60
    storage_timeout_seconds: float = 10.0
    default_org_id: UUID = DEFAULT_ORG_ID
    default_site_id: UUID = DEFAULT_SITE_ID
    default_actor: str = "site-admin"

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> "Settings":
        env = os.environ if env is None else env

        missing = [
            name
            for name in ("DATABASE_URL", "S3_ENDPOINT", "S3_BUCKET", "S3_ACCESS_KEY_ID", "S3_SECRET_ACCESS_KEY")
            if not (env.get(name) or "").strip()
        ]
        if missing:
            raise ConfigError("缺少必填环境变量：" + "、".join(missing))

        widths_raw = (env.get("MEDIA_DERIVATIVE_WIDTHS") or "480,960,1440,1920").strip()
        widths = tuple(_int(part.strip(), "MEDIA_DERIVATIVE_WIDTHS") for part in widths_raw.split(",") if part.strip())
        if not widths:
            raise ConfigError("MEDIA_DERIVATIVE_WIDTHS 至少需要一个宽度")

        prefix = (env.get("MEDIA_PUBLIC_PREFIX") or "/media").strip()
        if not prefix.startswith("/"):
            raise ConfigError("MEDIA_PUBLIC_PREFIX 必须以 / 开头")
        prefix = "/" + prefix.strip("/")

        return cls(
            database_url=env["DATABASE_URL"].strip(),
            s3_endpoint=env["S3_ENDPOINT"].strip(),
            s3_bucket=env["S3_BUCKET"].strip(),
            s3_access_key_id=env["S3_ACCESS_KEY_ID"].strip(),
            s3_secret_access_key=env["S3_SECRET_ACCESS_KEY"].strip(),
            s3_region=(env.get("S3_REGION") or "cn-north-1").strip(),
            s3_session_token=(env.get("S3_SESSION_TOKEN") or "").strip() or None,
            media_public_base_url=(env.get("MEDIA_PUBLIC_BASE_URL") or "").strip().rstrip("/"),
            media_public_prefix=prefix,
            max_upload_bytes=_int(env.get("MEDIA_MAX_UPLOAD_BYTES") or str(5 * 1024 * 1024), "MEDIA_MAX_UPLOAD_BYTES"),
            derivative_widths=widths,
            alt_text_max_chars=_int(env.get("MEDIA_ALT_TEXT_MAX_CHARS") or "60", "MEDIA_ALT_TEXT_MAX_CHARS"),
            storage_timeout_seconds=float(env.get("S3_TIMEOUT_SECONDS") or 10.0),
            default_org_id=_uuid(env.get("IAM_DEFAULT_ORG_ID") or str(DEFAULT_ORG_ID), "IAM_DEFAULT_ORG_ID"),
            default_site_id=_uuid(env.get("IAM_DEFAULT_SITE_ID") or str(DEFAULT_SITE_ID), "IAM_DEFAULT_SITE_ID"),
            default_actor=(env.get("IAM_DEFAULT_ACTOR") or "site-admin").strip(),
        )

    def public_url(self, path: str) -> str:
        """对外统一走官网域名的 /media/ 路径；未配置域名时给出相对路径。"""
        return f"{self.media_public_base_url}{path}" if self.media_public_base_url else path
