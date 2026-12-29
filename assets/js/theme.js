// ── Theme ─────────────────────────────────────────────────────────────────────
function applyTheme(theme) {
  const next = theme === 'light' ? 'light' : 'dark';
  document.documentElement.setAttribute('data-theme', next);
  const btn = document.getElementById('theme-btn');
  if (btn) btn.textContent = next === 'light' ? '☾ Dark' : '☀ Light';
  try { localStorage.setItem('wellbeing_theme', next); } catch {}
}
async function toggleTheme() {
  const cur = document.documentElement.getAttribute('data-theme') || 'dark';
  const next = cur === 'dark' ? 'light' : 'dark';
  document.documentElement.classList.add('theme-transitioning');
  applyTheme(next);
  setTimeout(() => document.documentElement.classList.remove('theme-transitioning'), 280);
  // Redraw active canvas charts so axis/grid colors match immediately
  if (lastDailyTotalsCache.length && activeSection === 'overview') renderHomeWeeklyChart(lastDailyTotalsCache);
  if (lastHourlyCache.length && activeSection === 'analytics') renderHourly(lastHourlyCache);
  if (lastDailyTotalsCache.length && activeSection === 'analytics' && window.LocalCharts) {
    const dc = document.getElementById('dayChart');
    if (dc) {
      dc.dataset.responsive = '1';
      window.LocalCharts.drawLine(dc, lastDailyTotalsCache.map(d => d.date), lastDailyTotalsCache.map(d => Math.round(d.total_minutes)), next === 'light' ? '#0f9f5f' : '#7ee8a2', next === 'light' ? 'rgba(15,159,95,.14)' : 'rgba(126,232,162,.14)');
    }
  }
  try { await apiFetch('/settings', { method: 'POST', body: JSON.stringify({ theme: next }) }); } catch {}
}
try {
  const savedTheme = localStorage.getItem('wellbeing_theme');
  if (savedTheme) applyTheme(savedTheme);
} catch {}

let insightsCache = [];
let insightIdx = 0;

function showOfflineBanner(isFileProtocol) {
  const el = document.getElementById('offline-banner');
  if (!el) return;
  el.classList.add('show');
  if (isFileProtocol) {
    el.innerHTML = `<span>Opened directly as a local file. Start the service and open <code>http://127.0.0.1:5000</code> for live data.</span>
      <div data-ui-style="display:flex;gap:8px;flex-wrap:wrap">
        <button class="btn btn-sm" type="button" data-action="copy-start-cmd">Copy Command</button>
        <a class="btn btn-accent btn-sm" href="http://127.0.0.1:5000" data-ui-style="text-decoration:none">Open Live App →</a>
      </div>`;
  } else {
    el.innerHTML = `<span>Local API is offline. Run <code>python api.py</code> or <code>python wellbeing_service.py start</code>.</span>
      <div data-ui-style="display:flex;gap:8px">
        <button class="btn btn-sm" type="button" data-action="copy-start-cmd">Copy Command</button>
        <button class="btn btn-accent btn-sm" type="button" data-action="refresh">Retry</button>
      </div>`;
  }
}

function hideOfflineBanner() {
  const el = document.getElementById('offline-banner');
  if (el) el.classList.remove('show');
}

async function copyStartCmd() {
  try { await navigator.clipboard.writeText('python wellbeing_service.py start'); toast('Copied start command'); }
  catch { toast('Run: python wellbeing_service.py start'); }
}

function toggleExportMenu(evt) {
  evt.stopPropagation();
  const dd = document.getElementById('export-dropdown');
  const open = dd.classList.toggle('open');
  dd.querySelector('button').setAttribute('aria-expanded', String(open));
}
function closeExportMenu() {
  const dd = document.getElementById('export-dropdown');
  if (dd) { dd.classList.remove('open'); dd.querySelector('button').setAttribute('aria-expanded', 'false'); }
}
document.addEventListener('click', (evt) => {
  if (!evt.target.closest || !evt.target.closest('#export-dropdown')) closeExportMenu();
});

function jumpToAlerts() {
  const card = document.getElementById('alerts-card');
  if (!card) return;
  card.scrollIntoView({ behavior: prefersReducedMotion() ? 'auto' : 'smooth', block: 'center' });
  card.classList.remove('card-highlight');
  void card.offsetWidth;
  card.classList.add('card-highlight');
}

function renderInsightBanner() {
  const el = document.getElementById('overview-insight');
  if (!el) return;
  if (!insightsCache.length) {
    el.textContent = 'Keep tracking to unlock insights.';
    return;
  }
  const msg = insightsCache[insightIdx % insightsCache.length];
  const counter = insightsCache.length > 1 ? `<span class="card-badge">${(insightIdx % insightsCache.length) + 1}/${insightsCache.length}</span>` : '';
  el.innerHTML = `<span>${esc(msg)}</span>${counter}`;
}

function cycleInsight() {
  if (insightsCache.length <= 1) return;
  insightIdx = (insightIdx + 1) % insightsCache.length;
  renderInsightBanner();
}
