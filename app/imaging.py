"""图片校验与处理。

职责边界：
1. 校验只看文件头魔数（magic bytes），扩展名与声明的 Content-Type 只用于交叉核对；
2. 处理一律从「解码后的像素」重新编码，绝不把原文件的 EXIF/XMP/ICC 带进任何输出，
   因此 GPS 信息在写入对象存储之前就已经消失；
3. 先按 EXIF Orientation 摆正，再裁剪，再生成派生图——裁剪坐标是「用户看到的图」的坐标。
"""

from __future__ import annotations

import hashlib
import io
from dataclasses import dataclass
from pathlib import Path

from PIL import Image, ImageOps, UnidentifiedImageError

from .errors import FieldError, UnsupportedMedia

MIME_BY_EXTENSION = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".webp": "image/webp"}
EXTENSION_BY_MIME = {"image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp"}
PIL_FORMAT_MIME = {"JPEG": "image/jpeg", "PNG": "image/png", "WEBP": "image/webp"}
ALLOWED_MIMES = frozenset(EXTENSION_BY_MIME)
TARGET_WIDTHS = (480, 960, 1440, 1920)


@dataclass(frozen=True, slots=True)
class Crop:
    x: int
    y: int
    width: int
    height: int

    def as_dict(self) -> dict[str, int]:
        return {"x": self.x, "y": self.y, "width": self.width, "height": self.height}


@dataclass(frozen=True, slots=True)
class Derivative:
    width: int
    height: int
    data: bytes
    format: str = "webp"

    @property
    def file_name(self) -> str:
        return f"{self.width}w.{self.format}"


@dataclass(frozen=True, slots=True)
class ProcessedImage:
    data: bytes
    mime: str
    extension: str
    width: int
    height: int
    sha256: str
    derivatives: tuple[Derivative, ...]


def sniff_mime(raw: bytes) -> str | None:
    """按文件头判断真实类型；不认识就返回 None。"""
    if raw.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if raw.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if len(raw) >= 12 and raw[0:4] == b"RIFF" and raw[8:12] == b"WEBP":
        return "image/webp"
    return None


def plan_widths(width: int, targets: tuple[int, ...] = TARGET_WIDTHS) -> tuple[int, ...]:
    """算出要生成哪些宽度，任何情况下都不放大。

    规则（与验收 2 对齐）：
    - 480/960/1440/1920 里小于原宽的档位全部生成；
    - 原宽本身不足最大档（1920）时，补一档「原宽」，所以 800px 原图得到 480 与 800；
    - 原宽大于等于最大档时只出命名档位，2400px 原图就是 480/960/1440/1920 四档；
    - 极小的原图（例如 300px）没有可用的命名档位，就只出原宽一档。
    """
    ordered = sorted(set(targets))
    selected = [value for value in ordered if value < width]
    if width <= ordered[-1] and width not in selected:
        selected.append(width)
    if not selected:
        selected.append(width)
    return tuple(sorted(set(selected)))


def parse_crop(
    x: int | None,
    y: int | None,
    width: int | None,
    height: int | None,
) -> Crop | None:
    """x/y/width/height 必须同时给或同时不给。"""
    values = (x, y, width, height)
    if all(value is None for value in values):
        return None
    if any(value is None for value in values):
        raise FieldError(
            "裁剪参数 x、y、width、height 必须同时提供",
            code="crop_incomplete",
            detail={"provided": {name: value for name, value in zip(("x", "y", "width", "height"), values) if value is not None}},
        )
    assert x is not None and y is not None and width is not None and height is not None
    if width <= 0 or height <= 0:
        raise FieldError("裁剪宽高必须大于 0", code="crop_invalid", detail={"width": width, "height": height})
    if x < 0 or y < 0:
        raise FieldError("裁剪起点不能为负数", code="crop_invalid", detail={"x": x, "y": y})
    return Crop(x=x, y=y, width=width, height=height)


def _open_image(raw: bytes, mime: str) -> Image.Image:
    try:
        image = Image.open(io.BytesIO(raw))
        image.load()
    except (UnidentifiedImageError, OSError, ValueError) as exc:
        raise UnsupportedMedia(
            "文件头是受支持的类型，但内容无法解码",
            code="image_decode_failed",
            detail={"detected": mime},
        ) from exc
    declared = PIL_FORMAT_MIME.get((image.format or "").upper())
    if declared != mime:
        raise UnsupportedMedia(
            "文件头与可解码格式不一致",
            code="image_format_mismatch",
            detail={"detected": mime, "decoded": declared or image.format},
        )
    return image


