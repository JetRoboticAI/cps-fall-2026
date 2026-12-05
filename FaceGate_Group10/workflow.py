"""SQLite jobs and the camera/recognition operations used by the MQTT worker."""
import json
import sqlite3
import threading
import time
import uuid
from pathlib import Path

import requests

from face_service.errors import ServiceError
from face_service.recognition import match
from face_service.storage import SQLiteStore


class Store(SQLiteStore):
    def __init__(self, path):
        super().__init__(path)
        with self._connect() as db:
            db.execute('''CREATE TABLE IF NOT EXISTS jobs (
                id TEXT PRIMARY KEY, action TEXT, user_id TEXT, source TEXT,
                image BLOB, status TEXT, created REAL, result TEXT, http_status INTEGER)''')
            db.execute("UPDATE jobs SET status='failed', image=NULL, result=?, http_status=503 "
                       "WHERE status IN ('queued','running')",
                       (json.dumps({'error': {'code': 'interrupted', 'message': 'Service restarted. Please retry.'}}),))

    def create_job(self, action, user_id=None, source='camera', image=None, job_id=None):
        if action not in ('enroll', 'recognize', 'delete', 'import'):
            raise ServiceError('invalid_action', 'Unsupported action.')
        if action in ('enroll', 'delete') and (not isinstance(user_id, str) or not user_id.strip()):
            raise ServiceError('missing_field', 'A non-empty user_id is required.')
        if user_id is not None and (not isinstance(user_id, str) or len(user_id) > 200):
            raise ServiceError('invalid_user_id', 'User ID must be at most 200 characters.')
        if source not in ('camera', 'upload'):
            raise ServiceError('invalid_source', 'Choose camera or upload.')
        if action in ('enroll', 'recognize') and source == 'upload' and not image:
            raise ServiceError('missing_field', 'Choose an image to upload.')
        job_id = job_id or str(uuid.uuid4())
        if not isinstance(job_id, str) or not 1 <= len(job_id) <= 100:
            raise ServiceError('invalid_id', 'Invalid request ID.')
        self.expire_jobs()
        with self._connect() as db:
            db.execute('BEGIN IMMEDIATE')
            if db.execute('SELECT 1 FROM jobs WHERE id=?', (job_id,)).fetchone():
                return job_id
            if db.execute("SELECT count(*) FROM jobs WHERE status IN ('queued','running')").fetchone()[0] >= 16:
                raise ServiceError('busy', 'Too many pending requests. Please wait.', 503)
            db.execute('INSERT OR IGNORE INTO jobs VALUES (?,?,?,?,?,?,?,?,?)',
                       (job_id, action, user_id, source, image, 'queued', time.time(), None, None))
        return job_id

    def expire_jobs(self):
        with self._connect() as db:
            db.execute("UPDATE jobs SET status='failed', image=NULL, result=?, http_status=408 "
                       "WHERE status='queued' AND created < ?",
                       (json.dumps({'error': {'code': 'expired', 'message': 'Request expired. Please retry.'}}),
                        time.time() - 120))

    def job(self, job_id, private=False):
        self.expire_jobs()
        with self._connect() as db:
            db.row_factory = sqlite3.Row
            row = db.execute('SELECT * FROM jobs WHERE id=?', (job_id,)).fetchone()
        if row is None:
            raise ServiceError('not_found', 'Request not found.', 404)
        result = dict(row)
        if not private:
            result.pop('image')
        result['result'] = json.loads(result['result']) if result['result'] else None
        return result

    def claim(self, job_id):
        with self._connect() as db:
            return db.execute("UPDATE jobs SET status='running' WHERE id=? AND status='queued'",
                              (job_id,)).rowcount == 1

    def finish(self, job_id, result, status):
        with self._connect() as db:
            db.execute('UPDATE jobs SET status=?, result=?, http_status=?, image=NULL WHERE id=?',
                       ('completed' if status < 400 else 'failed', json.dumps(result), status, job_id))

    def users(self):
        with self._connect() as db:
            rows = db.execute('SELECT user_id,created_at,updated_at FROM face_templates ORDER BY user_id').fetchall()
        return [dict(zip(('user_id', 'created_at', 'updated_at'), row)) for row in rows]

    def history(self):
        self.expire_jobs()
        with self._connect() as db:
            ids = [row[0] for row in db.execute('SELECT id FROM jobs ORDER BY created DESC LIMIT 40')]
        return [self.job(key) for key in ids]

    def delete_user(self, user_id):
        with self._connect() as db:
            removed = db.execute('DELETE FROM face_templates WHERE user_id=?', (user_id,)).rowcount
        if not removed:
            raise ServiceError('not_found', 'User not found.', 404)
        return {'status': 'deleted', 'user_id': user_id}

    def import_users(self, path):
        path = Path(path)
        if not path.is_file():
            raise ServiceError('not_found', 'Previous project database was not found.', 404)
        with sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True) as original:
            rows = original.execute('SELECT * FROM face_templates').fetchall()
        with self._connect() as db:
            before = db.total_changes
            db.executemany('INSERT OR IGNORE INTO face_templates VALUES (?,?,?,?,?,?,?)', rows)
            added = db.total_changes - before
        return {'status': 'imported', 'imported': added, 'skipped': len(rows) - added}


