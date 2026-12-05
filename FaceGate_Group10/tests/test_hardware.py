import json
from pathlib import Path
import time
import uuid

import numpy as np
import pytest

from hardware import AccessHardware
from workflow import Store, Operations
from mqtt_bus import MqttBus
from app import create_app
from face_service.errors import ServiceError
from test_workflow import Engine


class Pins:
    connected = True
    def __init__(self):
        self.calls = []
    def set_mode(self, pin, value):
        self.calls.append(('mode', pin, value)); return 0
    def set_PWM_frequency(self, pin, value):
        self.calls.append(('frequency', pin, value)); return value
    def set_PWM_range(self, pin, value):
        self.calls.append(('range', pin, value)); return value
    def set_PWM_dutycycle(self, pin, value):
        self.calls.append(('duty', pin, value)); return 0
    def set_servo_pulsewidth(self, pin, value):
        self.calls.append(('servo', pin, value)); return 0
    def write(self, pin, value):
        self.calls.append(('write', pin, value)); return 0
    def stop(self):
        self.connected = False
    def get_current_tick(self):
        return 1


@pytest.fixture
def rig(tmp_path):
    path = tmp_path / 'hardware.json'
    path.write_text((Path(__file__).parents[1] / 'hardware.json').read_text())
    pins, sleeps = Pins(), []
    return AccessHardware(path, client_factory=lambda: pins, sleep=sleeps.append), pins, sleeps


def test_match_two_short_beeps_opens_and_returns_within_tested_range(rig):
    hardware, pins, sleeps = rig
    result = hardware.apply('matched')
    assert result['status'] == 'completed' and result['servo_commanded']
    assert pins.calls.count(('duty', 23, 128)) == 2
    assert sleeps.count(.12) == 3  # two short tones plus one gap
    assert 2 in sleeps
    commands = [value for action, pin, value in pins.calls if action == 'servo']
    assert commands[0] == 1000 and 2000 in commands
    assert commands[-2:] == [1000, 0]
    assert all(value == 0 or 1000 <= value <= 2000 for value in commands)


def test_unknown_one_long_beep_and_no_servo_commands(rig):
    hardware, pins, sleeps = rig
    result = hardware.apply('unknown')
    assert result['pattern'] == 'one_long'
    assert result['servo_commanded'] is False
    assert pins.calls.count(('duty', 23, 128)) == 1
    assert sleeps == [.8]
    assert not any(pin == 18 for _, pin, _ in pins.calls)


@pytest.mark.parametrize('decision', ['no_face', 'multiple_faces', 'enrolled', 'error'])
def test_invalid_or_nonrecognition_decisions_do_nothing(rig, decision):
    hardware, pins, _ = rig
    assert hardware.apply(decision) is None
    assert pins.calls == []


def test_disabled_hardware_does_not_connect_and_setting_persists(rig):
    hardware, pins, _ = rig
    hardware.set_enabled(False)
    assert hardware.apply('matched')['status'] == 'disabled'
    assert pins.calls == []
    assert json.loads(hardware.config_path.read_text())['enabled'] is False


def test_gpio_error_is_reported_without_moving_motor(rig):
    hardware, pins, _ = rig
    pins.set_PWM_dutycycle = lambda pin, value: -41 if value else 0
    result = hardware.apply('matched')
    assert result['status'] == 'error'
    assert not result['servo_commanded']
    assert not any(pin == 18 for _, pin, _ in pins.calls)


def test_motor_error_attempts_return_and_stops_pwm(rig):
    hardware, pins, _ = rig
    original = pins.set_servo_pulsewidth
    def servo(pin, value):
        return -1 if value > 1000 else original(pin, value)
    pins.set_servo_pulsewidth = servo
    assert hardware.apply('matched')['status'] == 'error'
    assert ('servo', 18, 1000) in pins.calls
    assert ('servo', 18, 0) in pins.calls


def test_refuses_unconfirmed_servo_endpoints(rig):
    hardware, _, _ = rig
    for value in [500, 2500, '270', True]:
        with pytest.raises(ValueError):
            hardware.validate({**hardware.config, 'open_pulse_us': value})


def test_hardware_toggle_api_validates_and_persists(rig, tmp_path):
    hardware, _, _ = rig
    client = create_app(engine=Engine(), store=Store(tmp_path/'faces.sqlite3'),
                        start_mqtt=False, hardware=hardware).test_client()
    assert client.post('/api/hardware', json={'enabled':'false'}).status_code == 400
    assert client.post('/api/hardware', json={'enabled':False}).json['enabled'] is False
    assert client.get('/api/state').json['hardware']['enabled'] is False
    assert client.post('/api/hardware', json={'enabled':True}).json['enabled'] is True


