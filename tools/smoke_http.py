"""真 HTTP 冒烟：真 PostgreSQL 16 + 真 HTTP 的 S3 替身 + uvicorn，四条验收逐条打一遍。

    python tools/smoke_http.py

与 pytest 的区别：pytest 走 TestClient（ASGI 进程内），这里起真正的 uvicorn 进程，用 httpx 发
multipart 请求，再回头从 S3 替身里取对象字节检查 EXIF，并真跑「上传 → 灌引用 → DELETE 409 →
解除引用 → DELETE 200」的完整链路。产物写入 `evidence/http-smoke.txt`。

跑完会 `pg_ctl stop -m immediate` 并删除临时数据目录，同时停掉 S3 替身与 uvicorn 进程。
"""

from __future__ import annotations

import io
import os
import platform
import re
import socket
import subprocess
import sys
import time
from importlib import metadata
from pathlib import Path
from urllib.parse import urlparse

import httpx

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from PIL import Image  # noqa: E402

from tests.fake_s3 import FakeS3  # noqa: E402
from tools.pg_local import DEFAULT_PG_BIN, PgServer  # noqa: E402

ORG = "11111111-1111-4111-8111-111111111111"
SITE = "22222222-2222-4222-8222-222222222222"
HEADERS = {"X-Org-Id": ORG, "X-Site-Id": SITE, "X-Actor-Id": "smoke.tester", "X-Roles": "site_admin"}
GPS_IFD_TAG = 0x8825
FAILURES: list[str] = []


def check(ok: bool, message: str) -> None:
    print(("PASS " if ok else "FAIL ") + message, flush=True)
    if not ok:
        FAILURES.append(message)


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def pg_banner() -> str:
    """按交付口径只写大版本（PostgreSQL 16），不写小版本号。"""
    exe = DEFAULT_PG_BIN / ("postgres.exe" if os.name == "nt" else "postgres")
    if not exe.exists():
        return f"未找到 {exe}"
    out = subprocess.run(
        [str(exe), "--version"], capture_output=True, text=True, encoding="utf-8", errors="replace"
    )
    raw = (out.stdout or out.stderr).strip()
    match = re.search(r"PostgreSQL\)?\s+(\d+)", raw)
    return f"PostgreSQL {match.group(1)}" if match else raw


def package_version(name: str) -> str:
    try:
        return metadata.version(name)
    except Exception:  # pragma: no cover
        return "missing"


def exif_report(raw: bytes) -> tuple[int, dict]:
    with Image.open(io.BytesIO(raw)) as image:
        tags = dict(image.getexif())
        gps = dict(image.getexif().get_ifd(GPS_IFD_TAG))
    return len(tags), gps


def decode_variants(body: dict) -> list[int]:
    return [item["width"] for item in body["variants"]]


def wait_ready(base: str, timeout: float = 40.0) -> None:
    deadline = time.time() + timeout
    last: Exception | None = None
    while time.time() < deadline:
        try:
            response = httpx.get(base + "/healthz", timeout=2, trust_env=False)
            if response.status_code == 200:
                return
        except httpx.HTTPError as exc:
            last = exc
        time.sleep(0.25)
    raise RuntimeError(f"uvicorn 未就绪：{last}")


