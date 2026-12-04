"""Business regressions for paid templates, durable conversation paging and OBS."""
import uuid
from concurrent.futures import ThreadPoolExecutor

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from prism_ext import conversations, credits, ingest, obs_storage, share


@pytest.fixture
def database(tmp_path, monkeypatch):
    engine = create_engine(f'sqlite:///{tmp_path / "business.db"}')
    ingest._Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    monkeypatch.setattr(credits, '_get_session', factory)
    monkeypatch.setattr(conversations, '_get_session', factory)
    monkeypatch.setattr(credits, '_current_user', lambda: 'qa@example.org')
    monkeypatch.setattr(conversations, '_current_user', lambda: 'qa@example.org')
    yield factory
    engine.dispose()


def test_free_and_premium_enforced_in_backend(database, monkeypatch):
    monkeypatch.setattr(share, '_build_share', lambda *a, **k: {'share_url': '/share/abc'})
    for template in share.FREE_TEMPLATES:
        share.build_share({'template': template}, bill_template=True)
    assert credits.get_balance()['balance'] == 200
    with pytest.raises(credits.TemplatePaymentError):
        share.build_share({'template': 'dark'}, bill_template=True)
    paid = {'template': 'dark', 'premium_confirmed': True, 'request_id': uuid.uuid4().hex}
    first = share.build_share(paid, bill_template=True)
    assert credits.get_balance()['balance'] == 195
    assert share.build_share(paid, bill_template=True) == first
    assert credits.get_balance()['balance'] == 195


def test_failed_generation_refunds_exactly_once(database, monkeypatch):
    def fail(*a, **k):
        raise RuntimeError('OBS upload failed')
    monkeypatch.setattr(share, '_build_share', fail)
    request = {'template': 'navy', 'premium_confirmed': True, 'request_id': uuid.uuid4().hex}
    with pytest.raises(RuntimeError):
        share.build_share(request, bill_template=True)
    credits.complete_template(request['request_id'], None)
    assert credits.get_balance()['balance'] == 200
    assert sorted(r['amount'] for r in credits.list_records()['items']) == [-5, 5]


def test_interrupted_generation_is_reconciled_from_manifest_without_second_charge(database, tmp_path):
    import json
    from prism_ext.template_recovery import recover_orders

    request = {'template': 'navy', 'premium_confirmed': True, 'request_id': uuid.uuid4().hex}
    credits.reserve_template(request['request_id'], request)
    share_id = 'recovered'
    result = {'share_id': share_id, 'share_url': '/share/recovered', 'image_url': 'https://images.example/recovered.png'}
    for suffix in ('html', 'png'):
        (tmp_path / f'{share_id}.{suffix}').write_bytes(b'generated')
    (tmp_path / f'{share_id}.json').write_text(json.dumps({'report': request, 'result': result}))
    preview = recover_orders(database, tmp_path)
    assert preview[0]['action'] == 'complete' and not preview[0]['applied']
    assert credits.get_balance()['balance'] == 195
    with pytest.raises(ValueError, match='停止'):
        recover_orders(database, tmp_path, apply=True)
    recover_orders(database, tmp_path, apply=True, workers_stopped=True)
    assert credits.reserve_template(request['request_id'], request) == result
    assert credits.get_balance()['balance'] == 195
    assert recover_orders(database, tmp_path, apply=True, workers_stopped=True) == []


def test_missing_or_ambiguous_order_evidence_is_not_silently_refunded(database, tmp_path):
    import json
    from prism_ext.template_recovery import recover_orders

    request = {'template': 'navy', 'request_id': uuid.uuid4().hex}
    credits.reserve_template(request['request_id'], request)
    assert recover_orders(database, tmp_path, apply=True, workers_stopped=True)[0]['action'] == 'review'
    assert credits.get_balance()['balance'] == 195
    broken = tmp_path / 'broken.json'
    broken.write_text('{')
    assert recover_orders(database, tmp_path, apply=True, workers_stopped=True, refund_missing=True)[0]['action'] == 'review'
    broken.unlink()
    recover_orders(database, tmp_path, apply=True, workers_stopped=True, refund_missing=True)
    assert credits.get_balance()['balance'] == 200
    recover_orders(database, tmp_path, apply=True, workers_stopped=True, refund_missing=True)
    assert credits.get_balance()['balance'] == 200


def test_existing_balance_read_does_not_issue_write_statements(database):
    from sqlalchemy import event
    credits.get_balance()
    engine = database.kw['bind']
    statements = []
    def record(connection, cursor, statement, parameters, context, executemany):
        statements.append(statement.lstrip().split()[0].upper())
    event.listen(engine, 'before_cursor_execute', record)
    try:
        assert credits.get_balance()['balance'] == 200
        assert not {'INSERT', 'UPDATE', 'DELETE'} & set(statements)
    finally:
        event.remove(engine, 'before_cursor_execute', record)


