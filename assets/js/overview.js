// ── Health / Status Pill ──────────────────────────────────────────────────────
const GOAL_RING_CIRCUM = 2 * Math.PI * 82;
let homeBedtimeSchedule = null;
let homeBedtimeDirty = false;
let homeFocusTick = null;
let homeFocusSession = null;

async function updateHealth() {
  if (window.location.protocol === 'file:') {
    showOfflineBanner(true);
    const pill = document.getElementById('status-pill');
    const text = document.getElementById('status-text');
    pill.className = 'status-pill unavailable';
    text.textContent = 'App offline';
    document.getElementById('section-date').textContent = 'Preview mode · open http://127.0.0.1:5000';
    return;
  }
  const pill = document.getElementById('status-pill');
  const text = document.getElementById('status-text');
  const pauseBtn = document.getElementById('pause-toggle-btn');
  try {
    const h = await apiFetch('/health');
    hideOfflineBanner();
    currentHealth = h;
    const limitWarning = document.getElementById('limits-warning');
    limitWarning.textContent = h.limits_warning || '';
    limitWarning.hidden = !h.limits_warning;
    limitWarning.classList.toggle('show', Boolean(h.limits_warning));
    const emergEl = document.getElementById('emergency-uses');
    if (emergEl) emergEl.textContent = 'Emergency exits today: ' + (h.emergency_uses_today || 0);
    pill.className = 'status-pill';
    if (h.tracking === 'active') {
      pill.classList.add('active');
      text.textContent = 'Tracking on';
    } else if (h.tracking === 'paused') {
      pill.classList.add('paused');
      text.textContent = 'Tracking paused';
    } else if (h.tracking === 'idle' || h.tracking === 'locked') {
      pill.classList.add('paused');
      text.textContent = h.tracking === 'locked' ? 'Screen locked' : 'Away';
    } else if (h.tracking === 'reconnecting') {
      pill.classList.add('reconnecting');
      text.textContent = 'Reconnecting…';
    } else {
      pill.classList.add('unavailable');
      text.textContent = 'Tracker off';
    }
    pauseBtn.textContent = h.paused ? 'Resume' : 'Pause tracking';
  } catch {
    showOfflineBanner(false);
    pill.className = 'status-pill unavailable';
    text.textContent = 'App offline';
  }
}

// ── Phone-Style Home ──────────────────────────────────────────────────────────
async function loadOverview() {
  try {
    const [apps, stats, dailyRows, focusData, schedules] = await Promise.all([
      apiFetch('/today'),
      apiFetch('/stats'),
      apiFetch('/daily-totals?days=7'),
      apiFetch('/focus'),
      apiFetch('/schedules'),
    ]);
    todayUsageCache = apps;

    const goalMins = (stats.goals && stats.goals.daily_screen_time) || 0;
    const usedMins = stats.today.total_seconds / 60;
    const goalPct = goalMins > 0 ? Math.round((usedMins / goalMins) * 100) : 0;

    animateMetric(document.getElementById('m-total'), usedMins, (v) => fmt(v));
    document.getElementById('m-goal').textContent = goalMins > 0 ? `of ${fmt(goalMins)} goal (${goalPct}%)` : 'No daily goal set';

    const remEl = document.getElementById('home-goal-remaining');
    if (remEl) {
      if (goalMins <= 0) remEl.textContent = `${stats.today.apps_used} apps used today`;
      else if (usedMins >= goalMins) remEl.textContent = `Over goal by ${fmt(usedMins - goalMins)}`;
      else remEl.textContent = `${fmt(goalMins - usedMins)} left today`;
    }
    const prog = document.getElementById('home-goal-progress');
    if (prog) {
      const ratio = goalMins > 0 ? Math.min(1, usedMins / goalMins) : 0;
      prog.style.strokeDasharray = String(GOAL_RING_CIRCUM);
      prog.style.strokeDashoffset = String(GOAL_RING_CIRCUM * (1 - ratio));
      prog.classList.toggle('warn', goalPct >= 80 && goalPct < 100);
      prog.classList.toggle('danger', goalPct >= 100);
    }

    document.getElementById('section-date').textContent =
      new Date().toLocaleDateString('en-US', { weekday: 'long', month: 'long', day: 'numeric', year: 'numeric' });

    lastTodayAppsCache = apps;
    lastDailyTotalsCache = dailyRows || [];
    renderTodayApps(apps);
    renderHomeWeeklyChart(lastDailyTotalsCache);
    renderHomeFocusCard(focusData);
    renderHomeBedtimeCard(schedules);
  } catch (e) {
    const offline = window.location.protocol === 'file:';
    document.getElementById('today-app-list').innerHTML = offline
      ? '<div class="empty-state">Start the app and open http://127.0.0.1:5000 to see today\'s screen time.</div>'
      : `<div class="empty-state">Unable to load today's usage: ${esc(e.message)}</div>`;
  }
}

