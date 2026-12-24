// ── Navigation ────────────────────────────────────────────────────────────────
const SECTION_TITLES = {
  overview: 'Overview',
  analytics: 'Analytics & Heatmap',
  focus: 'Focus Mode',
  limits: 'App Time Limits',
  settings: 'Privacy & Settings',
  diagnostics: 'Diagnostics',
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
    if (s && !s.onboarding_done) {
      openModal('onboarding-modal');
    }
    if (s && s.theme) applyTheme(s.theme);
  } catch {}
  await updateHealth();
  await loadOverview();
  connectEvents();
  setInterval(() => {
    updateHealth();
    if (activeSection === 'overview') loadOverview();
  }, 15000);
})();
