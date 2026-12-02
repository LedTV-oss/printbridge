/* 3D preview like a slicer plater (Three.js r147, vendored).
   Modal overlay + inline box. Z-up orbit, shadows, per-plate tabs,
   bed-fit camera, view presets, wireframe, auto-rotate, dims + volume. */
const PVIEWS = [];
let PV_ANIM = false;
let PV_SEQ = 0;

function pvMakeView(canvasWrap, boxEl, heightFrac) {
  const renderer = new THREE.WebGLRenderer({antialias: true});
  renderer.setPixelRatio(Math.min(devicePixelRatio, 2));
  renderer.shadowMap.enabled = true;
  renderer.shadowMap.type = THREE.PCFSoftShadowMap;
  canvasWrap.appendChild(renderer.domElement);
  const scene = new THREE.Scene();
  scene.background = new THREE.Color(0x0b0e13);
  const camera = new THREE.PerspectiveCamera(45, 1, 0.1, 8000);
  camera.up.set(0, 0, 1); // Z-up like the slicer
  const controls = new THREE.OrbitControls(camera, renderer.domElement);
  controls.enableDamping = true;
  controls.dampingFactor = 0.08;
  const hemi = new THREE.HemisphereLight(0xdfeaff, 0x1a2027, 0.95);
  const key = new THREE.DirectionalLight(0xffffff, 1.25);
  key.position.set(150, -180, 260);
  key.castShadow = true;
  key.shadow.mapSize.set(2048, 2048);
  key.shadow.bias = -0.0004;
  const rim = new THREE.DirectionalLight(0x88aaff, 0.5);
  rim.position.set(-160, 140, 120);
  scene.add(hemi, key, rim);
  const view = {id: ++PV_SEQ, renderer, scene, camera, controls, key,
    boxEl, canvasWrap, heightFrac, visible: false, meshes: [],
    tools: null, plateBar: null, pv: null, plate: 0, bed: null};
  PVIEWS.push(view);
  pvBuildTools(view);
  return view;
}

function pvBuildTools(view) {
  const bar = document.createElement('div');
  bar.className = 'pv-tools';
  const mk = (label, title, fn) => {
    const b = document.createElement('button');
    b.textContent = label; b.title = title;
    b.onclick = () => fn(b);
    bar.appendChild(b);
    return b;
  };
  mk('Изо', 'Изометрия', () => pvSetView(view, 'iso'));
  mk('Сверху', 'Вид сверху', () => pvSetView(view, 'top'));
  mk('Спереди', 'Вид спереди', () => pvSetView(view, 'front'));
  mk('Сбоку', 'Вид справа', () => pvSetView(view, 'side'));
  mk('Каркас', 'Каркас вкл/выкл', b => {
    view.wire = !view.wire;
    view.meshes.forEach(m => m.material.wireframe = view.wire);
    b.classList.toggle('on', view.wire);
  });
  mk('⟳', 'Автовращение', b => {
    view.controls.autoRotate = !view.controls.autoRotate;
    view.controls.autoRotateSpeed = 1.2;
    b.classList.toggle('on', view.controls.autoRotate);
  });
  const plates = document.createElement('span');
  plates.className = 'pv-plates';
  bar.appendChild(plates);
  view.plateBar = plates;
  const head = view.boxEl.querySelector('.pv-head');
  head.after(bar);
  view.tools = bar;
}

function pvResizeView(v) {
  if (!v.visible) return;
  const w = Math.max(50, v.boxEl.clientWidth - 32);
  const h = Math.round(window.innerHeight * v.heightFrac);
  v.renderer.setSize(w, h);
  v.camera.aspect = w / h;
  v.camera.updateProjectionMatrix();
}
function pvResizeAll() { PVIEWS.forEach(pvResizeView); }
function pvTick() {
  let any = false;
  for (const v of PVIEWS) {
    if (!v.visible) continue;
    any = true;
    v.controls.update();
    v.renderer.render(v.scene, v.camera);
  }
  if (any) requestAnimationFrame(pvTick);
  else PV_ANIM = false;
}
function pvKick() { if (!PV_ANIM) { PV_ANIM = true; requestAnimationFrame(pvTick); } }