function renderTodayApps(apps) {
  const el = document.getElementById('today-app-list');
  if (!apps.length) {
    el.innerHTML = '<div class="empty-state">No apps tracked yet today. Use any app on your PC and it will appear here.</div>';
    return;
  }
  const maxSecs = Math.max(...apps.map(a => a.seconds), 1);
  el.innerHTML = apps.slice(0, 7).map(a => {
    const color = getColor(a.app_name);
    const pct = (a.enabled && a.limit_mins > 0) ? Math.min(100, a.pct) : Math.min(100, Math.round((a.seconds / maxSecs) * 100));
    const reached = Boolean(a.limit_reached);
    const barColor = reached || a.over_limit ? 'var(--danger)' : color;
    const rawName = a.raw_name || a.app_name;

    let subText = 'No timer set';
    let btnClass = 'btn btn-sm app-timer-btn';
    let btnText = 'Set timer';
    let btnAction = 'open-timer-sheet';
    if (reached) {
      subText = 'Reached · Resets at midnight';
      btnClass = 'btn btn-sm app-timer-btn reached';
      btnText = 'Reached';
      btnAction = 'open-reached-info';
    } else if (a.enabled && a.limit_mins > 0) {
      const rem = a.remaining_mins !== null && a.remaining_mins !== undefined ? fmt(a.remaining_mins) : fmt(Math.max(0, a.limit_mins - a.minutes));
      subText = `${rem} left of ${fmt(a.limit_mins)} timer`;
      btnText = 'Edit timer';
    }

    return `<div class="home-app-row">
      <button type="button" class="home-app-main" data-app-detail="${esc(rawName)}">
        <div class="app-avatar" data-ui-style="background:${color}22;color:${color}" aria-hidden="true">${esc(abbr(a.app_name))}</div>
        <div class="app-meta">
          <div class="app-name-line">
            <span class="app-name">${esc(a.app_name)}</span>
            <span class="cat-tag">${esc(a.category)}</span>
          </div>
          <div class="app-bar-track"><div class="app-bar-fill" data-ui-style="width:${pct}%;background:${barColor}"></div></div>
          <div class="app-limit">${esc(subText)}</div>
        </div>
        <div class="app-right">
          <div class="app-time">${esc(a.formatted)}</div>
        </div>
      </button>
      <div class="home-app-side">
        <button type="button" class="${btnClass}" data-action="${btnAction}" data-app="${esc(rawName)}">${esc(btnText)}</button>
      </div>
    </div>`;
  }).join('');
}

(function bindTodayAppList() {
  const el = document.getElementById('today-app-list');
  if (!el) return;
  el.addEventListener('click', (evt) => {
    const timerBtn = evt.target.closest('button[data-action="open-timer-sheet"], button[data-action="open-reached-info"]');
    if (timerBtn) {
      openTimerSheet(timerBtn.dataset.app);
      return;
    }
    const detailBtn = evt.target.closest('button[data-app-detail]');
    if (detailBtn) openAppDetail(detailBtn.dataset.appDetail);
  });
})();