def test_recognition_only_controls_hardware_and_keeps_identity_result(rig, tmp_path):
    hardware, pins, _ = rig
    store = Store(tmp_path/'faces.sqlite3')
    operations = Operations(Engine(), store, None, .6, '', hardware=hardware)
    job = dict(action='enroll', user_id='person', source='upload', image=b'face')
    assert operations.run(job)[0]['status'] == 'enrolled'
    assert pins.calls == []
    recognize = {**job, 'action':'recognize'}
    result, status = operations.run(recognize)
    result = operations.feedback(recognize, result)
    assert status == 200 and result['status'] == 'matched'
    assert result['hardware']['pattern'] == 'two_short'
    pins.calls.clear()
    with pytest.raises(ServiceError):
        operations.run({**job, 'action':'recognize', 'image':b'no-face'})
    assert pins.calls == []


def test_real_mqtt_duplicate_recognition_runs_one_hardware_cycle(rig, tmp_path):
    import socket
    with socket.socket() as sock:
        if sock.connect_ex(('127.0.0.1',1883)):
            pytest.skip('Start the local MQTT broker')
    hardware, pins, _ = rig
    store = Store(tmp_path/'faces.sqlite3')
    vector = np.zeros(512, dtype=np.float32); vector[0] = 1
    store.upsert('person', b'face', 'image/jpeg', vector, 'test-v1')
    bus = MqttBus(store, Operations(Engine(), store, None, .6, '', hardware=hardware),
                  prefix='hardware-test-'+uuid.uuid4().hex)
    bus.start()
    try:
        deadline = time.time()+8
        while not bus.connected() and time.time()<deadline:
            time.sleep(.05)
        assert bus.connected()
        key = store.create_job('recognize', source='upload', image=b'face')
        bus.publish(key); bus.publish(key)
        deadline = time.time()+8
        while time.time()<deadline:
            if any(event['topic']==bus.hardware_topic for event in bus.recent()):
                break
            time.sleep(.05)
        assert store.job(key)['result']['hardware']['status'] == 'completed'
        assert pins.calls.count(('duty',23,128)) == 2
        assert pins.calls.count(('servo',18,2000)) == 1
        assert len([event for event in bus.recent() if event['topic']==bus.hardware_topic]) == 1
    finally:
        bus.stop()


@pytest.mark.parametrize('code,status', [('no_face',422),('multiple_faces',422),('camera_unavailable',503),('model_unavailable',503),('internal_error',500)])
def test_recognition_error_feedback_is_one_long_tone_without_servo(rig, code, status):
    hardware, pins, sleeps = rig
    operations = Operations(Engine(), None, None, .6, '', hardware=hardware)
    result = operations.feedback({'action':'recognize'}, {'error':{'code':code,'message':'Failed'}})
    assert result['hardware']['decision'] == 'denied'
    assert result['hardware']['reason'] == code
    assert pins.calls.count(('duty',23,128)) == 1
    assert sleeps == [.8]
    assert not any(pin==18 for _,pin,_ in pins.calls)


def test_mqtt_multiple_faces_failure_beeps_once_despite_duplicate_command(rig, tmp_path):
    import socket
    with socket.socket() as sock:
        if sock.connect_ex(('127.0.0.1',1883)):
            pytest.skip('Start the local MQTT broker')
    hardware, pins, _ = rig
    store = Store(tmp_path/'faces.sqlite3')
    class MultipleFaces(Engine):
        def extract(self, image):
            raise ServiceError('multiple_faces','Exactly one face is required.',422)
    bus = MqttBus(store, Operations(MultipleFaces(),store,None,.6,'',hardware=hardware),
                  prefix='hardware-denial-test-'+uuid.uuid4().hex)
    bus.start()
    try:
        deadline=time.time()+8
        while not bus.connected() and time.time()<deadline:
            time.sleep(.05)
        assert bus.connected()
        key=store.create_job('recognize',source='upload',image=b'two-faces')
        bus.publish(key); bus.publish(key)
        deadline=time.time()+8
        while time.time()<deadline:
            if any(e['topic']==bus.hardware_topic for e in bus.recent()):
                break
            time.sleep(.05)
        result=store.job(key)
        assert result['http_status']==422
        assert result['result']['error']['code']=='multiple_faces'
        assert result['result']['hardware']['pattern']=='one_long'
        assert pins.calls.count(('duty',23,128))==1
        assert not any(pin==18 for _,pin,_ in pins.calls)
    finally:
        bus.stop()
