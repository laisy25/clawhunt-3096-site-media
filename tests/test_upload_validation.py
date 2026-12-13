"""上传入口的校验规则：类型（按魔数）、大小、alt_text、角色。"""

from __future__ import annotations

import io

from PIL import Image

from tests.conftest import files_payload, make_jpeg, make_png, make_webp

MAX_BYTES = 5 * 1024 * 1024


def test_upload_jpeg_returns_201_with_variants(client, headers, gps_jpeg):
    response = client.post(
        "/api/site-admin/media",
        files=files_payload(gps_jpeg, "hero.jpg", "image/jpeg"),
        data={"alt_text": "园区大堂实景"},
        headers=headers,
    )
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["mime_type"] == "image/jpeg"
    assert body["deduplicated"] is False
    assert body["usage_count"] == 0
    widths = [variant["width"] for variant in body["variants"]]
    assert widths == [480, 960, 1440, 1600]
    for variant in body["variants"]:
        assert variant["format"] == "webp"
        assert variant["height"] < variant["width"] or variant["height"] > 0
        assert variant["bytes"] > 0
        assert variant["url"].startswith("https://www.member-space.test/media/")


def test_upload_png_and_webp_are_accepted(client, headers):
    png = client.post(
        "/api/site-admin/media",
        files=files_payload(make_png(1200, 900), "banner.png", "image/png"),
        data={"alt_text": "春季招商横幅"},
        headers=headers,
    )
    assert png.status_code == 201, png.text
    assert png.json()["mime_type"] == "image/png"

    webp = client.post(
        "/api/site-admin/media",
        files=files_payload(make_webp(2000, 1500), "product.webp", "image/webp"),
        data={"alt_text": "产品图"},
        headers=headers,
    )
    assert webp.status_code == 201, webp.text
    assert webp.json()["mime_type"] == "image/webp"


def test_png_extension_with_text_content_is_rejected(client, headers, clean_objects):
    """验收 4：扩展名为 .png 但内容是文本，必须被拒，且不写任何对象。"""
    response = client.post(
        "/api/site-admin/media",
        files=files_payload(b"this is definitely not an image, just plain text\n", "fake.png", "image/png"),
        data={"alt_text": "伪装成图片的文本"},
        headers=headers,
    )
    assert response.status_code == 415, response.text
    body = response.json()
    assert body["code"] == "image_magic_not_allowed"
    assert clean_objects.objects == {}


def test_gif_is_rejected_by_magic(client, headers):
    gif = b"GIF89a" + b"\x00" * 64
    response = client.post(
        "/api/site-admin/media",
        files=files_payload(gif, "anim.gif", "image/gif"),
        data={"alt_text": "动图"},
        headers=headers,
    )
    assert response.status_code == 415
    assert response.json()["code"] == "image_magic_not_allowed"


def test_extension_and_magic_must_match(client, headers):
    response = client.post(
        "/api/site-admin/media",
        files=files_payload(make_jpeg(60, 40), "photo.png", "image/png"),
        data={"alt_text": "扩展名与内容不一致"},
        headers=headers,
    )
    assert response.status_code == 415
    assert response.json()["code"] == "image_extension_magic_mismatch"


def test_declared_content_type_must_match_magic(client, headers):
    response = client.post(
        "/api/site-admin/media",
        files=files_payload(make_jpeg(60, 40), "photo.jpg", "image/png"),
        data={"alt_text": "声明类型不一致"},
        headers=headers,
    )
    assert response.status_code == 415
    assert response.json()["code"] == "image_content_type_mismatch"


def test_unsupported_extension_is_rejected(client, headers):
    response = client.post(
        "/api/site-admin/media",
        files=files_payload(make_jpeg(60, 40), "photo.bmp", "image/jpeg"),
        data={"alt_text": "不支持的扩展名"},
        headers=headers,
    )
    assert response.status_code == 415
    assert response.json()["code"] == "image_extension_not_allowed"


def test_file_over_five_megabytes_is_rejected(client, headers, clean_objects):
    oversized = b"\xff\xd8\xff" + b"0" * MAX_BYTES
    response = client.post(
        "/api/site-admin/media",
        files=files_payload(oversized, "huge.jpg", "image/jpeg"),
        data={"alt_text": "超大文件"},
        headers=headers,
    )
    assert response.status_code == 413
    body = response.json()
    assert body["code"] == "file_too_large"
    assert body["max_bytes"] == MAX_BYTES
    assert clean_objects.objects == {}


