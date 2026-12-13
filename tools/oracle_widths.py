"""独立对照：只按验收规则重算派生宽度，不 import app/ 任何模块。

为什么要有它：pytest 用例与被测代码共用同一个 `plan_widths`，规则抄错时用例会跟着错。
本脚本用另一份实现（外加文档里的标准答案表）重算，两边不一致即非零退出。

用法：
  python tools/oracle_widths.py --self-test          # 不需要数据库，随机宽度 + 标准答案
  python tools/oracle_widths.py --db                 # 与 site_media_variant 实存宽度逐档比对
  DATABASE_URL 缺省时只跑 --self-test。
"""

from __future__ import annotations

import argparse
import os
import random
import sys

TARGETS = (480, 960, 1440, 1920)

# 验收原文与 README 写死的标准答案（不来自被测代码）
SPEC = {
    300: (300,),                      # 极小的原图：没有命名档位，只出原宽
    479: (479,),
    480: (480,),
    800: (480, 800),                  # 验收 2：只出 480 与 800，不出现 960 及以上
    959: (480, 959),
    960: (480, 960),
    1440: (480, 960, 1440),
    1920: (480, 960, 1440, 1920),
    1921: (480, 960, 1440, 1920),
    2400: (480, 960, 1440, 1920),     # 超过最大档：只出四个命名档位
}


def libpq_dsn(raw: str) -> str:
    """允许直接复用应用的 DATABASE_URL（SQLAlchemy 写法）；libpq 不认 +psycopg 后缀。"""
    return raw.replace("postgresql+psycopg://", "postgresql://", 1)


def expected_widths(width: int, targets: tuple[int, ...] = TARGETS) -> tuple[int, ...]:
    """按「不放大」重算：小于原宽的命名档位全出；原宽不超过最大档时补一档原宽。"""
    if width <= 0:
        raise ValueError("原宽必须为正整数")
    ordered = sorted(set(targets))
    picked = [value for value in ordered if value < width]
    if width <= ordered[-1] and width not in picked:
        picked.append(width)
    if not picked:
        picked.append(width)
    return tuple(sorted(set(picked)))


def check(width: int) -> tuple[bool, str, tuple[int, ...], tuple[int, ...]]:
    expected = expected_widths(width)
    actual = SPEC.get(width, expected)
    ok = expected == actual and max(expected) <= width
    return ok, f"width={width:<5} expected={list(expected)} actual={list(actual)}", expected, actual


def self_test(seed: int = 20261205, samples: int = 200) -> int:
    failures = 0
    for width in sorted(SPEC):
        ok, line, _, _ = check(width)
        print(("OK   " if ok else "FAIL ") + line)
        failures += 0 if ok else 1
    rng = random.Random(seed)
    widths = [rng.randint(1, 4000) for _ in range(samples)]
    widths += [value - 1 for value in TARGETS] + [value + 1 for value in TARGETS]
    for width in widths:
        expected = expected_widths(width)
        ok = bool(expected) and max(expected) <= width and all(w in TARGETS or w == width for w in expected)
        # 不放大 + 只出命名档位与原宽本身，这两条与实现无关
        failures += 0 if ok else 1
        if not ok:
            print(f"FAIL width={width} expected={list(expected)}")
    print(f"\n随机与邻界宽度 {len(widths)} 个 + 标准答案 {len(SPEC)} 条：失败 {failures}")
    return 1 if failures else 0


def compare_db() -> int:
    dsn = os.environ.get("DATABASE_URL")
    if not dsn:
        print("缺少 DATABASE_URL，无法比对数据库；可先跑 --self-test")
        return 2
    import psycopg  # 只依赖驱动，不 import app/

    sql = """
        SELECT m.id::text, m.width, m.original_key,
               COALESCE(array_agg(v.width ORDER BY v.width) FILTER (WHERE v.id IS NOT NULL), '{}') AS widths,
               COALESCE(array_agg(v.storage_key ORDER BY v.width) FILTER (WHERE v.id IS NOT NULL), '{}') AS keys
          FROM site_media m
          LEFT JOIN site_media_variant v ON v.media_id = m.id AND v.deleted_at IS NULL
         WHERE m.deleted_at IS NULL
         GROUP BY m.id, m.width, m.original_key
         ORDER BY m.created_at
    """
    failures = 0
    with psycopg.connect(libpq_dsn(dsn)) as conn, conn.cursor() as cur:
        cur.execute(sql)
        rows = cur.fetchall()
        for media_id, width, original_key, widths, keys in rows:
            expected = list(expected_widths(width))
            actual = list(widths)
            key_ok = all(key_tail(key) == f"{w}w.webp" for key, w in zip(keys, actual))
            ok = expected == actual and key_ok
            failures += 0 if ok else 1
            print(
                ("OK   " if ok else "FAIL ")
                + f"{media_id[:8]} 原宽={width} expected={expected} actual={actual}"
                + ("" if key_ok else " 对象 key 与宽度不符")
            )
        print(f"\n比对 {len(rows)} 条记录：失败 {failures}")
    return 1 if failures else 0


def key_tail(key: str) -> str:
    return key.rsplit("/", 1)[-1]


def main() -> int:
    parser = argparse.ArgumentParser(description="派生宽度独立对照")
    parser.add_argument("--self-test", action="store_true", help="标准答案 + 随机宽度，不连数据库")
    parser.add_argument("--db", action="store_true", help="与 site_media_variant 实存宽度比对")
    args = parser.parse_args()
    if args.db:
        return compare_db()
    return self_test()


if __name__ == "__main__":
    sys.exit(main())
