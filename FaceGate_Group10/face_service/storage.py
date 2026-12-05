"""Transactional single-template storage; query paths never load original images."""
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from datetime import datetime, timezone
import numpy as np
from .errors import ServiceError


class SQLiteStore:
    def __init__(self, path):
        self.path = str(path)
        try:
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
            with self._connect() as conn:
                conn.execute('''CREATE TABLE IF NOT EXISTS face_templates (
                    user_id TEXT PRIMARY KEY NOT NULL,
                    image BLOB NOT NULL, media_type TEXT NOT NULL,
                    embedding BLOB NOT NULL, model_key TEXT NOT NULL,
                    created_at TEXT NOT NULL, updated_at TEXT NOT NULL)''')
        except (OSError, sqlite3.Error) as exc:
            raise ServiceError('database_unavailable', 'Database initialization failed.', 503) from exc

    @contextmanager
    def _connect(self):
        conn = sqlite3.connect(self.path, timeout=5)
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def health(self):
        try:
            with self._connect() as conn:
                conn.execute('SELECT user_id FROM face_templates LIMIT 1').fetchone()
            return True
        except sqlite3.Error:
            return False

    def upsert(self, user_id, image, media_type, embedding, model_key):
        vector = np.asarray(embedding, dtype='<f4')
        if vector.shape != (512,) or not np.isfinite(vector).all():
            raise ServiceError('invalid_embedding', 'Invalid embedding.', 503)
        now = datetime.now(timezone.utc).isoformat()
        try:
            with self._connect() as conn:
                conn.execute('BEGIN IMMEDIATE')
                created = conn.execute('SELECT 1 FROM face_templates WHERE user_id=?', (user_id,)).fetchone() is None
                conn.execute('''INSERT INTO face_templates VALUES (?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(user_id) DO UPDATE SET image=excluded.image,
                    media_type=excluded.media_type, embedding=excluded.embedding,
                    model_key=excluded.model_key, updated_at=excluded.updated_at''',
                    (user_id, image, media_type, vector.tobytes(), model_key, now, now))
            return created
        except sqlite3.Error as exc:
            raise ServiceError('database_unavailable', 'Database write failed.', 503) from exc

    def list_templates(self):
        try:
            with self._connect() as conn:
                rows = conn.execute('SELECT user_id, embedding, model_key FROM face_templates ORDER BY user_id').fetchall()
            templates = []
            for user_id, blob, model_key in rows:
                vector = np.frombuffer(blob, dtype='<f4').copy()
                if vector.shape != (512,) or not np.isfinite(vector).all():
                    raise ValueError('Invalid stored embedding')
                templates.append(dict(user_id=user_id, embedding=vector, model_key=model_key))
            return templates
        except (sqlite3.Error, ValueError) as exc:
            raise ServiceError('database_unavailable', 'Database read failed.', 503) from exc
