const $ = id => document.getElementById(id);
const sel = $('printer'), drop = $('drop'), file = $('file'),
      status = $('status'), results = $('results');

fetch('/api/printers').then(r => r.json()).then(d => {
  sel.innerHTML = d.printers.map(p =>
    `<option value="${p.id}">${p.name} — ${p.bed_x|0}x${p.bed_y|0} · ${p.slots > 1 ? p.slots + ' цвета' : '1 экструдер'}</option>`).join('');
  const q = new URLSearchParams(location.search).get('printer');
  if (q && d.printers.some(p => p.id === q)) sel.value = q;
  else if (d.printers.some(p => p.id === 'creator5_pro')) sel.value = 'creator5_pro';
});
fetch('/api/auth/me').then(r => r.json()).then(j => {
  if (j.user) {
    loggedIn = true;
    $('me').textContent = j.user.email + (j.user.pro ? ' PRO' : '');
    loadHist();
  } else {
    $('me').innerHTML = '<a href="/account">Войти</a>';
  }
});
let loggedIn = false;

function setStep(n) {
  [1,2,3].forEach(i => $('s'+i).classList.toggle('on', i <= n));
}
function showStatus(t, err=false) {
  status.hidden = false; status.textContent = t;
  status.classList.toggle('err', err);
}
async function convertOne(f) {
  const fd = new FormData(); fd.append('file', f);
  // катушки — только для залогиненных (иначе сервер вернёт 401)
  const sp = ($('use-spools').checked && loggedIn) ? '&use_spools=1' : '';
  const r = await fetch('/api/convert?printer=' + encodeURIComponent(sel.value) + sp,
    {method:'POST', body:fd});
  return {file: f.name, ...(await r.json())};
}
async function convertFiles(list) {
  const files = [...list].filter(f => /\.3mf$/i.test(f.name));
  if (!files.length) { showStatus('Нужны файлы .3mf', true); return; }
  drop.classList.add('mini');  // свернуть дропзону в полоску после загрузки
  setStep(2); results.innerHTML = '';
  pvPreviewInline(files[0]);  // превью исходника — сразу, не дожидаясь конвертации
  showStatus(`Конвертация: 0/${files.length} …`);
  let done = 0;
  for (const f of files) {
    try {
      const j = await convertOne(f);
      done++;
      if (!j.ok) {
        results.innerHTML += `<div class="res err"><b>${j.file}</b> — ошибка: ${j.error}</div>`;
      } else {
        results.innerHTML += `<div class="res"><b>${j.filename}</b>
          <span class="muted">${j.printer.name} · ${j.source_format} · ${(j.size_bytes/1024/1024).toFixed(1)} МБ</span>
          <div class="row"><a class="btn sm" href="${j.download}">Скачать 3MF</a>
          <button class="btn ghost sm" data-preview="/api/preview/${j.token}">3D</button>
          ${j.preset ? `<button class="btn ghost sm" data-preset="${j.preset}" data-name="${j.filename}">Пресет процесса</button>` : ''}</div>
          <div class="notices">${j.notices.map(n => `<div class="notice"><b>${n.code}</b> — ${n.text}</div>`).join('')}</div>
          </div>`;
      }
    } catch(e) {
      done++;
      results.innerHTML += `<div class="res err"><b>${f.name}</b> — сеть: ${e}</div>`;
    }
    showStatus(`Конвертация: ${done}/${files.length} …`);
    setStep(done >= files.length ? 3 : 2);
  }
  showStatus(`Готово: ${done}/${files.length}. Откройте через Файл → Открыть проект.`);
  bindPresetButtons();
  results.querySelectorAll('[data-preview]').forEach(b => b.onclick = () => {
    const card = b.closest('.res').querySelector('b');
    pvOpen(b.dataset.preview, card ? card.textContent : '3D-превью');
  });
}
async function fetchDownload(url, fallbackName) {
  const r = await fetch(url);
  if (!r.ok) {
    let msg = 'HTTP ' + r.status;
    try { msg = (await r.json()).error || msg; } catch {}
    throw new Error(msg);
  }
  const blob = await r.blob();
  const a = document.createElement('a');
  a.href = URL.createObjectURL(blob);
  const cd = r.headers.get('Content-Disposition') || '';
  const m = cd.match(/filename\*=UTF-8''([^;]+)/) || cd.match(/filename="([^"]+)"/);
  a.download = (m && decodeURIComponent(m[1])) || fallbackName;
  document.body.appendChild(a); a.click(); a.remove();
  setTimeout(() => URL.revokeObjectURL(a.href), 5000);
}
function bindPresetButtons() {
  results.querySelectorAll('[data-preset]').forEach(b => b.onclick = async () => {
    try { await fetchDownload(b.dataset.preset, 'preset.process.json'); }
    catch(e) { showStatus('Пресет: ' + e.message, true); }
  });
}
drop.addEventListener('click', e => { if (e.target.tagName !== 'LABEL') file.click(); });
file.addEventListener('change', () => convertFiles(file.files));
['dragover','dragenter'].forEach(ev => drop.addEventListener(ev, e => {e.preventDefault(); drop.classList.add('over');}));
['dragleave','drop'].forEach(ev => drop.addEventListener(ev, e => {e.preventDefault(); drop.classList.remove('over');}));
drop.addEventListener('drop', e => convertFiles(e.dataTransfer.files));
sel.addEventListener('change', () => setStep(1));

async function loadHist() {
  const j = await (await fetch('/api/history')).json();
  if (!j.ok || !j.entries.length) return;
  $('hist-sec').hidden = false;
  $('hist').innerHTML = j.entries.slice(0,5).map(e =>
    `<div class="hrow">${e.thumb ? `<img src="${e.thumb}" loading="lazy">` : '<div class="noimg">3MF</div>'}
     <div><b>${e.name}</b><br><span class="muted">${new Date(e.created*1000).toLocaleString()}</span></div>
     <div class="row"><a class="btn sm" href="${e.download}">3MF</a></div></div>`).join('');
}
