"""接口契约：三个接口存在、方法正确、错误模型统一。"""

from __future__ import annotations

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