def _normalise_mode(image: Image.Image, mime: str) -> Image.Image:
    has_alpha = image.mode in ("RGBA", "LA", "PA") or (image.mode == "P" and "transparency" in image.info)
    if image.mode not in ("RGB", "RGBA"):
        image = image.convert("RGBA" if has_alpha else "RGB")
    if mime == "image/jpeg" and image.mode != "RGB":
        # JPEG 不支持 alpha：铺白底，避免透明区变黑块
        background = Image.new("RGB", image.size, (255, 255, 255))
        background.paste(image, mask=image.split()[-1])
        image = background
    return image


def _encode_original(image: Image.Image, mime: str) -> bytes:
    buffer = io.BytesIO()
    if mime == "image/jpeg":
        image.save(buffer, "JPEG", quality=90, optimize=True)
    elif mime == "image/png":
        image.save(buffer, "PNG", optimize=True)
    else:
        image.save(buffer, "WEBP", quality=90, method=4)
    return buffer.getvalue()


def _encode_webp(image: Image.Image, quality: int = 82) -> bytes:
    buffer = io.BytesIO()
    image.save(buffer, "WEBP", quality=quality, method=4)
    return buffer.getvalue()


def process(
    raw: bytes,
    *,
    file_name: str | None,
    declared_content_type: str | None = None,
    crop: Crop | None = None,
    targets: tuple[int, ...] = TARGET_WIDTHS,
) -> ProcessedImage:
    """校验 + 清洗 + 裁剪 + 派生。任何不合规都在写存储之前抛出。"""
    mime = sniff_mime(raw)
    if mime is None:
        raise UnsupportedMedia(
            "仅接受 JPG、PNG、WebP，且以文件头判定真实类型",
            code="image_magic_not_allowed",
            detail={"extension": (Path(file_name or "").suffix.lower() or None)},
        )

    extension = Path(file_name or "").suffix.lower()
    if extension not in MIME_BY_EXTENSION:
        raise UnsupportedMedia(
            "文件扩展名不受支持",
            code="image_extension_not_allowed",
            detail={"extension": extension or None},
        )
    if MIME_BY_EXTENSION[extension] != mime:
        raise UnsupportedMedia(
            "扩展名与文件头不一致，已拒绝",
            code="image_extension_magic_mismatch",
            detail={"extension": extension, "magic_mime": mime},
        )
    declared = (declared_content_type or "").split(";")[0].strip().lower()
    if declared and declared != "application/octet-stream" and declared != mime:
        raise UnsupportedMedia(
            "声明的 Content-Type 与文件头不一致，已拒绝",
            code="image_content_type_mismatch",
            detail={"declared": declared, "magic_mime": mime},
        )

    image = _open_image(raw, mime)
    # 先按拍摄方向摆正：只有这样裁剪坐标才和页面里看到的一致
    image = ImageOps.exif_transpose(image)
    image = _normalise_mode(image, mime)

    if crop is not None:
        if crop.x + crop.width > image.width or crop.y + crop.height > image.height:
            raise FieldError(
                "裁剪框超出原图范围",
                code="crop_out_of_bounds",
                detail={"crop": crop.as_dict(), "image": {"width": image.width, "height": image.height}},
            )
        image = image.crop((crop.x, crop.y, crop.x + crop.width, crop.y + crop.height))

    derivatives: list[Derivative] = []
    for target in plan_widths(image.width, targets):
        if target >= image.width:
            resized = image.copy()
        else:
            target_height = max(1, round(image.height * target / image.width))
            resized = image.resize((target, target_height), Image.LANCZOS)
        derivatives.append(
            Derivative(width=resized.width, height=resized.height, data=_encode_webp(resized))
        )

    cleaned = _encode_original(image, mime)
    return ProcessedImage(
        data=cleaned,
        mime=mime,
        extension=EXTENSION_BY_MIME[mime],
        width=image.width,
        height=image.height,
        sha256=hashlib.sha256(cleaned).hexdigest(),
        derivatives=tuple(derivatives),
    )