function renderHomeWeeklyChart(rows) {
  const canvas = document.getElementById('homeWeeklyChart');
  const avgEl = document.getElementById('home-week-avg');
  if (avgEl) {
    const totalSecs = (rows || []).reduce((sum, r) => sum + (Number(r.total_seconds) || 0), 0);
    const trackedDays = (rows || []).filter(r => (Number(r.total_seconds) || 0) > 0).length;
    avgEl.textContent = trackedDays > 0 ? `Daily avg ${fmt((totalSecs / trackedDays) / 60)}` : 'No weekly data yet';
  }
  if (!canvas || !window.LocalCharts || !rows || !rows.length) return;
  canvas.dataset.responsive = '1';
  const todayIso = new Date().toISOString().slice(0, 10);
  const drawFn = () => window.LocalCharts.drawBar(
    canvas,
    rows.map(r => {
      const dt = new Date(r.date + 'T12:00:00');
      return Number.isNaN(dt.getTime()) ? r.date.slice(5) : dt.toLocaleDateString('en-US', { weekday: 'short' });
    }),
    rows.map(r => Math.round(r.total_minutes)),
    (_v, _max, i) => rows[i] && rows[i].date === todayIso ? 'var(--accent)' : 'rgba(91,196,245,.72)'
  );
  drawFn();
  window.LocalCharts.observeResize(canvas, drawFn);
}

function renderHomeFocusCard(focusData) {
  clearInterval(homeFocusTick);
  homeFocusTick = null;
  const session = focusData && focusData.active;
  homeFocusSession = session || null;
  const statusEl = document.getElementById('home-focus-status');
  const toggleBtn = document.getElementById('home-focus-toggle');
  const endBtn = document.getElementById('home-focus-end');
  const todayMins = (focusData && focusData.today_focus_mins) || 0;
  if (!statusEl || !toggleBtn || !endBtn) return;

  if (!session) {
    statusEl.textContent = `Off · ${fmt(todayMins)} focused today`;
    toggleBtn.textContent = 'Start 25m';
    toggleBtn.setAttribute('aria-pressed', 'false');
    endBtn.hidden = true;
    return;
  }

  const updateLabel = (secs) => {
    const m = Math.floor(secs / 60);
    const s = secs % 60;
    const clock = `${String(m).padStart(2, '0')}:${String(s).padStart(2, '0')}`;
    statusEl.textContent = session.paused_at ? `${clock} paused` : `${clock} remaining`;
  };

  if (session.paused_at) {
    updateLabel(session.remaining_seconds);
    toggleBtn.textContent = 'Resume';
    toggleBtn.setAttribute('aria-pressed', 'true');
    endBtn.hidden = false;
  } else {
    const deadline = Date.now() + (session.remaining_seconds * 1000);
    const step = () => {
      const rem = Math.max(0, Math.ceil((deadline - Date.now()) / 1000));
      updateLabel(rem);
      if (rem <= 0) {
        clearInterval(homeFocusTick);
        homeFocusTick = null;
        loadOverview();
      }
    };
    step();
    if (!document.hidden) homeFocusTick = setInterval(step, 500);
    toggleBtn.textContent = 'Pause';
    toggleBtn.setAttribute('aria-pressed', 'true');
    endBtn.hidden = false;
  }
}

async function toggleHomeFocus() {
  try {
    if (!homeFocusSession) {
      await apiFetch('/focus/start', {
        method: 'POST',
        body: JSON.stringify({ mode: 'pomodoro', duration_mins: 25, label: 'Focus' })
      });
      toast('25m focus session started');
    } else if (homeFocusSession.paused_at) {
      await apiFetch(`/focus/${homeFocusSession.id}/resume`, { method: 'POST' });
      toast('Focus resumed');
    } else {
      await apiFetch(`/focus/${homeFocusSession.id}/pause`, { method: 'POST' });
      toast('Focus paused');
    }
    await loadOverview();
  } catch (e) { toast(e.message, true); }
}

async function endHomeFocus() {
  if (!homeFocusSession) return;
  try {
    await apiFetch(`/focus/${homeFocusSession.id}/complete`, {
      method: 'POST',
      body: JSON.stringify({ completed: false })
    });
    toast('Focus session ended');
    await loadOverview();
  } catch (e) { toast(e.message, true); }
}