def test_empty_file_is_rejected(client, headers):
    response = client.post(
        "/api/site-admin/media",
        files=files_payload(b"", "empty.jpg", "image/jpeg"),
        data={"alt_text": "空文件"},
        headers=headers,
    )
    assert response.status_code == 422
    assert response.json()["code"] == "file_empty"


def test_alt_text_is_required(client, headers):
    response = client.post(
        "/api/site-admin/media",
        files=files_payload(make_jpeg(60, 40), "photo.jpg", "image/jpeg"),
        data={"alt_text": "   "},
        headers=headers,
    )
    assert response.status_code == 422
    assert response.json()["code"] == "alt_text_required"


def test_alt_text_length_boundary(client, headers):
    sixty = "园" * 60
    ok = client.post(
        "/api/site-admin/media",
        files=files_payload(make_jpeg(640, 480), "ok.jpg", "image/jpeg"),
        data={"alt_text": sixty},
        headers=headers,
    )
    assert ok.status_code == 201, ok.text
    assert ok.json()["alt_text"] == sixty

    too_long = client.post(
        "/api/site-admin/media",
        files=files_payload(make_jpeg(640, 480), "too-long.jpg", "image/jpeg"),
        data={"alt_text": "园" * 61},
        headers=headers,
    )
    assert too_long.status_code == 422
    body = too_long.json()
    assert body["code"] == "alt_text_too_long"
    assert body["length"] == 61
    assert body["max_chars"] == 60


def test_role_header_is_enforced(client):
    response = client.post(
        "/api/site-admin/media",
        files=files_payload(make_jpeg(80, 60), "photo.jpg", "image/jpeg"),
        data={"alt_text": "无权限"},
        headers={"X-Roles": "crm_sales"},
    )
    assert response.status_code == 403
    assert response.json()["code"] == "forbidden"


def test_missing_role_header_is_rejected(client, headers):
    """漏带 X-Roles 不能等于放行：身份必须由网关注入。三个接口一致。"""
    response = client.post(
        "/api/site-admin/media",
        files=files_payload(make_jpeg(80, 60), "photo.jpg", "image/jpeg"),
        data={"alt_text": "没带角色头"},
    )
    assert response.status_code == 403
    assert response.json()["code"] == "forbidden"
    assert response.json()["required_role"] == "site_admin"

    listing = client.get("/api/site-admin/media")
    assert listing.status_code == 403

    # DELETE 是最有破坏性的接口，同样不能漏带角色就放行；且 403 后记录必须还在
    created = client.post(
        "/api/site-admin/media",
        files=files_payload(make_jpeg(90, 70), "delete-me.jpg", "image/jpeg"),
        data={"alt_text": "删除鉴权用例"},
        headers=headers,
    )
    assert created.status_code == 201, created.text
    media_id = created.json()["id"]
    deleted = client.delete(f"/api/site-admin/media/{media_id}")
    assert deleted.status_code == 403
    assert deleted.json()["code"] == "forbidden"

    still_there = client.get(
        "/api/site-admin/media", params={"page_size": 100}, headers=headers
    ).json()
    assert media_id in [item["id"] for item in still_there["items"]]


def test_corrupt_jpeg_with_valid_magic_is_rejected(client, headers):
    corrupt = b"\xff\xd8\xff\xe0" + b"broken-payload" * 8
    response = client.post(
        "/api/site-admin/media",
        files=files_payload(corrupt, "broken.jpg", "image/jpeg"),
        data={"alt_text": "损坏文件"},
        headers=headers,
    )
    assert response.status_code == 415
    assert response.json()["code"] == "image_decode_failed"


def test_response_never_leaks_bucket_or_endpoint(client, headers, gps_jpeg, settings):
    response = client.post(
        "/api/site-admin/media",
        files=files_payload(gps_jpeg, "hero.jpg", "image/jpeg"),
        data={"alt_text": "不泄露桶地址"},
        headers=headers,
    )
    assert response.status_code == 201
    raw = response.text
    assert settings.s3_bucket not in raw
    assert "127.0.0.1" not in raw
    assert settings.s3_endpoint not in raw
    assert "/media/" in raw


def test_healthz(client):
    response = client.get("/healthz")
    assert response.status_code == 200
    assert response.json()["status"] == "ok"


def test_png_with_alpha_keeps_transparency(client, headers):
    payload = make_png(1200, 900, alpha=True)
    response = client.post(
        "/api/site-admin/media",
        files=files_payload(payload, "logo.png", "image/png"),
        data={"alt_text": "带透明背景的 logo"},
        headers=headers,
    )
    assert response.status_code == 201, response.text
    with Image.open(io.BytesIO(payload)) as image:
        assert image.mode == "RGBA"
