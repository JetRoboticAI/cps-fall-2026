const el = id => document.getElementById(id);
const centre = { lat: 43.553, lng: -79.742 };
const formatter = new Intl.DateTimeFormat(undefined, { dateStyle: 'medium', timeStyle: 'short' });
let range, results = [], next, selected, requestVersion = 0;
let map, maps, AdvancedMarkerElement, markers = [];

function confidence(value) {
  return new Intl.NumberFormat(undefined, { style: 'percent', maximumFractionDigits: 1 }).format(value);
}

function confidenceBand(value) {
  if (value < 0.70) return 'low';
  if (value < 0.85) return 'medium';
  return 'high';
}

function localInput(date) {
  return new Date(+date - date.getTimezoneOffset() * 60_000).toISOString().slice(0, 16);
}

function recentRange() {
  const end = new Date(Math.floor(Date.now() / 60_000) * 60_000 + 60_000);
  const start = new Date(end);
  start.setDate(start.getDate() - 7);
  el('from').value = localInput(start);
  el('to').value = localInput(end);
  applyRange();
}

async function api(url, options) {
  const response = await fetch(url, options);
  if (!response.ok) {
    const data = await response.json().catch(() => ({}));
    throw new Error(data.error || `Request failed (${response.status}).`);
  }
  return response.status === 204 ? null : response.json();
}

function applyRange() {
  const from = new Date(el('from').value), to = new Date(el('to').value);
  if (!(from < to)) {
    el('error').textContent = 'The end time must be later than the start time.';
    el('error').hidden = false;
    return;
  }
  range = { from: from.toISOString(), to: to.toISOString() };
  loadResults();
}

async function loadResults(append = false) {
  const version = ++requestVersion;
  const cursor = append ? next : null;
  el('error').hidden = true;
  el('more').disabled = true;
  if (!append) el('count').textContent = 'Loading…';
  try {
    const query = new URLSearchParams({ ...range, ...cursor });
    const data = await api('/api/detections?' + query);
    if (version !== requestVersion) return;
    results = append ? [...results, ...data.results] : data.results;
    next = data.next;
    renderResults();
    renderMarkers();
  } catch (error) {
    if (version !== requestVersion) return;
    el('error').textContent = error.message;
    el('error').hidden = false;
    if (!append) {
      results = [];
      next = null;
      renderResults();
      renderMarkers();
      el('empty').hidden = true;
    }
  } finally {
    if (version === requestVersion) el('more').disabled = false;
  }
}

function renderResults() {
  const items = results.map(event => {
    const wrap = document.createElement('li');
    const button = document.createElement('button');
    const date = document.createElement('strong');
    const device = document.createElement('small');
    const score = document.createElement('span');
    button.className = 'result';
    button.type = 'button';
    date.textContent = formatter.format(new Date(event.detectedAt));
    device.textContent = event.device;
    score.className = 'confidence';
    score.textContent = confidence(event.confidence);
    button.append(date, device, score);
    button.addEventListener('click', () => showDetails(event));
    wrap.append(button);
    return wrap;
  });
  el('results').replaceChildren(...items);
  el('count').textContent = `${results.length}${next ? '+' : ''} shown`;
  el('map-count').textContent = `${results.length} ${results.length === 1 ? 'pin' : 'pins'}`;
  el('empty').hidden = !!results.length;
  el('more').hidden = !next;
}

function renderMarkers() {
  if (!map) return;
  for (const marker of markers) marker.map = null;
  const bounds = new maps.LatLngBounds();
  markers = results.map(event => {
    const position = { lat: event.latitude, lng: event.longitude };
    bounds.extend(position);
    const band = confidenceBand(event.confidence);
    const pin = document.createElement('span');
    pin.className = `map-pin band-${band}`;
    pin.setAttribute('aria-hidden', 'true');
    const marker = new AdvancedMarkerElement({
      map, position, gmpClickable: true,
      title: `Overflowing bin, ${band} confidence, ${formatter.format(new Date(event.detectedAt))}`
    });
    marker.append(pin);
    marker.addEventListener('gmp-click', () => showDetails(event));
    return marker;
  });
  if (results.length === 1) {
    map.setCenter(bounds.getCenter());
    map.setZoom(16);
  } else if (results.length > 1) {
    map.fitBounds(bounds, 64);
  }
}