function pvClearMeshes(view) {
  view.meshes.forEach(m => {
    view.scene.remove(m);
    m.geometry.dispose();
    m.material.dispose();
  });
  view.meshes = [];
}

function pvB64ToF32(b64) {
  const bin = atob(b64);
  const u8 = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i++) u8[i] = bin.charCodeAt(i);
  return new Float32Array(u8.buffer);
}
function pvB64ToU8(b64) {
  const bin = atob(b64);
  const u8 = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i++) u8[i] = bin.charCodeAt(i);
  return u8;
}

function pvRenderBed(view, pv) {
  while (view.scene.children.length > 3) view.scene.remove(view.scene.children[3]);
  view.meshes = [];
  const [bx, by] = pv.bed;
  const cx = bx / 2, cy = by / 2;
  const plate = new THREE.Mesh(
    new THREE.BoxGeometry(bx, by, 1.2),
    new THREE.MeshStandardMaterial({color: 0x1a2230, roughness: 0.85, metalness: 0.15}));
  plate.position.set(cx, cy, -0.6);
  plate.receiveShadow = true;
  view.scene.add(plate);
  const nx = Math.max(1, Math.round(bx / 10));
  const grid = new THREE.GridHelper(Math.max(bx, by), Math.max(nx, 1), 0x2dd4ee, 0x334155);
  grid.rotation.x = Math.PI / 2;
  grid.position.set(cx, cy, 0.02);
  grid.material.transparent = true;
  grid.material.opacity = 0.5;
  view.scene.add(grid);
  const frame = new THREE.LineLoop(
    new THREE.BufferGeometry().setFromPoints([
      new THREE.Vector3(0, 0, 0.05), new THREE.Vector3(bx, 0, 0.05),
      new THREE.Vector3(bx, by, 0.05), new THREE.Vector3(0, by, 0.05)]),
    new THREE.LineBasicMaterial({color: 0x2dd4ee}));
  view.scene.add(frame);
  view.scene.add(new THREE.AxesHelper(Math.min(bx, by) / 5));
  const R = Math.max(bx, by);
  Object.assign(view.key.shadow.camera, {left: -R, right: R, top: R, bottom: -R, far: 1200});
  view.key.shadow.camera.updateProjectionMatrix();
  view.key.target.position.set(cx, cy, 0);
  view.key.position.set(cx + R, cy - R, R * 1.6);
  view.scene.add(view.key.target);
  view.bed = {cx, cy, R};
}

function pvMeshFromObject(o, palette, wire) {
  let pos, col;
  if (o.positions_b64) {
    pos = pvB64ToF32(o.positions_b64);
    const idx = pvB64ToU8(o.colors_b64);
    const n = o.count;
    col = new Float32Array(n * 3);
    for (let k = 0; k < n; k++) {
      const c = palette[idx[k]] || [0.75, 0.75, 0.75];
      col[k*3] = c[0]; col[k*3+1] = c[1]; col[k*3+2] = c[2];
    }
  } else {
    const n = o.positions.length;
    pos = new Float32Array(n * 3); col = new Float32Array(n * 3);
    for (let k = 0; k < n; k++) {
      pos[k*3] = o.positions[k][0]; pos[k*3+1] = o.positions[k][1]; pos[k*3+2] = o.positions[k][2];
      col[k*3] = o.colors[k][0]; col[k*3+1] = o.colors[k][1]; col[k*3+2] = o.colors[k][2];
    }
  }
  const g = new THREE.BufferGeometry();
  g.setAttribute('position', new THREE.BufferAttribute(pos, 3));
  g.setAttribute('color', new THREE.BufferAttribute(col, 3));
  g.computeVertexNormals();
  const mesh = new THREE.Mesh(g, new THREE.MeshStandardMaterial(
    {vertexColors: true, roughness: 0.5, metalness: 0.08, side: THREE.DoubleSide,
     wireframe: !!wire}));
  mesh.castShadow = true;
  mesh.receiveShadow = true;
  return mesh;
}

