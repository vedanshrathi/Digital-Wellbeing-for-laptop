// ── Privacy & Settings ────────────────────────────────────────────────────────
async function loadSettings() {
  loadBackups();
  try {
    const [goalsData, privacy, settings, startup] = await Promise.all([
      apiFetch('/goals'), apiFetch('/privacy/summary'), apiFetch('/settings'), apiFetch('/startup')
    ]);
    document.getElementById('goal-screen').value = goalsData.goals.daily_screen_time ?? 300;
    document.getElementById('goal-focus').value = goalsData.goals.daily_focus_time ?? 120;
    document.getElementById('startup-setting').hidden = !startup.supported;
    document.getElementById('startup-unavailable').hidden = startup.supported;
    document.getElementById('startup-enabled').checked = startup.enabled;
    document.getElementById('limit-quiz-enabled').checked = Boolean(settings.limit_quiz_enabled);
    document.getElementById('online-quizzes-enabled').checked = Boolean(settings.online_quizzes_enabled);
    document.getElementById('gemini-quiz-row').hidden = !settings.gemini_api_key_configured;
    document.getElementById('gemini-quiz-enabled').checked = Boolean(settings.gemini_quiz_enabled);
    document.getElementById('gemini-quiz-enabled').disabled = !settings.online_quizzes_enabled;
    document.getElementById('quiz-preference-status').textContent = settings.gemini_api_key_configured
      ? 'Online questions and Gemini use are separate, optional settings.'
      : 'Online questions can use public headlines; Gemini stays off unless you configure an API key.';
    document.getElementById('excluded-input').value = (settings.excluded_apps || []).join(', ');
    document.getElementById('privacy-summary').innerHTML = `
      <div class="kv-row"><span class="kv-key">Storage</span><span class="kv-val">${esc(privacy.storage_scope)}</span></div>
      <div class="kv-row"><span class="kv-key">Retention policy</span><span class="kv-val">${privacy.retention_days} days</span></div>
      <div class="kv-row"><span class="kv-key">Database size</span><span class="kv-val">${Math.round(privacy.database_size_bytes / 1024)} KB</span></div>
      <p style="font-size:12px;color:var(--text2);margin-top:10px"><strong>Collected:</strong> ${esc(privacy.collected_data.join('; '))}.</p>
      <p style="font-size:12px;color:var(--text2);margin-top:6px"><strong>Not collected:</strong> ${esc(privacy.not_collected.join('; '))}.</p>
      ${Array.isArray(privacy.outbound_network) && privacy.outbound_network.length ? `<p style="font-size:12px;color:var(--text2);margin-top:6px"><strong>Optional outbound requests:</strong> ${esc(privacy.outbound_network.join('; '))}.</p>` : ''}
    `;
  } catch (e) { toast('Failed to load settings: ' + e.message, true); }
}

async function saveStartupPreference() {
  const input = document.getElementById('startup-enabled');
  const status = document.getElementById('startup-status');
  input.disabled = true;
  status.textContent = 'Saving startup preference…';
  try {
    const result = await apiFetch('/startup', { method: 'PATCH', body: JSON.stringify({ enabled: input.checked }) });
    input.checked = result.enabled;
    status.textContent = result.enabled ? 'Starts automatically when you sign in.' : 'Automatic startup is off.';
  } catch (e) {
    input.checked = !input.checked;
    status.textContent = 'Could not save startup preference. ' + e.message;
  } finally { input.disabled = false; }
}

async function saveLimitQuizPreference() {
  const input = document.getElementById('limit-quiz-enabled');
  try {
    await apiFetch('/settings', { method: 'POST', body: JSON.stringify({ limit_quiz_enabled: input.checked }) });
    toast('Limit quiz preference saved');
  } catch (e) { input.checked = !input.checked; toast(e.message, true); }
}

