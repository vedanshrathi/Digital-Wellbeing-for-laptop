// ── Health / Status Pill ──────────────────────────────────────────────────────
async function updateHealth() {
  if (window.location.protocol === 'file:') {
    showOfflineBanner(true);
    const pill = document.getElementById('status-pill');
    const text = document.getElementById('status-text');
    pill.className = 'status-pill unavailable';
    text.textContent = 'API offline';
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
    document.getElementById('emergency-uses').textContent = 'Emergency exits today: ' + (h.emergency_uses_today || 0);
    pill.className = 'status-pill';
    if (h.tracking === 'active') {
      pill.classList.add('active');
      text.textContent = 'Tracking active';
    } else if (h.tracking === 'paused') {
      pill.classList.add('paused');
      text.textContent = 'Tracking paused';
    } else if (h.tracking === 'idle' || h.tracking === 'locked') {
      pill.classList.add('paused');
      text.textContent = 'User ' + h.tracking;
    } else if (h.tracking === 'reconnecting') {
      pill.classList.add('reconnecting');
      text.textContent = 'Reconnecting…';
    } else {
      pill.classList.add('unavailable');
      text.textContent = 'Tracker offline';
    }
    pauseBtn.textContent = h.paused ? 'Resume' : 'Pause 15m';
  } catch {
    showOfflineBanner(false);
    pill.className = 'status-pill unavailable';
    text.textContent = 'API offline';
  }
}

// ── Overview ──────────────────────────────────────────────────────────────────
async function loadOverview() {
  try {
    const [apps, stats, alerts, hourly, analytics] = await Promise.all([
      apiFetch('/today'),
      apiFetch('/stats'),
      apiFetch('/alerts'),
      apiFetch('/hourly'),
      apiFetch('/analytics?days=7'),
    ]);
    todayUsageCache = apps;

    const goalMins = (stats.goals && stats.goals.daily_screen_time) || 0;
    const usedMins = stats.today.total_seconds / 60;
    const goalPct = goalMins > 0 ? Math.round((usedMins / goalMins) * 100) : 0;

    animateMetric(document.getElementById('m-total'), usedMins, (v) => fmt(v));
    document.getElementById('m-goal').textContent = goalMins > 0 ? `Goal: ${fmt(goalMins)} (${goalPct}%)` : 'No daily goal';
    const goalFill = document.getElementById('m-goal-fill');
    if (goalFill) {
      goalFill.style.width = goalMins > 0 ? Math.min(100, goalPct) + '%' : '0%';
      goalFill.classList.toggle('warn', goalPct >= 80 && goalPct < 100);
      goalFill.classList.toggle('danger', goalPct >= 100);
    }
    animateMetric(document.getElementById('m-focus'), stats.today.focus_minutes || 0, (v) => fmt(v));
    document.getElementById('m-streak').textContent = `Streak: ${stats.week.streak_days || 0} day(s)`;
    animateMetric(document.getElementById('m-exceeded'), stats.today.limits_exceeded || 0, (v) => String(Math.round(v)));
    document.getElementById('m-exceeded-apps').textContent = stats.today.exceeded_apps.join(', ') || 'none';
    animateMetric(document.getElementById('m-alerts'), stats.today.alerts_fired || 0, (v) => String(Math.round(v)));
    document.getElementById('m-appcount').textContent = `${stats.today.apps_used} apps used`;
    document.getElementById('section-date').textContent =
      new Date().toLocaleDateString('en-US', { weekday: 'long', month: 'long', day: 'numeric', year: 'numeric' });
    insightsCache = (analytics.insights && analytics.insights.length) ? analytics.insights : ['Keep tracking to unlock insights.'];
    renderInsightBanner();

    lastTodayAppsCache = apps;
    lastHourlyCache = hourly;
    renderTodayApps(apps);
    renderRing(apps);
    renderAlerts(alerts);
    renderHourly(hourly);
  } catch (e) {
    const offline = window.location.protocol === 'file:';
    document.getElementById('today-app-list').innerHTML = offline
      ? '<div class="empty-state">Start the local server to see live app usage.</div>'
      : `<div class="empty-state">Unable to load data: ${esc(e.message)}</div>`;
    document.getElementById('ring-container').innerHTML = '<div class="empty-state">—</div>';
    document.getElementById('alerts-list').innerHTML = '<div class="empty-state">No connection</div>';
    document.getElementById('overview-insight').textContent = offline
      ? 'Open http://127.0.0.1:5000 after starting the backend.'
      : 'Waiting for local service…';
  }
}

function renderTodayApps(apps) {
  const el = document.getElementById('today-app-list');
  if (!apps.length) {
    el.innerHTML = '<div class="empty-state">No apps tracked yet today. Start tracker.py to begin.</div>';
    return;
  }
  const maxSecs = Math.max(...apps.map(a => a.seconds), 1);
  el.innerHTML = apps.slice(0, 8).map(a => {
    const color = getColor(a.app_name);
    const pct = (a.enabled && a.limit_mins > 0) ? Math.min(100, a.pct) : Math.min(100, Math.round((a.seconds / maxSecs) * 100));
    const barColor = a.over_limit ? 'var(--danger)' : color;
    const limText = (a.enabled && a.limit_mins > 0) ? `lim ${fmt(a.limit_mins)}` : 'no limit';
    return `<div class="app-row clickable" role="button" tabindex="0" data-app="${esc(a.raw_name || a.app_name)}">
      <div class="app-avatar" style="background:${color}22;color:${color}">${esc(abbr(a.app_name))}</div>
      <div class="app-meta">
        <div class="app-name-line">
          <span class="app-name">${esc(a.app_name)}</span>
          <span class="cat-tag">${esc(a.category)}</span>
        </div>
        <div class="app-bar-track"><div class="app-bar-fill" style="width:${pct}%;background:${barColor}"></div></div>
      </div>
      <div class="app-right">
        <div class="app-time">${esc(a.formatted)}</div>
        <div class="app-limit">${esc(limText)}</div>
      </div>
    </div>`;
  }).join('');
}

