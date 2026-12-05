"""生成 samples/ 下的样例图片（全部为程序绘制的虚构内容，不含任何真实数据）。

    python tools/make_samples.py

产物：
    gps_1600x1200.jpg   带 GPS、相机型号、拍摄时间的 JPG（验收 1 用）
    plain_800x600.jpg   800px 宽（验收 2 用：只应出 480 与 800 两档）
    plain_1200x900.png  带透明通道的 PNG
    plain_2000x1500.webp
    not_an_image.png    扩展名是 .png、内容是文本（验收 4 用）
"""

from __future__ import annotations

import io
from pathlib import Path

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parents[1]
SAMPLES = ROOT / "samples"


def _canvas(width: int, height: int, base: tuple[int, int, int]) -> Image.Image:
    image = Image.new("RGB", (width, height), base)
    draw = ImageDraw.Draw(image)
    draw.rectangle([0, 0, width // 2, height // 3], fill=(238, 196, 64))
    draw.ellipse([width // 4, height // 4, width // 4 * 3, height // 4 * 3], fill=(206, 72, 72))
    draw.rectangle([width // 2, height // 2, width, height], fill=(46, 118, 182))
    return image


def make_gps_jpeg(path: Path) -> None:
    image = _canvas(1600, 1200, (28, 96, 168))
    exif = Image.Exif()
    exif[0x010F] = "FictionalCam"          # Make
    exif[0x0110] = "Fictional-QA"          # Model
    exif[0x0132] = "2026:01:02 03:04:05"   # DateTime
    exif[0x8825] = {                       # GPS IFD
        1: "N",
        2: (31.0, 13.0, 0.0),
        3: "E",
        4: (121.0, 47.0, 0.0),
    }
    image.save(path, "JPEG", quality=90, exif=exif)


def make_plain_jpeg(path: Path) -> None:
    _canvas(800, 600, (60, 60, 60)).save(path, "JPEG", quality=90)


def make_png(path: Path) -> None:
    image = Image.new("RGBA", (1200, 900), (20, 140, 90, 255))
    draw = ImageDraw.Draw(image)
    draw.rectangle([0, 0, 400, 300], fill=(250, 250, 250, 255))
    image.save(path, "PNG")


def make_webp(path: Path) -> None:
    _canvas(2000, 1500, (90, 60, 160)).save(path, "WEBP", quality=90)


def make_fake_text(path: Path) -> None:
    path.write_bytes(
        "\n".join(
            [
                "这不是图片，只是一段文本。",
                "扩展名 .png 骗不过文件头魔数校验：upload 应当返回 415 image_magic_not_allowed。",
            ]
        ).encode("utf-8")
    )


def main() -> None:
    SAMPLES.mkdir(parents=True, exist_ok=True)
    make_gps_jpeg(SAMPLES / "gps_1600x1200.jpg")
    make_plain_jpeg(SAMPLES / "plain_800x600.jpg")
    make_png(SAMPLES / "plain_1200x900.png")
    make_webp(SAMPLES / "plain_2000x1500.webp")
    make_fake_text(SAMPLES / "not_an_image.png")
    for path in sorted(SAMPLES.iterdir()):
        print(f"{path.name}\t{path.stat().st_size} bytes")
    # 自检：GPS 样例必须真的能被 Pillow 读出 GPS IFD
    with Image.open(SAMPLES / "gps_1600x1200.jpg") as image:
        gps = image.getexif().get_ifd(0x8825)
    assert gps, "GPS 样例未写入成功"
    print("GPS IFD:", dict(gps))


if __name__ == "__main__":
    main()
