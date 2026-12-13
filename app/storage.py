"""S3 兼容对象存储客户端封装（路径式寻址 + SigV4 签名）。

为什么不用 boto3：
- 客户是私有化部署、S3 兼容网关（MinIO / 云厂商 OSS-S3 网关），只需要 PUT/GET/HEAD/DELETE；
- 只依赖 httpx，行为可审计，签名过程完全在我们自己的代码里，测试可以对签名做逐字节复核；
- endpoint、桶名、access key、secret 全部来自环境变量，代码里没有默认值。

对外 URL 不在这里拼：写进库的 key 以 media/ 开头，反向代理把官网的 /media/* 映射到桶里的
media/*，浏览器看到的永远是官网域名，桶地址不进任何响应体。
"""

from __future__ import annotations

import hashlib
import hmac
from datetime import datetime, timezone
from urllib.parse import quote, urlparse

import httpx

ALGORITHM = "AWS4-HMAC-SHA256"
SERVICE = "s3"


class StorageError(RuntimeError):
    def __init__(self, message: str, *, status_code: int | None = None, key: str | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.key = key


def _sha256_hex(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


class S3Storage:
    """极简 S3 客户端：够用、可测、无隐含重试。"""

    def __init__(
        self,
        *,
        endpoint: str,
        bucket: str,
        access_key_id: str,
        secret_access_key: str,
        region: str = "cn-north-1",
        session_token: str | None = None,
        timeout: float = 10.0,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        raw_endpoint = endpoint if "://" in endpoint else f"http://{endpoint}"
        parsed = urlparse(raw_endpoint)
        if not parsed.netloc:
            raise StorageError(f"S3_ENDPOINT 非法：{endpoint!r}")
        self._scheme = parsed.scheme
        self._netloc = parsed.netloc
        self._base_path = parsed.path.rstrip("/")
        self._bucket = bucket
        self._access_key_id = access_key_id
        self._secret_access_key = secret_access_key
        self._region = region
        self._session_token = session_token
        # trust_env=False：绕过系统代理，内网/回环地址必须直连
        self._client = httpx.Client(timeout=timeout, trust_env=False, transport=transport)

    # ---------------------------------------------------------------- URL
    def _canonical_uri(self, key: str) -> str:
        return f"{self._base_path}/{self._bucket}/{quote(key, safe='/')}"

    def url_for(self, key: str) -> str:
        return f"{self._scheme}://{self._netloc}{self._canonical_uri(key)}"

    def public_path(self, key: str, prefix: str = "/media") -> str:
        """对象 key → 官网对外路径（默认 /media/...），反向代理负责转发到桶。

        桶内固定以 `media/` 打头，对外前缀由 MEDIA_PUBLIC_PREFIX 决定（默认 /media），
        所以换前缀只需要改配置，对象 key 与反向代理映射都不动。
        """
        tail = key.lstrip("/")
        if tail.startswith("media/"):
            tail = tail[len("media/") :]
        return f"{prefix.rstrip('/')}/{tail}"

    # ---------------------------------------------------------------- 签名
    def signed_headers(
        self,
        method: str,
        key: str,
        payload: bytes,
        *,
        content_type: str | None = None,
        now: datetime | None = None,
    ) -> tuple[str, dict[str, str]]:
        now = now or datetime.now(timezone.utc)
        amz_date = now.strftime("%Y%m%dT%H%M%SZ")
        datestamp = now.strftime("%Y%m%d")
        payload_hash = _sha256_hex(payload)

        headers = {
            "host": self._netloc,
            "x-amz-content-sha256": payload_hash,
            "x-amz-date": amz_date,
        }
        if content_type:
            headers["content-type"] = content_type
        if self._session_token:
            headers["x-amz-security-token"] = self._session_token

        signed_headers = ";".join(sorted(headers))
        canonical_headers = "".join(f"{name}:{headers[name]}\n" for name in sorted(headers))
        canonical_uri = self._canonical_uri(key)
        canonical_request = "\n".join(
            [method, canonical_uri, "", canonical_headers, signed_headers, payload_hash]
        )
        scope = f"{datestamp}/{self._region}/{SERVICE}/aws4_request"
        string_to_sign = "\n".join(
            [ALGORITHM, amz_date, scope, _sha256_hex(canonical_request.encode("utf-8"))]
        )

        key_bytes = ("AWS4" + self._secret_access_key).encode("utf-8")
        for part in (datestamp, self._region, SERVICE, "aws4_request"):
            key_bytes = hmac.new(key_bytes, part.encode("utf-8"), hashlib.sha256).digest()
        signature = hmac.new(key_bytes, string_to_sign.encode("utf-8"), hashlib.sha256).hexdigest()

        request_headers = dict(headers)
        request_headers["authorization"] = (
            f"{ALGORITHM} Credential={self._access_key_id}/{scope}, "
            f"SignedHeaders={signed_headers}, Signature={signature}"
        )
        return canonical_uri, request_headers

    # ---------------------------------------------------------------- 操作
    def put_object(self, key: str, data: bytes, content_type: str = "application/octet-stream") -> None:
        uri, headers = self.signed_headers("PUT", key, data, content_type=content_type)
        try:
            response = self._client.put(
                f"{self._scheme}://{self._netloc}{uri}", headers=headers, content=data
            )
        except httpx.HTTPError as exc:
            raise StorageError(f"对象存储不可达：{exc}", key=key) from exc
        if response.status_code not in (200, 201, 204):
            raise StorageError(
                f"上传对象失败（HTTP {response.status_code}）：{_snippet(response)}",
                status_code=response.status_code,
                key=key,
            )

    def get_object(self, key: str) -> bytes:
        uri, headers = self.signed_headers("GET", key, b"")
        try:
            response = self._client.get(f"{self._scheme}://{self._netloc}{uri}", headers=headers)
        except httpx.HTTPError as exc:
            raise StorageError(f"对象存储不可达：{exc}", key=key) from exc
        if response.status_code != 200:
            raise StorageError(
                f"读取对象失败（HTTP {response.status_code}）",
                status_code=response.status_code,
                key=key,
            )
        return response.content

    def head_object(self, key: str) -> dict[str, str] | None:
        uri, headers = self.signed_headers("HEAD", key, b"")
        try:
            response = self._client.head(f"{self._scheme}://{self._netloc}{uri}", headers=headers)
        except httpx.HTTPError as exc:
            raise StorageError(f"对象存储不可达：{exc}", key=key) from exc
        if response.status_code == 404:
            return None
        if response.status_code != 200:
            raise StorageError(
                f"探测对象失败（HTTP {response.status_code}）",
                status_code=response.status_code,
                key=key,
            )
        return {
            "content_type": response.headers.get("content-type", ""),
            "content_length": response.headers.get("content-length", ""),
            "etag": response.headers.get("etag", ""),
        }

    def delete_object(self, key: str) -> None:
        uri, headers = self.signed_headers("DELETE", key, b"")
        try:
            response = self._client.delete(f"{self._scheme}://{self._netloc}{uri}", headers=headers)
        except httpx.HTTPError as exc:
            raise StorageError(f"对象存储不可达：{exc}", key=key) from exc
        # S3 语义：删除不存在的对象也返回 204，这里同样容忍 404
        if response.status_code not in (200, 204, 404):
            raise StorageError(
                f"删除对象失败（HTTP {response.status_code}）",
                status_code=response.status_code,
                key=key,
            )

    def delete_objects(self, keys: list[str]) -> None:
        errors: list[str] = []
        for key in keys:
            try:
                self.delete_object(key)
            except StorageError as exc:
                errors.append(f"{key}: {exc}")
        if errors:
            raise StorageError("部分对象删除失败：" + "；".join(errors))

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> "S3Storage":
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()


def _snippet(response: httpx.Response) -> str:
    text = response.text.replace("\n", " ").strip()
    return text[:200] if text else "<empty>"