/* lazy HD: geometry of other plates loads on tab switch (full-res binary) */
async function pvEnsurePlate(view, idx) {
  const plate = view.pv.plates[idx];
  if (plate.loaded && plate.objects.length) return plate;
  let j;
  if (view.previewUrl) {
    const sep = view.previewUrl.includes('?') ? '&' : '?';
    const r = await fetch(`${view.previewUrl}${sep}plate=${idx}`);
    j = await r.json();
  } else if (view.file) {
    const fd = new FormData();
    fd.append('file', view.file);
    const r = await fetch(`/api/preview-upload?plate=${idx}`, {method: 'POST', body: fd});
    j = await r.json();
  } else throw new Error('no source');
  if (!j.ok) throw new Error(j.error || 'preview');
  const got = (j.plates || [])[idx] || j.plates[0];
  if (!got || !got.objects) throw new Error('нет геометрии');
  view.pv.plates[idx] = got;
  if (j.palette) view.pv.palette = j.palette;
  return got;
}

async function pvRenderPlate(view, idx, resetCam) {
  const pv = view.pv;
  if (!pv || !pv.plates.length) return;
  view.plate = Math.max(0, Math.min(idx, pv.plates.length - 1));
  const seq = (view.plateSeq = (view.plateSeq || 0) + 1);
  [...view.plateBar.children].forEach((b, i) => b.classList.toggle('on', i === view.plate));
  let plate = null;
  const LD = view.loader || null;
  const ldShow = (pct, label) => {
    if (LD && LD.box) {
      LD.box.hidden = false;
      if (LD.fill) LD.fill.style.width = Math.max(2, Math.min(100, pct)) + '%';
      if (LD.txt) LD.txt.textContent = label;
    } else if (view.statsEl) view.statsEl.textContent = label;
  };
  const ldHide = () => { if (LD && LD.box) LD.box.hidden = true; };
  try {
    ldShow(6, 'Загрузка плиты…');
    plate = await pvEnsurePlate(view, view.plate);
    if (seq !== view.plateSeq) return;  // newer tab click won
    ldShow(60, 'Построение 3D…');
    await new Promise(r => setTimeout(r, 20));  // дать лоадеру отрисоваться
    pvClearMeshes(view);
    plate.objects.forEach(o => {
      const mesh = pvMeshFromObject(o, pv.palette, view.wire);
      view.scene.add(mesh);
      view.meshes.push(mesh);
    });
  } catch (e) {
    ldHide();
    if (view.statsEl) view.statsEl.textContent = 'Превью: ' + e.message;
    return;
  }
  ldHide();
  const bb = new THREE.Box3();
  view.meshes.forEach(m => bb.expandByObject(m));
  const bc = bb.getCenter(new THREE.Vector3()), bs = bb.getSize(new THREE.Vector3());
  view.model = {cx: bc.x, cy: bc.y, cz: Math.max(bc.z, 0),
                r: Math.max(bs.x, bs.y, bs.z, 2)};
  if (resetCam) pvSetView(view, 'iso');
  const dims = bs.x > 1e8 ? '—' : [bs.x, bs.y, bs.z].map(v => v.toFixed(1)).join('×');
  const pname = pv.plates.length > 1 ? ` · плита «${plate.name}»` : '';
  if (view.statsEl) view.statsEl.textContent =
    `Габариты: ${dims} мм · треугольников: ${plate.tris} (показано ${plate.shown})${pname} · плита ${pv.bed[0]}×${pv.bed[1]} мм`;
  view.visible = true;
  pvResizeView(view);
  pvKick();
}

