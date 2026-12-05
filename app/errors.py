"""统一错误码。

接口对外只返回 code + message（可选字段明细），不把 Pillow / psycopg / S3 的原始
堆栈透给浏览器；排障细节只进日志。
"""

from __future__ import annotations

from typing import Any


class ApiError(Exception):
    status_code = 400
    code = "bad_request"

    def __init__(
        self,
        message: str,
        *,
        code: str | None = None,
        status_code: int | None = None,
        detail: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        if code is not None:
            self.code = code
        if status_code is not None:
            self.status_code = status_code
        self.detail = detail or {}

    def to_payload(self) -> dict[str, Any]:
        payload: dict[str, Any] = {"code": self.code, "message": self.message}
        payload.update(self.detail)
        return payload


class UnsupportedMedia(ApiError):
    status_code = 415
    code = "image_type_unsupported"


class FileTooLarge(ApiError):
    status_code = 413
    code = "file_too_large"


class FieldError(ApiError):
    status_code = 422
    code = "validation_error"


class MediaNotFound(ApiError):
    status_code = 404
    code = "media_not_found"


class MediaInUse(ApiError):
    status_code = 409
    code = "media_in_use"


class StorageUnavailable(ApiError):
    status_code = 502
    code = "storage_unavailable"
