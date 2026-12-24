// ── Navigation ────────────────────────────────────────────────────────────────
const SECTION_TITLES = {
  overview: 'Home',
  analytics: 'Stats',
  focus: 'Focus Timer',
  limits: 'App Timers',
  settings: 'Settings',
  diagnostics: 'App Health',
};
let activeSection = 'overview';

function showSection(name) {
  if (!Object.prototype.hasOwnProperty.call(SECTION_TITLES, name)) return;
  activeSection = name;
  document.querySelectorAll('.section').forEach(s => s.classList.remove('active'));
  document.getElementById('sec-' + name).classList.add('active');
  document.querySelectorAll('[data-sec]').forEach(b => {
    const selected = b.getAttribute('data-sec') === name;
    b.classList.toggle('active', selected);
    if (selected) b.setAttribute('aria-current', 'page');
    else b.removeAttribute('aria-current');
  });
  document.getElementById('section-title').textContent = SECTION_TITLES[name] || name;
  document.getElementById('section-title').focus();
  updateNavIndicator();
  if (window.LocalCharts) window.LocalCharts.hideTooltip();
  refreshAll();
}
window.addEventListener('resize', () => updateNavIndicator());

function refreshAll() {
  updateHealth();
  if (activeSection === 'overview') loadOverview();
  if (activeSection === 'analytics') loadAnalytics();
  if (activeSection === 'focus') loadFocus();
  if (activeSection === 'limits') loadLimits();
  if (activeSection === 'settings') loadSettings();
  if (activeSection === 'diagnostics') loadDiagnostics();
}

function bindStaticEvents() {
  document.addEventListener('click', (evt) => {
    const actionEl = evt.target.closest('[data-action]');
    if (actionEl) {
      const action = actionEl.dataset.action;
      if (action === 'open-cmdk') openCmdk();
      else if (action === 'toggle-theme') toggleTheme();
      else if (action === 'quick-pause') quickPauseToggle();
      else if (action === 'refresh') refreshAll();
      else if (action === 'toggle-export-menu') toggleExportMenu(evt);
      else if (action === 'export') { exportData(actionEl.dataset.export); closeExportMenu(); }
      else if (action === 'jump-alerts') jumpToAlerts();
      else if (action === 'cycle-insight') cycleInsight();
      else if (action === 'apply-analytics-dates') loadAnalytics(true);
      else if (action === 'export-analytics-csv') exportAnalyticsRange('csv');
      else if (action === 'focus-preset') selectFocusPreset(actionEl.dataset.mode, Number(actionEl.dataset.mins));
      else if (action === 'focus-custom') setCustomFocusDuration();
      else if (action === 'focus-start') startTimer();
      else if (action === 'focus-pause') pauseTimer();
      else if (action === 'focus-stop') stopTimer(false);
      else if (action === 'save-breaks') saveBreakSettings();
      else if (action === 'add-schedule') addSchedule();
      else if (action === 'save-limits') saveLimits();
      else if (action === 'add-limit') addNewLimit();
      else if (action === 'load-limits') loadLimits();
      else if (action === 'save-goals') saveGoals();
      else if (action === 'open-setup') openSetup();
      else if (action === 'pause-mins') pauseTracking(Number(actionEl.dataset.mins));
      else if (action === 'pause-tomorrow') pauseTrackingTomorrow();
      else if (action === 'resume-tracking') resumeTracking();
      else if (action === 'save-exclusions') saveExclusions();
      else if (action === 'create-backup') createBackup();
      else if (action === 'check-updates') checkForUpdates();
      else if (action === 'install-update') installUpdate();
      else if (action === 'delete-range') deleteRange();
      else if (action === 'delete-all') deleteAllHistory();
      else if (action === 'load-diagnostics') loadDiagnostics();
      else if (action === 'download-diagnostics') downloadDiagnostics();
      else if (action === 'close-modal') closeModal(actionEl.dataset.modal);
      else if (action === 'onboard-next') nextOnboardingStep();
      else if (action === 'onboard-prev') prevOnboardingStep();
      else if (action === 'onboard-complete') completeOnboarding(actionEl.dataset.skip === 'true');
      else if (action === 'copy-start-cmd') copyStartCmd();
      else if (action === 'home-focus-toggle') toggleHomeFocus();
      else if (action === 'home-focus-end') endHomeFocus();
      else if (action === 'bedtime-save-times') saveHomeBedtime();
      return;
    }

    const secEl = evt.target.closest('[data-sec]');
    if (secEl) {
      if (secEl.id === 'm-goal') evt.stopPropagation();
      showSection(secEl.dataset.sec);
    }
  });

  document.addEventListener('keydown', (evt) => {
    if (evt.key !== 'Enter') return;
    const target = evt.target;
    if (!target || target.tagName === 'BUTTON' || target.tagName === 'A') return;
    if (target.dataset && target.dataset.action === 'jump-alerts') {
      evt.preventDefault();
      jumpToAlerts();
    } else if (target.dataset && target.dataset.sec) {
      evt.preventDefault();
      showSection(target.dataset.sec);
    }
  });

  const bind = (id, ev, fn) => {
    const el = document.getElementById(id);
    if (el) el.addEventListener(ev, fn);
  };
  bind('range-select', 'change', () => loadAnalytics(false));
  bind('category-limit-form', 'submit', (e) => { e.preventDefault(); saveCategoryLimit(); });
  bind('category-rule-form', 'submit', (e) => { e.preventDefault(); saveCategoryRule(); });
  bind('sched-type', 'change', updateScheduleFields);
  bind('limit-search', 'input', renderLimits);
  bind('limit-sort', 'change', renderLimits);
  bind('limit-cat-filter', 'change', renderLimits);
  bind('startup-enabled', 'change', saveStartupPreference);
  bind('limit-quiz-enabled', 'change', saveLimitQuizPreference);
  bind('online-quizzes-enabled', 'change', () => saveQuizPreference('online_quizzes_enabled'));
  bind('gemini-quiz-enabled', 'change', () => saveQuizPreference('gemini_quiz_enabled'));
  bind('home-bedtime-toggle', 'change', (e) => saveHomeBedtime(e.target.checked));
}

