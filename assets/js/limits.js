// ── Limits Management ─────────────────────────────────────────────────────────
function setUnsaved(flag) {
  hasUnsavedLimits = flag;
  document.getElementById('unsaved-bar').classList.toggle('show', flag);
}

async function loadLimits() {
  const listEl = document.getElementById('limits-list');
  if (listEl && !limitApps.length) listEl.innerHTML = skeletonRows(4);
  try {
    const [limits, todayApps] = await Promise.all([apiFetch('/limits'), apiFetch('/today')]);
    todayUsageCache = todayApps;
    const byId = new Map();
    limits.forEach(l => byId.set(l.app_id, Object.assign({ used_mins: 0, remaining_mins: null }, l)));
    todayApps.forEach(a => {
      if (byId.has(a.app_id)) {
        const cur = byId.get(a.app_id);
        cur.used_mins = a.minutes;
        cur.remaining_mins = a.remaining_mins;
        cur.limit_reached = Boolean(cur.limit_reached || a.limit_reached);
        if (!cur.category) cur.category = a.category;
      } else {
        byId.set(a.app_id, {
          app_id: a.app_id, app_name: a.app_name, category: a.category,
          limit_mins: 0, enabled: false, enforcement_mode: 'notify',
          used_mins: a.minutes, remaining_mins: null,
          limit_reached: Boolean(a.limit_reached), is_new: true
        });
      }
    });
    limitApps = [...byId.values()];
    const cats = [...new Set(limitApps.map(l => l.category).filter(Boolean))].sort();
    const sel = document.getElementById('limit-cat-filter');
    const prev = sel.value;
    sel.innerHTML = '<option value="">All categories</option>' + cats.map(c => `<option value="${esc(c)}">${esc(c)}</option>`).join('');
    sel.value = prev;
    setUnsaved(false);
    renderLimits();
  } catch (e) {
    document.getElementById('limits-list').innerHTML = `<div class="empty-state">Failed to load timers: ${esc(e.message)}</div>`;
  }
}

function renderLimits() {
  const el = document.getElementById('limits-list');
  const q = (document.getElementById('limit-search').value || '').trim().toLowerCase();
  const cat = document.getElementById('limit-cat-filter').value || '';
  const sort = document.getElementById('limit-sort').value || 'usage';

  let list = limitApps.filter(l => (!q || l.app_name.toLowerCase().includes(q)) && (!cat || l.category === cat));
  list.sort((a, b) => sort === 'name' ? a.app_name.localeCompare(b.app_name) : (b.used_mins || 0) - (a.used_mins || 0));

  if (!list.length) { el.innerHTML = '<div class="empty-state">No matching apps yet. Add an app above or open apps on your PC.</div>'; return; }

  el.innerHTML = list.map(l => {
    const idx = limitApps.indexOf(l);
    const col = getColor(l.app_name);
    const used = l.used_mins || 0;
    const lim = Number(l.limit_mins) || 0;
    const pct = (l.enabled && lim > 0) ? Math.min(100, Math.round((used / lim) * 100)) : 0;
    const fillColor = (l.limit_reached || pct >= 100) ? 'var(--danger)' : pct >= 80 ? 'var(--warn)' : 'var(--accent)';
    const remText = l.limit_reached
      ? ' · Reached today (resets at midnight; emergency exit takes 60s in the limit window)'
      : ((l.enabled && lim > 0) ? ` · ${fmt(Math.max(0, lim - used))} left (${pct}%)` : '');
    return `<div class="limit-item" data-app="${esc(l.app_name)}">
      <div class="app-avatar" data-ui-style="background:${col}22;color:${col}">${esc(abbr(l.app_name))}</div>
      <div class="app-meta">
        <div class="app-name-line"><span class="app-name">${esc(l.app_name)}</span><span class="cat-tag">${esc(l.category || 'Other')}</span></div>
        <div class="app-limit">Today: ${esc(fmt(used))}${esc(remText)}</div>
        ${(l.enabled && lim > 0) ? `<div class="limit-mini-bar"><div class="limit-mini-fill" data-ui-style="width:${pct}%;background:${fillColor}"></div></div>` : ''}
      </div>
      <div class="limit-controls">
        ${[15, 30, 60, 120].map(p => `<button type="button" class="preset-btn ${lim === p && l.enabled ? 'selected' : ''}" data-idx="${idx}" data-preset="${p}">${p}</button>`).join('')}
        <input class="limit-input" type="number" min="0" max="1440" value="${lim}" data-idx="${idx}" data-field="limit_mins" aria-label="Minutes timer for ${esc(l.app_name)}">
        <select class="select" data-idx="${idx}" data-field="enforcement_mode" aria-label="When time is up for ${esc(l.app_name)}">
          ${[['notify','Remind me'],['wait','Make me wait'],['block','Block']].map(([v, lbl]) =>
            `<option value="${v}" ${l.enforcement_mode===v?'selected':''}>${lbl}</option>`).join('')}
        </select>
        <label class="toggle-switch" title="Enable timer">
          <input type="checkbox" ${l.enabled ? 'checked' : ''} data-idx="${idx}" data-field="enabled">
          <span class="toggle-track"></span><span class="toggle-thumb"></span>
        </label>
        <label><input type="checkbox" ${l.close_opt_in && l.enforcement_mode === 'block' ? 'checked' : ''} ${l.enforcement_mode !== 'block' ? 'disabled' : ''} data-idx="${idx}" data-field="close_opt_in"> Request window close</label>
        ${l.limit_reached ? `<button type="button" class="btn btn-accent btn-sm" data-extend-limit="${esc(l.app_id || l.app_name)}">Increase time today</button>` : ''}
        ${l.is_new || l.limit_reached ? '' : `<button type="button" class="btn btn-danger btn-sm" data-remove-limit="${esc(l.app_id || l.app_name)}" title="Delete timer">Del</button>`}
      </div>
    </div>`;
  }).join('');
}

