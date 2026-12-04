import express from 'express';
import mariadb from 'mariadb';
import { fileURLToPath } from 'node:url';

const database = process.env.DB_NAME || 'sidewalk_demo';
if (!['sidewalk_demo', 'sidewalk'].includes(database)) {
  throw new Error('DB_NAME must be sidewalk_demo or sidewalk');
}
const pool = mariadb.createPool({
  socketPath: process.env.DB_SOCKET || '/run/mysqld/mysqld.sock',
  user: process.env.DB_USER || 'sidewalk_web',
  password: process.env.DB_PASSWORD,
  database,
  dateStrings: true,
  connectionLimit: 4,
  acquireTimeout: 6_000
});
const app = express();
app.disable('x-powered-by');

const publicDir = fileURLToPath(new URL('./public/', import.meta.url));
const pageSize = 200;
const eventId = /^[1-9][0-9]{0,19}$/;
const validId = value => typeof value === 'string' && eventId.test(value) &&
  BigInt(value) <= 18_446_744_073_709_551_615n;

function utcDate(value) {
  if (typeof value !== 'string' || !/^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}Z$/.test(value)) return null;
  const date = new Date(value);
  if (!Number.isFinite(+date) || date.toISOString() !== value || date.getUTCFullYear() < 1000) return null;
  return value.slice(0, -1).replace('T', ' ');
}

app.use('/api', (_request, response, next) => {
  response.set('Cache-Control', 'no-store');
  next();
});

app.get('/api/config', (_request, response) => {
  response.json({
    mapsKey: process.env.GOOGLE_MAPS_API_KEY || null,
    mapId: process.env.GOOGLE_MAPS_MAP_ID || 'DEMO_MAP_ID',
    demo: database === 'sidewalk_demo'
  });
});

app.get('/api/detections', async (request, response) => {
  const { from, to, beforeTime, beforeId } = request.query;
  const lower = utcDate(from), upper = utcDate(to);
  const cursorTime = beforeTime && typeof beforeTime === 'string' &&
    /^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d\.\d{6}$/.test(beforeTime) &&
    utcDate(beforeTime.replace(' ', 'T').slice(0, -3) + 'Z')
    ? beforeTime : null;
  if (!lower || !upper || lower >= upper ||
      ((beforeTime !== undefined || beforeId !== undefined) &&
       (!cursorTime || !validId(beforeId)))) {
    return response.status(400).json({ error: 'Enter a valid date and time range.' });
  }

  const rows = await pool.query(
    `SELECT CAST(id AS CHAR) AS id, device_id AS device,
            DATE_FORMAT(detected_at_utc, '%Y-%m-%d %H:%i:%s.%f') AS cursorTime,
            latitude, longitude, latitude_error_m AS latitudeError,
            longitude_error_m AS longitudeError, max_confidence AS confidence
     FROM map_detections
     WHERE detected_at_utc >= ? AND detected_at_utc < ?
     ${cursorTime ? 'AND (detected_at_utc < ? OR (detected_at_utc = ? AND id < CAST(? AS UNSIGNED)))' : ''}
     ORDER BY detected_at_utc DESC, id DESC LIMIT ?`,
    [lower, upper, ...(cursorTime ? [cursorTime, cursorTime, beforeId] : []), pageSize + 1]);
  const more = rows.length > pageSize;
  const results = rows.slice(0, pageSize).map(row => ({
    ...row, detectedAt: row.cursorTime.replace(' ', 'T') + 'Z'
  }));
  const last = results.at(-1);
  response.json({ results, next: more ? { beforeTime: last.cursorTime, beforeId: last.id } : null });
});

async function sendImage(request, response, mapOnly) {
  const { id } = request.params;
  if (!validId(id)) return response.sendStatus(404);
  const rows = await pool.query(
    `SELECT i.jpeg FROM detection_images i
     ${mapOnly ? 'JOIN map_detections d ON d.id=i.event_id' : ''}
     WHERE i.event_id=CAST(? AS UNSIGNED)`,
    [id]);
  if (!rows.length) return response.sendStatus(404);
  response.set('X-Content-Type-Options', 'nosniff').type('jpeg').send(rows[0].jpeg);
}

app.get('/api/detections/:id/image', (request, response) => sendImage(request, response, true));
app.get('/api/records/:id/image', (request, response) => sendImage(request, response, false));