class Camera:
    def __init__(self, url):
        self.url = url.rstrip('/')
        self.lock = threading.Lock()
        self.last_ok = None
        self.last_error = None

    def capture(self):
        try:
            with self.lock, requests.Session() as session:
                session.trust_env = False
                with session.get(self.url + '/capture', params={'_cb': time.time_ns()},
                                 stream=True, timeout=(3, 12)) as response:
                    response.raise_for_status()
                    data = bytearray()
                    for chunk in response.iter_content(65536):
                        data.extend(chunk)
                        if len(data) > 4 * 1024 * 1024:
                            raise ServiceError('image_too_large', 'Lower the camera resolution.', 413)
            if not data.startswith(b'\xff\xd8\xff'):
                raise ServiceError('camera_unavailable', 'Camera returned an invalid JPEG.', 503)
            self.last_ok, self.last_error = time.time(), None
            return bytes(data)
        except (requests.RequestException, ServiceError) as exc:
            self.last_error = 'Camera unavailable. Connect the Pi to the ELEGOO hotspot.'
            if isinstance(exc, ServiceError):
                raise
            raise ServiceError('camera_unavailable', self.last_error, 503) from exc


class Operations:
    def __init__(self, engine, store, camera, threshold, legacy_path, hardware=None):
        self.engine, self.store, self.camera = engine, store, camera
        self.threshold, self.legacy_path = threshold, legacy_path
        self.hardware = hardware

    def run(self, job):
        action, user_id = job['action'], job['user_id']
        if action == 'delete':
            return self.store.delete_user(user_id), 200
        if action == 'import':
            return self.store.import_users(self.legacy_path), 200
        if self.engine is None or not self.engine.ready():
            raise ServiceError('model_unavailable', 'Face models are not ready.', 503)
        image = job['image'] if job['source'] == 'upload' else self.camera.capture()
        media_type, vector = self.engine.extract(image)
        if action == 'enroll':
            created = self.store.upsert(user_id, image, media_type, vector, self.engine.model_key)
            return {'status': 'enrolled' if created else 'updated', 'user_id': user_id}, 201 if created else 200
        result = match(vector, self.store.list_templates(), self.engine.model_key, self.threshold)
        return result, 200

    def feedback(self, job, result):
        """Apply feedback once at the MQTT worker boundary, including recognition errors."""
        if self.hardware is not None and job['action'] == 'recognize':
            decision = 'denied' if result.get('error') else result.get('status')
            result['hardware'] = self.hardware.apply(decision)
            if result.get('error') and result['hardware'] is not None:
                result['hardware']['reason'] = result['error']['code']
        return result