(function bindLimitsListEvents() {
  const el = document.getElementById('limits-list');
  if (!el) return;
  el.addEventListener('click', (evt) => {
    const extend = evt.target.closest('button[data-extend-limit]');
    if (extend) { openQuizModal(extend.dataset.extendLimit); return; }
    const presetBtn = evt.target.closest('button[data-preset]');
    if (presetBtn) {
      applyPreset(Number(presetBtn.dataset.idx), Number(presetBtn.dataset.preset));
      return;
    }
    const delBtn = evt.target.closest('button[data-remove-limit]');
    if (delBtn) removeLimit(delBtn.dataset.removeLimit);
  });
  el.addEventListener('change', (evt) => {
    const target = evt.target;
    if (!target || !target.dataset || !target.dataset.field) return;
    const idx = Number(target.dataset.idx);
    const field = target.dataset.field;
    const value = target.type === 'checkbox'
      ? target.checked
      : (field === 'limit_mins' ? Number(target.value) : target.value);
    updateLimitField(idx, field, value);
  });
})();

function updateLimitField(idx, field, value) {
  if (!limitApps[idx]) return;
  if (field === 'limit_mins') value = Math.max(0, Math.min(1440, Math.round(value || 0)));
  limitApps[idx][field] = value;
  if (field === 'enforcement_mode' && value !== 'block') limitApps[idx].close_opt_in = false;
  setUnsaved(true);
  if (field === 'limit_mins' || field === 'enabled' || field === 'enforcement_mode') renderLimits();
}

function applyPreset(idx, mins) {
  if (!limitApps[idx]) return;
  limitApps[idx].limit_mins = mins;
  limitApps[idx].enabled = true;
  setUnsaved(true);
  renderLimits();
}

async function addNewLimit() {
  const name = (document.getElementById('new-app-name').value || '').trim();
  const mins = Number(document.getElementById('new-app-mins').value);
  const mode = document.getElementById('new-app-mode').value;
  if (!name) { toast('Enter an app name', true); return; }
  try {
    await apiFetch('/limits', {
      method: 'POST',
      body: JSON.stringify([{ app_name: name, limit_mins: mins, enabled: true, enforcement_mode: mode }])
    });
    document.getElementById('new-app-name').value = '';
    toast(`Timer added for ${name}`);
    await loadLimits();
  } catch (e) {
    toast('Add failed: ' + e.message, true);
  }
}

async function saveLimits() {
  const payload = limitApps.map(l => ({
    app_name: l.app_id || l.app_name,
    limit_mins: Math.max(0, Math.min(1440, Math.round(Number(l.limit_mins) || 0))),
    enabled: Boolean(l.enabled),
    enforcement_mode: l.enforcement_mode || 'notify',
    close_opt_in: Boolean(l.close_opt_in),
  }));
  try {
    const res = await apiFetch('/limits', { method: 'POST', body: JSON.stringify(payload) });
    setUnsaved(false);
    toast(res.policy_notice || `Saved ${res.count} timer(s)`);
    await loadLimits();
  } catch (e) {
    toast('Save failed: ' + e.message, true);
  }
}

async function removeLimit(name) {
  if (!confirm(`Remove timer for ${name}?`)) return;
  try {
    await apiFetch('/limits/' + encodeURIComponent(name), { method: 'DELETE' });
    const row = [...document.querySelectorAll('#limits-list .limit-item')].find(el => el.dataset.app === name);
    if (row && !prefersReducedMotion()) {
      row.classList.add('removing');
      await new Promise(r => setTimeout(r, 250));
    }
    toast(`Removed timer for ${name}`);
    await loadLimits();
  } catch (e) {
    toast(e.message, true);
  }
}
