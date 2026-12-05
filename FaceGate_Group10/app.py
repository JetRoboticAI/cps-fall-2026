"""One local web application: browser UI, face API, and MQTT worker."""
import atexit
import os
from pathlib import Path
import threading
import time

import cv2
import numpy as np
import onnxruntime as ort

ROOT = Path(__file__).resolve().parent
os.environ.setdefault('UNIFACE_CACHE_DIR', str(ROOT / 'models'))
os.environ.setdefault('DATABASE_PATH', str(ROOT / 'data' / 'faces.sqlite3'))

from flask import jsonify, request, send_from_directory
from face_service.app import create_app as create_face_app
from face_service.errors import ServiceError
from face_service.recognition import UniFaceEngine
from workflow import Camera, Operations, Store
from mqtt_bus import MqttBus
from hardware import AccessHardware


class LockedEngine(UniFaceEngine):
    def __init__(self):
        self.lock = threading.Lock()
        super().__init__()
        # Independent preview pipeline: faster detection without changing templates.
        from uniface.constants import SCRFDWeights
        from uniface.detection import SCRFD
        self.preview_lock = threading.Lock()
        self.preview_name = 'SCRFD 500M / 320'
        self.preview_detector = SCRFD(model_name=SCRFDWeights.SCRFD_500M_KPS,
                                     input_size=(320, 320), providers=['CPUExecutionProvider'])
        options = ort.SessionOptions()
        options.intra_op_num_threads = 1
        options.inter_op_num_threads = 1
        options.log_severity_level = 3
        self.preview_detector.session = ort.InferenceSession(
            str(self.preview_detector._model_path), sess_options=options, providers=['CPUExecutionProvider'])

    def extract(self, data):
        with self.lock:
            return super().extract(data)