function pvDraw(view, pv) {
  view.pv = pv;
  view.wire = false;
  [...view.tools.querySelectorAll('button')].forEach(b => b.classList.remove('on'));
  view.plateBar.innerHTML = '';
  if (pv.plates.length > 1) {
    pv.plates.forEach((p, i) => {
      const b = document.createElement('button');
      b.textContent = p.name || ('Плита ' + (i + 1));
      b.title = `${p.tris} треугольников`;
      b.onclick = () => pvRenderPlate(view, i, false);
      view.plateBar.appendChild(b);
    });
  }
  pvRenderBed(view, pv);
  pvRenderPlate(view, 0, true);
}

function pvSetView(view, name) {
  if (!view.bed) return;
  const {cx, cy, R} = view.bed;
  // frame the MODEL when it is meaningful, else the whole bed
  let tx = cx, ty = cy, tz = R * 0.12, dist = R * 1.1;
  if (view.model && view.model.r > R * 0.12) {
    tx = view.model.cx; ty = view.model.cy; tz = view.model.cz;
    dist = Math.max(view.model.r * 1.9, R * 0.55);
  }
  const V = {
    iso: [tx + dist * 0.62, ty - dist * 0.78, tz + dist * 0.55],
    top: [tx, ty, tz + dist * 1.35],
    front: [tx, ty - dist * 1.3, tz + dist * 0.3],
    side: [tx + dist * 1.3, ty, tz + dist * 0.3],
  }[name] || [tx + dist, ty - dist, tz + dist * 0.5];
  view.camera.position.set(V[0], V[1], V[2]);
  view.controls.target.set(tx, ty, tz);
  view.controls.update();
}

function pvStatsLine(pv, plateIdx) {
  const plate = pv.plates[plateIdx || 0];
  if (!plate) return 'Нет геометрии';
  const min = [1e9, 1e9, 1e9], max = [-1e9, -1e9, -1e9];
  plate.objects.forEach(o => {
    const p = o.positions;
    for (let i = 0; i < p.length; i++) {
      for (let a = 0; a < 3; a++) {
        if (p[i][a] < min[a]) min[a] = p[i][a];
        if (p[i][a] > max[a]) max[a] = p[i][a];
      }
    }
  });
  const dims = max.map((v, i) => (v - min[i]).toFixed(1)).join('×');
  const pname = pv.plates.length > 1 ? ` · плита «${plate.name}»` : '';
  return `Габариты: ${dims} мм · ` +
    `треугольников: ${plate.tris} (показано ${plate.shown})${pname} · плита ${pv.bed[0]}×${pv.bed[1]} мм`;
}

/* ---- modal ---- */
let PV_MODAL = null;
function pvEnsureModal() {
  if (PV_MODAL) return true;
  if (typeof THREE === 'undefined') return false;
  PV_MODAL = pvMakeView(document.getElementById('pv-canvas'),
    document.getElementById('pv-box'), 0.72);
  PV_MODAL.statsEl = document.getElementById('pv-stats');
  PV_MODAL.loader = {
    box: document.getElementById('pv-loader-m'),
    fill: document.getElementById('pv-loader-m-fill'),
    txt: document.getElementById('pv-loader-m-txt'),
  };
  window.addEventListener('resize', pvResizeAll);
  document.getElementById('pv-close').onclick = pvHide;
  document.getElementById('pv-overlay').addEventListener('click', e => {
    if (e.target.id === 'pv-overlay') pvHide();
  });
  document.addEventListener('keydown', e => { if (e.key === 'Escape') pvHide(); });
  return true;
}
function pvHide() {
  document.getElementById('pv-overlay').hidden = true;
  document.getElementById('pv-box').hidden = true;
  if (PV_MODAL) PV_MODAL.visible = false;
}
function pvShow(title, pv) {
  if (!pvEnsureModal()) { alert('3D-движок не загрузился (нет three.min.js)'); return; }
  document.getElementById('pv-title').textContent = title;
  document.getElementById('pv-note').textContent =
    'Цвета приблизительные (по слотам филамента). Покрутите мышью, колесо — масштаб.';
  pvDraw(PV_MODAL, pv);
  document.getElementById('pv-overlay').hidden = false;
  document.getElementById('pv-box').hidden = false;
  pvResizeView(PV_MODAL);
}
async function pvOpen(url, title) {
  try {
    if (!pvEnsureModal()) { alert('3D-движок не загрузился (нет three.min.js)'); return; }
    document.getElementById('pv-title').textContent = title || '3D-превью';
    document.getElementById('pv-stats').textContent = 'Загрузка модели…';
    document.getElementById('pv-note').textContent = '';
    document.getElementById('pv-overlay').hidden = false;
    document.getElementById('pv-box').hidden = false;
    pvResizeView(PV_MODAL);
    pvKick();
    const r = await fetch(url);
    const j = await r.json();
    if (!j.ok) throw new Error(j.error || r.status);
    if (!j.plates || !j.plates.length) { alert('В файле нет геометрии для превью'); return; }
    PV_MODAL.previewUrl = url; PV_MODAL.file = null;
    pvShow(title || j.name, j);
  } catch(e) { alert('Превью: ' + e.message); }
}

