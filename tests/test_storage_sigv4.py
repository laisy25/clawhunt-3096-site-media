"""对象存储客户端：SigV4 签名被端点真实复核、读写删往返、对外路径映射。"""

from __future__ import annotations

import hashlib

import pytest

from app.storage import S3Storage, StorageError


def test_signature_and_payload_are_verified_by_endpoint(settings, storage, clean_objects):
    payload = b"hello-s3-object" * 10
    key = "media/probe/signature-check.bin"
    storage.put_object(key, payload, "application/octet-stream")

    stored = clean_objects.objects[key]
    assert stored.body == payload
    assert stored.content_type == "application/octet-stream"
    assert clean_objects.rejected == []
    assert clean_objects.signed_requests[-1]["method"] == "PUT"


def test_wrong_secret_is_rejected_with_403(settings, clean_objects):
    bad = S3Storage(
        endpoint=settings.s3_endpoint,
        bucket=settings.s3_bucket,
        access_key_id=settings.s3_access_key_id,
        secret_access_key="wrong-secret",
        region=settings.s3_region,
        timeout=5,
    )
    try:
        with pytest.raises(StorageError) as excinfo:
            bad.put_object("media/probe/bad-signature.bin", b"x", "application/octet-stream")
        assert excinfo.value.status_code == 403
        assert clean_objects.objects == {}
        assert "signature" in clean_objects.rejected
    finally:
        bad.close()


def test_get_head_delete_roundtrip(settings, storage, clean_objects):
    key = "media/probe/roundtrip.webp"
    body = b"RIFF\x00\x00\x00\x00WEBPVP8 " + b"\x11" * 32
    storage.put_object(key, body, "image/webp")

    head = storage.head_object(key)
    assert head is not None
    assert head["content_length"] == str(len(body))
    assert head["content_type"] == "image/webp"
    assert head["etag"].strip('"') == hashlib.md5(body).hexdigest()

    assert storage.get_object(key) == body

    storage.delete_object(key)
    assert storage.head_object(key) is None
    # 删除不存在的对象不报错（S3 语义）
    storage.delete_object(key)


def test_public_path_maps_bucket_prefix_to_site_domain_path(settings, storage):
    key = "media/org/site/media-id/480w.webp"
    assert storage.public_path(key) == "/media/org/site/media-id/480w.webp"
    assert settings.public_url(storage.public_path(key)) == (
        "https://www.member-space.test/media/org/site/media-id/480w.webp"
    )


def test_public_path_is_relative_when_no_site_domain_configured(settings, storage):
    relative = type(settings)(
        database_url=settings.database_url,
        s3_endpoint=settings.s3_endpoint,
        s3_bucket=settings.s3_bucket,
        s3_access_key_id=settings.s3_access_key_id,
        s3_secret_access_key=settings.s3_secret_access_key,
        s3_region=settings.s3_region,
        media_public_base_url="",
    )
    assert relative.public_url(storage.public_path("media/x/1w.webp")) == "/media/x/1w.webp"


def test_signature_differs_for_different_payloads(storage):
    _, first = storage.signed_headers("PUT", "media/a.bin", b"one", content_type="text/plain")
    _, second = storage.signed_headers("PUT", "media/a.bin", b"two", content_type="text/plain")
    assert first["authorization"] != second["authorization"]
    assert first["x-amz-content-sha256"] != second["x-amz-content-sha256"]
    assert "x-amz-date" in first
    assert "content-type;host;x-amz-content-sha256;x-amz-date" == _signed_headers(first)


def _signed_headers(headers: dict[str, str]) -> str:
    authorization = headers["authorization"]
    return authorization.split("SignedHeaders=")[1].split(",")[0]
