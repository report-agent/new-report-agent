"""Offline MySQL configuration/schema regressions; live writes use isolated fixtures."""
import pytest
from sqlalchemy.dialects import mysql
from sqlalchemy.schema import CreateTable

from prism_ext import business_db


@pytest.fixture(autouse=True)
def clear_config(monkeypatch):
    for key in ('BUSINESS_DB_BACKEND', 'BUSINESS_DB_URL', 'ARTICLE_DB_URL', 'DB_HOST', 'DB_USER', 'DB_PASSWORD', 'DB_NAME', 'DB_PORT'):
        monkeypatch.delenv(key, raising=False)


def test_missing_mysql_configuration_fails_without_sqlite_fallback():
    with pytest.raises(RuntimeError, match='必须使用 MySQL'):
        business_db.database_url()


def test_sqlite_runtime_url_is_rejected(monkeypatch):
    monkeypatch.setenv('ARTICLE_DB_URL', 'sqlite:///data/articles.db')
    with pytest.raises(RuntimeError, match='不会回退'):
        business_db.database_url()


def test_original_washing_project_fields_handle_special_passwords(monkeypatch):
    for key, value in {'DB_HOST': 'mysql.internal', 'DB_PORT': '3306', 'DB_USER': 'qa', 'DB_PASSWORD': 'a@b:/#?&', 'DB_NAME': 'finance'}.items():
        monkeypatch.setenv(key, value)
    url = business_db.database_url()
    assert url.drivername == 'mysql+pymysql'
    assert url.password == 'a@b:/#?&'
    assert url.query['charset'] == 'utf8mb4'


def test_legacy_article_url_still_selects_mysql(monkeypatch):
    monkeypatch.setenv('ARTICLE_DB_URL', 'mysql://qa:test@mysql.internal/finance')
    assert business_db.database_url().drivername == 'mysql+pymysql'


def test_business_connection_options_are_validated_and_forwarded(monkeypatch):
    monkeypatch.setenv('BUSINESS_DB_URL', 'mysql://qa:test@localhost/example')
    monkeypatch.setenv('BUSINESS_DB_POOL_SIZE', '2')
    monkeypatch.setenv('BUSINESS_DB_MAX_OVERFLOW', '0')
    monkeypatch.setenv('BUSINESS_DB_POOL_TIMEOUT', '.5')
    engine = business_db.create_business_engine()
    try:
        assert engine.pool.size() == 2
        assert engine.pool.timeout() == .5
    finally:
        engine.dispose()
    monkeypatch.setenv('BUSINESS_DB_READ_TIMEOUT', 'nan')
    with pytest.raises(RuntimeError, match='超时配置无效'):
        business_db.create_business_engine()


def test_sqlite_adapter_does_not_restore_legacy_global_subscriptions(tmp_path, monkeypatch):
    import json
    from sqlalchemy import inspect
    monkeypatch.setenv('BUSINESS_DB_BACKEND', 'sqlite')
    monkeypatch.setenv('BUSINESS_DB_URL', 'sqlite:///' + (tmp_path/'articles.db').as_posix())
    (tmp_path/'report_subscriptions.json').write_text(json.dumps({'morning': False, 'noon': True, 'evening': False}))
    engine = business_db.create_business_engine()
    business_db.initialize_schema(engine)
    assert 'fin_report_subscription' not in business_db.Base.metadata.tables
    assert not inspect(engine).has_table('fin_report_subscription')
    engine.dispose()


def test_legacy_share_click_table_gets_article_relation_and_index(tmp_path, monkeypatch):
    from sqlalchemy import create_engine, inspect, text

    monkeypatch.setenv('BUSINESS_DB_BACKEND', 'sqlite')
    engine = create_engine(f'sqlite:///{tmp_path / "legacy-share.db"}')
    with engine.begin() as connection:
        connection.execute(text(
            'CREATE TABLE fin_share_click ('
            'id INTEGER PRIMARY KEY AUTOINCREMENT, share_id VARCHAR(32) NOT NULL, '
            'visitor_id INTEGER, clicked_at DATETIME NOT NULL)'
        ))
    business_db.initialize_schema(engine)
    inspector = inspect(engine)
    assert 'article_id' in {column['name'] for column in inspector.get_columns('fin_share_click')}
    assert 'ix_fin_share_click_visitor_article' in {index['name'] for index in inspector.get_indexes('fin_share_click')}
    # The compatibility migration is idempotent on a second startup.
    business_db.initialize_schema(engine)
    engine.dispose()


