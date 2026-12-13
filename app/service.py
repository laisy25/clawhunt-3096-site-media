"""业务逻辑：上传落库、列表筛选分页、删除保护与引用清单。

一致性要点：
- 上传：先写对象存储，再提交数据库事务；数据库失败就删掉刚写的对象（补偿），不留悬挂对象；
- 删除：先对 site_media 行加 FOR UPDATE 锁，再数引用；有引用直接 409，绝不先删对象；
- usage_count 是冗余计数，与 usage 行在同一事务内增减；另外提供对账函数修正历史漂移。
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Sequence

from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload

from . import imaging
from .config import Settings
from .errors import FieldError, MediaInUse, MediaNotFound, StorageUnavailable
from .models import SiteMedia, SiteMediaUsage, SiteMediaVariant, utcnow
from .schemas import DeleteOut, MediaListOut, MediaOut, ReferenceOut, UploadOut, VariantOut
from .storage import S3Storage, StorageError

log = logging.getLogger("clawhunt3096.media")

ALLOWED_MIME_FILTERS = frozenset(imaging.ALLOWED_MIMES)


@dataclass(frozen=True, slots=True)
class Actor:
    org_id: uuid.UUID
    site_id: uuid.UUID
    actor: str


def normalise_alt_text(raw: str | None, max_chars: int) -> str:
    text = (raw or "").strip()
    if not text:
        raise FieldError(
            "alt_text 必填，用于无障碍读屏与 SEO",
            code="alt_text_required",
            detail={"field": "alt_text"},
        )
    if len(text) > max_chars:
        raise FieldError(
            f"alt_text 不能超过 {max_chars} 字",
            code="alt_text_too_long",
            detail={"field": "alt_text", "length": len(text), "max_chars": max_chars},
        )
    return text


def _escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


class MediaService:
    def __init__(self, settings: Settings, storage: S3Storage) -> None:
        self.settings = settings
        self.storage = storage

    # ------------------------------------------------------------ 上传
    def upload(
        self,
        session: Session,
        *,
        actor: Actor,
        raw: bytes,
        file_name: str | None,
        declared_content_type: str | None,
        alt_text: str | None,
        crop: imaging.Crop | None,
    ) -> tuple[SiteMedia, bool]:
        alt = normalise_alt_text(alt_text, self.settings.alt_text_max_chars)
        processed = imaging.process(
            raw,
            file_name=file_name,
            declared_content_type=declared_content_type,
            crop=crop,
            targets=self.settings.derivative_widths,
        )

        existing = self._find_active_by_checksum(session, actor, processed.sha256)
        if existing is not None:
            log.info("media deduplicated checksum=%s id=%s", processed.sha256[:12], existing.id)
            return existing, True

        media_id = uuid.uuid4()
        prefix = f"media/{actor.org_id}/{actor.site_id}/{media_id}"
        original_key = f"{prefix}/original{processed.extension}"
        variant_plan = [
            (variant, f"{prefix}/{variant.file_name}") for variant in processed.derivatives
        ]

        written: list[str] = []
        try:
            self._put(original_key, processed.data, processed.mime, written)
            for variant, key in variant_plan:
                self._put(key, variant.data, "image/webp", written)
        except StorageUnavailable:
            self._best_effort_delete(written)
            raise

        media = SiteMedia(
            id=media_id,
            org_id=actor.org_id,
            site_id=actor.site_id,
            file_name=(file_name or f"{media_id}{processed.extension}")[:255],
            mime_type=processed.mime,
            size_bytes=len(processed.data),
            width=processed.width,
            height=processed.height,
            alt_text=alt,
            checksum_sha256=processed.sha256,
            original_key=original_key,
            usage_count=0,
            created_by=actor.actor,
            updated_by=actor.actor,
            variants=[
                SiteMediaVariant(
                    org_id=actor.org_id,
                    site_id=actor.site_id,
                    width=variant.width,
                    height=variant.height,
                    format=variant.format,
                    size_bytes=len(variant.data),
                    storage_key=key,
                    created_by=actor.actor,
                )
                for variant, key in variant_plan
            ],
        )
        session.add(media)
        try:
            session.commit()
        except IntegrityError:
            # 并发上传同一张图：唯一索引兜底，删掉本次写的对象，返回已存在的那条
            session.rollback()
            self._best_effort_delete(written)
            existing = self._find_active_by_checksum(session, actor, processed.sha256)
            if existing is None:
                raise
            return existing, True
        except Exception:
            session.rollback()
            self._best_effort_delete(written)
            raise

        session.refresh(media)
        # 刷新后 variants 关系里已有刚写入的档位
        media.variants  # noqa: B018 - 触发加载，保证响应里带全档位
        return media, False

    def _put(self, key: str, data: bytes, content_type: str, written: list[str]) -> None:
        try:
            self.storage.put_object(key, data, content_type)
            written.append(key)
        except StorageError as exc:
            log.error("对象存储写入失败 key=%s err=%s", key, exc)
            raise StorageUnavailable(
                "对象存储写入失败，请稍后重试",
                detail={"reason": "put_failed"},
            ) from exc

    def _best_effort_delete(self, keys: Sequence[str]) -> None:
        for key in list(keys):
            try:
                self.storage.delete_object(key)
            except StorageError as exc:  # pragma: no cover - 补偿路径，失败只记日志
                log.warning("补偿删除失败 key=%s err=%s", key, exc)

    def _find_active_by_checksum(
        self, session: Session, actor: Actor, checksum: str
    ) -> SiteMedia | None:
        return session.scalar(
            select(SiteMedia)
            .where(
                SiteMedia.org_id == actor.org_id,
                SiteMedia.site_id == actor.site_id,
                SiteMedia.checksum_sha256 == checksum,
                SiteMedia.deleted_at.is_(None),
            )
            .options(selectinload(SiteMedia.variants))
        )

    # ------------------------------------------------------------ 列表
    def list_media(
        self,
        session: Session,
        *,
        actor: Actor,
        file_name: str | None,
        mime: str | None,
        page: int,
        page_size: int,
    ) -> list[SiteMedia]:
        stmt = select(SiteMedia).where(
            SiteMedia.org_id == actor.org_id,
            SiteMedia.site_id == actor.site_id,
            SiteMedia.deleted_at.is_(None),
        )
        if file_name:
            pattern = f"%{_escape_like(file_name.strip())}%"
            stmt = stmt.where(SiteMedia.file_name.ilike(pattern, escape="\\"))
        if mime:
            normalised = mime.strip().lower()
            if normalised not in ALLOWED_MIME_FILTERS:
                raise FieldError(
                    "mime 只支持 image/jpeg、image/png、image/webp",
                    code="mime_filter_unsupported",
                    detail={"field": "mime", "value": mime},
                )
            stmt = stmt.where(SiteMedia.mime_type == normalised)
        stmt = (
            stmt.order_by(SiteMedia.created_at.desc(), SiteMedia.id.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
            .options(selectinload(SiteMedia.variants))
        )
        return list(session.scalars(stmt).all())

    def count_media(
        self,
        session: Session,
        *,
        actor: Actor,
        file_name: str | None,
        mime: str | None,
    ) -> int:
        stmt = select(func.count()).select_from(SiteMedia).where(
            SiteMedia.org_id == actor.org_id,
            SiteMedia.site_id == actor.site_id,
            SiteMedia.deleted_at.is_(None),
        )
        if file_name:
            stmt = stmt.where(SiteMedia.file_name.ilike(f"%{_escape_like(file_name.strip())}%", escape="\\"))
        if mime:
            stmt = stmt.where(SiteMedia.mime_type == mime.strip().lower())
        return int(session.scalar(stmt) or 0)

    def list_page(
        self,
        session: Session,
        *,
        actor: Actor,
        file_name: str | None,
        mime: str | None,
        page: int,
        page_size: int,
    ) -> MediaListOut:
        rows = self.list_media(
            session, actor=actor, file_name=file_name, mime=mime, page=page, page_size=page_size
        )
        total = self.count_media(session, actor=actor, file_name=file_name, mime=mime)
        pages = (total + page_size - 1) // page_size
        return MediaListOut(
            items=[self.to_media_out(row) for row in rows],
            total=total,
            page=page,
            page_size=page_size,
            pages=pages,
        )

    # ------------------------------------------------------------ 删除
    def delete_media(
        self,
        session: Session,
        *,
        actor: Actor,
        media_id: uuid.UUID,
    ) -> DeleteOut:
        media = session.scalar(
            select(SiteMedia)
            .where(
                SiteMedia.id == media_id,
                SiteMedia.org_id == actor.org_id,
                SiteMedia.site_id == actor.site_id,
            )
            .with_for_update()
        )
        if media is None or media.deleted_at is not None:
            session.rollback()
            raise MediaNotFound("图片不存在或已删除", detail={"media_id": str(media_id)})

        usages = list(
            session.scalars(
                select(SiteMediaUsage)
                .where(
                    SiteMediaUsage.media_id == media.id,
                    SiteMediaUsage.deleted_at.is_(None),
                )
                .order_by(SiteMediaUsage.page_title, SiteMediaUsage.block_key)
            ).all()
        )
        if usages:
            session.rollback()
            raise MediaInUse(
                f"该图片仍被 {len(usages)} 处页面引用，请先在页面里替换后再删除",
                detail={
                    "media_id": str(media.id),
                    "usage_count": len(usages),
                    "references": [
                        self.to_reference(usage).model_dump(mode="json") for usage in usages
                    ],
                },
            )

        now = utcnow()
        media.deleted_at = now
        media.updated_at = now
        media.updated_by = actor.actor
        media.usage_count = 0
        keys = [media.original_key] + [variant.storage_key for variant in media.variants]
        variants_removed = len(media.variants)
        session.commit()

        cleanup = "done"
        try:
            self.storage.delete_objects(keys)
        except StorageError as exc:
            # 软删除已生效；对象清理留给后台补偿任务，接口不因此失败
            log.warning("对象清理失败 media=%s err=%s", media.id, exc)
            cleanup = "pending"
            media.cleanup_pending = True
            session.commit()

        return DeleteOut(
            id=media.id,
            deleted_at=media.deleted_at,
            storage_cleanup=cleanup,
            removed_variants=variants_removed,
        )

    # ------------------------------------------------------------ 引用
    def attach_usage(
        self,
        session: Session,
        *,
        actor: Actor,
        media_id: uuid.UUID,
        page_id: uuid.UUID,
        page_slug: str,
        page_title: str,
        block_key: str,
    ) -> SiteMediaUsage:
        """官网页面保存时调用：登记一次引用（同一页面同一区块幂等）。"""
        media = session.scalar(
            select(SiteMedia)
            .where(
                SiteMedia.id == media_id,
                SiteMedia.org_id == actor.org_id,
                SiteMedia.site_id == actor.site_id,
            )
            .with_for_update()
        )
        if media is None or media.deleted_at is not None:
            raise MediaNotFound("图片不存在或已删除", detail={"media_id": str(media_id)})

        existing = session.scalar(
            select(SiteMediaUsage).where(
                SiteMediaUsage.media_id == media_id,
                SiteMediaUsage.page_id == page_id,
                SiteMediaUsage.block_key == block_key,
                SiteMediaUsage.deleted_at.is_(None),
            )
        )
        if existing is not None:
            return existing

        usage = SiteMediaUsage(
            org_id=actor.org_id,
            site_id=actor.site_id,
            media_id=media_id,
            page_id=page_id,
            page_slug=page_slug,
            page_title=page_title,
            block_key=block_key,
            created_by=actor.actor,
            updated_by=actor.actor,
        )
        session.add(usage)
        session.execute(
            update(SiteMedia)
            .where(SiteMedia.id == media_id)
            .values(usage_count=SiteMedia.usage_count + 1)
        )
        session.commit()
        session.refresh(usage)
        # 计数是 SQL 直接加的，让 ORM 里的旧值失效，避免同一会话读到脏数据
        session.expire(media, ["usage_count"])
        return usage

    def detach_usage(
        self,
        session: Session,
        *,
        actor: Actor,
        data_id: uuid.UUID,
    ) -> int:
        usage = session.scalar(
            select(SiteMediaUsage)
            .where(
                SiteMediaUsage.id == data_id,
                SiteMediaUsage.org_id == actor.org_id,
                SiteMediaUsage.site_id == actor.site_id,
                SiteMediaUsage.deleted_at.is_(None),
            )
            .with_for_update()
        )
        if usage is None:
            raise MediaNotFound("引用不存在或已解除", detail={"usage_id": str(data_id)})
        now = utcnow()
        usage.deleted_at = now
        usage.updated_at = now
        usage.updated_by = actor.actor
        session.execute(
            update(SiteMedia)
            .where(SiteMedia.id == usage.media_id)
            .values(usage_count=func.greatest(SiteMedia.usage_count - 1, 0))
        )
        media_id = usage.media_id
        session.commit()
        return session.scalar(select(SiteMedia.usage_count).where(SiteMedia.id == media_id)) or 0

    def recompute_usage_counts(self, session: Session) -> int:
        """对账：把 usage_count 修正成与有效引用行一致，返回被修正的行数。"""
        counts = (
            select(SiteMediaUsage.media_id, func.count().label("n"))
            .where(SiteMediaUsage.deleted_at.is_(None))
            .group_by(SiteMediaUsage.media_id)
            .subquery()
        )
        expected = func.coalesce(
            select(counts.c.n).where(counts.c.media_id == SiteMedia.id).scalar_subquery(), 0
        )
        fixed = session.execute(
            update(SiteMedia)
            .where(SiteMedia.usage_count != expected)
            .values(usage_count=expected)
        ).rowcount
        session.commit()
        return int(fixed or 0)

    # ------------------------------------------------------------ 序列化
    def _public_url(self, key: str) -> str:
        """对象 key → 对外 URL：前缀取 MEDIA_PUBLIC_PREFIX，域名取 MEDIA_PUBLIC_BASE_URL。"""
        return self.settings.public_url(
            self.storage.public_path(key, self.settings.media_public_prefix)
        )

    def to_variant_out(self, variant: SiteMediaVariant) -> VariantOut:
        return VariantOut(
            width=variant.width,
            height=variant.height,
            format=variant.format,
            bytes=variant.size_bytes,
            url=self._public_url(variant.storage_key),
        )

    def to_media_out(self, media: SiteMedia) -> MediaOut:
        return MediaOut(
            id=media.id,
            file_name=media.file_name,
            mime_type=media.mime_type,
            size_bytes=media.size_bytes,
            width=media.width,
            height=media.height,
            alt_text=media.alt_text,
            checksum_sha256=media.checksum_sha256,
            usage_count=media.usage_count,
            url=self._public_url(media.original_key),
            variants=[self.to_variant_out(variant) for variant in media.variants],
            created_at=media.created_at,
            created_by=media.created_by,
            updated_at=media.updated_at,
        )

    def to_upload_out(self, media: SiteMedia, *, deduplicated: bool) -> UploadOut:
        base = self.to_media_out(media)
        return UploadOut(**base.model_dump(), deduplicated=deduplicated)

    def to_reference(self, usage: SiteMediaUsage) -> ReferenceOut:
        path = f"/{usage.page_slug.lstrip('/')}"
        return ReferenceOut(
            page_id=usage.page_id,
            page_title=usage.page_title,
            page_slug=usage.page_slug,
            block_key=usage.block_key,
            url=self.settings.public_url(path),
        )
