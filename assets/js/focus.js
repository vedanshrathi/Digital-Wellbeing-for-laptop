// ── Focus Mode ────────────────────────────────────────────────────────────────
let focusInterval = null;
let focusMode = 'pomodoro';
let focusPlannedMins = 25;
let focusRemainingSecs = 25 * 60;
let activeFocusSessionId = null;
let focusDeadline = 0;

function runFocusClock(seconds) {
  clearInterval(focusInterval);
  focusDeadline = Date.now() + seconds * 1000;
  const tick = () => {
    focusRemainingSecs = Math.max(0, Math.ceil((focusDeadline - Date.now()) / 1000));
    renderTimer();
    if (!focusRemainingSecs) stopTimer(true);
  };
  if (!document.hidden) focusInterval = setInterval(tick, 250);
  document.getElementById('focus-state-badge').textContent = 'Running';
  document.getElementById('timer-start-btn').disabled = true;
  document.getElementById('timer-pause-btn').disabled = false;
  document.getElementById('timer-stop-btn').disabled = false;
  updateFocusRingUI('running');
}

function restoreFocusClock(session) {
  activeFocusSessionId = session.id;
  focusMode = session.mode;
  focusPlannedMins = session.duration_mins;
  focusRemainingSecs = session.remaining_seconds;
  renderTimer();
  if (!session.paused_at) runFocusClock(focusRemainingSecs);
  else {
    document.getElementById('focus-state-badge').textContent = 'Paused';
    document.getElementById('timer-start-btn').disabled = false;
    document.getElementById('timer-pause-btn').disabled = true;
    document.getElementById('timer-stop-btn').disabled = false;
    updateFocusRingUI('paused');
  }
}

const FOCUS_RING_CIRCUM = 2 * Math.PI * 96;

function updateFocusRingUI(state) {
  const wrap = document.getElementById('focus-ring-wrap');
  const prog = document.getElementById('focus-ring-progress');
  const sub = document.getElementById('focus-ring-sub');
  const totalSecs = Math.max(1, focusPlannedMins * 60);
  const ratio = Math.max(0, Math.min(1, focusRemainingSecs / totalSecs));
  if (prog) {
    prog.style.strokeDasharray = String(FOCUS_RING_CIRCUM);
    prog.style.strokeDashoffset = String(FOCUS_RING_CIRCUM * (1 - ratio));
  }
  if (wrap && state) {
    wrap.classList.toggle('running', state === 'running');
    wrap.classList.toggle('paused', state === 'paused');
    if (state === 'completed') {
      wrap.classList.remove('completed');
      void wrap.offsetWidth;
      wrap.classList.add('completed');
    }
  }
  if (sub && state) {
    sub.textContent = state === 'running' ? `${focusMode.replace('_', ' ')} · running`
      : state === 'paused' ? 'Paused'
      : state === 'completed' ? 'Completed!' : 'Ready';
  }
}

function playFocusChime() {
  const toggle = document.getElementById('focus-chime-toggle');
  if (!toggle || !toggle.checked) return;
  try {
    const AudioCtx = window.AudioContext || window.webkitAudioContext;
    if (!AudioCtx) return;
    const ctx = new AudioCtx();
    [523.25, 659.25].forEach((freq, i) => {
      const osc = ctx.createOscillator();
      const gain = ctx.createGain();
      osc.type = 'sine';
      osc.frequency.value = freq;
      gain.gain.setValueAtTime(0.001, ctx.currentTime + i * 0.16);
      gain.gain.exponentialRampToValueAtTime(0.14, ctx.currentTime + i * 0.16 + 0.03);
      gain.gain.exponentialRampToValueAtTime(0.0001, ctx.currentTime + i * 0.16 + 0.55);
      osc.connect(gain);
      gain.connect(ctx.destination);
      osc.start(ctx.currentTime + i * 0.16);
      osc.stop(ctx.currentTime + i * 0.16 + 0.58);
    });
  } catch {}
}

function launchFocusBurst() {
  if (prefersReducedMotion() || document.hidden) return;
  const canvas = document.getElementById('focus-confetti');
  if (!canvas) return;
  const ctx = canvas.getContext('2d');
  const w = canvas.width, h = canvas.height;
  const cols = ['#7ee8a2', '#5bc4f5', '#b09ef8', '#f5a623'];
  const parts = Array.from({ length: 24 }, (_, i) => {
    const a = (i / 24) * Math.PI * 2 + Math.random() * 0.25;
    const spd = 2.2 + Math.random() * 3.0;
    return { x: w / 2, y: h / 2, vx: Math.cos(a) * spd, vy: Math.sin(a) * spd - 0.8, life: 1, col: cols[i % cols.length], r: 2.5 + Math.random() * 2 };
  });
  const step = () => {
    if (document.hidden) {
      ctx.clearRect(0, 0, w, h);
      return;
    }
    ctx.clearRect(0, 0, w, h);
    let alive = false;
    parts.forEach(p => {
      p.x += p.vx;
      p.y += p.vy;
      p.vy += 0.08;
      p.life -= 0.028;
      if (p.life > 0) {
        alive = true;
        ctx.globalAlpha = p.life;
        ctx.fillStyle = p.col;
        ctx.beginPath();
        ctx.arc(p.x, p.y, p.r, 0, Math.PI * 2);
        ctx.fill();
      }
    });
    ctx.globalAlpha = 1;
    if (alive) requestAnimationFrame(step);
    else ctx.clearRect(0, 0, w, h);
  };
  requestAnimationFrame(step);
}