def test_legacy_article_table_gets_quality_columns(tmp_path, monkeypatch):
    from sqlalchemy import create_engine, inspect, text

    monkeypatch.setenv('BUSINESS_DB_BACKEND', 'sqlite')
    monkeypatch.setenv('BUSINESS_DB_URL', f'sqlite:///{tmp_path / "legacy-quality.db"}')
    engine = create_engine(f'sqlite:///{tmp_path / "legacy-quality.db"}')
    business_db.Base.metadata.create_all(engine)
    with engine.begin() as connection:
        connection.execute(text('ALTER TABLE fin_article DROP COLUMN quality_score'))
        connection.execute(text('ALTER TABLE fin_article DROP COLUMN quality_reason'))
    business_db.initialize_schema(engine)
    columns = {column['name'] for column in inspect(engine).get_columns('fin_article')}
    assert {'quality_score', 'quality_reason'} <= columns
    business_db.initialize_schema(engine)
    engine.dispose()


def test_backend_mismatch_does_not_silently_change_provider(monkeypatch):
    monkeypatch.setenv('BUSINESS_DB_BACKEND', 'sqlite')
    monkeypatch.setenv('BUSINESS_DB_URL', 'mysql+pymysql://qa:password@host/database')
    with pytest.raises(RuntimeError, match='SQLite 适配器'):
        business_db.database_url()


def test_business_sessions_use_the_installed_generic_package(tmp_path, monkeypatch):
    from deerflow_storage import Database
    from sqlalchemy import select

    monkeypatch.setenv('BUSINESS_DB_BACKEND', 'sqlite')
    monkeypatch.setenv('BUSINESS_DB_URL', 'sqlite:///' + (tmp_path / 'integrated.db').as_posix())
    monkeypatch.setattr(business_db, '_database', None)
    try:
        with business_db.get_session() as session:
            table = business_db.Base.metadata.tables['fin_report_config']
            session.execute(table.insert().values(key='session-check', value='false', remark='会话回归'))
            session.commit()
        assert isinstance(business_db._database, Database)
        with business_db.get_session() as session:
            assert session.scalar(select(table.c.value).where(table.c.key == 'session-check')) == 'false'
    finally:
        if business_db._database is not None:
            business_db._database.dispose()


def test_report_config_defaults_are_persisted_without_overwriting_changes(tmp_path, monkeypatch):
    from sqlalchemy import create_engine, inspect, select, text, update
    from prism_ext.report_config import DEFAULTS, REMARKS, FinReportConfig

    monkeypatch.setenv('BUSINESS_DB_BACKEND', 'sqlite')
    monkeypatch.setenv('BUSINESS_DB_URL', f'sqlite:///{tmp_path / "config-seed.db"}')
    engine = create_engine(f'sqlite:///{tmp_path / "config-seed.db"}')
    business_db.initialize_schema(engine)
    with engine.connect() as connection:
        rows = dict(connection.execute(select(FinReportConfig.key, FinReportConfig.value)).all())
        actual_remarks = dict(connection.execute(select(FinReportConfig.key, FinReportConfig.remark)).all())
    assert rows == DEFAULTS
    assert actual_remarks == REMARKS
    assert len(DEFAULTS) == 9

    with engine.begin() as connection:
        connection.execute(
            update(FinReportConfig)
            .where(FinReportConfig.key == 'quality_scoring_enabled')
            .values(value='false')
        )
        connection.execute(text('ALTER TABLE fin_report_config DROP COLUMN remark'))
    business_db.initialize_schema(engine)
    with engine.connect() as connection:
        rows = dict(connection.execute(select(FinReportConfig.key, FinReportConfig.value)).all())
        actual_remarks = dict(connection.execute(select(FinReportConfig.key, FinReportConfig.remark)).all())
    assert rows == {**DEFAULTS, 'quality_scoring_enabled': 'false'}
    assert actual_remarks == REMARKS
    assert 'remark' in {column['name'] for column in inspect(engine).get_columns('fin_report_config')}
    engine.dispose()


