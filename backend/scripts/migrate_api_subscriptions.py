"""核对/迁移独立 api 项目的个人订阅数据到 agent 网关用户 ID。

默认只做预演。只有旧 fin_subscription.external_user_id 能唯一匹配
fin_hzy_identity.hzy_user_id，且网关用户 oauth_id 也唯一匹配时，才允许
--apply；user_id=3 这类旧 JWT 编号不会在没有内部平台身份时猜映射。
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from sqlalchemy import MetaData, Table, create_engine, func, select


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--gateway-db', type=Path, default=Path('.deer-flow/data/deerflow.db'), help='deer-flow 网关 SQLite 数据库')
    parser.add_argument('--apply', action='store_true', help='实际更新匹配成功的 user_id 映射')
    args = parser.parse_args()

    from dotenv import load_dotenv

    from prism_ext.business_db import create_business_engine

    load_dotenv()
    engine = create_business_engine()
    if engine.dialect.name != 'mysql':
        parser.error('此迁移工具只面向 MySQL 业务库')
    if engine.url.database == 'fin_daily_agent':
        engine.dispose()
        parser.error("旧结构迁移工具不适用于 fin_daily_agent；请使用 migrate_fin_daily_agent.py 并核对迁移记录")

    gateway = create_engine(f'sqlite:///{args.gateway_db.as_posix()}')
    metadata = MetaData()
    subscription = Table('fin_subscription', metadata, autoload_with=engine)
    task = Table('fin_push_task', metadata, autoload_with=engine)
    identity = Table('fin_hzy_identity', metadata, autoload_with=engine)
    user = Table('users', metadata, autoload_with=gateway)
    result = {'matched': [], 'skipped': [], 'updated_subscriptions': 0, 'updated_tasks': 0}
    try:
        with gateway.connect() as gw:
            with engine.begin() as db:
                rows = db.execute(select(subscription)).mappings().all()
                for row in rows:
                    external_user_id = str(row.get('external_user_id') or '').strip()
                    if not external_user_id:
                        result['skipped'].append({'old_user_id': row['user_id'], 'reason': '缺少 external_user_id，需人工核对'})
                        continue
                    emails = db.execute(select(identity.c.user_email).where(identity.c.hzy_user_id == external_user_id).limit(2)).scalars().all()
                    if len(emails) != 1:
                        result['skipped'].append({'old_user_id': row['user_id'], 'external_user_id': external_user_id, 'reason': f'业务库匹配到 {len(emails)} 个内部平台身份'})
                        continue
                    gateway_users = gw.execute(select(user.c.id, user.c.email).where(user.c.oauth_provider == 'hzy', user.c.oauth_id == external_user_id).limit(2)).all()
                    if len(gateway_users) != 1:
                        result['skipped'].append({'old_user_id': row['user_id'], 'external_user_id': external_user_id, 'reason': f'网关匹配到 {len(gateway_users)} 个用户'})
                        continue
                    gateway_id, email = gateway_users[0]
                    entry = {'old_user_id': row['user_id'], 'new_user_id': gateway_id, 'external_user_id': external_user_id, 'local_email': email}
                    result['matched'].append(entry)
                    if not args.apply:
                        continue
                    occupied = db.execute(select(subscription.c.id).where(subscription.c.user_id == gateway_id).limit(1)).first()
                    if occupied and occupied[0] != row['id']:
                        result['skipped'].append({**entry, 'reason': f'新用户 {gateway_id} 已存在订阅，需人工合并'})
                        continue
                    db.execute(subscription.update().where(subscription.c.id == row['id']).values(user_id=gateway_id))
                    result['updated_subscriptions'] += 1
                    result['updated_tasks'] += db.execute(task.update().where(task.c.user_id == row['user_id']).values(user_id=gateway_id)).rowcount
                result['subscription_rows'] = db.scalar(select(func.count()).select_from(subscription))
                result['push_task_rows'] = db.scalar(select(func.count()).select_from(task))
                result['identity_rows'] = db.scalar(select(func.count()).select_from(identity))
    finally:
        gateway.dispose()
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
