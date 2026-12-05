"""本地 PostgreSQL 16 起停。

不起前台 `postgres.exe`：Windows 上走仓库里的隐藏启动脚本（wscript + pg_ctl -w start），
Linux/CI 上退化为 `pg_ctl start -w`；两者都是等实例就绪后立即返回，不留控制台窗口。
测试与会话结束一律 `pg_ctl stop -m immediate` 并删除临时数据目录。
"""

from __future__ import annotations

import os
import shutil
import socket
import subprocess
import time
from pathlib import Path

import psycopg

ROOT = Path(__file__).resolve().parents[1]
WORKSPACE = ROOT.parents[1]
DEFAULT_PG_BIN = Path(
    os.environ.get("PG_BIN", str(WORKSPACE / "_pg" / "ext" / "pgsql" / "bin"))
)
DEFAULT_HIDDEN_START = Path(
    os.environ.get("PG_HIDDEN_START", str(WORKSPACE / "clawhunt-mcp" / "pg-hidden-start.vbs"))
)
# Windows 的 55398–55497 是保留段，绑上去会 WSAEACCES
RESERVED_PORTS = range(55398, 55498)


def free_port(start: int = 15440, end: int = 15580) -> int:
    for candidate in range(start, end):
        if candidate in RESERVED_PORTS:
            continue
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.settimeout(0.2)
            if sock.connect_ex(("127.0.0.1", candidate)) != 0:
                return candidate
    raise RuntimeError("找不到可用端口")


def wait_ready(dsn: str, timeout: float = 40.0) -> None:
    deadline = time.time() + timeout
    last: Exception | None = None
    while time.time() < deadline:
        try:
            with psycopg.connect(dsn, connect_timeout=2) as conn:
                conn.execute("SELECT 1")
                return
        except Exception as exc:  # pragma: no cover - 启动期重试
            last = exc
            time.sleep(0.25)
    raise RuntimeError(f"PostgreSQL 未在 {timeout}s 内就绪：{last}")


class PgServer:
    def __init__(self, pg_bin: Path = DEFAULT_PG_BIN, database: str = "media3096", keep: bool = False) -> None:
        self.pg_bin = pg_bin
        self.database = database
        self.keep = keep
        self.port = free_port()
        self.data_dir = ROOT / "var" / f"pgdata-{self.port}"
        self.log_file = ROOT / "var" / f"pg-{self.port}.log"
        self._started = False

    # ------------------------------------------------------------------ 路径
    def exe(self, name: str) -> Path:
        candidate = self.pg_bin / (f"{name}.exe" if os.name == "nt" else name)
        if not candidate.exists():
            raise RuntimeError(f"找不到 {candidate}（用 PG_BIN 指定 PostgreSQL bin 目录）")
        return candidate

    @property
    def admin_dsn(self) -> str:
        return f"postgresql://postgres@127.0.0.1:{self.port}/postgres"

    @property
    def dsn(self) -> str:
        return f"postgresql://postgres@127.0.0.1:{self.port}/{self.database}"

    @property
    def sqlalchemy_dsn(self) -> str:
        return f"postgresql+psycopg://postgres@127.0.0.1:{self.port}/{self.database}"

    # ------------------------------------------------------------------ 起停
    def start(self) -> "PgServer":
        if self._started:
            return self
        self.data_dir.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(
            [
                str(self.exe("initdb")),
                "-D",
                str(self.data_dir),
                "-U",
                "postgres",
                "--auth=trust",
                "-E",
                "UTF8",
                "--locale=C",
                "--no-sync",
            ],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.STDOUT,
        )
        if os.name == "nt" and DEFAULT_HIDDEN_START.exists():
            subprocess.run(
                [
                    "wscript.exe",
                    "//B",
                    "//Nologo",
                    str(DEFAULT_HIDDEN_START),
                    str(self.data_dir),
                    str(self.port),
                    str(self.log_file),
                ],
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        else:  # pragma: no cover - Linux/CI 路径
            subprocess.run(
                [
                    str(self.exe("pg_ctl")),
                    "-D",
                    str(self.data_dir),
                    "-l",
                    str(self.log_file),
                    "-o",
                    f"-p {self.port} -c listen_addresses=127.0.0.1 "
                    "-c fsync=off -c synchronous_commit=off -c full_page_writes=off",
                    "start",
                    "-w",
                ],
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        wait_ready(self.admin_dsn)
        with psycopg.connect(self.admin_dsn, autocommit=True) as conn:
            conn.execute(f'CREATE DATABASE "{self.database}"')
        wait_ready(self.dsn)
        self._started = True
        return self

    def server_version(self) -> str:
        with psycopg.connect(self.dsn) as conn:
            return str(conn.execute("SHOW server_version").fetchone()[0])

    def stop(self) -> None:
        if not self._started:
            return
        try:
            subprocess.run(
                [str(self.exe("pg_ctl")), "-D", str(self.data_dir), "stop", "-m", "immediate"],
                check=False,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=60,
            )
        finally:
            self._started = False
            if not self.keep:
                shutil.rmtree(self.data_dir, ignore_errors=True)
                if self.log_file.exists():
                    self.log_file.unlink(missing_ok=True)

    def __enter__(self) -> "PgServer":
        return self.start()

    def __exit__(self, *exc_info: object) -> None:
        self.stop()


if __name__ == "__main__":  # 手工调试：python -m tools.pg_local --keep
    import argparse

    parser = argparse.ArgumentParser()
    parser.add_argument("--keep", action="store_true")
    parser.add_argument("--database", default="media3096")
    args = parser.parse_args()
    server = PgServer(database=args.database, keep=args.keep)
    server.start()
    print(f"PostgreSQL {server.server_version()} @ {server.dsn}")
    print("Ctrl+C 停止")
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        server.stop()