function renderTimer() {
  const m = Math.floor(focusRemainingSecs / 60);
  const s = focusRemainingSecs % 60;
  document.getElementById('timer-display').textContent = `${String(m).padStart(2, '0')}:${String(s).padStart(2, '0')}`;
  updateFocusRingUI(focusInterval ? 'running' : undefined);
}
function selectFocusPreset(mode, mins) {
  if (focusInterval || activeFocusSessionId) return;
  focusMode = mode;
  focusPlannedMins = mins;
  focusRemainingSecs = mins * 60;
  renderTimer();
  updateFocusRingUI('ready');
}
function setCustomFocusDuration() {
  const input = document.getElementById('focus-custom-mins');
  if (!input.reportValidity() || !input.value) return;
  if (focusInterval || activeFocusSessionId) { toast('End the current session first', true); return; }
  selectFocusPreset('custom', input.valueAsNumber);
  toast('Custom duration set');
}
async function startTimer() {
  if (focusInterval) return;
  if (!activeFocusSessionId) {
    try {
      const label = document.getElementById('focus-label').value.trim();
      const s = await apiFetch('/focus/start', {
        method: 'POST',
        body: JSON.stringify({ mode: focusMode, duration_mins: focusPlannedMins, label })
      });
      activeFocusSessionId = s.id;
    } catch (e) {
      toast('Could not start session: ' + e.message, true);
      return;
    }
  } else {
    try {
      const s = await apiFetch(`/focus/${activeFocusSessionId}/resume`, { method: 'POST' });
      focusRemainingSecs = s.remaining_seconds;
    } catch (e) { toast('Could not resume: ' + e.message, true); return; }
  }
  runFocusClock(focusRemainingSecs);
}
async function pauseTimer() {
  if (!activeFocusSessionId) return;
  try {
    const s = await apiFetch(`/focus/${activeFocusSessionId}/pause`, { method: 'POST' });
    focusRemainingSecs = s.remaining_seconds;
  } catch (e) { toast('Could not pause: ' + e.message, true); return; }
  clearInterval(focusInterval);
  focusInterval = null;
  document.getElementById('focus-state-badge').textContent = 'Paused';
  document.getElementById('timer-start-btn').disabled = false;
  document.getElementById('timer-pause-btn').disabled = true;
  updateFocusRingUI('paused');
}
async function stopTimer(completed) {
  clearInterval(focusInterval);
  focusInterval = null;
  if (activeFocusSessionId) {
    try {
      if (completed) await apiFetch('/focus');
      else await apiFetch(`/focus/${activeFocusSessionId}/complete`, {
        method: 'POST', body: JSON.stringify({ completed: false })
      });
    } catch (e) {
      toast('Could not finish session: ' + e.message, true);
      if (!completed) { runFocusClock(focusRemainingSecs); return; }
    }
    activeFocusSessionId = null;
  }
  focusRemainingSecs = focusPlannedMins * 60;
  renderTimer();
  document.getElementById('focus-state-badge').textContent = completed ? 'Completed!' : 'Ready';
  document.getElementById('timer-start-btn').disabled = false;
  document.getElementById('timer-pause-btn').disabled = true;
  document.getElementById('timer-stop-btn').disabled = true;
  updateFocusRingUI(completed ? 'completed' : 'ready');
  if (completed) {
    toast('Focus session completed!');
    launchFocusBurst();
    playFocusChime();
  }
  loadFocus();
}
async function loadFocus() {
  try {
    const [data, settings, schedules] = await Promise.all([
      apiFetch('/focus'),
      apiFetch('/settings'),
      apiFetch('/schedules'),
    ]);
    if (data.active && !activeFocusSessionId) restoreFocusClock(data.active);
    document.getElementById('focus-today-badge').textContent = `${data.today_focus_mins}m today`;
    const el = document.getElementById('focus-history');
    if (!data.sessions.length) { el.innerHTML = '<div class="empty-state">No focus sessions yet</div>'; }
    else {
      el.innerHTML = data.sessions.slice(0, 10).map(s => `<div class="kv-row">
        <span>${esc(s.label || s.mode)} (${s.duration_mins}m)</span>
        <span class="kv-val" data-ui-style="color:${s.completed ? 'var(--accent)' : 'var(--text3)'}">${s.completed ? 'Done' : 'Ended'}</span>
      </div>`).join('');
    }
    const br = settings.break_reminders || {};
    document.getElementById('br-enabled').checked = br.enabled !== false;
    document.getElementById('br-eye').value = br.eye_rest_mins ?? 20;
    document.getElementById('br-stretch').value = br.stretch_mins ?? 45;
    document.getElementById('br-hydrate').value = br.hydration_mins ?? 60;
    document.getElementById('focus-distractors').value = (settings.focus_distractors || []).join(', ');
    renderSchedules(schedules);
  } catch {}
}