app.get('/api/records', async (request, response) => {
  const { beforeId } = request.query;
  if (beforeId !== undefined && !validId(beforeId)) {
    return response.status(400).json({ error: 'Invalid detection page.' });
  }
  const size = 50;
  const rows = await pool.query(
    `SELECT CAST(d.id AS CHAR) AS id, d.event_key, d.device_id, d.frame_at_utc,
            d.detected_at_utc, d.gps_fix_at_utc, d.latitude, d.longitude,
            d.latitude_error_m, d.longitude_error_m, d.class_id, d.class_name,
            d.max_confidence, d.review_status, d.reviewed_at_utc, d.reviewed_by, d.deleted_at_utc,
            EXISTS(SELECT 1 FROM detection_images i WHERE i.event_id=d.id) AS hasImage
     FROM detection_events d
     ${beforeId ? 'WHERE d.id < CAST(? AS UNSIGNED)' : ''}
     ORDER BY d.id DESC LIMIT ?`,
    [...(beforeId ? [beforeId] : []), size + 1]);
  const results = rows.slice(0, size);
  if (results.length) {
    const placeholders = results.map(() => 'CAST(? AS UNSIGNED)').join(',');
    const boxes = await pool.query(
      `SELECT CAST(event_id AS CHAR) AS eventId, box_number, x, y, width, height, confidence
       FROM detection_boxes WHERE event_id IN (${placeholders})
       ORDER BY event_id DESC, box_number`,
      results.map(row => row.id));
    const byId = new Map(results.map(row => [row.id, []]));
    for (const { eventId, ...box } of boxes) byId.get(eventId).push(box);
    for (const row of results) {
      row.boxes = byId.get(row.id);
      row.hasImage = Number(row.hasImage) !== 0;
    }
  }
  response.json({ results, next: rows.length > size ? results.at(-1).id : null });
});

app.patch('/api/detections/:id/incorrect', async (request, response) => {
  const { id } = request.params;
  if (!validId(id)) return response.sendStatus(404);
  // A custom header prevents a cross-origin form from issuing a review.
  if (request.get('X-Sidewalk-Review') !== '1') return response.sendStatus(403);
  const result = await pool.query(
    `UPDATE detection_events SET review_status='incorrect',
     reviewed_at_utc=UTC_TIMESTAMP(6), reviewed_by=?
     WHERE id=CAST(? AS UNSIGNED) AND review_status IN ('unreviewed','confirmed')
       AND latitude IS NOT NULL AND longitude IS NOT NULL AND deleted_at_utc IS NULL`,
    [process.env.REVIEWER_NAME || 'local-map-reviewer', id]);
  return response.sendStatus(result.affectedRows ? 204 : 404);
});

app.delete('/api/records/:id', async (request, response) => {
  const { id } = request.params;
  if (!validId(id)) return response.sendStatus(404);
  if (request.get('X-Sidewalk-Review') !== '1') return response.sendStatus(403);
  await pool.query(
    'UPDATE detection_events SET deleted_at_utc=UTC_TIMESTAMP(6) WHERE id=CAST(? AS UNSIGNED) AND deleted_at_utc IS NULL',
    [id]);
  const [record] = await pool.query(
    'SELECT deleted_at_utc FROM detection_events WHERE id=CAST(? AS UNSIGNED)', [id]);
  if (!record) return response.sendStatus(404);
  response.json({ deletedAt: record.deleted_at_utc });
});

app.use(express.static(publicDir));
app.use((error, _request, response, _next) => {
  console.error('Request failed:', error.code || error.message);
  response.status(500).json({ error: 'The detection database is unavailable.' });
});

const host = process.env.HOST || '127.0.0.1';
if (!['127.0.0.1', '::1', 'localhost', '0.0.0.0'].includes(host)) {
  throw new Error('Set HOST to a loopback address or 0.0.0.0 for LAN access');
}
const server = app.listen(Number(process.env.PORT || 3000), host, () => {
  console.log(`Sidewalk map listening on http://${host.includes(':') ? '[' + host + ']' : host}:${server.address().port} (${database})`);
});
for (const signal of ['SIGINT','SIGTERM']) {
  process.once(signal, () => server.close(() => pool.end()));
}
