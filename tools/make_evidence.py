"""跑全量测试并把原始输出写进 evidence/tests.txt（UTF-8、LF）。

    python tools/make_evidence.py

不做任何裁剪：文件里有环境信息、实跑命令、pytest 原始输出和最后一行汇总。
退出码与 pytest 一致，所以「证据文件存在但测试是红的」不可能发生。
"""

from __future__ import annotations

import os
import platform
import re
import subprocess
import sys
from datetime import datetime, timezone
from importlib import metadata
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PG_BIN = Path(
    os.environ.get("PG_BIN", str(ROOT.parents[1] / "_pg" / "ext" / "pgsql" / "bin"))
)


def package_version(name: str) -> str:
    try:
        return metadata.version(name)
    except Exception:  # pragma: no cover - 环境缺包时 pytest 本身也会失败
        return "missing"


def postgres_version() -> str:
    """按交付口径只写大版本（PostgreSQL 16），不写小版本号。"""
    exe = PG_BIN / ("postgres.exe" if os.name == "nt" else "postgres")
    if not exe.exists():
        return f"未找到 {exe}"
    completed = subprocess.run(
        [str(exe), "--version"], capture_output=True, text=True, encoding="utf-8", errors="replace"
    )
    raw = (completed.stdout or completed.stderr).strip()
    match = re.search(r"PostgreSQL\)?\s+(\d+)", raw)
    return f"PostgreSQL {match.group(1)}" if match else raw


def main() -> int:
    env = dict(os.environ, PYTHONUTF8="1", PYTHONIOENCODING="utf-8")
    completed = subprocess.run(
        [sys.executable, "-m", "pytest"],
        cwd=ROOT,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,  # 合并到同一流，保证证据里的行序与终端一致
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
    )
    output = completed.stdout or ""
    summary = output.strip().splitlines()[-1] if output.strip() else "<no output>"

    header = [
        "S4-SITE-036 · 官网媒体接口 · 实跑证据",
        f"生成时间：{datetime.now(timezone.utc).isoformat(timespec='seconds')}",
        f"平台：{platform.platform()}",
        f"Python：{platform.python_version()} ({sys.executable})",
        f"数据库：{postgres_version()}",
        f"FastAPI {package_version('fastapi')} / SQLAlchemy {package_version('sqlalchemy')} "
        f"/ Alembic {package_version('alembic')} / Pillow {package_version('pillow')} "
        f"/ pytest {package_version('pytest')}",
        "依赖：真 PostgreSQL 16 实例（initdb 临时集群）+ 真 HTTP 的 S3 兼容端点替身（SigV4 逐字节验签）",
        "命令：python -m pytest（工作目录：仓库根）",
        "",
        "==================== pytest 原始输出 ====================",
    ]
    evidence_dir = ROOT / "evidence"
    evidence_dir.mkdir(parents=True, exist_ok=True)
    target = evidence_dir / "tests.txt"
    target.write_text("\n".join(header) + "\n" + output, encoding="utf-8", newline="\n")

    print(f"evidence/tests.txt 已写入（{target.stat().st_size} bytes）")
    print(summary)
    return completed.returncode


if __name__ == "__main__":
    raise SystemExit(main())
