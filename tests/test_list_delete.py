"""列表筛选分页、删除保护（验收 3）、软删除、引用计数对账、站点隔离。"""

from __future__ import annotations

import uuid

from sqlalchemy import select

from app.models import SiteMedia, SiteMediaUsage
from tests.conftest import files_payload, make_jpeg, make_png, make_webp


def _key(media_url: str) -> str:
    return media_url[len("https://www.member-space.test/") :]


def _upload(client, headers, payload, name, content_type, alt="官网图片"):
    response = client.post(
        "/api/site-admin/media",
        files=files_payload(payload, name, content_type),
        data={"alt_text": alt},
        headers=headers,
    )
    assert response.status_code == 201, response.text
    return response.json()


def test_list_filters_by_file_name_and_mime(client, headers):
    _upload(client, headers, make_png(1200, 900), "banner-spring.png", "image/png")
    _upload(client, headers, make_jpeg(1600, 1200), "hero-spring.jpg", "image/jpeg")
    _upload(client, headers, make_webp(2000, 1500), "product-detail.webp", "image/webp")

    by_name = client.get("/api/site-admin/media", params={"file_name": "spring"}, headers=headers)
    assert by_name.status_code == 200
    assert by_name.json()["total"] == 2
    assert {item["file_name"] for item in by_name.json()["items"]} == {"banner-spring.png", "hero-spring.jpg"}

    by_mime = client.get("/api/site-admin/media", params={"mime": "image/png"}, headers=headers)
    assert by_mime.json()["total"] == 1
    assert by_mime.json()["items"][0]["mime_type"] == "image/png"

    combined = client.get(
        "/api/site-admin/media", params={"file_name": "spring", "mime": "image/jpeg"}, headers=headers
    )
    assert combined.json()["total"] == 1


def test_list_pagination(client, headers):
    for index in range(5):
        _upload(client, headers, make_jpeg(900 + index, 700), f"page-{index}.jpg", "image/jpeg")

    first = client.get("/api/site-admin/media", params={"page": 1, "page_size": 2}, headers=headers).json()
    assert first["total"] == 5
    assert first["pages"] == 3
    assert first["page"] == 1
    assert len(first["items"]) == 2

    last = client.get("/api/site-admin/media", params={"page": 3, "page_size": 2}, headers=headers).json()
    assert len(last["items"]) == 1

    seen = set()
    for page in (1, 2, 3):
        payload = client.get(
            "/api/site-admin/media", params={"page": page, "page_size": 2}, headers=headers
        ).json()
        seen.update(item["id"] for item in payload["items"])
    assert len(seen) == 5


def test_list_rejects_unknown_mime_filter(client, headers):
    response = client.get("/api/site-admin/media", params={"mime": "image/gif"}, headers=headers)
    assert response.status_code == 422
    assert response.json()["code"] == "mime_filter_unsupported"


def test_duplicate_content_is_deduplicated(client, headers, clean_objects):
    payload = make_jpeg(1000, 750)
    first = _upload(client, headers, payload, "same.jpg", "image/jpeg")
    objects_after_first = len(clean_objects.objects)
    second = _upload(client, headers, payload, "same-again.jpg", "image/jpeg")

    assert second["id"] == first["id"]
    assert second["deduplicated"] is True
    assert first["deduplicated"] is False
    assert len(clean_objects.objects) == objects_after_first


def test_storage_keys_follow_the_documented_layout(client, headers, clean_objects, settings):
    media = _upload(client, headers, make_jpeg(900, 600), "layout.jpg", "image/jpeg")
    prefix = f"media/{settings.default_org_id}/{settings.default_site_id}/{media['id']}"
    assert _key(media["url"]) == f"{prefix}/original.jpg"
    keys = sorted(clean_objects.objects)
    assert f"{prefix}/480w.webp" in keys
    assert f"{prefix}/900w.webp" in keys
    assert all(key.startswith(f"{prefix}/") for key in keys)


