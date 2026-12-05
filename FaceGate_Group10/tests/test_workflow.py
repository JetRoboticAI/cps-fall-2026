import json
import sqlite3
import threading
import time
import uuid

import numpy as np
import paho.mqtt.client as mqtt
import pytest

from app import create_app
from face_service.errors import ServiceError
from mqtt_bus import MqttBus
from workflow import Camera, Operations, Store


class Engine:
    model_key = 'test-v1'
    calls = 0

    def ready(self):
        return True

    def extract(self, image):
        self.calls += 1
        if image == b'no-face':
            raise ServiceError('no_face', 'No face.', 422)
        vector = np.zeros(512, dtype=np.float32)
        vector[0] = 1
        return 'image/jpeg', vector


@pytest.fixture
def store(tmp_path):
    return Store(tmp_path / 'faces.sqlite3')


def test_jobs_validate_fields_and_keep_upload_private(store):
    for action, user, source, image in [('bad', None, 'camera', None), ('enroll', ' ', 'camera', None),
                                         ('recognize', None, 'upload', None)]:
        with pytest.raises(ServiceError):
            store.create_job(action, user, source, image)
    key = store.create_job('enroll', 'person', 'upload', b'jpeg')
    assert 'image' not in store.job(key)
    assert store.claim(key)
    assert not store.claim(key)
    store.finish(key, {'status': 'enrolled'}, 201)
    assert store.job(key, private=True)['image'] is None
    assert store.job(key)['result'] == {'status': 'enrolled'}


def test_expired_and_interrupted_jobs_release_upload(store):
    expired = store.create_job('recognize', source='upload', image=b'photo')
    with store._connect() as db:
        db.execute('UPDATE jobs SET created=? WHERE id=?', (time.time() - 121, expired))
    assert store.job(expired)['http_status'] == 408
    assert store.job(expired, private=True)['image'] is None
    pending = store.create_job('recognize', source='upload', image=b'photo')
    reopened = Store(store.path)
    assert reopened.job(pending)['result']['error']['code'] == 'interrupted'
    assert reopened.job(pending, private=True)['image'] is None


def test_pending_queue_is_bounded_and_ids_are_idempotent(store):
    key = store.create_job('recognize', job_id='duplicate')
    assert store.create_job('recognize', job_id='duplicate') == key
    for _ in range(15):
        store.create_job('recognize')
    with pytest.raises(ServiceError) as exc:
        store.create_job('recognize')
    assert exc.value.code == 'busy'


def test_import_preserves_existing_users_and_source(store, tmp_path):
    previous = Store(tmp_path / 'old.sqlite3')
    vector = np.zeros(512, dtype=np.float32)
    vector[0] = 1
    previous.upsert('same', b'old', 'image/jpeg', vector, 'test-v1')
    previous.upsert('new', b'new', 'image/jpeg', vector, 'test-v1')
    store.upsert('same', b'current', 'image/jpeg', vector, 'test-v1')
    assert store.import_users(previous.path) == {'status':'imported','imported':1,'skipped':1}
    with store._connect() as db:
        assert db.execute("SELECT image FROM face_templates WHERE user_id='same'").fetchone()[0] == b'current'
    assert len(previous.users()) == 2


def test_operation_failures_keep_previous_enrollment(store):
    operations = Operations(Engine(), store, None, .6, '')
    job = dict(action='enroll', user_id='a', source='upload', image=b'face')
    assert operations.run(job)[1] == 201
    with pytest.raises(ServiceError):
        operations.run({**job, 'image': b'no-face'})
    assert operations.run({**job, 'action':'recognize'})[0]['user_id'] == 'a'
    assert store.delete_user('a') == {'status':'deleted','user_id':'a'}


def test_ui_api_rejects_offline_mqtt_and_cross_origin(store):
    client = create_app(engine=Engine(), store=store, start_mqtt=False).test_client()
    assert client.get('/').status_code == 200
    assert client.get('/api/state').json['mqtt']['connected'] is False
    assert client.post('/api/jobs', json={'action':'recognize'}).status_code == 503
    assert client.post('/api/jobs', json={'action':'recognize'}, headers={'Origin':'https://other.test'}).status_code == 403
    assert client.post('/api/jobs', data=b'x'*(5*1024*1024+1), content_type='multipart/form-data').status_code == 503
    assert 'no-store' in client.get('/').headers['Cache-Control']


def test_real_mqtt_jobs_deduplicate_and_deliver_results(store):
    """Requires the project's local broker; skip if it is not running."""
    import socket
    with socket.socket() as sock:
        if sock.connect_ex(('127.0.0.1',1883)) != 0:
            pytest.skip('Start the local broker with sh run.sh start')
    engine = Engine()
    prefix = 'facegate-test-' + uuid.uuid4().hex
    bus = MqttBus(store, Operations(engine, store, None, .6, ''), prefix=prefix)
    bus.start()
    try:
        deadline = time.time() + 8
        while not bus.connected() and time.time() < deadline:
            time.sleep(.05)
        assert bus.connected()
        key = store.create_job('enroll', 'mqtt-person', 'upload', b'face')
        bus.publish(key)
        bus.publish(key)
        deadline = time.time() + 8
        while time.time() < deadline:
            if store.job(key)['status'] == 'completed' and any(e['topic'] == bus.result_topic for e in bus.recent()):
                break
            time.sleep(.05)
        assert store.job(key)['http_status'] == 201
        assert engine.calls == 1
        assert any(e['topic'] == bus.result_topic and e['payload']['id'] == key for e in bus.recent())
        assert store.job(key, private=True)['image'] is None
    finally:
        bus.stop()


@pytest.mark.parametrize('separate_preview', [False, True])
def test_light_preview_returns_normalized_five_points_without_saving(store, separate_preview):
    from types import SimpleNamespace
    import cv2
    import io
    engine = Engine()
    engine.lock = threading.Lock()
    engine.detector = SimpleNamespace(detect=lambda image: [SimpleNamespace(
        landmarks=np.array([[20,20],[80,20],[50,50],[30,80],[70,80]]), bbox=np.array([10,10,90,90]))])
    if separate_preview:
        engine.preview_detector = engine.detector
        engine.preview_lock = threading.Lock()
        engine.preview_name = 'SCRFD 500M / 320'
        def reject_identity_detector(image):
            raise AssertionError('Preview must not use the identity detector')
        engine.detector = SimpleNamespace(detect=reject_identity_detector)
    client = create_app(engine=engine, store=store, start_mqtt=False).test_client()
    _, encoded = cv2.imencode('.png', np.zeros((100,100,3), dtype=np.uint8))
    response = client.post('/api/preview/landmarks', data={'image':(io.BytesIO(encoded.tobytes()),'image.png')})
    assert response.status_code == 200
    assert response.json['faces'][0]['points'][0] == [.2,.2]
    assert response.json['faces'][0]['box'] == [.1,.1,.9,.9]
    assert store.users() == [] and store.history() == [] and engine.calls == 0
    assert client.post('/api/preview/landmarks', data={'image':(io.BytesIO(b''),'empty.jpg')}).status_code == 400
