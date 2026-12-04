"""分类日报与推送短码结构迁移（默认预演，--apply 执行）。

- 创建 fin_day_category_report / fin_day_category_report_article（幂等）。
- 给 fin_push_task 增加 category_report_ids/title/url/short_code/external_user_id。
- 旧 payload 字段保留，新代码不再使用。
- 存量任务 short_code 为空时先回填随机短码，再创建唯一索引。
"""

from __future__ import annotations

import argparse
import json
import random

from sqlalchemy import MetaData, Table, inspect, select, text

_ALPHABET = "23456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"


def _new_code(existing: set[str]) -> str:
    for _ in range(100):
        code = "".join(random.SystemRandom().choices(_ALPHABET, k=10))
        if code not in existing:
            existing.add(code)
            return code
    raise RuntimeError("短码生成冲突")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="实际执行迁移；默认只输出预演结果")
    args = parser.parse_args()

    from dotenv import load_dotenv

    from prism_ext import business_db, category_report, subscription  # noqa: F401  -- 注册模型

    load_dotenv()
    engine = business_db.create_business_engine()
    if engine.dialect.name != "mysql":
        parser.error("此迁移工具只面向 MySQL 业务库")

    metadata = MetaData()
    business_db.register_models()
    if engine.url.database == 'fin_daily_agent':
        engine.dispose()
        parser.error("旧结构迁移工具不适用于 fin_daily_agent；请使用 migrate_fin_daily_agent.py 并核对迁移记录")

    result = {"created_tables": [], "added_columns": [], "backfilled_short_codes": 0, "added_indexes": [], "applied": args.apply}

    inspector = inspect(engine)
    existing_tables = set(inspector.get_table_names())
    for table in (category_report.FinDayCategoryReport.__table__, category_report.FinDayCategoryReportArticle.__table__):
        if table.name not in existing_tables:
            result["created_tables"].append(table.name)
            if args.apply:
                table.create(engine)

    if args.apply:
        inspector = inspect(engine)
    columns = {column["name"]: column for column in inspector.get_columns("fin_push_task")}
    additions = {
        "external_user_id": "VARCHAR(64) NOT NULL DEFAULT '' COMMENT '内部平台用户 ID'",
        "category_report_ids": "VARCHAR(512) NOT NULL DEFAULT '' COMMENT '本次推送分类日报ID，逗号分隔'",
        "title": "VARCHAR(255) NOT NULL DEFAULT '' COMMENT '推送标题'",
        "url": "VARCHAR(1024) NOT NULL DEFAULT '' COMMENT '完整H5目标地址'",
        "short_code": "VARCHAR(32) NOT NULL DEFAULT '' COMMENT '短码，不含/pushadd/前缀'",
    }
    task = Table("fin_push_task", metadata, autoload_with=engine)
    if args.apply:
        with engine.begin() as db:
            for name, definition in additions.items():
                if name not in columns:
                    db.execute(text(f"ALTER TABLE fin_push_task ADD COLUMN {name} {definition}"))
                    result["added_columns"].append(name)
            rows = db.execute(select(task.c.id, task.c.short_code)).all()
            existing_codes = {row.short_code for row in rows if row.short_code}
            for row in rows:
                if row.short_code:
                    continue
                code = _new_code(existing_codes)
                db.execute(text("UPDATE fin_push_task SET short_code=:code, url=:url WHERE id=:id"), {"code": code, "url": f"/#/report/{code}", "id": row.id})
                result["backfilled_short_codes"] += 1
            indexes = {item["name"] for item in inspect(engine).get_indexes("fin_push_task")}
            if "uk_push_task_short_code" not in indexes:
                db.execute(text("ALTER TABLE fin_push_task ADD UNIQUE KEY uk_push_task_short_code (short_code)"))
                result["added_indexes"].append("uk_push_task_short_code")
    else:
        result["added_columns"] = [name for name in additions if name not in columns]
        index_names = {item["name"] for item in inspector.get_indexes("fin_push_task")}
        if "uk_push_task_short_code" not in index_names:
            result["added_indexes"].append("uk_push_task_short_code")
        with engine.connect() as db:
            empty_count = db.execute(text("SELECT COUNT(*) FROM fin_push_task WHERE short_code = ''")).scalar()
            result["backfilled_short_codes"] = int(empty_count or 0)

    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
