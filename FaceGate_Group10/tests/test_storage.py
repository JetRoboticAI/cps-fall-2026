import sqlite3
import numpy as np
import pytest
from face_service.storage import SQLiteStore
from face_service.errors import ServiceError


def vector(index=0):
    value = np.zeros(512, dtype=np.float32)
    value[index] = 1
    return value


def test_atomic_replacement_and_reopen(tmp_path):
    path = tmp_path / 'faces.sqlite3'
    store = SQLiteStore(path)
    assert store.upsert(' user_1 ', b'original', 'image/png', vector(), 'v1')
    assert not store.upsert(' user_1 ', b'replacement', 'image/jpeg', vector(1), 'v2')
    reopened = SQLiteStore(path)
    rows = reopened.list_templates()
    assert len(rows) == 1 and rows[0]['user_id'] == ' user_1 '
    assert set(rows[0]) == {'user_id', 'embedding', 'model_key'}
    assert np.array_equal(rows[0]['embedding'], vector(1))
    with sqlite3.connect(path) as conn:
        row = conn.execute('SELECT image,media_type,model_key FROM face_templates').fetchone()
    assert row == (b'replacement', 'image/jpeg', 'v2')


def test_transaction_failure_preserves_entire_old_row(tmp_path):
    path = tmp_path / 'faces.sqlite3'
    store = SQLiteStore(path)
    store.upsert('a', b'old', 'image/png', vector(), 'v1')
    with sqlite3.connect(path) as conn:
        before = conn.execute('SELECT * FROM face_templates').fetchall()
        conn.execute("CREATE TRIGGER reject_update BEFORE UPDATE ON face_templates BEGIN SELECT RAISE(ABORT, 'test failure'); END")
    with pytest.raises(ServiceError) as exc:
        store.upsert('a', b'new', 'image/jpeg', vector(1), 'v2')
    assert exc.value.status == 503
    with sqlite3.connect(path) as conn:
        assert conn.execute('SELECT * FROM face_templates').fetchall() == before


def test_missing_table_not_ready(tmp_path):
    store = SQLiteStore(tmp_path / 'faces.sqlite3')
    with sqlite3.connect(store.path) as conn:
        conn.execute('DROP TABLE face_templates')
    assert not store.health()