def test_delete_referenced_media_returns_409_with_pages(client, headers, service, session, actor, clean_objects):
    """验收 3：被引用的媒体删除返回 409，并列出引用页面。"""
    media = _upload(client, headers, make_jpeg(1600, 1200), "referenced.jpg", "image/jpeg")
    media_id = uuid.UUID(media["id"])
    objects_before = set(clean_objects.objects)

    page_a = uuid.uuid4()
    page_b = uuid.uuid4()
    first = service.attach_usage(
        session,
        actor=actor,
        media_id=media_id,
        page_id=page_a,
        page_slug="about-us",
        page_title="关于我们",
        block_key="hero",
    )
    service.attach_usage(
        session,
        actor=actor,
        media_id=media_id,
        page_id=page_b,
        page_slug="contact",
        page_title="联系我们",
        block_key="banner",
    )

    response = client.delete(f"/api/site-admin/media/{media_id}", headers=headers)
    assert response.status_code == 409, response.text
    body = response.json()
    assert body["code"] == "media_in_use"
    assert body["usage_count"] == 2
    titles = {ref["page_title"] for ref in body["references"]}
    assert titles == {"关于我们", "联系我们"}
    for ref in body["references"]:
        assert ref["page_slug"] in {"about-us", "contact"}
        assert ref["block_key"] in {"hero", "banner"}
        assert ref["url"].startswith("https://www.member-space.test/")

    # 409 之后图还在，且列表里 usage_count 是 2
    assert set(clean_objects.objects) == objects_before, "409 不能先删对象"
    listing = client.get("/api/site-admin/media", headers=headers).json()
    assert listing["total"] == 1
    assert listing["items"][0]["usage_count"] == 2

    # 解除一处引用后仍是 409；全部解除才能删
    service.detach_usage(session, actor=actor, data_id=first.id)
    still = client.delete(f"/api/site-admin/media/{media_id}", headers=headers)
    assert still.status_code == 409
    assert still.json()["usage_count"] == 1


def test_delete_unreferenced_media_soft_deletes_and_cleans_objects(
    client, headers, service, session, actor, clean_objects
):
    media = _upload(client, headers, make_jpeg(1600, 1200), "orphan.jpg", "image/jpeg")
    media_id = uuid.UUID(media["id"])
    keys_before = set(clean_objects.objects)
    assert len(keys_before) == 1 + len(media["variants"])

    response = client.delete(f"/api/site-admin/media/{media_id}", headers=headers)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["storage_cleanup"] == "done"
    assert body["removed_variants"] == len(media["variants"])

    row = session.scalar(select(SiteMedia).where(SiteMedia.id == media_id))
    session.refresh(row)
    assert row.deleted_at is not None
    assert clean_objects.objects == {}
    assert client.get("/api/site-admin/media", headers=headers).json()["total"] == 0

    again = client.delete(f"/api/site-admin/media/{media_id}", headers=headers)
    assert again.status_code == 404
    assert again.json()["code"] == "media_not_found"


def test_deleted_media_no_longer_blocks_new_upload_of_same_file(client, headers):
    payload = make_jpeg(800, 600)
    first = _upload(client, headers, payload, "reuse.jpg", "image/jpeg")
    client.delete(f"/api/site-admin/media/{first['id']}", headers=headers)
    second = _upload(client, headers, payload, "reuse.jpg", "image/jpeg")
    assert second["id"] != first["id"]
    assert second["deduplicated"] is False


def test_usage_count_reconcile_repairs_drift(client, headers, service, session, actor):
    media = _upload(client, headers, make_jpeg(900, 600), "drift.jpg", "image/jpeg")
    media_id = uuid.UUID(media["id"])

    # 绕过服务直接插引用行，模拟历史数据/直接改库造成的计数漂移
    session.add(
        SiteMediaUsage(
            org_id=actor.org_id,
            site_id=actor.site_id,
            media_id=media_id,
            page_id=uuid.uuid4(),
            page_slug="join-us",
            page_title="加入我们",
            block_key="gallery",
            created_by="legacy",
            updated_by="legacy",
        )
    )
    session.commit()
    assert session.scalar(select(SiteMedia.usage_count).where(SiteMedia.id == media_id)) == 0

    assert service.recompute_usage_counts(session) == 1
    assert session.scalar(select(SiteMedia.usage_count).where(SiteMedia.id == media_id)) == 1

    response = client.delete(f"/api/site-admin/media/{media_id}", headers=headers)
    assert response.status_code == 409
    assert response.json()["references"][0]["page_title"] == "加入我们"


def test_site_scope_isolates_records(client, headers):
    media = _upload(client, headers, make_jpeg(900, 600), "scoped.jpg", "image/jpeg")
    other_site = dict(headers)
    other_site["X-Site-Id"] = str(uuid.uuid4())

    assert client.get("/api/site-admin/media", headers=other_site).json()["total"] == 0
    response = client.delete(f"/api/site-admin/media/{media['id']}", headers=other_site)
    assert response.status_code == 404


def test_attach_usage_is_idempotent(client, headers, service, session, actor):
    media = _upload(client, headers, make_jpeg(900, 600), "idem.jpg", "image/jpeg")
    media_id = uuid.UUID(media["id"])
    page_id = uuid.uuid4()
    for _ in range(2):
        service.attach_usage(
            session,
            actor=actor,
            media_id=media_id,
            page_id=page_id,
            page_slug="index",
            page_title="首页",
            block_key="hero",
        )
    assert session.scalar(select(SiteMedia.usage_count).where(SiteMedia.id == media_id)) == 1
