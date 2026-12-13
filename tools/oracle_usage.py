"""独立对照：引用计数对账，不 import app/ 任何模块。

`site_media.usage_count` 是接口对外返回的数字；这里直接数 `site_media_usage` 里的有效行，
两者不等即非零退出——所以计数对不对不靠被测服务自报。

用法：
  python tools/oracle_usage.py                     # 全部有效媒体逐条对账
  python tools/oracle_usage.py --media <uuid>      # 只看一条（验收 3 用）
需要环境变量 DATABASE_URL。
"""

from __future__ import annotations

import argparse
import os
import sys

def libpq_dsn(raw: str) -> str:
    """允许直接复用应用的 DATABASE_URL（SQLAlchemy 写法）；libpq 不认 +psycopg 后缀。"""
    return raw.replace("postgresql+psycopg://", "postgresql://", 1)


SQL_ALL = """
    SELECT m.id::text,
           m.usage_count,
           count(u.id) FILTER (WHERE u.deleted_at IS NULL) AS active_rows,
           COALESCE(
               json_agg(json_build_object('page_title', u.page_title,
                                          'page_slug',  u.page_slug,
                                          'block_key',  u.block_key)
                        ORDER BY u.page_title)
               FILTER (WHERE u.id IS NOT NULL AND u.deleted_at IS NULL),
               '[]'::json
           ) AS references
      FROM site_media m
      LEFT JOIN site_media_usage u ON u.media_id = m.id
     WHERE m.deleted_at IS NULL {media_filter}
     GROUP BY m.id, m.usage_count
     ORDER BY m.created_at
"""


def main() -> int:
    parser = argparse.ArgumentParser(description="引用计数独立对账")
    parser.add_argument("--media", help="只核对这一条 media 的 uuid")
    args = parser.parse_args()

    dsn = os.environ.get("DATABASE_URL")
    if not dsn:
        print("缺少 DATABASE_URL")
        return 2

    import psycopg  # 只依赖驱动，不 import app/

    sql = SQL_ALL.format(
        media_filter="AND m.id = %(media)s::uuid" if args.media else ""
    )
    params = {"media": args.media} if args.media else {}

    failures = 0
    with psycopg.connect(libpq_dsn(dsn)) as conn, conn.cursor() as cur:
        cur.execute(sql, params)
        rows = cur.fetchall()
        for media_id, usage_count, active_rows, references in rows:
            ok = int(usage_count) == int(active_rows)
            failures += 0 if ok else 1
            expected = int(active_rows)
            print(
                ("OK   " if ok else "FAIL ")
                + f"{media_id[:8]} expected={expected} actual={usage_count} "
                + f"references={references}"
            )
        print(f"\n对账 {len(rows)} 条：失败 {failures}")
        if not rows:
            print("没有可比对的记录（先上传一张图，或用 tools/seed_usage.py 灌引用行）")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
