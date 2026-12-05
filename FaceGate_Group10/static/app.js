'use strict';
const $ = id => document.getElementById(id);
const icon = (name, className='') => `<svg class="${className}" aria-hidden="true"><use href="#${name}"/></svg>`;
const escapeHTML = value => String(value ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
let state = {users: [], history: [], events: []};
let source = 'camera', upload = null, busy = false, previewBusy = false, previewURL = null;
let resultTime = 0, continuousTimer = null, currentJob = null, previewOnline = false;
let previewBlob = null;
let previewTimer = null;
const LIGHT_PREVIEW_INTERVAL_MS = 200;
const DENSE_PREVIEW_INTERVAL_MS = 3000;
let landmarker = null, FaceLandmarkerClass = null, meshLoading = null, frameVersion = 0;
const labels = {enroll:'Enroll face', recognize:'Recognition', delete:'Delete person', import:'Import people'};
const statusLabels = {enrolled:'Enrolled', updated:'Template updated', matched:'Match found', unknown:'Unknown face', deleted:'Deleted', imported:'Imported', queued:'Queued', running:'Processing', completed:'Completed', failed:'Failed'};
const errorLabels = {no_face:'No face detected. Face the camera and improve the lighting.', multiple_faces:'Multiple faces detected. Include only one person.', model_mismatch:'Stored templates use a different model. Please re-enroll.', camera_unavailable:'Camera unavailable. Check the ELEGOO hotspot connection.', invalid_image:'Please use a valid JPEG or PNG photo.', mqtt_unavailable:'MQTT is offline. Wait for reconnection or restart the app.', image_too_large:'Image too large. Use a photo smaller than 5 MiB.', missing_field:'Enter a person ID or choose a photo.', expired:'Request expired. Please try again.', interrupted:'The service restarted. Please try again.'};
function errorText(result) { return errorLabels[result?.error?.code] || result?.error?.message || 'Request failed. Please try again.'; }
function clock(time) { return new Date((time || Date.now()/1000)*1000).toLocaleTimeString('en-CA', {hour12:false}); }
function toast(text) { $('toast').textContent = text; $('toast').hidden = false; clearTimeout(toast.timer); toast.timer = setTimeout(() => $('toast').hidden = true, 4500); }
async function api(path, options = {}) {
  const response = await fetch(path, {...options, signal: options.signal || AbortSignal.timeout(25000)});
  const data = await response.json();
  if (!response.ok) throw new Error(errorText(data));
  return data;
}
function showPage(page) {
  document.querySelectorAll('.page').forEach(el => el.classList.toggle('active', el.id === page));
  document.querySelectorAll('.nav').forEach(el => {const active=el.dataset.page===page; el.classList.toggle('active',active); if(active) el.setAttribute('aria-current','page'); else el.removeAttribute('aria-current');});
  const copy = {workspace:['Recognition','Recognition workspace','Capture a face. Verify an identity.'],people:['People','Familiar faces','A considered directory of the people you know.'],activity:['Activity & MQTT','Activity & messages','A clear account of every request and response.']}[page];
  $('page-label').textContent = copy[0]; $('heading').textContent = copy[1]; $('subtitle').textContent = copy[2];
  if (page === 'workspace') schedulePreview(0);
  else clearTimeout(previewTimer);
}
document.querySelectorAll('[data-page]').forEach(el => el.onclick = () => showPage(el.dataset.page));
document.querySelectorAll('[data-goto]').forEach(el => el.onclick = () => showPage(el.dataset.goto));
function confirmAction(title, message) {
  $('confirm-title').textContent = title; $('confirm-message').textContent = message;
  $('confirm-dialog').showModal();
  return new Promise(resolve => {
    const done = value => { $('confirm-dialog').close(); resolve(value); };
    $('confirm-ok').onclick = () => done(true); $('confirm-cancel').onclick = () => done(false);
    $('confirm-dialog').oncancel = event => {event.preventDefault(); done(false);};
  });
}
async function loadMesh() {
  if (landmarker) return landmarker;
  if (meshLoading) return meshLoading;
  $('mesh-status').textContent = 'Loading the mesh model…';
  meshLoading = (async () => {
    const {FilesetResolver, FaceLandmarker} = await import('/static/vendor/mediapipe/vision_bundle.mjs');
    FaceLandmarkerClass = FaceLandmarker;
    const fileset = await FilesetResolver.forVisionTasks('/static/vendor/mediapipe/wasm');
    landmarker = await FaceLandmarker.createFromOptions(fileset, {
      baseOptions:{modelAssetPath:'/models/face_landmarker.task', delegate:'CPU'},
      runningMode:'IMAGE', numFaces:2, outputFaceBlendshapes:false, outputFacialTransformationMatrixes:false,
      minFaceDetectionConfidence:0.5, minFacePresenceConfidence:0.5
    });
    return landmarker;
  })().catch(error => {meshLoading = null; throw error;});
  return meshLoading;
}
function clearMesh() { const canvas=$('mesh-canvas'); canvas.getContext('2d').clearRect(0,0,canvas.width,canvas.height); }
async function drawMesh(version) {
  clearMesh();
  if ($('mesh-mode').value === 'off' || $('preview').hidden) { $('mesh-status').textContent='Overlay off'; return; }
  if ($('mesh-mode').value === 'light') {
    try {
      $('mesh-status').textContent='Detecting five landmarks…';
      const form=new FormData(); form.set('image',previewBlob,'preview.jpg');
      const result=await api('/api/preview/landmarks',{method:'POST',body:form});
      if(version!==frameVersion || $('mesh-mode').value!=='light') return;
      const canvas=$('mesh-canvas'), image=$('preview');
      canvas.width=image.naturalWidth; canvas.height=image.naturalHeight;
      const context=canvas.getContext('2d');
      context.strokeStyle='#8affc5'; context.fillStyle='#c2ffe0'; context.lineWidth=Math.max(1,canvas.width/700);
      for(const face of result.faces) {
        const [x1,y1,x2,y2]=face.box;
        context.strokeRect(x1*canvas.width,y1*canvas.height,(x2-x1)*canvas.width,(y2-y1)*canvas.height);
        context.beginPath();
        for(const [a,b] of [[0,1],[0,2],[1,2],[2,3],[2,4],[3,4]]) {
          context.moveTo(face.points[a][0]*canvas.width,face.points[a][1]*canvas.height);
          context.lineTo(face.points[b][0]*canvas.width,face.points[b][1]*canvas.height);
        }
        context.stroke();
        for(const [x,y] of face.points) {context.beginPath();context.arc(x*canvas.width,y*canvas.height,Math.max(2,canvas.width/350),0,Math.PI*2);context.fill();}
      }
      $('mesh-status').textContent=`${result.faces.length} face(s) · ${result.model || "UniFace"} · ${result.elapsed_ms} ms`;
    } catch(error) {if(version===frameVersion) $('mesh-status').textContent=error.message;}
    return;
  }
  try {
    const detector = await loadMesh();
    if (version !== frameVersion || $('mesh-mode').value !== 'dense' || $('preview').hidden) return;
    const image=$('preview'), canvas=$('mesh-canvas');
    canvas.width=image.naturalWidth; canvas.height=image.naturalHeight;
    const started=performance.now();
    const result=detector.detect(image);
    const elapsed=Math.round(performance.now()-started);
    const context=canvas.getContext('2d');
    const lines=(points, connections, color, width) => {
      context.strokeStyle=color; context.lineWidth=width; context.beginPath();
      for(const edge of connections) {
        const a=points[edge.start], b=points[edge.end];
        if(a && b) { context.moveTo(a.x*canvas.width,a.y*canvas.height); context.lineTo(b.x*canvas.width,b.y*canvas.height); }
      }
      context.stroke();
    };
    for(const points of result.faceLandmarks) {
      lines(points,FaceLandmarkerClass.FACE_LANDMARKS_TESSELATION,'rgba(104,242,193,.48)',Math.max(.6,canvas.width/1500));
      for(const name of ['FACE_LANDMARKS_FACE_OVAL','FACE_LANDMARKS_LEFT_EYE','FACE_LANDMARKS_RIGHT_EYE','FACE_LANDMARKS_LIPS']) {
        lines(points,FaceLandmarkerClass[name],'rgba(183,255,220,.95)',Math.max(1,canvas.width/1000));
      }
    }
    $('mesh-status').textContent=result.faceLandmarks.length ? `${result.faceLandmarks[0].length} point dense mesh · ${result.faceLandmarks.length} face(s) · ${elapsed} ms` : `No face detected · ${elapsed} ms`;
  } catch(error) {
    $('mesh-status').textContent='Mesh unavailable. Switch it off and on to retry.';
    console.error('Face mesh:',error);
  }
}
async function displayImage(blob) {
  const version=++frameVersion;
  previewBlob=blob;
  clearMesh();
  if(previewURL) URL.revokeObjectURL(previewURL);
  previewURL=URL.createObjectURL(blob);
  $('preview').src=previewURL;
  await $('preview').decode();
  if(version!==frameVersion) return;
  $('preview').hidden=false; $('view-empty').hidden=true;
  await drawMesh(version);
}
async function refreshPreview() {
  clearTimeout(previewTimer);
  if(source!=='camera' || previewBusy || busy || document.hidden || !$('workspace').classList.contains('active')) return;
  previewBusy=true;
  const started=performance.now();
  let failed=false;
  try {
    const response=await fetch(`/api/camera/snapshot?t=${Date.now()}`,{signal:AbortSignal.timeout(20000)});
    if(!response.ok) { const data=await response.json(); throw new Error(errorText(data)); }
    const blob=await response.blob();
    if(source!=='camera') return;
    previewOnline=true; updateCameraStatus();
    $('preview-time').textContent=clock();
    await displayImage(blob);
  } catch(error) {
    failed=true;
    previewOnline=false;
    if(source==='camera') {
      $('preview').hidden=true; clearMesh(); $('view-empty').hidden=false;
      $('view-empty').querySelector('strong').textContent='Camera preview unavailable';
      $('view-empty').querySelector(':scope > span:last-child').textContent=error.message;
    }
  } finally {
    previewBusy=false; updateCameraStatus();
    schedulePreview(failed ? 3000 : Math.max(0, previewInterval()-(performance.now()-started)));
  }
}
function previewInterval() {
  return $('mesh-mode').value === 'light' ? LIGHT_PREVIEW_INTERVAL_MS : DENSE_PREVIEW_INTERVAL_MS;
}
function updatePreviewNote() {
  $('preview-note').textContent=source==='upload' ? 'Enroll or recognize using the selected photo' :
    $('mesh-mode').value==='light' ? 'Fast preview · up to 5 fps · new capture for recognition' :
    'Refreshes every 3 s · new capture for recognition';
}
function schedulePreview(delay=previewInterval()) {
  clearTimeout(previewTimer);
  if(source==='camera' && !busy && !document.hidden && $('workspace').classList.contains('active')) {
    previewTimer=setTimeout(refreshPreview, delay);
  }
}
function updateCameraStatus() {
  $('camera-status').textContent=previewOnline ? 'Connected' : state.camera?.last_ok && !state.camera?.error ? 'Frame received' : 'Waiting for camera';
  $('camera-dot').className=`status-dot ${previewOnline ? 'online':'offline'}`;
}
function setSource(value) {
  clearTimeout(previewTimer);
  source=value; ++frameVersion; clearMesh();
  $('source-camera').classList.toggle('selected',value==='camera'); $('source-upload').classList.toggle('selected',value==='upload');
  $('source-camera').setAttribute('aria-pressed',String(value==='camera')); $('source-upload').setAttribute('aria-pressed',String(value==='upload'));
  $('upload-box').hidden=value!=='upload'; $('refresh-camera').hidden=value!=='camera';
  $('source-badge').textContent=value==='camera'?'Camera snapshots':'Upload photo';
  $('preview-caption').textContent=value==='camera'?'ELEGOO / SNAPSHOT':'LOCAL / UPLOAD';
  updatePreviewNote();
  $('preview').hidden=true; $('view-empty').hidden=false;
  $('view-empty').querySelector('strong').textContent=value==='camera'?'Connecting to your camera':'Choose a face photo';
  $('view-empty').querySelector(':scope > span:last-child').textContent=value==='camera'?'Keep the Pi connected to the ELEGOO hotspot':'JPEG / PNG · Up to 5 MiB per request';
  if(value==='camera') refreshPreview();
  else if(upload) displayImage(upload);
}
$('source-camera').onclick=()=>setSource('camera'); $('source-upload').onclick=()=>setSource('upload');
$('refresh-camera').onclick=refreshPreview;
$('image-file').onchange=async()=>{
  const file=$('image-file').files[0];
  if(!file) return;
  if(!['image/jpeg','image/png'].includes(file.type) || file.size>5*1024*1024-4096) {toast('Choose a JPEG or PNG photo smaller than 5 MiB.'); $('image-file').value=''; return;}
  upload=file;
  try {await displayImage(file); $('preview-time').textContent=file.name; $('upload-filename').textContent=file.name;} catch {upload=null; toast('Cannot read this photo. Please choose another.');}
};
$('mesh-mode').onchange=async()=>{
  updatePreviewNote();
  if(previewBusy) return; // The current frame uses the selected mode before the next capture.
  clearTimeout(previewTimer);
  previewBusy=true;
  try {await drawMesh(++frameVersion);}
  finally {previewBusy=false; schedulePreview(0);}
};
function setBusy(value) {
  busy=value;
  ['enroll','recognize','source-camera','source-upload','image-file','import-users'].forEach(id=>$(id).disabled=value);
  document.querySelectorAll('[data-delete],[data-update]').forEach(el=>el.disabled=value);
  $('recognize').innerHTML=value?`${icon('loader','spinning')}<span>Recognizing…</span>`:`${icon('scan')}<span>Recognize face</span>${icon('arrow','arrow')}`;
  if(value) clearTimeout(previewTimer);
  else schedulePreview(0);
}
function renderResult(job) {
  const result=job.result || {}, status=result.status, error=result.error;
  $('result-time').textContent=clock(); resultTime=Date.now();
  const title=error?'Operation failed':statusLabels[status]||'Completed';
  let message=error?errorText(result):status==='unknown'?(result.reason==='empty_database'?'No enrollments yet. Enroll someone first.':'No match above the threshold. Check that the person is enrolled.'):result.user_id?`Person ID: ${result.user_id}`:status==='imported'?`Imported ${result.imported}; skipped ${result.skipped} existing enrollments.`:'Operation completed.';
  const hardware=result.hardware;
  const hardwareFeedback=hardware?`<div class="hardware-result ${hardware.status==='error'?'failed':''}">${escapeHTML(hardware.message)}</div>`:'';
  const score=Number.isFinite(result.similarity)?`<div class="score">Cosine similarity ${result.similarity.toFixed(3)} / threshold ${result.threshold.toFixed(2)}<div class="score-track"><span style="width:${Math.max(0,Math.min(100,result.similarity*100))}%"></span></div></div>`:'';
  $('result-body').className=`result-body ${error||status==='unknown'?'error':'success'}`;
  $('result-body').innerHTML=`<span class="result-symbol"><svg><use href="#${error||status==='unknown'?'scan':'check'}"/></svg></span><h3>${escapeHTML(title)}</h3><p>${escapeHTML(message)}</p>${score}${hardwareFeedback}`;
  $('job-reference').hidden=false; $('job-reference').textContent=`REQUEST ${job.id}`;
}
async function run(action,userId=null) {
  if(busy) return;
  if(['enroll','delete','import'].includes(action)) {$('continuous').checked=false; clearTimeout(continuousTimer);}
  if(action==='enroll') {
    userId=$('user-id').value;
    if(!userId.trim()) {toast('Enter a person ID first.'); $('user-id').focus(); return;}
    if(state.users.some(user=>user.user_id===userId) && !await confirmAction('Update face template',`Replace the existing face photo and template for ${userId}?`)) return;
  }
  if(['enroll','recognize'].includes(action) && source==='upload' && !upload) {toast('Choose a photo first.'); return;}
  setBusy(true); $('result-time').textContent='Processing your request…';
  try {
    const form=new FormData(); form.set('action',action); form.set('source',source);
    if(userId!==null) form.set('user_id',userId);
    if(source==='upload' && upload && ['enroll','recognize'].includes(action)) form.set('image',upload);
    const submitted=await api('/api/jobs',{method:'POST',body:form}); currentJob=submitted.id;
    const deadline=Date.now()+210000;
    while(Date.now()<deadline) {
      const job=await api(`/api/jobs/${encodeURIComponent(submitted.id)}`);
      if(['completed','failed'].includes(job.status)) {renderResult(job); if(job.http_status>=400 && job.http_status!==422) $('continuous').checked=false; return;}
      await new Promise(resolve=>setTimeout(resolve,600));
    }
    throw new Error('This is taking longer than expected. Check the activity log before enrolling again.');
  } catch(error) {toast(error.message); $('result-time').textContent='Request not submitted or incomplete'; $('continuous').checked=false;}
  finally {
    currentJob=null; setBusy(false); await refreshState();
    if($('continuous').checked && action==='recognize') continuousTimer=setTimeout(()=>run('recognize'),3000);
  }
}
$('hardware-enabled').onchange=async()=>{
  const enabled=$('hardware-enabled').checked;
  $('hardware-enabled').disabled=true;
  try {
    await api('/api/hardware',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({enabled})});
    toast(enabled?'Servo and buzzer feedback enabled.':'Servo and buzzer feedback disabled.');
  } catch(error) {toast(error.message);}
  finally {await refreshState(); $('hardware-enabled').disabled=Boolean(state.hardware?.busy);}
};
$('enroll').onclick=()=>run('enroll'); $('recognize').onclick=()=>run('recognize');
$('continuous').onchange=()=>{clearTimeout(continuousTimer); if($('continuous').checked && !busy) run('recognize');};
$('import-users').onclick=async()=>{if(await confirmAction('Import previous enrollments','Copy enrollments from the previous database. Existing IDs will be skipped and the original database will stay unchanged.')) run('import');};
function historyTable(jobs) {
  if(!jobs.length) return '<div class="empty">No activity yet. Start by enrolling a face.</div>';
  return `<table><thead><tr><th>Action</th><th>Person ID</th><th>Result</th><th>Similarity</th><th>Time</th></tr></thead><tbody>${jobs.map(job=>{
    const result=job.result||{}, code=result.error?.code, status=code||result.status||job.status;
    const title=code?(errorLabels[code]||result.error.message):(statusLabels[status]||status);
    return `<tr><td>${escapeHTML(labels[job.action]||job.action)}</td><td>${escapeHTML(result.user_id||job.user_id||'—')}</td><td><span title="${escapeHTML(title)}" class="status-label ${code||status==='unknown'?'bad':['queued','running'].includes(status)?'wait':''}">${escapeHTML(code==='no_face'?'No face':code==='multiple_faces'?'Multiple faces':code?'Failed':statusLabels[status]||status)}</span></td><td>${Number.isFinite(result.similarity)?result.similarity.toFixed(3):'—'}</td><td>${clock(job.created)}</td></tr>`;
  }).join('')}</tbody></table>`;
}
let usersKey='', historyKey='', eventsKey='';
async function refreshState() {
  try {
    state=await api('/api/state');
    const hardware=state.hardware || {};
    $('hardware-enabled').checked=Boolean(hardware.enabled);
    $('hardware-enabled').disabled=Boolean(hardware.busy);
    $('hardware-status').textContent=!hardware.enabled?'Disabled':hardware.busy?'Cycle in progress':hardware.connected?'Ready':'Driver offline';
    $('hardware-position').textContent=`SG90: ${hardware.closed_pulse_us || 1000}–${hardware.open_pulse_us || 2000} µs · ${hardware.hold_seconds || 2} s hold · automatic return`;
    $('hardware-detail').textContent=hardware.error || 'Matched: 2 short beeps + servo cycle · Unknown: 1 long beep';
    $('mqtt-status').textContent=state.mqtt.connected?'Connected':'Connecting / offline';
    $('mqtt-dot').className=`status-dot ${state.mqtt.connected?'online':'offline'}`;
    $('user-count').textContent=state.users.length; $('nav-count').textContent=state.users.length;
    $('threshold-note').textContent=`UniFace MobileNet · cosine threshold ${state.threshold.toFixed(2)}`;
    $('broker-address').textContent=`${state.mqtt.host}:${state.mqtt.port}`;
    $('command-topic').textContent=state.mqtt.command_topic; $('result-topic').textContent=state.mqtt.result_topic;
    $('import-users').hidden=!state.legacy_available;
    updateCameraStatus();
    const nextUsers=JSON.stringify(state.users);
    if(nextUsers!==usersKey) {
      usersKey=nextUsers;
      $('people-list').innerHTML=state.users.length?state.users.map(user=>`<div class="person"><div class="person-head"><img alt="${escapeHTML(user.user_id)}  enrollment photo" src="/api/users/${encodeURIComponent(user.user_id)}/image?t=${encodeURIComponent(user.updated_at)}"><div><strong>${escapeHTML(user.user_id)}</strong><small>Updated  ${escapeHTML(new Date(user.updated_at).toLocaleString('en-CA'))}</small></div></div><div class="person-actions"><button class="text-button" data-update="${escapeHTML(user.user_id)}">${icon('edit')}Update face</button><button class="text-button danger" data-delete="${escapeHTML(user.user_id)}">${icon('trash')}Delete</button></div></div>`).join(''):'<div class="empty">No people yet. Enroll a face in the workspace or import previous enrollments.</div>';
      document.querySelectorAll('[data-update]').forEach(el=>{el.disabled=busy; el.onclick=()=>{$('user-id').value=el.dataset.update; showPage('workspace'); $('user-id').focus();};});
      document.querySelectorAll('[data-delete]').forEach(el=>{el.disabled=busy; el.onclick=async()=>{if(await confirmAction('Delete person',`Delete the photo and face template for ${el.dataset.delete}? This cannot be undone.`)) run('delete',el.dataset.delete);};});
    }
    const nextHistory=JSON.stringify(state.history);
    if(nextHistory!==historyKey) {historyKey=nextHistory; $('recent-history').innerHTML=historyTable(state.history.slice(0,5)); $('full-history').innerHTML=historyTable(state.history);}
    const nextEvents=JSON.stringify(state.events);
    if(nextEvents!==eventsKey) {eventsKey=nextEvents; $('mqtt-events').innerHTML=state.events.length?state.events.map(event=>`<div class="mqtt-event"><time>${clock(event.time)}</time><strong>${escapeHTML(event.topic)}</strong><pre>${escapeHTML(JSON.stringify(event.payload,null,2))}</pre></div>`).join(''):'<div class="empty">Enroll or recognize a face to see real MQTT messages here.</div>';}
  } catch(error) {$('mqtt-status').textContent='Service disconnected'; $('mqtt-dot').className='status-dot offline';}
}
$('today').textContent=new Date().toLocaleDateString('en-CA',{year:'numeric',month:'long',day:'numeric',weekday:'long'});
setInterval(refreshState,2500);
document.addEventListener('visibilitychange',()=>{if(document.hidden){$('continuous').checked=false; clearTimeout(continuousTimer); clearTimeout(previewTimer);}else{refreshState(); refreshPreview();}});
refreshState(); refreshPreview();
