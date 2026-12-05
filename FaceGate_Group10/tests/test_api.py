import io
import sqlite3
import numpy as np
import pytest
from face_service.app import create_app
from face_service.errors import ServiceError
from face_service.storage import SQLiteStore


class Engine:
    model_key = 'test-v1'
    def ready(self):
        return True
    def extract(self, data):
        if data == b'bad':
            raise ServiceError('invalid_image', 'Bad image.', 400)
        if data == b'none':
            raise ServiceError('no_face', 'No face.', 422)
        if data == b'many':
            raise ServiceError('multiple_faces', 'Multiple faces.', 422)
        vector = np.zeros(512, dtype=np.float32)
        vector[1 if data == b'other' else 0] = 1
        return 'image/png', vector


@pytest.fixture
def setup(tmp_path):
    engine = Engine()
    store = SQLiteStore(tmp_path / 'faces.sqlite3')
    app = create_app(engine=engine, store=store, config={'TESTING': True})
    return app.test_client(), engine, store


def post(client, route, data=b'face', **fields):
    return client.post('/api/v1/faces/' + route, data={**fields, 'image': (io.BytesIO(data), 'image.png')})


def test_user_id_is_required_and_preserved(setup):
    client, _, _ = setup
    assert post(client, 'enroll', user_token='token').status_code == 400
    assert post(client, 'enroll', user_id=' ').status_code == 400
    result = post(client, 'enroll', user_id=' person_1 ')
    assert result.status_code == 201
    assert result.json == {'status': 'enrolled', 'user_id': ' person_1 '}
    assert post(client, 'enroll', user_id=' person_1 ').json['status'] == 'updated'
    result = post(client, 'recognize')
    assert result.status_code == 200
    assert result.json['user_id'] == ' person_1 '
    assert result.json['status'] == 'matched'
    assert post(client, 'recognize', data=b'other').json['status'] == 'unknown'


def test_empty_database(setup):
    client, _, _ = setup
    result = post(client, 'recognize')
    assert result.status_code == 200
    assert result.json == dict(status='unknown', user_id=None, similarity=None, threshold=0.6, reason='empty_database')


@pytest.mark.parametrize('data,status,code', [(b'bad',400,'invalid_image'), (b'none',422,'no_face'), (b'many',422,'multiple_faces')])
def test_failed_extract_keeps_old_registration(setup, data, status, code):
    client, _, store = setup
    post(client, 'enroll', user_id='a')
    with sqlite3.connect(store.path) as conn:
        before = conn.execute('SELECT * FROM face_templates').fetchall()
    result = post(client, 'enroll', data=data, user_id='a')
    assert result.status_code == status and result.json['error']['code'] == code
    with sqlite3.connect(store.path) as conn:
        assert conn.execute('SELECT * FROM face_templates').fetchall() == before


def test_model_mismatch_can_be_repaired_by_enroll(setup):
    client, engine, _ = setup
    post(client, 'enroll', user_id='a')
    engine.model_key = 'test-v2'
    result = post(client, 'recognize')
    assert result.status_code == 503 and result.json['error']['code'] == 'model_mismatch'
    assert post(client, 'enroll', user_id='a').status_code == 200
    assert post(client, 'recognize').json['status'] == 'matched'


def test_health_missing_image_and_upload_limit(setup):
    client, engine, _ = setup
    assert client.get('/health').status_code == 200
    assert client.post('/api/v1/faces/recognize').status_code == 400
    assert post(client, 'recognize', data=b'x' * (5 * 1024 * 1024)).status_code == 413
    engine.ready = lambda: False
    assert client.get('/health').status_code == 503
    assert post(client, 'recognize').status_code == 503