def test_day_report_has_status_budget_and_checkpoint_columns():
    from prism_ext.daily_report import FinDayReport

    table = FinDayReport.__table__
    assert table.name == 'fin_day_report'
    assert table.comment == '日报场次状态、生成预算与搜索检查点'
    expected = {
        'report_date': '日报日期',
        'kind': '日报场次：morning/noon/evening',
        'article_type': '文章类型',
        'status': 'pending/generating/generated/classified/failed',
        'error': '最近一次失败原因',
        'attempts': '当天当场次已认领的生成尝试次数',
        'active': '生成认领标志：1=已认领或执行中，0=未占用',
        'last_attempt': '最近一次生成认领时间',
        'cache_json': '搜索检查点缓存（已完成关键词及资讯）',
        'started_at': '本次生成开始时间',
        'finished_at': '本次生成结束时间',
        'created_at': '创建时间',
        'updated_at': '更新时间',
    }
    assert {column.name: column.comment for column in table.columns} == expected
    assert [column.name for column in table.primary_key.columns] == ['report_date', 'kind', 'article_type']
    ddl = str(CreateTable(table).compile(dialect=mysql.dialect()))
    for comment in (table.comment, *expected.values()):
        assert comment in ddl


def test_all_business_models_compile_for_mysql_with_large_history_storage():
    business_db.register_models()
    tables = business_db.Base.metadata.tables
    assert {'fin_article', 'fin_day_report', 'fin_credit_record', 'fin_ui_conversation', 'fin_ui_conversation_turn', 'fin_template_order'} <= set(tables)
    assert 'fin_report_generation_budget' not in tables
    assert 'fin_report_subscription' not in tables
    for table in tables.values():
        ddl = str(CreateTable(table).compile(dialect=mysql.dialect()))
        assert 'ENGINE=InnoDB' in ddl and 'CHARSET=utf8mb4' in ddl
    assert 'LONGTEXT' in str(CreateTable(tables['fin_ui_conversation_turn']).compile(dialect=mysql.dialect()))
    assert 'LONGTEXT' in str(CreateTable(tables['fin_day_report']).compile(dialect=mysql.dialect()))
    assert 'LONGTEXT' in str(CreateTable(tables['fin_report_config']).compile(dialect=mysql.dialect()))


def test_authoritative_server_migration_requires_backup_and_preserves_articles(tmp_path, monkeypatch):
    from sqlalchemy import create_engine, select
    from scripts import migrate_financial_mysql as migration
    business_db.register_models()
    source, target = create_engine('sqlite://'), create_engine('sqlite://')
    for engine in (source, target):
        business_db.Base.metadata.create_all(engine)
    record = business_db.Base.metadata.tables['fin_credit_record']
    article = business_db.Base.metadata.tables['fin_article']
    from datetime import date
    with source.begin() as db:
        db.execute(record.insert().values(id=1, user_id='user-a', scene='chat_turn', amount=-1, ref_id='source', balance_after=85))
        db.execute(article.insert().values(id=1, title='来自测试服', url_hash='b' * 32, fetch_date=date(2026, 11, 2)))
    with target.begin() as db:
        db.execute(record.insert().values(id=1, user_id='user-a', scene='chat_turn', amount=-2, ref_id='target', balance_after=141))
        db.execute(article.insert().values(id=1, title='原洗稿库', url_hash='a' * 32, fetch_date=date(2026, 11, 2)))
    monkeypatch.setattr(migration, 'initialize_schema', lambda engine: None)
    monkeypatch.setattr(migration, 'backfill_categories', lambda engine: 0)
    with pytest.raises(RuntimeError, match='冲突'):
        migration.transfer(source, target, apply=False)
    with pytest.raises(RuntimeError, match='备份'):
        migration.transfer(source, target, apply=True, authoritative=True)
    backup = tmp_path/'before.json'
    migration.transfer(source, target, apply=True, authoritative=True, target_backup=backup)
    with target.connect() as db:
        assert db.scalar(select(record.c.balance_after)) == 85
        assert set(db.scalars(select(article.c.title))) == {'原洗稿库', '来自测试服'}
    import json
    assert json.loads(backup.read_text())['fin_credit_record'][0]['balance_after'] == 141
    source.dispose()
    target.dispose()