async function saveBreakSettings() {
  try {
    const distractors = document.getElementById('focus-distractors').value
      .split(',').map(s => s.trim()).filter(Boolean);
    await apiFetch('/settings', {
      method: 'POST',
      body: JSON.stringify({
        break_reminders: {
          enabled: document.getElementById('br-enabled').checked,
          eye_rest_mins: Number(document.getElementById('br-eye').value) || 0,
          stretch_mins: Number(document.getElementById('br-stretch').value) || 0,
          hydration_mins: Number(document.getElementById('br-hydrate').value) || 0,
        },
        focus_distractors: distractors,
      })
    });
    toast('Focus & break settings saved');
  } catch (e) { toast(e.message, true); }
}

function renderSchedules(schedules) {
  const el = document.getElementById('schedules-list');
  if (!schedules.length) { el.innerHTML = '<div class="empty-state">No schedules configured</div>'; return; }
  el.innerHTML = schedules.map(s => `<div class="kv-row">
    <div>
      <div data-ui-style="font-size:13px;font-weight:500">${esc(s.name)} <span class="cat-tag">${esc(s.schedule_type)}</span></div>
      <div class="alert-time">${esc(s.days_of_week)} · ${esc(s.start_time)}–${esc(s.end_time)}${s.app_id ? ` · ${esc(s.app_id)}: ${s.limit_mins ?? 0} min · ${esc(s.level || 'notify')}` : ''}</div>
    </div>
    <div data-ui-style="display:flex;gap:6px;align-items:center">
      <button type="button" class="btn btn-sm" data-toggle-sched="${s.id}" data-enabled="${!s.enabled}">${s.enabled ? 'On' : 'Off'}</button>
      <button type="button" class="btn btn-danger btn-sm" data-delete-sched="${s.id}">Del</button>
    </div>
  </div>`).join('');
}

(function bindSchedulesListEvents() {
  const el = document.getElementById('schedules-list');
  if (!el) return;
  el.addEventListener('click', (evt) => {
    const toggleBtn = evt.target.closest('button[data-toggle-sched]');
    if (toggleBtn) {
      toggleSched(Number(toggleBtn.dataset.toggleSched), toggleBtn.dataset.enabled === 'true');
      return;
    }
    const delBtn = evt.target.closest('button[data-delete-sched]');
    if (delBtn) deleteSched(Number(delBtn.dataset.deleteSched));
  });
})();

function updateScheduleFields() {
  const type = document.getElementById('sched-type').value;
  const isLimit = type === 'weekday_limit' || type === 'weekend_limit';
  document.getElementById('sched-limit-fields').hidden = !isLimit;
  if (type === 'weekday_limit') document.getElementById('sched-days').value = 'mon,tue,wed,thu,fri';
  if (type === 'weekend_limit') document.getElementById('sched-days').value = 'sat,sun';
}

async function addSchedule() {
  const name = (document.getElementById('sched-name').value || '').trim();
  if (!name) { toast('Enter a schedule name', true); return; }
  const type = document.getElementById('sched-type').value;
  const isLimit = type === 'weekday_limit' || type === 'weekend_limit';
  const app = document.getElementById('sched-app').value.trim();
  const limit = document.getElementById('sched-limit');
  if (isLimit && (!app || !limit.reportValidity() || limit.value === '')) {
    toast('Enter an app name and a valid daily limit', true); return;
  }
  try {
    await apiFetch('/schedules', {
      method: 'POST',
      body: JSON.stringify({
        name,
        schedule_type: type,
        ...(isLimit ? { app_name: app, limit_mins: limit.valueAsNumber, level: document.getElementById('sched-level').value } : {}),
        start_time: document.getElementById('sched-start').value,
        end_time: document.getElementById('sched-end').value,
        days_of_week: document.getElementById('sched-days').value,
        enabled: true,
      })
    });
    document.getElementById('sched-name').value = '';
    toast('Schedule added');
    loadFocus();
  } catch (e) { toast(e.message, true); }
}

async function toggleSched(id, enabled) {
  try {
    await apiFetch(`/schedules/${id}`, { method: 'PATCH', body: JSON.stringify({ enabled }) });
    loadFocus();
  } catch (e) { toast(e.message, true); }
}

async function deleteSched(id) {
  try {
    await apiFetch(`/schedules/${id}`, { method: 'DELETE' });
    toast('Schedule removed');
    loadFocus();
  } catch (e) { toast(e.message, true); }
}