def main() -> int:
    print("S4-SITE-036 · 真 HTTP 冒烟（真 uvicorn 进程 + 真 PostgreSQL 16 + 真 HTTP S3 替身）")
    print(f"环境：{platform.platform()} / Python {platform.python_version()}")
    print(f"数据库：{pg_banner()}")
    print(
        f"依赖：fastapi {package_version('fastapi')} / uvicorn {package_version('uvicorn')} "
        f"/ httpx {package_version('httpx')} / Pillow {package_version('pillow')}"
    )

    server = PgServer(database="media3096_smoke")
    fake: FakeS3 | None = None
    process: subprocess.Popen[bytes] | None = None
    log_path = ROOT / "var" / "uvicorn-smoke.log"
    log_file = None
    try:
        server.start()
        env = dict(
            os.environ,
            DATABASE_URL=server.sqlalchemy_dsn,
            S3_ENDPOINT="",
            PYTHONUTF8="1",
            PYTHONIOENCODING="utf-8",
        )
        print(f"\n临时实例：PostgreSQL 16 @ 127.0.0.1:{server.port}（数据目录跑完即删）")

        print("\n$ python -m alembic upgrade head", flush=True)
        completed = subprocess.run([sys.executable, "-m", "alembic", "upgrade", "head"], cwd=ROOT, env=env)
        check(completed.returncode == 0, f"alembic upgrade head rc={completed.returncode}")

        fake = FakeS3().start()
        port = free_port()
        base = f"http://127.0.0.1:{port}"
        env.update(
            S3_ENDPOINT=fake.endpoint,
            S3_BUCKET=fake.bucket,
            S3_ACCESS_KEY_ID=fake.access_key_id,
            S3_SECRET_ACCESS_KEY=fake.secret_access_key,
            S3_REGION=fake.region,
            MEDIA_PUBLIC_BASE_URL="https://www.member-space.test",
        )
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log_file = log_path.open("wb")
        process = subprocess.Popen(  # noqa: F841 - finally 里统一收尾
            [
                sys.executable,
                "-m",
                "uvicorn",
                "app.main:build_app",
                "--factory",
                "--host",
                "127.0.0.1",
                "--port",
                str(port),
                "--log-level",
                "warning",
            ],
            cwd=ROOT,
            env=env,
            stdout=log_file,
            stderr=subprocess.STDOUT,
        )
        wait_ready(base)
        print(f"\n$ uvicorn app.main:build_app --factory --port {port}  →  {base}/healthz 200")
        client = httpx.Client(base_url=base, timeout=30, trust_env=False)

        # ---------------------------------------------------------------- 验收 1
        gps_bytes = (ROOT / "samples" / "gps_1600x1200.jpg").read_bytes()
        response = client.post(
            "/api/site-admin/media",
            files={"file": ("gps_1600x1200.jpg", gps_bytes, "image/jpeg")},
            data={"alt_text": "园区大堂实景"},
            headers=HEADERS,
        )
        body = response.json()
        check(response.status_code == 201, f"上传带 GPS 的 JPG → {response.status_code}")
        widths = decode_variants(body)
        print(f"     原图 {body['width']}x{body['height']}，派生档位 {widths}")
        check(widths == [480, 960, 1440, 1600], f"1600px 原图的派生档位 = {widths}")
        urls = [body["url"]] + [item["url"] for item in body["variants"]]
        leaked = False
        for url in urls:
            key = urlparse(url).path.lstrip("/")
            stored = fake.objects.get(key)
            if stored is None:
                check(False, f"对象缺失 {key}")
                continue
            tags, gps = exif_report(stored.body)
            leaked = leaked or bool(tags) or bool(gps) or b"FictionalCam" in stored.body
            print(f"     {key.rsplit('/', 1)[-1]:<14} exif_tags={tags} gps={gps}")
        check(not leaked, f"验收 1：{len(urls)} 个对象（原图 + 全部派生图）都读不到 GPS/EXIF")

        # ---------------------------------------------------------------- 验收 2
        plain_800 = (ROOT / "samples" / "plain_800x600.jpg").read_bytes()
        response = client.post(
            "/api/site-admin/media",
            files={"file": ("plain_800x600.jpg", plain_800, "image/jpeg")},
            data={"alt_text": "标准园区图"},
            headers=HEADERS,
        )
        body_800 = response.json()
        check(response.status_code == 201, f"上传 800px 原图 → {response.status_code}")
        widths = decode_variants(body_800)
        print(f"     原图 {body_800['width']}x{body_800['height']}，派生档位 {widths}")
        check(widths == [480, 800], f"验收 2：800px 原图只出 {widths}，不出现 960 及以上")
        heights = [item["height"] for item in body_800["variants"]]
        check(heights == [360, 600], f"派生高度 {heights}")

        # ---------------------------------------------------------------- 验收 4
        before = len(fake.objects)
        response = client.post(
            "/api/site-admin/media",
            files={"file": ("fake.png", (ROOT / "samples" / "not_an_image.png").read_bytes(), "image/png")},
            data={"alt_text": "伪装成图片的文本"},
            headers=HEADERS,
        )
        body_text = response.json()
        check(response.status_code == 415, f"上传扩展名 .png、内容是文本的文件 → {response.status_code}")
        print(f"     code={body_text['code']} message={body_text['message']}")
        check(body_text["code"] == "image_magic_not_allowed", "验收 4：错误码 image_magic_not_allowed")
        check(len(fake.objects) == before, f"拒绝时未写任何对象（{before} → {len(fake.objects)}）")

        # ---------------------------------------------------------------- 验收 3
        media_id = body_800["id"]
        seed_env = dict(env, DATABASE_URL=server.dsn)
        print("\n$ python tools/seed_usage.py --media <800px 媒体> --pages samples/pages.json", flush=True)
        completed = subprocess.run(
            [
                sys.executable,
                "tools/seed_usage.py",
                "--media",
                media_id,
                "--pages",
                "samples/pages.json",
            ],
            cwd=ROOT,
            env=seed_env,
        )
        check(completed.returncode == 0, f"seed_usage rc={completed.returncode}")

        response = client.delete(f"/api/site-admin/media/{media_id}", headers=HEADERS)
        check(response.status_code == 409, f"DELETE 被引用的媒体 → {response.status_code}")
        if response.status_code == 409:
            body_409 = response.json()
            print(
                f"     code={body_409['code']} usage_count={body_409['usage_count']} "
                f"references={body_409['references']}"
            )
            titles = {ref["page_title"] for ref in body_409["references"]}
            check(titles == {"关于我们", "联系我们"}, f"验收 3：引用页面清单 = {sorted(titles)}")
            check(body_409["usage_count"] == 2, f"usage_count={body_409['usage_count']}")

        listing = client.get("/api/site-admin/media", params={"mime": "image/jpeg"}, headers=HEADERS).json()
        check(listing["total"] == 2, f"409 后列表仍有 2 条（图片未被删除），实际 {listing['total']}")

        print("\n$ python tools/seed_usage.py --media <800px 媒体> --pages samples/pages.json --clear-only", flush=True)
        completed = subprocess.run(
            [
                sys.executable,
                "tools/seed_usage.py",
                "--media",
                media_id,
                "--pages",
                "samples/pages.json",
                "--clear-only",
            ],
            cwd=ROOT,
            env=seed_env,
        )
        check(completed.returncode == 0, f"seed_usage --clear-only rc={completed.returncode}")
        response = client.delete(f"/api/site-admin/media/{media_id}", headers=HEADERS)
        check(response.status_code == 200, f"解除引用后 DELETE → {response.status_code}")
        if response.status_code == 200:
            body_deleted = response.json()
            print(
                f"     storage_cleanup={body_deleted['storage_cleanup']} "
                f"removed_variants={body_deleted['removed_variants']}"
            )

        listing = client.get("/api/site-admin/media", params={"mime": "image/jpeg"}, headers=HEADERS).json()
        check(listing["total"] == 1, f"软删除后列表只剩 1 条，实际 {listing['total']}")
        check(
            all(item["id"] != media_id for item in listing["items"]),
            "被删除的记录不再出现在列表里",
        )
        client.close()
    finally:
        if process is not None:
            process.terminate()
            try:
                process.wait(timeout=15)
            except subprocess.TimeoutExpired:  # pragma: no cover
                process.kill()
            print(f"\nuvicorn 进程已终止（rc={process.returncode}），日志 {log_path.relative_to(ROOT)}")
        if log_file is not None:
            log_file.close()
        if process is not None:
            try:
                log_path.unlink(missing_ok=True)
            except OSError:  # pragma: no cover - Windows 句柄延迟释放
                time.sleep(1)
                try:
                    log_path.unlink(missing_ok=True)
                except OSError:
                    pass
        if fake is not None:
            fake.stop()
        data_dir_existed = server.data_dir.exists()
        server.stop()
        print(f"清理：pg_ctl stop -m immediate；数据目录已删={not server.data_dir.exists()}（清理前存在={data_dir_existed}）")
        print(f"清理后 var 目录内容={sorted(p.name for p in (ROOT / 'var').glob('*')) if (ROOT / 'var').exists() else []}")

    if FAILURES:
        print(f"\n失败 {len(FAILURES)} 项：" + "；".join(FAILURES))
        return 1
    print("\n四条验收在真 HTTP 上全部通过（1 → 2 → 4 → 3 顺序执行）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