(function bindTodayAppList() {
  const el = document.getElementById('today-app-list');
  if (!el) return;
  el.addEventListener('click', (evt) => {
    const row = evt.target.closest('.app-row.clickable[data-app]');
    if (row) openAppDetail(row.dataset.app);
  });
  el.addEventListener('keydown', (evt) => {
    if (evt.key !== 'Enter') return;
    const row = evt.target.closest('.app-row.clickable[data-app]');
    if (row) openAppDetail(row.dataset.app);
  });
})();

function renderRing(apps) {
  const el = document.getElementById('ring-container');
  if (!apps.length) { el.innerHTML = '<div class="empty-state">No data yet</div>'; return; }
  const top5 = apps.slice(0, 5);
  const otherMins = apps.slice(5).reduce((s, a) => s + a.minutes, 0);
  const labels = top5.map(a => a.app_name).concat(otherMins > 0 ? ['Other'] : []);
  const values = top5.map(a => a.minutes).concat(otherMins > 0 ? [Math.round(otherMins * 10) / 10] : []);
  const colors = labels.map((l, i) => i < top5.length ? getColor(l) : '#6b7280');
  const total = values.reduce((s, v) => s + v, 0);

  el.innerHTML = `<div class="ring-wrap">
    <div class="ring-canvas-wrap">
      <canvas id="ringChart" width="140" height="140" role="img" aria-label="Screen time by application"></canvas>
      <div class="ring-center"><div class="ring-center-value" id="ring-center-val">${esc(fmt(total))}</div><div class="ring-center-label" id="ring-center-lbl">total</div></div>
    </div>
    <div class="ring-legend" id="ring-legend">${labels.map((l, i) =>
      `<div class="legend-item" data-idx="${i}"><div class="legend-dot" style="background:${colors[i]}"></div><span class="legend-name">${esc(l)}</span><span class="legend-val">${esc(fmt(values[i]))}</span></div>`
    ).join('')}</div>
  </div>`;

  const syncCenterAndLegend = (idx) => {
    const valEl = document.getElementById('ring-center-val');
    const lblEl = document.getElementById('ring-center-lbl');
    if (valEl && lblEl) {
      if (idx >= 0 && idx < labels.length) {
        valEl.textContent = fmt(values[idx]);
        lblEl.textContent = labels[idx].slice(0, 12);
      } else {
        valEl.textContent = fmt(total);
        lblEl.textContent = 'total';
      }
    }
    el.querySelectorAll('.legend-item').forEach((item, i) => {
      item.classList.toggle('is-active', idx === i);
      item.classList.toggle('is-dimmed', idx !== -1 && idx !== i);
    });
  };

  const canvas = document.getElementById('ringChart');
  if (window.LocalCharts && canvas) {
    window.LocalCharts.drawDoughnut(canvas, values, colors, { labels, onHover: syncCenterAndLegend });
    el.querySelectorAll('.legend-item').forEach((item) => {
      const idx = Number(item.dataset.idx);
      item.addEventListener('pointerenter', () => {
        if (canvas.__setHighlight) canvas.__setHighlight(idx);
        syncCenterAndLegend(idx);
      });
      item.addEventListener('pointerleave', () => {
        if (canvas.__setHighlight) canvas.__setHighlight(-1);
        syncCenterAndLegend(-1);
      });
    });
  }
}

function renderAlerts(alerts) {
  const el = document.getElementById('alerts-list');
  document.getElementById('alert-badge').textContent = `${alerts.length} today`;
  if (!alerts.length) { el.innerHTML = '<div class="empty-state">No alerts fired today</div>'; return; }
  el.innerHTML = alerts.slice(0, 8).map(a => {
    const color = a.level === 'exceeded' ? 'var(--danger)' : 'var(--warn)';
    const label = a.title || `${a.app_name} — ${a.level}`;
    return `<div class="alert-item">
      <div class="alert-icon" style="background:var(--bg3);color:${color}">${a.level === 'exceeded' ? '!' : 'i'}</div>
      <div><div class="alert-title">${esc(label)}</div><div class="alert-time">${esc(a.fired_at)}</div></div>
    </div>`;
  }).join('');
}

function renderHourly(rows) {
  const nowHour = new Date().getHours();
  const displayed = rows.filter(r => r.hour <= nowHour);
  document.getElementById('hourly-badge').textContent =
    `Today · through ${fmtHour(nowHour)}`;
  const summary = displayed.filter(r => r.seconds > 0)
    .map(r => `${fmtHour(r.hour)}: ${r.minutes} minutes`).join('; ');
  document.getElementById('hourly-summary').textContent = summary || 'No activity recorded today.';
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