async function saveQuizPreference(key) {
  const online = document.getElementById('online-quizzes-enabled');
  const gemini = document.getElementById('gemini-quiz-enabled');
  const status = document.getElementById('quiz-preference-status');
  const onlineBefore = key === 'online_quizzes_enabled' ? !online.checked : online.checked;
  const geminiBefore = gemini.checked;
  const update = { [key]: key === 'online_quizzes_enabled' ? online.checked : gemini.checked };
  if (key === 'online_quizzes_enabled' && !online.checked) {
    update.gemini_quiz_enabled = false;
    gemini.checked = false;
  }
  online.disabled = true;
  gemini.disabled = true;
  status.textContent = 'Saving quiz privacy settings…';
  try {
    await apiFetch('/settings', { method: 'POST', body: JSON.stringify(update) });
    gemini.disabled = !online.checked;
    status.textContent = online.checked
      ? 'Online questions are on. Network access happens only when you start a quiz.'
      : 'Online questions are off. Quizzes use offline questions without a connectivity check.';
    if (gemini.checked) status.textContent += ' Gemini question generation is also on.';
  } catch (e) {
    online.checked = onlineBefore;
    gemini.checked = geminiBefore;
    gemini.disabled = !online.checked;
    status.textContent = 'Could not save quiz privacy settings. ' + e.message;
  } finally {
    online.disabled = false;
    if (document.getElementById('gemini-quiz-row').hidden) gemini.disabled = false;
  }
}

async function checkForUpdates() {
  const button = document.getElementById('update-check-btn');
  const install = document.getElementById('update-install-btn');
  const status = document.getElementById('update-status');
  button.disabled = true;
  button.textContent = 'Checking…';
  install.hidden = true;
  try {
    const update = await apiFetch('/updates/latest?refresh=1');
    if (!update.available) {
      status.textContent = `You have the latest release (${update.current_version}).`;
    } else {
      status.innerHTML = `Version ${esc(update.latest_version)} is available. ` +
        `<a href="${esc(update.release_url)}" target="_blank" rel="noopener noreferrer">View release notes</a>.` +
        (update.can_install ? '' : ` ${esc(update.install_reason)}`);
      install.hidden = !update.can_install;
      install.dataset.version = update.latest_version;
    }
  } catch (e) { status.textContent = 'Update check failed. ' + e.message; }
  finally { button.disabled = false; button.textContent = 'Check for updates'; }
}

async function installUpdate() {
  const button = document.getElementById('update-install-btn');
  if (!confirm(`Download and install Digital Wellbeing ${button.dataset.version}? The app will close and reopen.`)) return;
  button.disabled = true;
  document.getElementById('update-status').textContent = 'Downloading and verifying the signed installer…';
  try {
    const result = await apiFetch('/updates/install', { method: 'POST', body: JSON.stringify({}) });
    document.getElementById('update-status').textContent =
      `Update ${result.version} is verified. Digital Wellbeing will close, update, and reopen.`;
  } catch (e) {
    document.getElementById('update-status').textContent = 'Update was not started. ' + e.message;
    button.disabled = false;
  }
}

async function saveGoals() {
  try {
    await apiFetch('/goals', {
      method: 'POST',
      body: JSON.stringify({
        daily_screen_time: Number(document.getElementById('goal-screen').value) || 0,
        daily_focus_time: Number(document.getElementById('goal-focus').value) || 0,
      })
    });
    toast('Goals saved');
    loadOverview();
  } catch (e) { toast('Save failed: ' + e.message, true); }
}

