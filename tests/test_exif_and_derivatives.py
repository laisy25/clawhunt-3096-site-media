"""EXIF/GPS 清洗、尺寸档位、EXIF 方向、裁剪。

验收 1：带 GPS 的 JPG 上传后，所有输出（原图 + 每个派生图）都读不到 GPS 字段。
验收 2：800px 原图只出 480 与 800 两档，不出现 960 及以上。
"""

from __future__ import annotations

import io

from PIL import Image

from app.imaging import plan_widths
from tests.conftest import GPS_IFD_TAG, exif_tags, files_payload, gps_ifd, image_size, make_jpeg


def _key_from_url(url: str) -> str:
    prefix = "https://www.member-space.test/"
    assert url.startswith(prefix), url
    return url[len(prefix) :]


def _upload(client, headers, payload: bytes, name: str, content_type: str, alt: str = "样图"):
    return client.post(
        "/api/site-admin/media",
        files=files_payload(payload, name, content_type),
        data={"alt_text": alt},
        headers=headers,
    )


def test_gps_and_all_exif_removed_from_every_output(client, headers, storage, gps_jpeg):
    """验收 1。"""
    response = _upload(client, headers, gps_jpeg, "gps.jpg", "image/jpeg")
    assert response.status_code == 201, response.text
    body = response.json()

    keys = [_key_from_url(body["url"])] + [_key_from_url(item["url"]) for item in body["variants"]]
    assert len(keys) == 1 + len(body["variants"])
    for key in keys:
        raw = storage.get_object(key)
        assert gps_ifd(raw) == {}, f"{key} 仍能读出 GPS"
        assert GPS_IFD_TAG not in exif_tags(raw), f"{key} 仍带 GPS IFD 指针"
        assert exif_tags(raw) == {}, f"{key} 仍带 EXIF"
        assert b"KeepTidyCam" not in raw, f"{key} 仍残留相机厂商字符串"
        with Image.open(io.BytesIO(raw)) as image:
            assert "exif" not in image.info


def test_width_800_generates_480_and_800_only(client, headers, jpeg_800):
    """验收 2。"""
    response = _upload(client, headers, jpeg_800, "plain-800.jpg", "image/jpeg")
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["width"] == 800
    widths = [variant["width"] for variant in body["variants"]]
    assert widths == [480, 800]
    assert 960 not in widths and 1440 not in widths and 1920 not in widths
    assert body["variants"][0]["height"] == 360
    assert body["variants"][1]["height"] == 600


def test_small_image_is_never_upscaled(client, headers):
    response = _upload(client, headers, make_jpeg(400, 300), "small.jpg", "image/jpeg")
    assert response.status_code == 201
    widths = [variant["width"] for variant in response.json()["variants"]]
    assert widths == [400]


def test_large_image_generates_the_four_named_widths(client, headers):
    response = _upload(client, headers, make_jpeg(2400, 1800), "large.jpg", "image/jpeg")
    assert response.status_code == 201
    assert [variant["width"] for variant in response.json()["variants"]] == [480, 960, 1440, 1920]


def test_exif_orientation_is_applied_before_resizing(client, headers):
    # orientation=6：显示时顺时针转 90°，1600x800 应变成 800x1600
    payload = make_jpeg(1600, 800, orientation=6)
    response = _upload(client, headers, payload, "rotated.jpg", "image/jpeg")
    assert response.status_code == 201, response.text
    body = response.json()
    assert (body["width"], body["height"]) == (800, 1600)
    variants = body["variants"]
    assert [(item["width"], item["height"]) for item in variants] == [(480, 960), (800, 1600)]


def test_crop_is_applied_before_generating_derivatives(client, headers, storage):
    response = client.post(
        "/api/site-admin/media",
        files=files_payload(make_jpeg(1600, 1200), "crop.jpg", "image/jpeg"),
        data={"alt_text": "裁剪样图", "x": "100", "y": "100", "width": "600", "height": "400"},
        headers=headers,
    )
    assert response.status_code == 201, response.text
    body = response.json()
    assert (body["width"], body["height"]) == (600, 400)
    assert [(item["width"], item["height"]) for item in body["variants"]] == [(480, 320), (600, 400)]
    for variant in body["variants"]:
        raw = storage.get_object(_key_from_url(variant["url"]))
        assert image_size(raw) == (variant["width"], variant["height"])


def test_crop_out_of_bounds_is_rejected(client, headers, clean_objects):
    response = client.post(
        "/api/site-admin/media",
        files=files_payload(make_jpeg(800, 600), "crop-bad.jpg", "image/jpeg"),
        data={"alt_text": "越界裁剪", "x": "700", "y": "0", "width": "400", "height": "200"},
        headers=headers,
    )
    assert response.status_code == 422
    body = response.json()
    assert body["code"] == "crop_out_of_bounds"
    assert body["crop"] == {"x": 700, "y": 0, "width": 400, "height": 200}
    assert clean_objects.objects == {}


def test_partial_crop_parameters_are_rejected(client, headers):
    response = client.post(
        "/api/site-admin/media",
        files=files_payload(make_jpeg(800, 600), "crop-partial.jpg", "image/jpeg"),
        data={"alt_text": "只给两个参数", "x": "10", "width": "300"},
        headers=headers,
    )
    assert response.status_code == 422
    body = response.json()
    assert body["code"] == "crop_incomplete"


def test_negative_crop_origin_is_rejected(client, headers):
    response = client.post(
        "/api/site-admin/media",
        files=files_payload(make_jpeg(800, 600), "crop-negative.jpg", "image/jpeg"),
        data={"alt_text": "负起点", "x": "-1", "y": "0", "width": "300", "height": "200"},
        headers=headers,
    )
    assert response.status_code == 422
    assert response.json()["code"] == "crop_invalid"


def test_plan_widths_contract():
    assert plan_widths(800) == (480, 800)
    assert plan_widths(1920) == (480, 960, 1440, 1920)
    assert plan_widths(2400) == (480, 960, 1440, 1920)
    assert plan_widths(400) == (400,)
    assert plan_widths(480) == (480,)
    assert plan_widths(1600) == (480, 960, 1440, 1600)