def create_app(engine=None, store=None, start_mqtt=True, hardware=None):
    store = store or Store(os.environ['DATABASE_PATH'])
    if engine is None:
        engine = LockedEngine()
    app = create_face_app(engine=engine, store=store)
    app.static_folder = str(ROOT / 'static')
    camera = Camera(os.getenv('CAMERA_URL', 'http://192.168.4.1'))
    preview_lock = getattr(engine, 'preview_lock', getattr(engine, 'lock', threading.Lock()))
    preview_detector = getattr(engine, 'preview_detector', getattr(engine, 'detector', None))
    preview_name = getattr(engine, 'preview_name', 'UniFace')
    if hardware is None and start_mqtt:
        hardware = AccessHardware()
    operations = Operations(engine, store, camera, float(app.config['FACE_MATCH_THRESHOLD']),
                            os.getenv('LEGACY_DATABASE_PATH', str(ROOT.parent / 'SEP769-main' /
                                      'facial_recognition_service/data/faces.sqlite3')), hardware=hardware)
    bus = MqttBus(store, operations, host=os.getenv('MQTT_HOST', '127.0.0.1'),
                  port=int(os.getenv('MQTT_PORT', '1883')), prefix=os.getenv('MQTT_PREFIX', 'facegate'),
                  username=os.getenv('MQTT_USERNAME'), password=os.getenv('MQTT_PASSWORD'))
    app.extensions.update(camera=camera, mqtt=bus, jobs=store, hardware=hardware)
    if start_mqtt:
        bus.start()
        atexit.register(hardware.stop)
        atexit.register(bus.stop)

    @app.after_request
    def no_cache(response):
        response.headers['Cache-Control'] = 'no-store'
        response.headers['X-Content-Type-Options'] = 'nosniff'
        response.headers['X-Frame-Options'] = 'DENY'
        return response

    @app.before_request
    def same_origin():
        if request.method == 'POST' and request.headers.get('Origin'):
            if request.headers['Origin'] != request.host_url.rstrip('/'):
                raise ServiceError('invalid_origin', 'Use the local application page.', 403)

    @app.get('/')
    def index():
        return send_from_directory(app.static_folder, 'index.html')

    @app.get('/api/state')
    def state():
        return jsonify(mqtt={'connected': bus.connected(), 'host': bus.host, 'port': bus.port,
                             'command_topic': bus.command_topic, 'result_topic': bus.result_topic},
                       camera={'url': camera.url, 'last_ok': camera.last_ok, 'error': camera.last_error},
                       model_ready=engine.ready(), preview_model=preview_name, threshold=operations.threshold,
                       hardware=hardware.status() if hardware else {'enabled': False, 'connected': False},
                       users=store.users(), history=store.history(), events=bus.recent(),
                       legacy_available=Path(operations.legacy_path).is_file())

    @app.post('/api/hardware')
    def hardware_settings():
        if hardware is None:
            raise ServiceError('hardware_unavailable', 'Hardware controller is not running.', 503)
        fields = request.get_json(silent=True)
        if not isinstance(fields, dict) or type(fields.get('enabled')) is not bool:
            raise ServiceError('invalid_request', 'enabled must be true or false.')
        try:
            return jsonify(hardware.set_enabled(fields['enabled']))
        except RuntimeError as exc:
            raise ServiceError('hardware_busy', str(exc), 409) from exc

    @app.get('/api/camera/snapshot')
    def snapshot():
        return app.response_class(camera.capture(), mimetype='image/jpeg')

    @app.get('/models/face_landmarker.task')
    def mesh_model():
        return send_from_directory(ROOT / 'models', 'face_landmarker.task')

    @app.post('/api/preview/landmarks')
    def preview_landmarks():
        upload = request.files.get('image')
        if upload is None:
            raise ServiceError('missing_field', 'image is required.')
        data = upload.read()
        if not data.startswith((b'\xff\xd8\xff', b'\x89PNG\r\n\x1a\n')):
            raise ServiceError('invalid_image', 'Use a valid JPEG or PNG image.')
        try:
            image = cv2.imdecode(np.frombuffer(data, dtype=np.uint8), cv2.IMREAD_COLOR)
        except cv2.error as exc:
            raise ServiceError('invalid_image', 'Use a valid JPEG or PNG image.') from exc
        if image is None:
            raise ServiceError('invalid_image', 'Use a valid JPEG or PNG image.')
        height, width = image.shape[:2]
        if max(height, width) > 960:
            scale = 960 / max(height, width)
            image = cv2.resize(image, (round(width * scale), round(height * scale)))
        height, width = image.shape[:2]
        started = time.perf_counter()
        if preview_detector is None:
            raise ServiceError('model_unavailable', 'Preview detector is unavailable.', 503)
        with preview_lock:
            faces = preview_detector.detect(image)
        return jsonify(faces=[{'points': (np.asarray(face.landmarks) / [width, height]).tolist(),
                               'box': (np.asarray(face.bbox) / [width, height, width, height]).tolist()}
                              for face in faces], model=preview_name,
                       elapsed_ms=round((time.perf_counter()-started)*1000))

    @app.post('/api/jobs')
    def submit():
        if not bus.connected():
            raise ServiceError('mqtt_unavailable', 'MQTT broker is offline. Please wait or restart the app.', 503)
        fields = request.get_json(silent=True) if request.is_json else request.form
        if not isinstance(fields, dict) and not hasattr(fields, 'get'):
            raise ServiceError('invalid_request', 'Provide an action.')
        upload = request.files.get('image')
        job_id = store.create_job(fields.get('action'), fields.get('user_id'),
                                  fields.get('source', 'camera'), upload.read() if upload else None)
        try:
            bus.publish(job_id)
        except ServiceError as exc:
            store.finish(job_id, {'error': {'code': exc.code, 'message': exc.message}}, exc.status)
            raise
        return jsonify(id=job_id, status='queued'), 202

    @app.get('/api/jobs/<job_id>')
    def job(job_id):
        return jsonify(store.job(job_id))

    @app.get('/api/users/<path:user_id>/image')
    def user_image(user_id):
        with store._connect() as db:
            row = db.execute('SELECT image,media_type FROM face_templates WHERE user_id=?', (user_id,)).fetchone()
        if not row:
            raise ServiceError('not_found', 'User not found.', 404)
        return app.response_class(row[0], mimetype=row[1])

    return app