async function pauseTracking(minutes) {
  try {
    await apiFetch('/tracking/pause', { method: 'POST', body: JSON.stringify({ minutes }) });
    toast(`Tracking paused for ${minutes}m`);
    updateHealth();
  } catch (e) { toast(e.message, true); }
}
async function pauseTrackingTomorrow() {
  try {
    await apiFetch('/tracking/pause', { method: 'POST', body: JSON.stringify({ mode: 'tomorrow' }) });
    toast('Tracking paused until tomorrow');
    updateHealth();
  } catch (e) { toast(e.message, true); }
}
async function resumeTracking() {
  try {
    await apiFetch('/tracking/resume', { method: 'POST' });
    toast('Tracking resumed');
    updateHealth();
  } catch (e) { toast(e.message, true); }
}
function quickPauseToggle() {
  if (currentHealth.paused) resumeTracking();
  else pauseTracking(15);
}
async function saveExclusions() {
  const list = document.getElementById('excluded-input').value.split(',').map(s => s.trim()).filter(Boolean);
  try {
    await apiFetch('/settings', { method: 'POST', body: JSON.stringify({ excluded_apps: list }) });
    toast('Exclusions updated');
  } catch (e) { toast(e.message, true); }
}
async function createBackup() {
  try {
    await apiFetch('/privacy/backup', { method: 'POST' });
    toast('Verified backup created');
    loadBackups();
  } catch (e) { toast(e.message, true); }
}
async function loadBackups() {
  const el = document.getElementById('backup-list');
  try {
    const files = await apiFetch('/privacy/backups');
    el.innerHTML = files.length ? files.map(f => `<div class="kv-row"><span>${esc(f.filename)} · ${Math.round(f.size_bytes / 1024)} KB</span>
      <a class="btn btn-sm" href="${API}/privacy/backups/${encodeURIComponent(f.filename)}" download>Download</a></div>`).join('')
      : '<div class="empty-state">No backups yet</div>';
  } catch (e) { el.textContent = 'Could not list backups: ' + e.message; }
}
async function deleteRange() {
  const start = document.getElementById('del-start').value;
  const end = document.getElementById('del-end').value;
  if (!start || !end || start > end) { toast('Select a valid date range', true); return; }
  if (!confirm(`Permanently delete usage, alerts, events, focus sessions and quiz history from ${start} to ${end}? Existing backups will remain.`)) return;
  try {
    const res = await apiFetch('/privacy/delete-range', { method: 'POST', body: JSON.stringify({ start, end }) });
    toast(`Deleted ${res.usage_deleted} usage rows, ${res.focus_deleted} focus sessions and ${res.quiz_deleted ?? 0} quiz attempts`);
    loadSettings();
  } catch (e) { toast(e.message, true); }
}
async function deleteAllHistory() {
  const typed = prompt('Type DELETE_ALL to permanently clear tracked history. Existing backups will remain.');
  if (typed !== 'DELETE_ALL') return;
  try {
    await apiFetch('/privacy/delete-all', { method: 'POST', body: JSON.stringify({ confirm: 'DELETE_ALL' }) });
    toast('All history deleted');
    loadSettings();
  } catch (e) { toast(e.message, true); }
}

// ── Diagnostics ───────────────────────────────────────────────────────────────
async function loadDiagnostics() {
  const bodyEl = document.getElementById('diag-body');
  if (bodyEl && !bodyEl.children.length) bodyEl.innerHTML = skeletonRows(3);
  try {
    const d = await apiFetch('/diagnostics');
    document.getElementById('diag-version').textContent = `v${d.version}`;
    document.getElementById('diag-body').innerHTML = `
      <div class="kv-row"><span class="kv-key">API Status</span><span class="kv-val">${esc(d.api)}</span></div>
      <div class="kv-row"><span class="kv-key">Tracker Status</span><span class="kv-val">${esc(d.tracker.tracker)} (${esc(d.tracker.tracking)})</span></div>
      <div class="kv-row"><span class="kv-key">Last Heartbeat</span><span class="kv-val">${esc(d.tracker.last_heartbeat || 'never')}</span></div>
      <div class="kv-row"><span class="kv-key">Schema Version</span><span class="kv-val">v${d.schema_version}</span></div>
      <div class="kv-row"><span class="kv-key">DB Integrity</span><span class="kv-val">${d.database.integrity.ok ? 'OK' : esc(d.database.integrity.result)}</span></div>
      <div class="kv-row"><span class="kv-key">DB Size</span><span class="kv-val">${Math.round(d.database.size_bytes / 1024)} KB</span></div>
      <div class="kv-row"><span class="kv-key">Default Enforcement</span><span class="kv-val">${esc(d.default_enforcement_mode)}</span></div>
      <div class="kv-row"><span class="kv-key">OS Notifications</span><span class="kv-val">${d.notifications_enabled ? 'Enabled' : 'Disabled'}</span></div>
    `;
  } catch (e) {
    document.getElementById('diag-body').innerHTML = `<div class="empty-state">${esc(e.message)}</div>`;
  }
}
