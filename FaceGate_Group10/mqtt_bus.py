"""Real MQTT request/result transport. Inference never runs on the network thread."""
from collections import deque
import json
import logging
import queue
import threading
import time
import uuid

import paho.mqtt.client as mqtt

from face_service.errors import ServiceError

log = logging.getLogger(__name__)


class MqttBus:
    def __init__(self, store, operations, host='127.0.0.1', port=1883, prefix='facegate', username=None, password=None):
        self.store, self.operations = store, operations
        self.host, self.port = host, port
        self.command_topic, self.result_topic = prefix + '/commands', prefix + '/results'
        self.status_topic = prefix + '/status'
        self.hardware_topic = prefix + '/hardware'
        self.events = deque(maxlen=80)
        self.lock = threading.Lock()
        self.work = queue.Queue(maxsize=16)
        self.ready = {'gateway': threading.Event(), 'worker': threading.Event()}
        self.clients = {}
        self.stopped = threading.Event()
        for role in self.ready:
            client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2,
                                 client_id=f'facegate-{role}-{uuid.uuid4().hex[:8]}')
            if username:
                client.username_pw_set(username, password)
            client.user_data_set(role)
            client.on_connect = self._connect
            client.on_subscribe = self._subscribed
            client.on_disconnect = self._disconnect
            client.on_message = self._message
            client.reconnect_delay_set(1, 10)
            if role == 'worker':
                client.will_set(self.status_topic, json.dumps({'status': 'offline'}), qos=1, retain=True)
            self.clients[role] = client

    def start(self):
        threading.Thread(target=self._worker, daemon=True, name='face-worker').start()
        for client in self.clients.values():
            client.connect_async(self.host, self.port, 30)
            client.loop_start()

    def stop(self):
        self.stopped.set()
        self.clients['worker'].publish(self.status_topic, '{"status":"offline"}', qos=1, retain=True)
        for client in self.clients.values():
            client.disconnect()
            client.loop_stop()

    def connected(self):
        return all(event.is_set() for event in self.ready.values())

    def _connect(self, client, role, flags, reason_code, properties):
        if reason_code == 0:
            if role == 'worker':
                client.subscribe(self.command_topic, qos=1)
            else:
                client.subscribe([(self.result_topic, 1), (self.hardware_topic, 1)])

    def _subscribed(self, client, role, mid, reason_codes, properties):
        if any(code.is_failure for code in reason_codes):
            return
        self.ready[role].set()
        if role == 'worker':
            client.publish(self.status_topic, '{"status":"online"}', qos=1, retain=True)

    def _disconnect(self, client, role, flags, reason_code, properties):
        self.ready[role].clear()

    def record(self, topic, payload):
        with self.lock:
            self.events.appendleft({'time': time.time(), 'topic': topic, 'payload': payload})

    def recent(self):
        with self.lock:
            return list(self.events)

    def publish(self, job_id):
        if not self.connected():
            raise ServiceError('mqtt_unavailable', 'MQTT broker is offline. Please retry when connected.', 503)
        payload = {'id': job_id, 'expires_at': time.time() + 120}
        info = self.clients['gateway'].publish(self.command_topic, json.dumps(payload), qos=1, retain=False)
        if info.rc != mqtt.MQTT_ERR_SUCCESS:
            raise ServiceError('mqtt_unavailable', 'Could not send MQTT command.', 503)

    def _message(self, client, role, message):
        # Never replay a retained operation when the service reconnects.
        if message.retain or len(message.payload) > 8192:
            return
        try:
            data = json.loads(message.payload)
            if not isinstance(data, dict):
                return
            if role == 'gateway':
                self.record(message.topic, data)
                return
            expires = float(data.get('expires_at', 0))
            if not time.time() < expires <= time.time() + 300:
                return
            if 'action' in data:
                if data.get('source', 'camera') != 'camera':
                    return
                job_id = self.store.create_job(data['action'], data.get('user_id'),
                                               job_id=data.get('id'))
            else:
                job_id = data.get('id')
                if not isinstance(job_id, str):
                    return
            self.record(message.topic, {**data, 'id': job_id})
            self.work.put_nowait((job_id, expires))
        except queue.Full:
            if self.store.claim(job_id):
                self._finish(job_id, {'error': {'code': 'busy', 'message': 'Queue is full. Retry later.'}}, 503)
        except (ValueError, TypeError, ServiceError):
            log.warning('Ignored invalid MQTT command')
        except Exception:
            log.exception('MQTT command failed')

    def _finish(self, job_id, result, status):
        self.store.finish(job_id, result, status)
        payload = {'id': job_id, 'http_status': status, 'result': result, 'time': time.time()}
        self.clients['worker'].publish(self.result_topic, json.dumps(payload), qos=1, retain=False)
        if result.get('hardware') is not None:
            event = {'id': job_id, **result['hardware'], 'time': time.time()}
            self.clients['worker'].publish(self.hardware_topic, json.dumps(event), qos=1, retain=False)

    def _worker(self):
        while not self.stopped.is_set():
            try:
                job_id, expires = self.work.get(timeout=1)
            except queue.Empty:
                continue
            job = None
            try:
                if not self.store.claim(job_id):
                    continue  # QoS 1 may redeliver: each database operation executes once.
                job = self.store.job(job_id, private=True)
                if time.time() > expires:
                    raise ServiceError('expired', 'Request expired. Please retry.', 408)
                result, status = self.operations.run(job)
            except ServiceError as exc:
                result, status = {'error': {'code': exc.code, 'message': exc.message}}, exc.status
            except Exception:
                log.exception('Worker operation failed')
                result, status = {'error': {'code': 'internal_error', 'message': 'Operation failed. See service log.'}}, 500
            finally:
                self.work.task_done()
            if job is not None:
                try:
                    result = self.operations.feedback(job, result)
                except Exception:
                    log.exception('Recognition feedback failed')
                    result['hardware'] = {'status': 'error', 'message': 'Hardware feedback failed.'}
            self._finish(job_id, result, status)