function showDetails(event) {
  selected = event;
  el('image-error').hidden = true;
  el('evidence').hidden = false;
  el('evidence').src = `/api/detections/${event.id}/image`;
  el('confirmation').hidden = true;
  el('incorrect').hidden = false;
  el('review-error').hidden = true;
  const fields = [
    ['Detected', formatter.format(new Date(event.detectedAt))],
    ['Confidence', confidence(event.confidence)],
    ['Device', event.device],
    ['Camera GPS', `${event.latitude.toFixed(5)}, ${event.longitude.toFixed(5)}`]
  ];
  if (event.latitudeError != null && event.longitudeError != null) {
    fields.push(['GPS estimates', `${event.latitudeError.toFixed(1)} m lat / ${event.longitudeError.toFixed(1)} m lon`]);
  }
  el('metadata').replaceChildren(...fields.flatMap(([label, value]) => {
    const dt = document.createElement('dt'), dd = document.createElement('dd');
    dt.textContent = label;
    dd.textContent = value;
    return [dt, dd];
  }));
  if (!el('details').open) el('details').showModal();
}

function mapMessage(message) {
  el('map-message').textContent = message;
  el('map-message').hidden = !message;
}

async function loadMap(config) {
  if (!config.mapsKey) {
    mapMessage('Add GOOGLE_MAPS_API_KEY to webapp/.env and restart the server to display the map.');
    return;
  }
  let authFailed = false;
  window.gm_authFailure = () => {
    authFailed = true;
    mapMessage('Google Maps could not authenticate. Check the API key and its website restrictions.');
  };
  await new Promise((resolve, reject) => {
    const script = document.createElement('script');
    const timeout = setTimeout(() => reject(new Error('Google Maps timed out.')), 15_000);
    window.sidewalkMapReady = () => { clearTimeout(timeout); resolve(); };
    script.onerror = () => { clearTimeout(timeout); reject(new Error('Google Maps could not load.')); };
    const url = new URL('https://maps.googleapis.com/maps/api/js');
    url.search = new URLSearchParams({ key: config.mapsKey, v: 'weekly', loading: 'async', callback: 'sidewalkMapReady' });
    script.src = url.href;
    script.async = true;
    document.head.append(script);
  });
  maps = window.google.maps;
  const [mapLibrary, markerLibrary] = await Promise.all([maps.importLibrary('maps'), maps.importLibrary('marker')]);
  AdvancedMarkerElement = markerLibrary.AdvancedMarkerElement;
  map = new mapLibrary.Map(el('map'), {
    center: centre, zoom: 14, mapId: config.mapId, streetViewControl: false, mapTypeControl: false
  });
  if (!authFailed) mapMessage('');
  renderMarkers();
}

el('filters').addEventListener('submit', event => { event.preventDefault(); applyRange(); });
el('recent').addEventListener('click', recentRange);
el('more').addEventListener('click', () => loadResults(true));
el('close').addEventListener('click', () => el('details').close());
el('evidence').addEventListener('error', () => {
  el('evidence').hidden = true;
  el('image-error').hidden = false;
});
el('incorrect').addEventListener('click', () => {
  el('incorrect').hidden = true;
  el('confirmation').hidden = false;
  el('confirm').focus();
});
el('cancel').addEventListener('click', () => {
  el('confirmation').hidden = true;
  el('incorrect').hidden = false;
  el('incorrect').focus();
});
el('confirm').addEventListener('click', async () => {
  el('confirm').disabled = true;
  try {
    await api(`/api/detections/${selected.id}/incorrect`, {
      method: 'PATCH', headers: { 'X-Sidewalk-Review': '1' }
    });
    el('details').close();
    loadResults();
  } catch (error) {
    el('review-error').hidden = false;
    el('review-error').textContent = error.message;
  } finally {
    el('confirm').disabled = false;
  }
});

el('zone').textContent = Intl.DateTimeFormat().resolvedOptions().timeZone;
recentRange();
api('/api/config').then(loadMap).catch(error => mapMessage(error.message));
