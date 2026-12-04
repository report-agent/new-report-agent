"""订阅用户身份迁移（默认预演，--apply 执行）。

- fin_subscription.user_id 改为业务用户 ID：内部平台用户优先取 external_user_id。
- 新增 gateway_user_id 保存 agent/deer-flow 本地用户 UUID。
- 同步迁移 fin_push_task.user_id，保持任务归属一致。
- 可选删除旧 api 联调数据 user_id='3'（须显式传 --remove-legacy-user3）。
"""

from __future__ import annotations

import argparse
import json

from sqlalchemy import inspect, text


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="实际执行迁移；默认只预演")
    parser.add_argument("--remove-legacy-user3", action="store_true", help="同时删除旧联调订阅 user_id='3' 及其推送任务")
    args = parser.parse_args()
    if args.remove_legacy_user3 and not args.apply:
        parser.error("--remove-legacy-user3 必须和 --apply 一起使用")

    from dotenv import load_dotenv

    from prism_ext import business_db, subscription  # noqa: F401  -- 注册模型

    load_dotenv(".env")
    engine = business_db.create_business_engine()
    if engine.dialect.name != "mysql":
        parser.error("此迁移工具只面向 MySQL 业务库")

    if engine.url.database == 'fin_daily_agent':
        engine.dispose()
        parser.error("旧结构迁移工具不适用于 fin_daily_agent；请使用 migrate_fin_daily_agent.py 并核对迁移记录")

    result = {
        "applied": args.apply,
        "added_columns": [],
        "removed_legacy_user3": False,
        "migrated_external_subscriptions": 0,
        "backfilled_local_gateway_ids": 0,
        "migrated_push_tasks": 0,
        "conflicts": {},
    }

    with engine.connect() as db:
        columns = {column["name"] for column in inspect(db).get_columns("fin_subscription")}
        has_gateway_column = "gateway_user_id" in columns
        result["added_columns"] = [] if has_gateway_column else ["gateway_user_id"]

        result["conflicts"]["duplicate_external_user_id"] = [
            dict(row)
            for row in db.execute(text("""
                SELECT external_user_id, COUNT(*) AS cnt
                FROM fin_subscription
                WHERE external_user_id IS NOT NULL AND external_user_id <> ''
                GROUP BY external_user_id
                HAVING COUNT(*) > 1
            """)).mappings()
        ]
        result["conflicts"]["target_user_id_exists"] = [
            dict(row)
            for row in db.execute(text("""
                SELECT s.id AS subscription_id,
                       s.user_id AS old_user_id,
                       s.external_user_id AS target_user_id,
                       u.id AS conflict_subscription_id
                FROM fin_subscription s
                JOIN fin_subscription u ON u.user_id = s.external_user_id AND u.id <> s.id
                WHERE s.external_user_id IS NOT NULL AND s.external_user_id <> ''
            """)).mappings()
        ]
        result["migrated_external_subscriptions"] = int(db.execute(text("""
            SELECT COUNT(*)
            FROM fin_subscription
            WHERE external_user_id IS NOT NULL AND external_user_id <> ''
              AND user_id <> external_user_id
        """)).scalar() or 0)
        if has_gateway_column:
            result["conflicts"]["push_task_unique_collision"] = [
                dict(row)
                for row in db.execute(text("""
                    SELECT user_id, kind, report_date, COUNT(*) AS cnt
                    FROM (
                        SELECT s.user_id, pt.kind, pt.report_date
                        FROM fin_push_task pt
                        JOIN fin_subscription s
                          ON pt.user_id = s.gateway_user_id
                         AND s.gateway_user_id <> ''
                         AND s.gateway_user_id <> s.user_id
                        UNION ALL
                        SELECT pt.user_id, pt.kind, pt.report_date
                        FROM fin_push_task pt
                    ) mapped
                    GROUP BY user_id, kind, report_date
                    HAVING COUNT(*) > 1
                """)).mappings()
            ]
            result["backfilled_local_gateway_ids"] = int(db.execute(text("""
                SELECT COUNT(*)
                FROM fin_subscription
                WHERE gateway_user_id IS NULL OR gateway_user_id = ''
            """)).scalar() or 0)
            result["migrated_push_tasks"] = int(db.execute(text("""
                SELECT COUNT(*)
                FROM fin_push_task pt
                JOIN fin_subscription s
                  ON pt.user_id = s.gateway_user_id
                 AND s.gateway_user_id <> ''
                 AND s.gateway_user_id <> s.user_id
            """)).scalar() or 0)
        if args.remove_legacy_user3:
            result["legacy_user3_tasks"] = int(db.execute(text("SELECT COUNT(*) FROM fin_push_task WHERE user_id='3'")).scalar() or 0)
            result["legacy_user3_subscriptions"] = int(db.execute(text("SELECT COUNT(*) FROM fin_subscription WHERE user_id='3'")).scalar() or 0)

        has_conflicts = any(result["conflicts"][key] for key in result["conflicts"])
        if has_conflicts:
            result["error"] = "存在迁移冲突，已停止执行，请先人工合并"
            print(json.dumps(result, ensure_ascii=False, indent=2))
            raise SystemExit(2)

        if not args.apply:
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return

        db.commit()
        with db.begin():
            if "gateway_user_id" not in columns:
                db.execute(text("""
                    ALTER TABLE fin_subscription
                    ADD COLUMN gateway_user_id VARCHAR(64) NOT NULL DEFAULT ''
                    COMMENT 'agent/deer-flow 本地用户 UUID' AFTER user_id,
                    ADD INDEX ix_fin_subscription_gateway_user_id (gateway_user_id)
                """))

            if args.remove_legacy_user3:
                db.execute(text("DELETE FROM fin_push_task WHERE user_id = '3'"))
                db.execute(text("DELETE FROM fin_subscription WHERE user_id = '3'"))
                result["removed_legacy_user3"] = True

            db.execute(text("""
                UPDATE fin_subscription
                SET gateway_user_id = IF(gateway_user_id = '', user_id, gateway_user_id),
                    user_id = external_user_id
                WHERE external_user_id IS NOT NULL AND external_user_id <> ''
            """))
            db.execute(text("""
                UPDATE fin_subscription
                SET gateway_user_id = user_id
                WHERE gateway_user_id = ''
            """))
            db.execute(text("""
                UPDATE fin_push_task pt
                JOIN fin_subscription s
                  ON pt.user_id = s.gateway_user_id
                 AND s.gateway_user_id <> ''
                 AND s.gateway_user_id <> s.user_id
                SET pt.user_id = s.user_id
            """))

    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
