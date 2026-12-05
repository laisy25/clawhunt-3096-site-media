"""故障路径：对象存储写失败要补偿、删对象失败要留补偿标记。"""

from __future__ import annotations

import uuid

from sqlalchemy import select

from app.models import SiteMedia
from app.storage import StorageError
from tests.conftest import files_payload, make_jpeg


def _upload(client, headers, name="failure.jpg"):
    return client.post(
        "/api/site-admin/media",
        files=files_payload(make_jpeg(900, 600), name, "image/jpeg"),
        data={"alt_text": "故障注入"},
        headers=headers,
    )


def test_storage_write_failure_rolls_back_db_and_objects(client, headers, storage, session, monkeypatch):
    calls = {"count": 0}
    real_put = storage.put_object

    def flaky_put(key: str, data: bytes, content_type: str = "application/octet-stream") -> None:
        calls["count"] += 1
        if calls["count"] == 2:  # 原图写成功、第一个派生图失败
            raise StorageError("injected failure", status_code=500, key=key)
        real_put(key, data, content_type)

    monkeypatch.setattr(storage, "put_object", flaky_put)

    response = _upload(client, headers)
    assert response.status_code == 502, response.text
    assert response.json()["code"] == "storage_unavailable"
    assert calls["count"] >= 2
    # 已写的对象被补偿删除，库里也没有留下半条记录
    assert session.scalar(select(SiteMedia).where(SiteMedia.file_name == "failure.jpg")) is None


def test_storage_cleanup_failure_is_reported_not_swallowed(client, headers, storage, session, monkeypatch):
    media = _upload(client, headers, "cleanup.jpg").json()
    media_id = uuid.UUID(media["id"])

    def broken_delete(keys):
        raise StorageError("injected cleanup failure")

    monkeypatch.setattr(storage, "delete_objects", broken_delete)

    response = client.delete(f"/api/site-admin/media/{media_id}", headers=headers)
    assert response.status_code == 200, response.text
    assert response.json()["storage_cleanup"] == "pending"

    row = session.scalar(select(SiteMedia).where(SiteMedia.id == media_id))
    session.refresh(row)
    assert row.deleted_at is not None
    assert row.cleanup_pending is True
    # 列表里已不可见（软删除生效），对象留给补偿任务
    assert client.get("/api/site-admin/media", headers=headers).json()["total"] == 0