/* ---- inline (source preview right after upload) ---- */
let PV_INLINE = null;
function pvEnsureInline() {
  if (PV_INLINE) return true;
  if (typeof THREE === 'undefined') return false;
  PV_INLINE = pvMakeView(document.getElementById('pv-inline-canvas'),
    document.getElementById('pv-inline-box'), 0.62);
  PV_INLINE.statsEl = document.getElementById('pv-inline-stats');
  PV_INLINE.loader = {
    box: document.getElementById('pv-loader'),
    fill: document.getElementById('pv-loader-fill'),
    txt: document.getElementById('pv-loader-txt'),
  };
  window.addEventListener('resize', pvResizeAll);
  return true;
}
async function pvPreviewInline(file) {
  const box = document.getElementById('pv-inline-box');
  const title = document.getElementById('pv-inline-title');
  const stats = document.getElementById('pv-inline-stats');
  const loader = document.getElementById('pv-loader');
  const fill = document.getElementById('pv-loader-fill');
  const txt = document.getElementById('pv-loader-txt');
  box.hidden = false;
  title.textContent = 'Превью: ' + file.name;
  if (!pvEnsureInline()) {
    stats.textContent = '3D-движок не загрузился (обновите страницу через Ctrl+F5)';
    return;
  }
  stats.textContent = '';
  const setProgress = (pct, label) => {
    if (loader) loader.hidden = false;
    if (fill) fill.style.width = Math.max(2, Math.min(100, pct)) + '%';
    if (txt) txt.textContent = label;
  };
  try {
    setProgress(4, 'Загрузка файла…');
    const fd = new FormData();
    fd.append('file', file);
    const j = await new Promise((resolve, reject) => {
      const xhr = new XMLHttpRequest();
      xhr.open('POST', '/api/preview-upload');
      xhr.responseType = 'json';
      xhr.upload.onprogress = e => {
        if (e.lengthComputable) setProgress(4 + 56 * e.loaded / e.total,
          `Загрузка файла… ${(e.loaded / 1048576).toFixed(1)} / ${(e.total / 1048576).toFixed(1)} МБ`);
      };
      xhr.onload = () => (xhr.status === 200 && xhr.response)
        ? resolve(xhr.response) : reject(new Error('HTTP ' + xhr.status));
      xhr.onerror = () => reject(new Error('сеть'));
      xhr.send(fd);
    });
    if (!j.ok) throw new Error(j.error || 'preview');
    if (!j.plates || !j.plates.length) throw new Error('нет геометрии');
    setProgress(72, 'Разбор геометрии…');
    await new Promise(r => setTimeout(r, 30));  // дать лоадеру отрисоваться
    PV_INLINE.previewUrl = j.preview_token ? ('/api/preview/' + j.preview_token) : null;
    PV_INLINE.file = PV_INLINE.previewUrl ? null : file;
    setProgress(88, 'Построение 3D…');
    pvDraw(PV_INLINE, j);
    setProgress(100, 'Готово');
    if (loader) loader.hidden = true;
  } catch (e) {
    setProgress(100, 'Превью недоступно: ' + e.message);
  }
}