function renderHomeBedtimeCard(schedules) {
  const found = (schedules || []).find(s => s.schedule_type === 'wind_down') || null;
  homeBedtimeSchedule = found;
  const toggle = document.getElementById('home-bedtime-toggle');
  const startIn = document.getElementById('home-bedtime-start');
  const endIn = document.getElementById('home-bedtime-end');
  const statusEl = document.getElementById('home-bedtime-status');
  if (toggle) toggle.checked = Boolean(found && found.enabled);
  if (startIn && found && found.start_time && !homeBedtimeDirty && document.activeElement !== startIn) startIn.value = found.start_time;
  if (endIn && found && found.end_time && !homeBedtimeDirty && document.activeElement !== endIn) endIn.value = found.end_time;
  if (statusEl) {
    const startVal = (startIn && startIn.value) || '22:30';
    const endVal = (endIn && endIn.value) || '07:00';
    statusEl.textContent = (found && found.enabled)
      ? `On · ${startVal} to ${endVal} (quiets reminders + 1 start notice)`
      : `Off · ${startVal} to ${endVal} (quiets reminders & sends 1 notice when on)`;
  }
}

async function saveHomeBedtime(overrideEnabled) {
  const toggle = document.getElementById('home-bedtime-toggle');
  const startIn = document.getElementById('home-bedtime-start');
  const endIn = document.getElementById('home-bedtime-end');
  const enabled = typeof overrideEnabled === 'boolean' ? overrideEnabled : Boolean(toggle && toggle.checked);
  const startTime = (startIn && startIn.value) || '22:30';
  const endTime = (endIn && endIn.value) || '07:00';
  try {
    if (homeBedtimeSchedule) {
      homeBedtimeSchedule = await apiFetch(`/schedules/${homeBedtimeSchedule.id}`, {
        method: 'PATCH',
        body: JSON.stringify({ enabled, start_time: startTime, end_time: endTime }),
      });
    } else {
      homeBedtimeSchedule = await apiFetch('/schedules', {
        method: 'POST',
        body: JSON.stringify({
          name: 'Bedtime',
          schedule_type: 'wind_down',
          days_of_week: 'mon,tue,wed,thu,fri,sat,sun',
          start_time: startTime,
          end_time: endTime,
          enabled,
        }),
      });
    }
    homeBedtimeDirty = false;
    toast(enabled ? `Bedtime on (${startTime}–${endTime})` : 'Bedtime off');
    await loadOverview();
  } catch (e) {
    if (toggle && homeBedtimeSchedule) toggle.checked = Boolean(homeBedtimeSchedule.enabled);
    toast('Could not update Bedtime: ' + e.message, true);
  }
}

(function bindHomeBedtimeInputs() {
  ['home-bedtime-start', 'home-bedtime-end'].forEach((id) => {
    const el = document.getElementById(id);
    if (!el) return;
    el.addEventListener('input', () => { homeBedtimeDirty = true; });
    el.addEventListener('change', () => { homeBedtimeDirty = true; });
  });
})();

function renderHourly(rows) {
  const nowHour = new Date().getHours();
  const displayed = rows.filter(r => r.hour <= nowHour);
  const badge = document.getElementById('hourly-badge');
  if (badge) badge.textContent = `Today · through ${fmtHour(nowHour)}`;
  const summary = displayed.filter(r => r.seconds > 0)
    .map(r => `${fmtHour(r.hour)}: ${r.minutes} minutes`).join('; ');
  const sumEl = document.getElementById('hourly-summary');
  if (sumEl) sumEl.textContent = summary || 'No activity recorded today.';
  const canvas = document.getElementById('hourlyChart');
  if (!canvas || !window.LocalCharts) return;
  canvas.dataset.responsive = '1';
  const drawFn = () => window.LocalCharts.drawBar(
    canvas,
    displayed.map(r => r.label),
    displayed.map(r => Math.round(r.minutes)),
    (v, max) => (v / max) > 0.75 ? 'rgba(240,96,96,.82)' : (v / max) > 0.4 ? 'rgba(245,166,35,.80)' : 'rgba(91,196,245,.72)'
  );
  drawFn();
  window.LocalCharts.observeResize(canvas, drawFn);
}
