"""测试用的 S3 兼容端点替身。

它不是 mock 掉网络：起真实 HTTP 服务（uvicorn，127.0.0.1 随机端口），逐字节复核
SigV4 签名与 x-amz-content-sha256，签名不对就 403，所以「客户端签名正确、请求体完整」
是被真实验证过的；生产换成客户自有 S3 网关时，客户端代码一行不改。
"""

from __future__ import annotations

import hashlib
import hmac
import socket
import threading
import time
from dataclasses import dataclass

import uvicorn
from fastapi import FastAPI, Request, Response

ALGORITHM = "AWS4-HMAC-SHA256"


def _sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


@dataclass
class FakeObject:
    body: bytes
    content_type: str


class FakeS3:
    def __init__(
        self,
        *,
        access_key_id: str = "test-access-key",
        secret_access_key: str = "test-secret-key",
        region: str = "cn-north-1",
        bucket: str = "media-test",
    ) -> None:
        self.access_key_id = access_key_id
        self.secret_access_key = secret_access_key
        self.region = region
        self.bucket = bucket
        self.objects: dict[str, FakeObject] = {}
        self.signed_requests: list[dict[str, str]] = []
        self.rejected: list[str] = []
        self._server: uvicorn.Server | None = None
        self._thread: threading.Thread | None = None
        self.port = _free_port()
        self.app = self._build_app()

    # ------------------------------------------------------------------ 生命周期
    def start(self) -> "FakeS3":
        config = uvicorn.Config(self.app, host="127.0.0.1", port=self.port, log_level="warning", access_log=False)
        self._server = uvicorn.Server(config)
        self._thread = threading.Thread(target=self._server.run, name="fake-s3", daemon=True)
        self._thread.start()
        deadline = time.time() + 15
        while time.time() < deadline:
            if self._server.started:
                return self
            if self._thread.is_alive() is False:
                break
            time.sleep(0.05)
        raise RuntimeError("本地 S3 替身未能在 15s 内启动")

    def stop(self) -> None:
        if self._server is not None:
            self._server.should_exit = True
        if self._thread is not None:
            self._thread.join(timeout=10)
        self._server = None
        self._thread = None

    @property
    def endpoint(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def reset(self) -> None:
        self.objects.clear()
        self.signed_requests.clear()
        self.rejected.clear()

    # ------------------------------------------------------------------ 验签
    def verify(self, request: Request, body: bytes, raw_path: str) -> tuple[bool, str]:
        authorization = request.headers.get("authorization", "")
        if not authorization.startswith(ALGORITHM + " "):
            return False, "algorithm"
        fields: dict[str, str] = {}
        for chunk in authorization[len(ALGORITHM) + 1 :].split(","):
            if "=" in chunk:
                name, value = chunk.split("=", 1)
                fields[name.strip()] = value.strip()
        credential = fields.get("Credential", "")
        signed_headers = fields.get("SignedHeaders", "")
        signature = fields.get("Signature", "")
        try:
            access_key, datestamp, region, service, terminator = credential.split("/")
        except ValueError:
            return False, "credential"
        if access_key != self.access_key_id:
            return False, "access_key"
        if region != self.region or service != "s3" or terminator != "aws4_request":
            return False, "scope"
        if not signed_headers or not signature:
            return False, "authorization_fields"

        payload_hash = request.headers.get("x-amz-content-sha256", "")
        if payload_hash != _sha256_hex(body):
            return False, "payload_hash"

        header_values = {}
        for name in signed_headers.split(";"):
            header_values[name] = request.headers.get(name, "")
        canonical_headers = "".join(f"{name}:{header_values[name]}\n" for name in signed_headers.split(";"))
        canonical_request = "\n".join(
            [request.method, raw_path, "", canonical_headers, signed_headers, payload_hash]
        )
        scope = f"{datestamp}/{self.region}/s3/aws4_request"
        string_to_sign = "\n".join(
            [ALGORITHM, request.headers.get("x-amz-date", ""), scope, _sha256_hex(canonical_request.encode())]
        )
        key = ("AWS4" + self.secret_access_key).encode()
        for part in (datestamp, self.region, "s3", "aws4_request"):
            key = hmac.new(key, part.encode(), hashlib.sha256).digest()
        expected = hmac.new(key, string_to_sign.encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(expected, signature):
            return False, "signature"
        return True, "ok"

    # ------------------------------------------------------------------ 路由
    def _build_app(self) -> FastAPI:
        app = FastAPI(title="fake-s3")

        @app.post("/_admin/reset")
        def reset() -> dict[str, int]:
            self.reset()
            return {"ok": 1}

        @app.get("/_admin/objects")
        def list_objects() -> dict[str, list[dict[str, str | int]]]:
            return {
                "objects": [
                    {
                        "key": key,
                        "size": len(obj.body),
                        "content_type": obj.content_type,
                        "etag": hashlib.md5(obj.body).hexdigest(),
                    }
                    for key, obj in sorted(self.objects.items())
                ]
            }

        @app.get("/_admin/rejected")
        def list_rejected() -> dict[str, list[str]]:
            return {"rejected": list(self.rejected)}

        @app.put("/{bucket}/{key:path}")
        async def put_object(bucket: str, key: str, request: Request) -> Response:
            body = await request.body()
            ok, reason = self.verify(request, body, request.scope["raw_path"].decode())
            if not ok:
                self.rejected.append(reason)
                return Response(status_code=403, content=f"signature rejected: {reason}")
            if bucket != self.bucket:
                return Response(status_code=404, content="no such bucket")
            self.objects[key] = FakeObject(body=body, content_type=request.headers.get("content-type", ""))
            self.signed_requests.append({"method": "PUT", "key": key, "bucket": bucket, "reason": reason})
            return Response(status_code=200, headers={"ETag": hashlib.md5(body).hexdigest()})

        @app.get("/{bucket}/{key:path}")
        async def get_object(bucket: str, key: str, request: Request) -> Response:
            body = b""
            ok, reason = self.verify(request, body, request.scope["raw_path"].decode())
            if not ok:
                self.rejected.append(reason)
                return Response(status_code=403, content=f"signature rejected: {reason}")
            obj = self.objects.get(key)
            if obj is None or bucket != self.bucket:
                return Response(status_code=404)
            return Response(
                content=obj.body,
                media_type=obj.content_type,
                headers={"ETag": hashlib.md5(obj.body).hexdigest()},
            )

        @app.head("/{bucket}/{key:path}")
        async def head_object(bucket: str, key: str, request: Request) -> Response:
            ok, reason = self.verify(request, b"", request.scope["raw_path"].decode())
            if not ok:
                self.rejected.append(reason)
                return Response(status_code=403)
            obj = self.objects.get(key)
            if obj is None or bucket != self.bucket:
                return Response(status_code=404)
            return Response(
                status_code=200,
                headers={
                    "Content-Type": obj.content_type,
                    "Content-Length": str(len(obj.body)),
                    "ETag": hashlib.md5(obj.body).hexdigest(),
                },
            )

        @app.delete("/{bucket}/{key:path}")
        async def delete_object(bucket: str, key: str, request: Request) -> Response:
            ok, reason = self.verify(request, b"", request.scope["raw_path"].decode())
            if not ok:
                self.rejected.append(reason)
                return Response(status_code=403)
            self.objects.pop(key, None)
            return Response(status_code=204)

        return app


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])
