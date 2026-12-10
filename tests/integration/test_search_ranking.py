"""The two-phase top-K and rowid-span search must return exactly the reference ranking."""
import random
import sqlite3

import pytest

from tests.integration.test_importer import import_case, factory
from tests.support.encrypted import Engine
from tests.support.schemas import TABLE
from wechat_bridge.search.tokenize import normalize

WORDS = ['好的', '发票', 'invoice', '🐈', '明天 开会', 'lunch', 'Ｈello', 'café', '谢谢', 'report']


def _archive(tmp_path, count=900):
    from wechat_bridge.archive.importer import refresh_archive
    from wechat_bridge.search.repository import QueryRepository
    cfg = import_case(tmp_path)
    rnd = random.Random(7)
    rows = []
    for n in range(100, 100 + count):
        # Many exact duplicates and shared timestamps force ties on every ranking key.
        text = rnd.choice(WORDS) if n % 4 == 0 else ' '.join(rnd.choice(WORDS) for _ in range(rnd.randint(1, 5)))
        rows.append(f"({n},{n},1,1,{1700000000 + n // 3},'{text}',0)")
    with Engine(cfg.account_root / 'db_storage/message/message_0.db') as writer:
        writer.run('BEGIN')
        writer.run(f'INSERT INTO {TABLE}(local_id,server_id,local_type,real_sender_id,create_time,message_content,WCDB_CT_message_content) VALUES' + ','.join(rows))
        writer.run('COMMIT')
    # Two published generations, so the generation filter has rows to exclude.
    for _ in range(2):
        assert refresh_archive(cfg, adapter_factory=factory)['status'] == 'complete'
    return cfg, QueryRepository(cfg)


def _reference(cfg, query):
    import json
    db = sqlite3.connect(cfg.state_dir / 'archive.sqlite3')
    generation = db.execute('SELECT active_generation FROM archive_state').fetchone()[0]
    ranked = []
    for record_id, time_sort, data in db.execute('SELECT record_id,time_sort,data FROM messages WHERE generation=?', (generation,)):
        text = normalize(json.loads(data).get('text') or '')
        position = text.find(query) + 1
        if position:
            ranked.append(((position, len(text), -time_sort, record_id), record_id))
    db.close()
    return [record_id for _, record_id in sorted(ranked)]


def _pages(repo, query, limit, **filters):
    seen, cursor = [], None
    while True:
        page = repo.search_messages(query, limit=limit, cursor=cursor, **filters)
        seen += [item['message_id'] for item in page['items']]
        cursor = page['next_cursor']
        if cursor is None:
            return seen


@pytest.mark.parametrize('gate', [0, None])
def test_search_pages_match_reference_ranking(tmp_path, monkeypatch, gate):
    # gate=0 forces the two-phase path; None keeps the default gate (single phase here).
    if gate is not None:
        monkeypatch.setattr('wechat_bridge.search.repository.TWO_PHASE_MIN_CANDIDATES', gate)
    cfg, repo = _archive(tmp_path)
    for query in ('好的', '发票', 'invoice', 'hello', '🐈', '明天 开会', 'cafe', 'café', 'report 谢谢', 'absent literal'):
        expected = _reference(cfg, normalize(query))
        for limit in (1, 7, 50, 200):
            assert _pages(repo, query, limit) == expected, (query, limit)


def test_filtered_search_keeps_reference_ranking(tmp_path, monkeypatch):
    monkeypatch.setattr('wechat_bridge.search.repository.TWO_PHASE_MIN_CANDIDATES', 0)
    cfg, repo = _archive(tmp_path, count=300)
    expected = _reference(cfg, normalize('好的'))
    assert _pages(repo, '好的', 9, type='text') == expected
    assert _pages(repo, '好的', 9, start='2000-01-01T00:00:00Z') == expected


def test_search_span_is_cached_per_generation(tmp_path):
    from wechat_bridge.archive.importer import refresh_archive
    cfg, repo = _archive(tmp_path, count=60)
    first = repo.search_messages('好的')['generation']
    assert (first, 'messages') in repo._spans
    assert refresh_archive(cfg, adapter_factory=factory)['status'] == 'complete'
    second = repo.search_messages('好的')
    assert second['generation'] != first and (second['generation'], 'messages') in repo._spans
    assert [i['message_id'] for i in second['items']] == _reference(cfg, normalize('好的'))[:50]
