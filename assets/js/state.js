const API = '/api';
const PALETTE = ['#5bc4f5','#7ee8a2','#f08abf','#b09ef8','#f5a623','#f06060','#38bdf8','#34d399','#fb923c','#a78bfa'];
const appColors = {};
let colorIdx = 0;
let sessionToken = null;
let limitApps = [];
let todayUsageCache = [];
let hasUnsavedLimits = false;
let currentHealth = { tracking: 'unavailable', paused: false };
let ringChart = null, hourlyChart = null, dayChart = null;
let lastHourlyCache = [], lastTodayAppsCache = [], lastDailyTotalsCache = [];

function esc(value) {
  return String(value ?? '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;');
}

function getColor(name) {
  const key = String(name || 'unknown').toLowerCase();
  if (!appColors[key]) appColors[key] = PALETTE[colorIdx++ % PALETTE.length];
  return appColors[key];
}

function fmt(mins) {
  const m = Number(mins) || 0;
  if (m < 1) return '0m';
  if (m < 60) return Math.round(m) + 'm';
  return Math.floor(m / 60) + 'h ' + String(Math.round(m % 60)).padStart(2, '0') + 'm';
}

function abbr(name) { return String(name || '?').slice(0, 2).toUpperCase(); }
function fmtHour(h) { return h === 0 ? '12am' : h === 12 ? '12pm' : h < 12 ? h + 'am' : (h - 12) + 'pm'; }

const prefersReducedMotion = () =>
  Boolean(window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches);

function toast(msg, isError = false) {
  const el = document.getElementById('toast');
  el.textContent = msg;
  el.classList.toggle('error', isError);
  // Restart auto-dismiss progress bar animation cleanly
  el.classList.remove('show');
  void el.offsetWidth;
  el.classList.add('show');
  clearTimeout(window._toastTimer);
  window._toastTimer = setTimeout(() => el.classList.remove('show'), 2800);
}
document.getElementById('toast').addEventListener('click', (e) => {
  e.currentTarget.classList.remove('show');
  clearTimeout(window._toastTimer);
});

function skeletonRows(count = 3) {
  return Array.from({ length: count }, () =>
    '<div class="skeleton-row"><div class="skeleton skeleton-avatar"></div><div class="skeleton-col"><div class="skeleton skeleton-line"></div><div class="skeleton skeleton-line full"></div></div></div>'
  ).join('');
}

function animateMetric(el, targetNum, formatter) {
  if (!el) return;
  const prev = Number(el.dataset.numVal);
  const startVal = Number.isFinite(prev) ? prev : 0;
  el.dataset.numVal = String(targetNum);
  if (prefersReducedMotion() || startVal === targetNum) {
    el.textContent = formatter(targetNum);
    return;
  }
  const start = performance.now();
  const dur = 440;
  if (el.__animId) cancelAnimationFrame(el.__animId);
  const step = (now) => {
    const t = Math.min(1, (now - start) / dur);
    const eased = 1 - Math.pow(1 - t, 3);
    el.textContent = formatter(startVal + (targetNum - startVal) * eased);
    if (t < 1) el.__animId = requestAnimationFrame(step);
    else el.__animId = 0;
  };
  el.__animId = requestAnimationFrame(step);
}

function updateNavIndicator() {
  const nav = document.getElementById('sidebar-nav');
  const ind = document.getElementById('nav-indicator');
  if (!nav || !ind) return;
  const activeBtn = nav.querySelector('.nav-item.active');
  if (!activeBtn) { ind.style.opacity = '0'; return; }
  ind.style.opacity = '1';
  ind.style.height = activeBtn.offsetHeight + 'px';
  ind.style.transform = `translateY(${activeBtn.offsetTop}px)`;
}

// Subtle cursor-tracking spotlight sheen on cards
if (window.matchMedia && window.matchMedia('(pointer: fine)').matches) {
  document.addEventListener('pointermove', (evt) => {
    if (prefersReducedMotion()) return;
    const card = evt.target && evt.target.closest ? evt.target.closest('.metric-card, .card') : null;
    if (!card) return;
    const rect = card.getBoundingClientRect();
    card.style.setProperty('--mx', (evt.clientX - rect.left) + 'px');
    card.style.setProperty('--my', (evt.clientY - rect.top) + 'px');
  }, { passive: true });
}

async function ensureToken() {
  if (sessionToken) return sessionToken;
  const res = await fetch(API + '/session', { credentials: 'same-origin' });
  if (!res.ok) throw new Error('Session bootstrap failed');
  const data = await res.json();
  sessionToken = data.token;
  return sessionToken;
}

async function apiFetch(path, options = {}) {
  const method = (options.method || 'GET').toUpperCase();
  const headers = Object.assign({}, options.headers || {});
  if (method !== 'GET' && method !== 'HEAD') {
    const tok = await ensureToken();
    headers['X-Wellbeing-Token'] = tok;
    if (options.body && !headers['Content-Type']) {
      headers['Content-Type'] = 'application/json';
    }
  }
  const res = await fetch(API + path, Object.assign({}, options, { headers, credentials: 'same-origin' }));
  let data = null;
  const contentType = res.headers.get('content-type') || '';
  if (contentType.includes('application/json')) {
    data = await res.json();
  }
  if (!res.ok) {
    const err = new Error((data && data.error) || `HTTP ${res.status}`);
    err.status = res.status;
    err.data = data;
    throw err;
  }
  if (data && data.policy_notice) {
    const notice = document.getElementById('limit-policy-notice');
    if (notice) { notice.textContent = data.policy_notice; notice.hidden = false; }
  }
  return data;
}
