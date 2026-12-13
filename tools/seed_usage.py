"""过渡期引用灌注：页面保存流程（本单外）未上线时，用它把引用行写进 site_media_usage。

用途只有一个：让验收方不必等页面流程接入，就能复现「被引用的媒体删除返回 409 并列出引用页面」。
幂等：同一 (media_id, page_id, block_key) 只留一条有效行，重复执行不增加计数。

用法：
  python tools/seed_usage.py --media <uuid> --pages pages.json
  python tools/seed_usage.py --media <uuid> --pages pages.json --clear       # 先清掉旧引用再重灌
  python tools/seed_usage.py --media <uuid> --pages pages.json --clear-only  # 只清除引用，不重灌
pages.json 形如：
  [{"page_title": "关于我们", "page_slug": "about-us", "block_key": "hero"},
   {"page_title": "联系我们", "page_slug": "contact",  "block_key": "banner"}]
page_id 按 page_slug 用 uuid5 稳定生成（也可在 JSON 里显式给 page_id）。
需要环境变量 DATABASE_URL。
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import uuid

PAGE_NS = uuid.UUID("6f1d1d4e-1c1a-5f3a-9a3e-0a3096d1e5a1")


def libpq_dsn(raw: str) -> str:
    """允许直接复用应用的 DATABASE_URL（SQLAlchemy 写法）；libpq 不认 +psycopg 后缀。"""
    return raw.replace("postgresql+psycopg://", "postgresql://", 1)


def main() -> int:
    parser = argparse.ArgumentParser(description="过渡期引用灌注（幂等）")
    parser.add_argument("--media", required=True, help="site_media.id")
    parser.add_argument("--pages", required=True, help="页面清单 JSON")
    parser.add_argument("--clear", action="store_true", help="先软删除该图的既有有效引用")
    parser.add_argument(
        "--clear-only",
        action="store_true",
        help="只软删除该图的全部有效引用，不再重新灌注（演示「解除引用后即可删除」）",
    )
    args = parser.parse_args()

    dsn = os.environ.get("DATABASE_URL")
    if not dsn:
        print("缺少 DATABASE_URL")
        return 2

    with open(args.pages, encoding="utf-8") as handle:
        pages = json.load(handle)
    if not isinstance(pages, list) or not pages:
        print("pages.json 必须是非空数组")
        return 2

    import psycopg

    insert_sql = """
        INSERT INTO site_media_usage (
            id, org_id, site_id, media_id, page_id, page_slug, page_title, block_key,
            first_seen_at, created_at, created_by, updated_at, updated_by
        )
        SELECT %(id)s, m.org_id, m.site_id, m.id, %(page_id)s, %(page_slug)s, %(page_title)s, %(block_key)s,
               now(), now(), 'seed_usage', now(), 'seed_usage'
          FROM site_media m
         WHERE m.id = %(media)s::uuid AND m.deleted_at IS NULL
        ON CONFLICT (media_id, page_id, block_key) WHERE deleted_at IS NULL
        DO UPDATE SET page_title = EXCLUDED.page_title,
                      page_slug  = EXCLUDED.page_slug,
                      updated_at = now(),
                      updated_by = 'seed_usage'
    """

    with psycopg.connect(libpq_dsn(dsn)) as conn, conn.cursor() as cur:
        cur.execute("SELECT id FROM site_media WHERE id = %s::uuid AND deleted_at IS NULL", (args.media,))
        if cur.fetchone() is None:
            print(f"找不到有效媒体 {args.media}")
            return 2

        if args.clear or args.clear_only:
            cur.execute(
                "UPDATE site_media_usage SET deleted_at = now(), updated_at = now(), updated_by = 'seed_usage' "
                "WHERE media_id = %s::uuid AND deleted_at IS NULL",
                (args.media,),
            )
            cleared = cur.rowcount

        if not args.clear_only:
            for page in pages:
                slug = str(page["page_slug"])
                page_id = page.get("page_id") or str(uuid.uuid5(PAGE_NS, slug))
                cur.execute(
                    insert_sql,
                    {
                        "id": str(uuid.uuid4()),
                        "media": args.media,
                        "page_id": page_id,
                        "page_slug": slug,
                        "page_title": str(page["page_title"]),
                        "block_key": str(page["block_key"]),
                    },
                )

        cur.execute(
            "UPDATE site_media m SET usage_count = ("
            "  SELECT count(*) FROM site_media_usage u "
            "   WHERE u.media_id = m.id AND u.deleted_at IS NULL"
            "), updated_at = now(), updated_by = 'seed_usage' "
            "WHERE m.id = %s::uuid",
            (args.media,),
        )
        cur.execute(
            "SELECT m.usage_count, count(u.id) FILTER (WHERE u.deleted_at IS NULL) "
            "FROM site_media m LEFT JOIN site_media_usage u ON u.media_id = m.id "
            "WHERE m.id = %s::uuid GROUP BY m.usage_count",
            (args.media,),
        )
        usage_count, rows = cur.fetchone()
        conn.commit()

    if args.clear_only:
        print(f"媒体 {args.media[:8]} 已清除有效引用 {cleared} 条，当前有效引用行 {rows} 条，"
              f"site_media.usage_count={usage_count}")
    else:
        print(f"媒体 {args.media[:8]} 有效引用行 {rows} 条，site_media.usage_count={usage_count}")
    print("下一步：python tools/oracle_usage.py --media " + args.media)
    return 0 if int(usage_count) == int(rows) else 1


if __name__ == "__main__":
    sys.exit(main())
