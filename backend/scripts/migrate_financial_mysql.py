"""Explicit, non-destructive business-data transfer from legacy SQLite to MySQL.

Run from backend: python -m scripts.migrate_financial_mysql --source data/articles.db
Dry-run is default; --apply initializes compatible tables and transfers records.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from sqlalchemy import MetaData, Table, create_engine, inspect, select

from prism_ext.business_db import Base, backfill_categories, create_business_engine, initialize_schema, register_models


def transfer(source, target, *, apply: bool, subscriptions: Path | None = None, authoritative: bool = False, target_backup: Path | None = None) -> dict:
    if target.url.database == 'fin_daily_agent':
        raise RuntimeError('旧业务迁移不可写入 fin_daily_agent；请使用 migrate_fin_daily_agent.py')
    register_models()
    names = set(inspect(source).get_table_names())
    target_names = set(inspect(target).get_table_names())
    results = {}
    source_meta = MetaData()
    plans = {}
    replacement_snapshot = {}
    with source.connect() as old, target.connect() as current:
        for table in Base.metadata.sorted_tables:
            if table.name not in names:
                continue
            legacy = Table(table.name, source_meta, autoload_with=source)
            rows = list(old.execute(select(legacy)).mappings())
            existing = []
            if table.name in target_names:
                # Reflect the live table: the original washing schema has extra fields.
                live = Table(table.name, MetaData(), autoload_with=target)
                existing = list(current.execute(select(live.c.url_hash) if table.name == 'fin_article' else select(live)).mappings())
            pending = []
            if table.name == 'fin_article':
                known_urls = {str(row['url_hash']) for row in existing if row['url_hash']}
                for row in rows:
                    if row.get('url_hash') and row['url_hash'] in known_urls:
                        continue
                    values = {key: value for key, value in row.items() if key in table.columns and key != 'id'}
                    pending.append(values)
                    if row.get('url_hash'):
                        known_urls.add(row['url_hash'])
            else:
                if authoritative:
                    replacement_snapshot[table.name] = [dict(row) for row in existing]
                    pending = [{key: value for key, value in row.items() if key in table.columns} for row in rows]
                    plans[table.name] = pending
                    results[table.name] = {'source': len(rows), 'replace_target': len(existing), 'insert': len(pending)}
                    continue
                primary = [column.name for column in table.primary_key]
                by_key = {tuple(row[key] for key in primary): row for row in existing}
                for row in rows:
                    values = {key: value for key, value in row.items() if key in table.columns}
                    previous = by_key.get(tuple(row[key] for key in primary))
                    if previous is None:
                        pending.append(values)
                    elif any(previous[key] != value for key, value in values.items()):
                        raise RuntimeError(f'{table.name} 存在主键数据冲突；未执行迁移，请人工核对')
            plans[table.name] = pending
            results[table.name] = {'source': len(rows), 'insert': len(pending), 'skip': len(rows) - len(pending)}
    if subscriptions and subscriptions.exists():
        from prism_ext.daily_report import REPORT_KINDS
        data = json.loads(subscriptions.read_text(encoding='utf-8'))
        plans['fin_report_subscription'] = [{'kind': key, 'enabled': int(bool(data.get(key, True)))} for key in REPORT_KINDS]
        if authoritative and 'fin_report_subscription' in target_names:
            live = Table('fin_report_subscription', MetaData(), autoload_with=target)
            with target.connect() as connection:
                replacement_snapshot['fin_report_subscription'] = [dict(row) for row in connection.execute(select(live)).mappings()]
    if apply:
        if authoritative:
            if target_backup is None:
                raise RuntimeError('以测试服为准时必须指定服务器内的 MySQL 备份文件')
            target_backup.parent.mkdir(parents=True, exist_ok=True)
            with target_backup.open('x', encoding='utf-8') as backup:
                json.dump(replacement_snapshot, backup, ensure_ascii=False, default=str)
            target_backup.chmod(0o600)
        initialize_schema(target)
        with target.begin() as connection:
            for name, rows in plans.items():
                if authoritative and name != 'fin_article' and name in replacement_snapshot:
                    connection.execute(Base.metadata.tables[name].delete())
                if name == 'fin_report_subscription':
                    from sqlalchemy.dialects.mysql import insert
                    for row in rows:
                        stmt = insert(Base.metadata.tables[name]).values(**row)
                        connection.execute(stmt.on_duplicate_key_update(kind=stmt.inserted.kind))
                else:
                    for offset in range(0, len(rows), 200):
                        connection.execute(Base.metadata.tables[name].insert(), rows[offset:offset + 200])
        results['category_backfill'] = backfill_categories(target)
    return results


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=Path, required=True)
    parser.add_argument('--subscriptions', type=Path, default=Path('data/report_subscriptions.json'))
    parser.add_argument('--apply', action='store_true')
    parser.add_argument('--authoritative-business', action='store_true', help='Explicitly replace non-article business tables with this server snapshot; requires target backup')
    parser.add_argument('--target-backup', type=Path)
    args = parser.parse_args()
    from dotenv import load_dotenv
    load_dotenv()
    if not args.source.is_file():
        parser.error('Legacy SQLite database does not exist')
    # SQLite is only read by this one-off migration, never by business runtime.
    source = create_engine(f'sqlite:///{args.source.resolve().as_posix()}')
    target = create_business_engine()
    if target.dialect.name != 'mysql':
        parser.error('此迁移工具的目标必须为 MySQL，请设置 BUSINESS_DB_BACKEND=mysql')
    try:
        print(json.dumps(transfer(source, target, apply=args.apply, subscriptions=args.subscriptions, authoritative=args.authoritative_business, target_backup=args.target_backup), ensure_ascii=False, indent=2))
    except Exception as exc:
        print(f'迁移失败：{type(exc).__name__}。原库保留；请核对结构、连接或数据冲突。')
        raise SystemExit(1) from None
    finally:
        source.dispose()
        target.dispose()


if __name__ == '__main__':
    main()
