"""HTTP 接口：三个媒体接口 + 健康检查。

鉴权是 S2-IAM 的接口桩：从网关注入的 X-Org-Id / X-Site-Id / X-Actor-Id / X-Roles 取身份，
真实接入时把这一个依赖换成 S2-IAM 的校验即可，路由与业务逻辑不用改。
"""

from __future__ import annotations

import logging
import uuid

from fastapi import Depends, FastAPI, File, Form, Query, Request, UploadFile
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session, sessionmaker

from . import __version__, imaging
from .config import Settings
from .errors import ApiError, FileTooLarge, FieldError
from .schemas import DeleteOut, MediaListOut, UploadOut
from .service import Actor, MediaService
from .storage import S3Storage

log = logging.getLogger("clawhunt3096.api")
ROLE_SITE_ADMIN = "site_admin"


def _uuid_header(raw: str | None, name: str, default: uuid.UUID) -> uuid.UUID:
    if not raw:
        return default
    try:
        return uuid.UUID(raw)
    except ValueError as exc:
        raise FieldError(
            f"请求头 {name} 不是合法 UUID", code="bad_identity_header", detail={"header": name}
        ) from exc


def actor_from_headers(settings: Settings, headers) -> Actor:
    roles = [part.strip() for part in (headers.get("x-roles") or "").split(",") if part.strip()]
    # 角色缺失与角色不符同样拒绝：身份必须由网关注入，不能靠「漏头就放行」
    if ROLE_SITE_ADMIN not in roles:
        raise ApiError(
            "缺少 site_admin 角色，不能维护官网媒体",
            status_code=403,
            code="forbidden",
            detail={"required_role": ROLE_SITE_ADMIN, "roles": roles},
        )
    return Actor(
        org_id=_uuid_header(headers.get("x-org-id"), "X-Org-Id", settings.default_org_id),
        site_id=_uuid_header(headers.get("x-site-id"), "X-Site-Id", settings.default_site_id),
        actor=(headers.get("x-actor-id") or settings.default_actor).strip()[:64],
    )


def create_app(settings: Settings, session_factory: sessionmaker[Session], storage: S3Storage) -> FastAPI:
    app = FastAPI(
        title="会员空间平台 · 官网媒体接口",
        version=__version__,
        description="官网上传（类型/大小/alt/裁剪校验 + EXIF 清洗 + 多尺寸 WebP 派生）与引用保护删除",
    )
    service = MediaService(settings, storage)
    app.state.settings = settings
    app.state.service = service

    def get_session():
        session = session_factory()
        try:
            yield session
        finally:
            session.close()

    def get_actor(request: Request) -> Actor:
        return actor_from_headers(settings, request.headers)

    @app.exception_handler(ApiError)
    def handle_api_error(request: Request, exc: ApiError) -> JSONResponse:  # noqa: ARG001
        payload = exc.to_payload()
        log.info("api error path=%s code=%s status=%s", request.url.path, exc.code, exc.status_code)
        return JSONResponse(status_code=exc.status_code, content=payload)

    @app.get("/healthz", summary="健康检查")
    def healthz() -> dict[str, str]:
        return {"status": "ok", "service": "site-media", "version": __version__}

    @app.post(
        "/api/site-admin/media",
        response_model=UploadOut,
        status_code=201,
        summary="上传官网图片",
    )
    def upload_media(
        file: UploadFile = File(description="JPG / PNG / WebP，单文件不超过 5MB"),
        alt_text: str = Form(default="", description="替代文本，必填，不超过 60 字"),
        x: int | None = Form(default=None, description="裁剪起点 x（像素）"),
        y: int | None = Form(default=None, description="裁剪起点 y（像素）"),
        width: int | None = Form(default=None, description="裁剪宽度（像素）"),
        height: int | None = Form(default=None, description="裁剪高度（像素）"),
        session: Session = Depends(get_session),
        actor: Actor = Depends(get_actor),
    ) -> UploadOut:
        crop = imaging.parse_crop(x, y, width, height)
        # 先按上限读，避免超大文件把内存/临时盘打满
        data = file.file.read(settings.max_upload_bytes + 1)
        file.file.close()
        if not data:
            raise FieldError("上传文件为空", code="file_empty")
        if len(data) > settings.max_upload_bytes:
            raise FileTooLarge(
                f"单文件不能超过 {settings.max_upload_bytes // (1024 * 1024)}MB",
                detail={"max_bytes": settings.max_upload_bytes, "received_bytes": len(data)},
            )
        media, deduplicated = service.upload(
            session,
            actor=actor,
            raw=data,
            file_name=file.filename,
            declared_content_type=file.content_type,
            alt_text=alt_text,
            crop=crop,
        )
        return service.to_upload_out(media, deduplicated=deduplicated)

    @app.get(
        "/api/site-admin/media",
        response_model=MediaListOut,
        summary="按文件名、mime 筛选并分页",
    )
    def list_media(
        file_name: str | None = Query(default=None, max_length=120, description="文件名模糊匹配"),
        mime: str | None = Query(default=None, description="image/jpeg、image/png、image/webp"),
        page: int = Query(default=1, ge=1),
        page_size: int = Query(default=20, ge=1, le=100),
        session: Session = Depends(get_session),
        actor: Actor = Depends(get_actor),
    ) -> MediaListOut:
        return service.list_page(
            session,
            actor=actor,
            file_name=file_name,
            mime=mime,
            page=page,
            page_size=page_size,
        )

    @app.delete(
        "/api/site-admin/media/{media_id}",
        response_model=DeleteOut,
        summary="删除图片（被引用时 409）",
    )
    def delete_media(
        media_id: uuid.UUID,
        session: Session = Depends(get_session),
        actor: Actor = Depends(get_actor),
    ) -> DeleteOut:
        return service.delete_media(session, actor=actor, media_id=media_id)

    return app
