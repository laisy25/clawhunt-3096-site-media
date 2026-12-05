"""对外响应模型：显式白名单字段，桶名、endpoint、对象 key 之外的东西一概不出现。"""

from __future__ import annotations

import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict


class VariantOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    width: int
    height: int
    format: str
    bytes: int
    url: str


class MediaOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    file_name: str
    mime_type: str
    size_bytes: int
    width: int
    height: int
    alt_text: str
    checksum_sha256: str
    usage_count: int
    url: str
    variants: list[VariantOut]
    created_at: datetime
    created_by: str
    updated_at: datetime


class UploadOut(MediaOut):
    deduplicated: bool = False


class MediaListOut(BaseModel):
    items: list[MediaOut]
    total: int
    page: int
    page_size: int
    pages: int


class ReferenceOut(BaseModel):
    page_id: uuid.UUID
    page_title: str
    page_slug: str
    block_key: str
    url: str


class DeleteOut(BaseModel):
    id: uuid.UUID
    deleted_at: datetime
    storage_cleanup: str
    removed_variants: int
