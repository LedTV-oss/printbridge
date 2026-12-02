const $ = id => document.getElementById(id);
let ME = null, PRINTERS = [], SPOOLS = [], SLOTS = {};

async function api(path, opts={}) {
  const r = await fetch(path, opts);
  return r.json();
}
async function refreshMe() {
  const j = await api('/api/auth/me');
  ME = j.user;
  $('loginbox').hidden = !!ME;
  $('mebox').hidden = !ME;
  $('spools-sec').hidden = !ME;
  $('hist-sec').hidden = !ME;
  if (ME) {
    $('me-email').textContent = ME.email + (ME.pro >= 2 ? ' · UNLIMITED' : ME.pro ? ' · PRO' : ' · Free');
    const q = j.quota;
    $('me-quota').textContent = q.limit === null ? 'Скачиваний: без лимита · загрузка до 2 ГБ'
      : `Скачиваний: ${q.used} из ${q.limit} / ${q.period === 'day' ? 'день' : 'месяц'}`;
    loadSpools(); loadHist();
  }
}
$('b-reg').onclick = async () => {
  const j = await api('/api/auth/register', {method:'POST',
    headers:{'Content-Type':'application/json'},
    body: JSON.stringify({email:$('email').value, password:$('pw').value})});
  if (!j.ok) { const e=$('auth-err'); e.hidden=false; e.textContent='Ошибка: '+j.error; return; }
  refreshMe();
};
$('b-login').onclick = async () => {
  const j = await api('/api/auth/login', {method:'POST',
    headers:{'Content-Type':'application/json'},
    body: JSON.stringify({email:$('email').value, password:$('pw').value})});
  if (!j.ok) { const e=$('auth-err'); e.hidden=false; e.textContent='Ошибка: '+j.error; return; }
  refreshMe();
};
$('b-logout').onclick = async () => { await api('/api/auth/logout',{method:'POST'}); location.reload(); };
$('b-token').onclick = async () => { const j = await api('/api/account/token'); if (j.ok) $('token').textContent = j.api_token; };
$('b-regen').onclick = async () => {
  const j = await api('/api/account/token/regen',{method:'POST'});
  if (j.ok) $('token').textContent = j.api_token;
};

async function loadSpools() {
  const j = await api('/api/spools'); if (!j.ok) return;
  SPOOLS = j.spools; SLOTS = j.slots;
  $('spools').innerHTML = SPOOLS.map(s =>
    `<div class="spool"><span class="dot" style="background:${s.colour}"></span>
     <b>${s.name || s.material}</b> <span class="muted">${s.material} ${s.grams||''}г</span>
     <button data-del="${s.id}" class="x">×</button></div>`).join('') || '<p class="muted">Пока пусто</p>';
  $('spools').querySelectorAll('[data-del]').forEach(b => b.onclick = async () => {
    await fetch('/api/spools?id='+b.dataset.del, {method:'DELETE'}); loadSpools();
  });
  renderSlots();
}
$('b-sp-add').onclick = async () => {
  await api('/api/spools', {method:'POST', headers:{'Content-Type':'application/json'},
    body: JSON.stringify({name:$('sp-name').value, material:$('sp-mat').value,
      colour:$('sp-col').value, grams:parseFloat($('sp-g').value)||0})});
  $('sp-name').value=''; loadSpools();
};
$('slot-printer').onchange = renderSlots;
function renderSlots() {
  const pid = $('slot-printer').value;
  const p = PRINTERS.find(x => x.id === pid); if (!p) return;
  let h = '';
  for (let i = 0; i < p.slots; i++) {
    const cur = SLOTS[`${pid}:${i}`];
    h += `<div class="slotrow"><span>Слот ${i+1}</span><select data-slot="${i}">
      <option value="">— цвет модели —</option>
      ${SPOOLS.map(s => `<option value="${s.id}" ${s.id===cur?'selected':''}>${s.name||s.material} (${s.material})</option>`).join('')}
      </select></div>`;
  }
  $('slots').innerHTML = h;
  $('slots').querySelectorAll('select').forEach(sel => sel.onchange = async () => {
    await api('/api/slots', {method:'POST', headers:{'Content-Type':'application/json'},
      body: JSON.stringify({printer:pid, slot:parseInt(sel.dataset.slot),
        spool_id: sel.value ? parseInt(sel.value) : null})});
    loadSpools();
  });
}
async function loadHist() {
  const j = await api('/api/history'); if (!j.ok) return;
  $('hist').innerHTML = j.entries.map(e =>
    `<div class="hrow">${e.thumb ? `<img src="${e.thumb}" loading="lazy">` : '<div class="noimg">3MF</div>'}
     <div><b>${e.name}</b><br><span class="muted">${e.printer} · ${e.source_format} · ${new Date(e.created*1000).toLocaleString()} · ${(e.size/1024/1024).toFixed(1)} МБ</span></div>
     <div class="row"><a class="btn sm" href="${e.download}">3MF</a><button class="btn ghost sm" data-preview="${e.download.replace('/api/download/', '/api/preview/')}">3D</button><button class="btn ghost sm" data-preset="${e.preset}">Пресет</button></div>
     </div>`).join('') || '<p class="muted">Пока пусто — конвертируйте в /app</p>';
  document.querySelectorAll('#hist [data-preset]').forEach(b => b.onclick = async () => {
    try {
      const r = await fetch(b.dataset.preset);
      if (!r.ok) throw new Error((await r.json()).error || r.status);
      const blob = await r.blob();
      const a = document.createElement('a');
      a.href = URL.createObjectURL(blob); a.download = 'preset.process.json';
      document.body.appendChild(a); a.click(); a.remove();
    } catch(e) { alert('Пресет: ' + e.message); }
  });
  document.querySelectorAll('#hist [data-preview]').forEach(b => b.onclick = () => {
    const card = b.closest('.hrow').querySelector('b');
    pvOpen(b.dataset.preview, card ? card.textContent : '3D-превью');
  });
}
api('/api/printers').then(d => {
  PRINTERS = d.printers;
  $('slot-printer').innerHTML = PRINTERS.map(p => `<option value="${p.id}">${p.name}</option>`).join('');
});
refreshMe();
