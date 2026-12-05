"""HTTP boundary. Authentication and user identity resolution belong to callers."""
import math
import os
from flask import Flask, jsonify, request
from werkzeug.exceptions import HTTPException
from .errors import ServiceError
from .storage import SQLiteStore


def create_app(engine=None, store=None, config=None):
    app = Flask(__name__)
    app.config.update(MAX_CONTENT_LENGTH=5 * 1024 * 1024,
                      FACE_MATCH_THRESHOLD=os.getenv('FACE_MATCH_THRESHOLD', '0.6'),
                      DATABASE_PATH=os.getenv('DATABASE_PATH', '/data/faces.sqlite3'))
    if config:
        app.config.update(config)
    threshold = float(app.config['FACE_MATCH_THRESHOLD'])
    if not math.isfinite(threshold) or not -1 <= threshold <= 1:
        raise ValueError('FACE_MATCH_THRESHOLD must be finite and between -1 and 1.')
    if engine is None:
        try:
            from .recognition import UniFaceEngine
            engine = UniFaceEngine()
        except Exception:
            app.logger.error('Model initialization failed; service is not ready.')
    if store is None:
        try:
            store = SQLiteStore(app.config['DATABASE_PATH'])
        except ServiceError:
            app.logger.error('Database initialization failed; service is not ready.')
    app.extensions['face_engine'] = engine
    app.extensions['face_store'] = store

    def ensure_ready():
        if engine is None or not engine.ready():
            raise ServiceError('model_unavailable', 'Model is not ready.', 503)
        if store is None or not store.health():
            raise ServiceError('database_unavailable', 'Database is not ready.', 503)

    def image_bytes():
        image = request.files.get('image')
        if image is None:
            raise ServiceError('missing_field', 'image is required.')
        return image.read()

    @app.errorhandler(ServiceError)
    def service_error(exc):
        return jsonify(error={'code': exc.code, 'message': exc.message}), exc.status

    @app.errorhandler(HTTPException)
    def http_error(exc):
        code = 'image_too_large' if exc.code == 413 else 'http_error'
        return jsonify(error={'code': code, 'message': exc.description}), exc.code

    @app.errorhandler(Exception)
    def unexpected_error(exc):
        app.logger.error('Unexpected request failure (%s).', type(exc).__name__)
        return jsonify(error={'code': 'internal_error', 'message': 'Internal service error.'}), 500

    @app.get('/health')
    def health():
        ensure_ready()
        return jsonify(status='ready')

    @app.post('/api/v1/faces/enroll')
    def enroll():
        user_id = request.form.get('user_id')
        if user_id is None or not user_id.strip():
            raise ServiceError('missing_field', 'A non-empty user_id is required.')
        data = image_bytes()
        ensure_ready()
        media_type, vector = engine.extract(data)
        created = store.upsert(user_id, data, media_type, vector, engine.model_key)
        return jsonify(status='enrolled' if created else 'updated', user_id=user_id), 201 if created else 200

    @app.post('/api/v1/faces/recognize')
    def recognize():
        data = image_bytes()
        ensure_ready()
        _, vector = engine.extract(data)
        from .recognition import match
        return jsonify(match(vector, store.list_templates(), engine.model_key, threshold))

    return app
