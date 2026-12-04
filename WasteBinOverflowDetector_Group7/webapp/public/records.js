const body = document.getElementById('record-rows');
const status = document.getElementById('records-status');
const more = document.getElementById('records-more');
let next = null;

function element(tag, value) {
  const node = document.createElement(tag);
  if (value !== undefined) node.textContent = value ?? '—';
  return node;
}

function fields(items) {
  const list = element('dl');
  for (const [label, value] of items) list.append(element('dt', label), element('dd', value));
  return list;
}

function render(event) {
  const row = body.insertRow();
  const heading = element('th', event.id);
  heading.scope = 'row';
  row.append(heading);
  row.insertCell().append(fields([['Event key', event.event_key], ['Device', event.device_id]]));
  row.insertCell().append(fields([
    ['Class ID', event.class_id], ['Name', event.class_name], ['Max confidence', event.max_confidence]
  ]));
  row.insertCell().append(fields([
    ['Frame', event.frame_at_utc], ['Detected', event.detected_at_utc], ['GPS fix', event.gps_fix_at_utc]
  ]));
  const gps = row.insertCell();
  if (event.latitude === null || event.longitude === null) gps.append(element('strong', 'No GPS fix'));
  gps.append(fields([
    ['Latitude', event.latitude], ['Longitude', event.longitude],
    ['Latitude error (m)', event.latitude_error_m], ['Longitude error (m)', event.longitude_error_m]
  ]));
  row.insertCell().append(fields([
    ['Status', event.review_status], ['Reviewer', event.reviewed_by], ['Reviewed', event.reviewed_at_utc]
  ]));
  const boxes = element('ul');
  boxes.className = 'boxes';
  for (const box of event.boxes) {
    boxes.append(element('li',
      `#${box.box_number} · x ${box.x}, y ${box.y}, width ${box.width}, height ${box.height} · confidence ${box.confidence}`));
  }
  row.insertCell().append(event.boxes.length ? boxes : element('span', '—'));

  const evidence = row.insertCell();
  if (event.hasImage) {
    const link = element('a');
    link.href = `/api/records/${event.id}/image`;
    link.target = '_blank';
    link.rel = 'noopener';
    const thumbnail = element('img');
    thumbnail.loading = 'lazy';
    thumbnail.src = link.href;
    thumbnail.alt = '';
    link.append(thumbnail, 'Open JPEG');
    evidence.append(link);
  } else {
    evidence.textContent = '—';
  }
  const actions = row.insertCell();
  const showDeleted = timestamp => {
    row.classList.add('record-deleted');
    actions.replaceChildren(fields([['Deleted (UTC)', timestamp]]));
  };
  if (event.deleted_at_utc) {
    showDeleted(event.deleted_at_utc);
    return;
  }
  const remove = element('button', 'Delete');
  remove.type = 'button';
  remove.className = 'danger';
  remove.setAttribute('aria-label', `Delete record ${event.id}`);
  const feedback = element('p');
  feedback.setAttribute('role', 'alert');
  feedback.hidden = true;
  actions.append(remove, feedback);
  remove.addEventListener('click', async () => {
    if (!window.confirm(`Delete record ${event.id} from the map? Its evidence will stay in detection records.`)) return;
    remove.disabled = true;
    feedback.hidden = true;
    try {
      const response = await fetch(`/api/records/${event.id}`, {
        method: 'DELETE', headers: { 'X-Sidewalk-Review': '1' }
      });
      if (!response.ok) throw new Error('Could not delete this record.');
      const { deletedAt } = await response.json();
      showDeleted(deletedAt);
      status.textContent = `Record ${event.id} deleted from the map.`;
    } catch (error) {
      feedback.textContent = error.message;
      feedback.hidden = false;
      remove.disabled = false;
    }
  });
}

async function load() {
  more.disabled = true;
  status.classList.remove('error');
  status.textContent = 'Loading records…';
  try {
    const response = await fetch('/api/records' + (next ? '?beforeId=' + encodeURIComponent(next) : ''));
    if (!response.ok) throw new Error('Could not load detection records.');
    const page = await response.json();
    page.results.forEach(render);
    next = page.next;
    more.hidden = !next;
    const count = body.rows.length;
    status.textContent = count ? `${count} ${count === 1 ? 'record' : 'records'} shown` : 'No detections have been stored.';
  } catch (error) {
    status.classList.add('error');
    status.textContent = error.message;
    more.textContent = 'Retry';
    more.hidden = false;
  } finally {
    if (!status.classList.contains('error')) more.textContent = 'Load older records';
    more.disabled = false;
  }
}

more.addEventListener('click', load);
load();
