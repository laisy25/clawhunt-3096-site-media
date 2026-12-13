"""接口契约：三个接口存在、方法正确、错误模型统一、对外 URL 前缀可配置。"""

from __future__ import annotations

from dataclasses import replace

from fastapi.testclient import TestClient

from app.api import create_app
from tests.conftest import files_payload, make_jpeg


def test_openapi_exposes_exactly_the_three_media_endpoints(client):
    schema = client.get("/openapi.json").json()
    paths = schema["paths"]
    assert set(paths) == {
        "/api/site-admin/media",
        "/api/site-admin/media/{media_id}",
        "/healthz",
    }
    assert set(paths["/api/site-admin/media"]) == {"post", "get"}
    assert set(paths["/api/site-admin/media/{media_id}"]) == {"delete"}


def test_error_payload_shape_is_uniform(client, headers):
    response = client.post(
        "/api/site-admin/media",
        files=files_payload(b"not an image", "x.png", "image/png"),
        data={"alt_text": "x"},
        headers=headers,
    )
    assert response.status_code == 415
    body = response.json()
    assert set(body) >= {"code", "message"}
    assert isinstance(body["code"], str) and isinstance(body["message"], str)


def test_bad_identity_header_is_rejected(client):
    response = client.post(
        "/api/site-admin/media",
        files=files_payload(make_jpeg(80, 60), "x.jpg", "image/jpeg"),
        data={"alt_text": "x"},
        headers={"X-Org-Id": "not-a-uuid", "X-Roles": "site_admin"},
    )
    assert response.status_code == 422
    assert response.json()["code"] == "bad_identity_header"


def test_list_escapes_sql_like_wildcards(client, headers):
    for name in ("promo-100%.jpg", "promo-100x.jpg"):
        response = client.post(
            "/api/site-admin/media",
            files=files_payload(make_jpeg(300, 200), name, "image/jpeg"),
            data={"alt_text": "通配符转义"},
            headers=headers,
        )
        assert response.status_code == 201, response.text

    percent = client.get("/api/site-admin/media", params={"file_name": "100%"}, headers=headers)
    assert percent.status_code == 200
    assert percent.json()["total"] == 1
    assert percent.json()["items"][0]["file_name"] == "promo-100%.jpg"

    underscore = client.get("/api/site-admin/media", params={"file_name": "100_"}, headers=headers)
    assert underscore.json()["total"] == 0


def test_public_media_prefix_from_settings_is_used(
    settings, session_factory, storage, clean_objects, headers
):
    """MEDIA_PUBLIC_PREFIX 必须真的生效：换前缀只改配置，对象 key 不动。"""
    custom = replace(settings, media_public_prefix="/static")
    client = TestClient(create_app(custom, session_factory, storage))
    response = client.post(
        "/api/site-admin/media",
        files=files_payload(make_jpeg(800, 600), "prefix.jpg", "image/jpeg"),
        data={"alt_text": "自定义公开前缀"},
        headers=headers,
    )
    assert response.status_code == 201, response.text
    body = response.json()
    expected = "https://www.member-space.test/static/"
    assert body["url"].startswith(expected), body["url"]
    for variant in body["variants"]:
        assert variant["url"].startswith(expected), variant["url"]
    # 对象 key 仍是桶内的 media/ 前缀（反向代理映射不受影响）
    assert any(key.startswith("media/") for key in clean_objects.objects)
    # 默认配置不受影响
    assert settings.media_public_prefix == "/media"