// ── Cross-process SSE Alerts ──────────────────────────────────────────────────
function connectEvents() {
  if (!window.EventSource) return;
  const es = new EventSource(`${API}/alerts/stream`);
  es.onmessage = (evt) => {
    try {
      const data = JSON.parse(evt.data);
      if (data.title) toast(data.title, data.level === 'exceeded');
      if (activeSection === 'overview') loadOverview();
      updateHealth();
    } catch {}
  };
}

// ── Init ──────────────────────────────────────────────────────────────────────
(async function init() {
  bindStaticEvents();
  updateNavIndicator();
  updateFocusRingUI('ready');
  if (window.location.protocol === 'file:') {
    await updateHealth();
    await loadOverview();
    return;
  }
  try { await ensureToken(); } catch {}
  try {
    const s = await apiFetch('/settings');
    if (s && s.theme) applyTheme(s.theme);
    if (s && !s.onboarding_done) {
      await openSetup();
    }
  } catch {}
  await updateHealth();
  await loadOverview();
  connectEvents();
  const syncVisibilityPause = () => {
    const hidden = Boolean(document.hidden);
    document.documentElement.classList.toggle('page-hidden', hidden);
    if (hidden) {
      clearInterval(homeFocusTick);
      homeFocusTick = null;
      clearInterval(focusInterval);
      focusInterval = null;
    } else {
      refreshAll();
    }
  };
  document.addEventListener('visibilitychange', syncVisibilityPause);
  document.documentElement.classList.toggle('page-hidden', Boolean(document.hidden));
  setInterval(() => {
    if (document.hidden) return;
    updateHealth();
    if (activeSection === 'overview') loadOverview();
  }, 15000);
})();