def test_recovery_rejects_mismatched_or_duplicate_evidence(database, tmp_path):
    import json
    from prism_ext.template_recovery import recover_orders
    request = {'template': 'navy', 'request_id': uuid.uuid4().hex}
    credits.reserve_template(request['request_id'], request)
    result = {'share_id': 'one', 'share_url': '/share/one', 'image_url': '/share/one.png'}
    for suffix in ('html', 'png'):
        (tmp_path / f'one.{suffix}').write_bytes(b'generated')
    path = tmp_path / 'one.json'
    path.write_text(json.dumps({'report': {**request, 'template': 'dark'}, 'result': result}))
    assert recover_orders(database, tmp_path, apply=True, workers_stopped=True, refund_missing=True)[0]['action'] == 'review'
    path.write_text(json.dumps({'report': request, 'result': result}))
    (tmp_path / 'two.json').write_text(path.read_text())
    assert recover_orders(database, tmp_path, apply=True, workers_stopped=True, refund_missing=True)[0]['action'] == 'review'
    assert credits.get_balance()['balance'] == 195


def test_category_totals_and_latest_exclude_deleted_articles(database, monkeypatch):
    from datetime import date
    from prism_ext import ingest
    monkeypatch.setattr(ingest, '_get_session', database)
    category = next(iter(ingest.CATEGORY_KEYS))
    with database() as db:
        for i, deleted in enumerate((0, 0, 1)):
            db.add(ingest.FinArticle(title=f'资讯{i}', category=category, url_hash=str(i) * 32,
                                    fetch_date=date.today(), is_deleted=deleted))
        db.commit()
    result = ingest.category_summary(latest=1)
    assert result[category]['total'] == 2
    assert len(result[category]['latest']) == 1
    assert all(result[c]['total'] == 0 for c in ingest.CATEGORY_KEYS if c != category)


def test_insufficient_balance_never_generates(database, monkeypatch):
    credits.get_balance()
    with database() as db:
        db.get(credits.CreditAccount, 'qa@example.org').balance = 4
        db.commit()
    calls = []
    monkeypatch.setattr(share, '_build_share', lambda *a, **k: calls.append(1))
    with pytest.raises(credits.TemplatePaymentError) as error:
        share.build_share({'template': 'violet', 'premium_confirmed': True}, bill_template=True)
    assert error.value.balance == 4
    assert calls == []


def test_concurrent_template_charges_do_not_lose_updates(database):
    credits.get_balance()
    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(lambda key: credits.reserve_template(key, {'template': 'dark'}), ['request-one', 'request-two']))
    assert credits.get_balance()['balance'] == 190


def test_durable_history_keyset_paging_and_idempotent_updates(database, monkeypatch):
    session = uuid.uuid4().hex
    for i in range(23):
        conversations.save_turn(session, 'server-thread', {'id': str(i), 'question': f'问题{i}', 'answerText': str(i), 'status': 'done'})
    conversations.save_turn(session, 'server-thread', {'id': '22', 'question': '问题22', 'answerText': '已补齐', 'status': 'done'})
    page = conversations.get_turns(session)
    assert [t['id'] for t in page['items']] == [str(i) for i in range(13, 23)]
    assert page['items'][-1]['answerText'] == '已补齐'
    older = conversations.get_turns(session, page['before'])
    oldest = conversations.get_turns(session, older['before'])
    assert [t['id'] for t in oldest['items'] + older['items'] + page['items']] == [str(i) for i in range(23)]
    assert oldest['before'] is None
    with database() as db:
        assert len(db.scalars(select(conversations.ConversationTurn)).all()) == 23
    monkeypatch.setattr(conversations, '_current_user', lambda: 'another@example.org')
    assert conversations.list_conversations() == []
    with pytest.raises(LookupError):
        conversations.get_turns(session)
    with pytest.raises(LookupError):
        conversations.save_turn(session, 'server-thread', {'id': 'evil'})


def test_obs_upload_uses_image_type_and_public_url(monkeypatch, tmp_path):
    import obs
    captured = {}
    class Client:
        def __init__(self, **kwargs):
            pass
        def putFile(self, bucket, key, path, headers):
            captured.update(bucket=bucket, key=key, content_type=headers.contentType)
            return type('Response', (), {'status': 200})()
        def close(self):
            pass
    monkeypatch.setattr(obs, 'ObsClient', Client)
    for key, value in {'OBS_AK': 'test', 'OBS_SK': 'test', 'OBS_ENDPOINT': 'https://obs.example.org', 'OBS_BUCKET': 'test', 'OBS_PUBLIC_BASE_URL': 'https://images.example.org'}.items():
        monkeypatch.setenv(key, value)
    url = obs_storage.upload_share_image(str(tmp_path/'image.png'), 'abc123')
    assert url.startswith('https://images.example.org/financial-daily/share/')
    assert url.endswith('/abc123.png')
    assert captured['content_type'] == 'image/png'
