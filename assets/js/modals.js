// ── Modals: App Drill-Down & Onboarding ───────────────────────────────────────
let modalReturnFocus = null;
function openModal(id) {
  const modal = document.getElementById(id);
  if (document.querySelector('.modal-backdrop.show')) return;
  modalReturnFocus = document.activeElement;
  modal.hidden = false;
  modal.classList.add('show');
  const first = modal.querySelector('input:not([disabled]), button:not([disabled]), select:not([disabled])');
  if (first) first.focus();
  const shell = document.querySelector('.app-shell');
  shell.inert = true;
  shell.setAttribute('aria-hidden', 'true');
}
function closeModal(id) {
  const modal = document.getElementById(id);
  if (!modal || !modal.classList.contains('show')) return;
  modal.classList.remove('show');
  modal.hidden = true;
  const shell = document.querySelector('.app-shell');
  shell.inert = false;
  shell.removeAttribute('aria-hidden');
  if (modalReturnFocus && modalReturnFocus.isConnected) modalReturnFocus.focus();
  modalReturnFocus = null;
}
document.addEventListener('keydown', event => {
  const modal = document.querySelector('.modal-backdrop.show');
  if (modal && event.key === 'Tab') {
    const items = [...modal.querySelectorAll('button:not([disabled]), input:not([disabled]), select:not([disabled]), a[href], [tabindex="0"]')]
      .filter(el => el.getClientRects().length);
    if (!items.length) { event.preventDefault(); return; }
    const first = items[0], last = items[items.length - 1];
    if (event.shiftKey && (document.activeElement === first || !modal.contains(document.activeElement))) {
      event.preventDefault(); last.focus();
    } else if (!event.shiftKey && (document.activeElement === last || !modal.contains(document.activeElement))) {
      event.preventDefault(); first.focus();
    }
  }
  if (event.key === ' ' && event.target.matches('[role="button"]')) {
    event.preventDefault(); event.target.click();
  }
}, true);

async function openAppDetail(appName) {
  try {
    const d = await apiFetch('/apps/' + encodeURIComponent(appName) + '/detail?days=14');
    const todayMatch = (todayUsageCache || []).find(a => (a.raw_name || a.app_name) === appName || a.app_name === d.app_name);
    const reached = Boolean(todayMatch && todayMatch.limit_reached);
    document.getElementById('app-modal-title').textContent = d.app_name;
    const peakLabel = d.peak_hour === null ? '—' : fmtHour(d.peak_hour);
    document.getElementById('app-modal-body').innerHTML = `
      <div class="kv-row"><span class="kv-key">Today</span><span class="kv-val">${esc(fmt(d.today_seconds / 60))}</span></div>
      <div class="kv-row"><span class="kv-key">14-day total</span><span class="kv-val">${esc(fmt(d.total_seconds / 60))}</span></div>
      <div class="kv-row"><span class="kv-key">Peak hour</span><span class="kv-val">${esc(peakLabel)}</span></div>
      <div class="kv-row"><span class="kv-key">Category</span>
        <input class="input" id="meta-cat" value="${esc(d.category || '')}" style="width:160px">
      </div>
      <div class="kv-row"><span class="kv-key">Display name</span>
        <input class="input" id="meta-alias" value="${esc(d.app_name || '')}" style="width:160px">
      </div>
      <div class="kv-row"><span class="kv-key">When time is up</span>
        <select class="select" id="meta-mode">
          ${[['notify','Remind me'],['wait','Make me wait'],['block','Block']].map(([v, lbl]) =>
            `<option value="${v}" ${d.enforcement_mode===v?'selected':''}>${lbl}</option>`).join('')}
        </select>
      </div>
      ${reached ? `<div class="reached-info-box"><strong>Timer reached for today.</strong> Pass a 10-question quiz with at least 6 correct to add time today. Timers reset at <strong>midnight (12:00 AM)</strong>. For urgent access, switch back to ${esc(d.app_name)} to open the limit window and wait 60 seconds for a 15-minute emergency exit.</div>` : ''}
      <div class="mini-bar-wrap"><canvas id="app-detail-chart"></canvas></div>
      <div style="margin-top:14px;display:flex;gap:8px;justify-content:flex-end">
        ${reached ? `<button type="button" class="btn btn-sm" data-extend-app="${esc(appName)}">Increase time today</button>` : ''}
        <button type="button" class="btn btn-accent btn-sm" data-save-app="${esc(appName)}">Save Changes</button>
      </div>
    `;
    openModal('app-modal');
    const dc = document.getElementById('app-detail-chart');
    if (dc && window.LocalCharts && d.daily && d.daily.length) {
      dc.dataset.responsive = '1';
      window.LocalCharts.drawBar(
        dc,
        d.daily.map(r => r.date.slice(5)),
        d.daily.map(r => Math.round(r.minutes)),
        getColor(d.app_name)
      );
    }
  } catch (e) { toast(e.message, true); }
}

async function saveAppMetadata(appName) {
  try {
    await apiFetch('/apps/' + encodeURIComponent(appName) + '/metadata', {
      method: 'POST',
      body: JSON.stringify({
        display_name: document.getElementById('meta-alias').value.trim(),
        category: document.getElementById('meta-cat').value.trim(),
        enforcement_mode: document.getElementById('meta-mode').value,
      })
    });
    closeModal('app-modal');
    toast('App settings updated');
    refreshAll();
  } catch (e) { toast(e.message, true); }
}

let onboardingStep = 1;
let onboardingWindDownId = null;
const OB_STEP_LABELS = {
  1: 'Step 1 of 3 · Your privacy',
  2: 'Step 2 of 3 · Daily goals & bedtime',
  3: 'Step 3 of 3 · Optional app timers',
};

function setOnboardingStep(step) {
  onboardingStep = Math.max(1, Math.min(3, step));
  [1, 2, 3].forEach((n) => {
    const panel = document.getElementById(`ob-step-${n}`);
    if (panel) panel.hidden = n !== onboardingStep;
  });
  document.querySelectorAll('[data-ob-dot]').forEach((dot) => {
    const n = Number(dot.dataset.obDot);
    dot.classList.toggle('active', n === onboardingStep);
    dot.classList.toggle('done', n < onboardingStep);
  });
  const label = document.getElementById('ob-step-label');
  if (label) label.textContent = OB_STEP_LABELS[onboardingStep] || '';
  const prevBtn = document.getElementById('ob-prev-btn');
  const nextBtn = document.getElementById('ob-next-btn');
  const finishBtn = document.getElementById('ob-finish-btn');
  if (prevBtn) prevBtn.hidden = onboardingStep === 1;
  if (nextBtn) nextBtn.hidden = onboardingStep === 3;
  if (finishBtn) finishBtn.hidden = onboardingStep !== 3;
  updateOnboardingFinishLabel();
}

function nextOnboardingStep() {
  if (onboardingStep === 2) {
    const goal = document.getElementById('ob-goal');
    const focus = document.getElementById('ob-focus');
    if (goal && !goal.reportValidity()) return;
    if (focus && !focus.reportValidity()) return;
  }
  setOnboardingStep(onboardingStep + 1);
}

function prevOnboardingStep() {
  setOnboardingStep(onboardingStep - 1);
}

function updateOnboardingFinishLabel() {
  const finishBtn = document.getElementById('ob-finish-btn');
  if (!finishBtn) return;
  const checked = document.querySelectorAll('#ob-apps-list input[data-ob-app-check]:checked').length;
  finishBtn.textContent = checked > 0
    ? `Save ${checked} timer${checked === 1 ? '' : 's'} & finish`
    : 'Finish with 0 timers';
}

function renderOnboardingApps(detectedApps, existingLimits) {
  const listEl = document.getElementById('ob-apps-list');
  if (!listEl) return;
  const limitById = new Map();
  (existingLimits || []).forEach((l) => {
    const key = String(l.app_id || l.app_name || '').toLowerCase();
    if (key) limitById.set(key, l);
  });

  if (!detectedApps.length) {
    listEl.innerHTML = '<div class="empty-state" id="ob-apps-empty">No apps have been detected on this PC yet. Leave the tracker running for a bit, then add timers anytime from Home or App Timers.</div>';
    updateOnboardingFinishLabel();
    return;
  }

  listEl.innerHTML = detectedApps.map((app) => {
    const rawName = app.raw_name || app.app_name;
    const key = String(app.app_id || rawName || '').toLowerCase();
    const existing = limitById.get(key);
    const defaultMins = existing && existing.limit_mins > 0 ? existing.limit_mins : 30;
    const existingMode = existing ? (existing.enforcement_mode || 'notify') : 'notify';
    const existingHint = existing && existing.enabled
      ? `Current timer: ${fmt(existing.limit_mins)}`
      : (app.formatted ? `Seen ${app.formatted}` : 'Detected on this PC');
    return `<div class="ob-app-row" data-ob-app-row="${esc(rawName)}">
      <label class="ob-app-check">
        <input type="checkbox" class="toggle-cb" data-ob-app-check="${esc(rawName)}" data-category="${esc(app.category || 'Other')}">
        <span>${esc(app.app_name || rawName)}<span class="ob-app-meta">${esc(existingHint)}</span></span>
      </label>
      <div class="ob-app-controls">
        <input type="number" class="input input-mono" data-ob-mins min="1" max="1440" value="${defaultMins}" disabled aria-label="${esc(app.app_name || rawName)} daily limit minutes" style="width:74px">
        <span style="font-size:12px;color:var(--text3)">min</span>
        <select class="select" data-ob-mode disabled aria-label="${esc(app.app_name || rawName)} mode" style="width:130px">
          <option value="notify" ${existingMode === 'notify' ? 'selected' : ''}>Remind me</option>
          <option value="graceful_close" ${existingMode === 'graceful_close' ? 'selected' : ''}>Make me wait</option>
          <option value="block_day" ${existingMode === 'block_day' ? 'selected' : ''}>Block</option>
        </select>
      </div>
    </div>`;
  }).join('');
  updateOnboardingFinishLabel();
}

(function bindOnboardingControls() {
  const modal = document.getElementById('onboarding-modal');
  if (!modal) return;
  modal.addEventListener('change', (evt) => {
    const themeSel = evt.target.closest('#ob-theme');
    if (themeSel) {
      applyTheme(themeSel.value);
      return;
    }
    const cb = evt.target.closest('input[data-ob-app-check]');
    if (cb) {
      const row = cb.closest('[data-ob-app-row]');
      if (row) {
        const minsEl = row.querySelector('[data-ob-mins]');
        const modeEl = row.querySelector('[data-ob-mode]');
        if (minsEl) minsEl.disabled = !cb.checked;
        if (modeEl) modeEl.disabled = !cb.checked;
      }
      updateOnboardingFinishLabel();
    }
  });
  modal.addEventListener('click', (evt) => {
    const presetBtn = evt.target.closest('button[data-ob-goal]');
    if (presetBtn) {
      const goalInput = document.getElementById('ob-goal');
      if (goalInput) goalInput.value = presetBtn.dataset.obGoal;
    }
  });
})();

async function openSetup() {
  try {
    setOnboardingStep(1);
    const [goals, settings, schedules, today, analytics, limits] = await Promise.all([
      apiFetch('/goals'),
      apiFetch('/settings'),
      apiFetch('/schedules').catch(() => ({ schedules: [] })),
      apiFetch('/today').catch(() => ({ apps: [] })),
      apiFetch('/analytics?days=30').catch(() => ({ apps: [] })),
      apiFetch('/limits').catch(() => ({ limits: [] })),
    ]);
    document.getElementById('ob-goal').value = goals.goals.daily_screen_time ?? 300;
    document.getElementById('ob-focus').value = goals.goals.daily_focus_time ?? 120;
    document.getElementById('ob-theme').value = settings.theme;

    const asList = (val, key) => Array.isArray(val) ? val : ((val && Array.isArray(val[key])) ? val[key] : []);
    const windDown = asList(schedules, 'schedules').find(s => s.schedule_type === 'wind_down') || null;
    onboardingWindDownId = windDown ? windDown.id : null;
    const btCheck = document.getElementById('ob-bedtime');
    const btStart = document.getElementById('ob-bedtime-start');
    const btEnd = document.getElementById('ob-bedtime-end');
    if (btCheck) btCheck.checked = Boolean(windDown && windDown.enabled);
    if (btStart) btStart.value = (windDown && windDown.start_time) || '22:30';
    if (btEnd) btEnd.value = (windDown && windDown.end_time) || '07:00';

    const byId = new Map();
    const collect = (arr) => (arr || []).forEach((item) => {
      const key = String(item.app_id || item.raw_name || item.app_name || '').toLowerCase();
      if (!key || byId.has(key)) return;
      byId.set(key, item);
    });
    collect(asList(today, 'apps'));
    collect(asList(analytics, 'apps'));
    renderOnboardingApps([...byId.values()].slice(0, 12), asList(limits, 'limits'));

    openModal('onboarding-modal');
  } catch (e) { toast(e.message, true); }
}

async function completeOnboarding(skipped) {
  try {
    if (!skipped) {
      const goal = document.getElementById('ob-goal');
      const focus = document.getElementById('ob-focus');
      if (!goal.reportValidity() || !focus.reportValidity()) {
        setOnboardingStep(2);
        return;
      }
      const theme = document.getElementById('ob-theme').value;
      await apiFetch('/goals', {
        method: 'POST',
        body: JSON.stringify({
          daily_screen_time: goal.valueAsNumber,
          daily_focus_time: focus.valueAsNumber,
        })
      });
      await apiFetch('/settings', { method: 'POST', body: JSON.stringify({ theme, onboarding_done: true }) });
      applyTheme(theme);

      const btCheck = document.getElementById('ob-bedtime');
      const btStart = document.getElementById('ob-bedtime-start');
      const btEnd = document.getElementById('ob-bedtime-end');
      if (btCheck && onboardingWindDownId) {
        await apiFetch(`/schedules/${onboardingWindDownId}`, {
          method: 'PATCH',
          body: JSON.stringify({
            enabled: btCheck.checked,
            start_time: (btStart && btStart.value) || '22:30',
            end_time: (btEnd && btEnd.value) || '07:00',
          }),
        });
      }

      const checkedRows = [...document.querySelectorAll('#ob-apps-list input[data-ob-app-check]:checked')];
      for (const cb of checkedRows) {
        const row = cb.closest('[data-ob-app-row]');
        const minsInput = row ? row.querySelector('[data-ob-mins]') : null;
        const modeSelect = row ? row.querySelector('[data-ob-mode]') : null;
        if (minsInput && !minsInput.reportValidity()) return;
        const mins = minsInput ? minsInput.valueAsNumber : 30;
        const mode = modeSelect ? modeSelect.value : 'notify';
        await apiFetch('/limits', {
          method: 'POST',
          body: JSON.stringify({
            app_name: cb.dataset.obAppCheck,
            limit_mins: Math.round(mins),
            enabled: true,
            enforcement_mode: mode,
            category: cb.dataset.category || 'Other',
          }),
        });
      }
    } else {
      await apiFetch('/settings', { method: 'POST', body: JSON.stringify({ onboarding_done: true }) });
    }
    closeModal('onboarding-modal');
    refreshAll();
  } catch (e) { toast(e.message, true); }
}

function downloadDiagnostics() {
  window.location.href = `${API}/diagnostics/download`;
}

function exportAnalyticsRange(format) {
  let query = analyticsQuery;
  if (query.startsWith('days=')) {
    const end = new Date();
    const start = new Date(end.getFullYear(), end.getMonth(), end.getDate());
    start.setDate(start.getDate() - Number(query.slice(5)) + 1);
    const localDate = d => `${d.getFullYear()}-${String(d.getMonth()+1).padStart(2,'0')}-${String(d.getDate()).padStart(2,'0')}`;
    query = `start=${localDate(start)}&end=${localDate(end)}`;
  }
  window.location.href = `${API}/export?format=${encodeURIComponent(format)}&${query}`;
}

// ── Export ────────────────────────────────────────────────────────────────────
function exportData(format) {
  window.location.href = `${API}/export?format=${encodeURIComponent(format)}`;
}

// ── Quiz Gate (Online Current Affairs / Offline BODMAS) ──────────────────────
const quizState = {
  appName: '',
  status: null,
  selectedTopic: 'sports',
  selectedCountry: 'India',
  difficulty: 'medium',
  extraMins: 15,
  attempt: null,
  currentIdx: 0,
  answers: [],
  feedback: [],
  scopes: [],
  scopeIndex: 0,
  busy: false,
};

async function openQuizModal(appName) {
  quizState.appName = appName;
  quizState.attempt = null;
  quizState.answers = [];
  quizState.currentIdx = 0;
  document.getElementById('quiz-modal-title').textContent = `Extend ${appName}`;
  document.getElementById('quiz-subtitle').textContent = 'Loading quiz options…';
  document.getElementById('quiz-modal-body').innerHTML = skeletonRows(3);
  openModal('quiz-modal');
  try {
    const [st, options] = await Promise.all([
      apiFetch('/quiz/status'),
      apiFetch('/limits/quiz/options?app_name=' + encodeURIComponent(appName)),
    ]);
    quizState.status = st;
    quizState.scopes = options.scopes;
    quizState.scopeIndex = 0;
    quizState.extraMins = Math.min(st.default_extra_mins || 15, st.max_extra_mins || 60);
    renderQuizSetup();
  } catch (e) {
    document.getElementById('quiz-modal-body').innerHTML = `<div class="empty-state">${esc(e.message)}</div>`;
  }
}

function renderQuizSetup() {
  const st = quizState.status || {};
  const online = Boolean(st.online_enabled);
  const qCount = 10;
  const passTh = 6;
  const topics = st.topics || [];
  const countries = st.countries || ['India', 'United States', 'United Kingdom', 'Japan'];
  const maxExtra = st.max_extra_mins || 60;
  const extraOpts = [...new Set([10, 15, 30, 60, quizState.extraMins, maxExtra])].filter(m => m > 0 && m <= maxExtra).sort((a, b) => a - b);

  document.getElementById('quiz-subtitle').textContent =
    `Answer ${passTh}/${qCount} MCQs correctly to extend today's limit.`;

  const pillHtml = online
    ? '<span class="quiz-mode-pill">● Online · Current Affairs MCQs</span>'
    : '<span class="quiz-mode-pill offline">● Offline · BODMAS Math MCQs</span>';

  const topicHtml = online ? `
    <div class="quiz-label">Choose Current Affairs Topic</div>
    <div class="quiz-chips">
      ${topics.map(t => `<button type="button" class="quiz-chip ${quizState.selectedTopic === t.id ? 'active' : ''}" data-quiz-topic="${esc(t.id)}">${esc(t.label)}</button>`).join('')}
    </div>
    ${quizState.selectedTopic === 'country' ? `
      <div class="quiz-label">Select or Enter Country</div>
      <div style="display:flex;gap:8px;margin-top:6px;flex-wrap:wrap">
        <select class="select" id="quiz-country-select">
          ${countries.map(c => `<option value="${esc(c)}" ${quizState.selectedCountry === c ? 'selected' : ''}>${esc(c)}</option>`).join('')}
        </select>
        <input class="input" id="quiz-country-input" placeholder="Or type country name" value="${esc(quizState.selectedCountry)}" style="flex:1;min-width:140px">
      </div>` : ''}
  ` : `
    <div class="quiz-label">BODMAS Math Difficulty</div>
    <div class="quiz-chips">
      ${[['easy', 'Easy'], ['medium', 'Medium'], ['hard', 'Hard']].map(([id, lbl]) =>
        `<button type="button" class="quiz-chip ${quizState.difficulty === id ? 'active' : ''}" data-quiz-diff="${id}">${lbl}</button>`
      ).join('')}
    </div>
    <p style="font-size:12px;color:var(--text2);margin-top:8px">Online questions are off. This quiz stays on your device and uses ${qCount} integer BODMAS questions (Brackets, Orders, Division, Multiplication, Addition, Subtraction). Turn them on in Settings if you want current-affairs questions.</p>
  `;

  document.getElementById('quiz-modal-body').innerHTML = `
    <div style="display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap">
      ${pillHtml}
      <button type="button" class="btn btn-sm" data-quiz-action="reload">Reload options</button>
    </div>
    ${quizState.scopes.length > 1 ? `<div class="quiz-label">Timer to extend</div>
      <select class="select" id="quiz-scope-select">
        ${quizState.scopes.map((s, i) => `<option value="${i}" ${i === quizState.scopeIndex ? 'selected' : ''}>${esc(s.scope === 'app' ? 'App timer' : 'Category timer: ' + s.target)}</option>`).join('')}
      </select>` : ''}
    ${topicHtml}
    <div class="quiz-label">Extra Time Requested</div>
    <div class="quiz-chips">
      ${extraOpts.map(m => `<button type="button" class="quiz-chip ${quizState.extraMins === m ? 'active' : ''}" data-quiz-extra="${m}">+${m} min</button>`).join('')}
    </div>
    <div style="margin-top:18px;display:flex;justify-content:flex-end;gap:8px">
      <button type="button" class="btn" data-action="close-modal" data-modal="quiz-modal">Cancel</button>
      <button type="button" class="btn btn-accent" data-quiz-action="start" ${quizState.scopes.length ? '' : 'disabled'}>Start ${qCount}-Question Quiz</button>
    </div>
  `;
}

function setQuizTopic(topic) { quizState.selectedTopic = topic; renderQuizSetup(); }
function setQuizCountry(country) { quizState.selectedCountry = country; renderQuizSetup(); }
function setQuizDifficulty(diff) { quizState.difficulty = diff; renderQuizSetup(); }
function setQuizExtra(mins) { quizState.extraMins = mins; renderQuizSetup(); }

async function startQuizAttempt() {
  const scope = quizState.scopes[quizState.scopeIndex];
  if (!scope) { toast('This timer is no longer reached.', true); return; }
  const body = {
    app_name: quizState.appName,
    scope: scope.scope,
    target: scope.target,
    requested_extra_mins: quizState.extraMins,
    topic: quizState.selectedTopic,
    country: quizState.selectedTopic === 'country' ? quizState.selectedCountry : undefined,
    difficulty: quizState.difficulty,
  };
  document.getElementById('quiz-modal-body').innerHTML = skeletonRows(4);
  try {
    const attempt = await apiFetch('/limits/quiz/start', { method: 'POST', body: JSON.stringify(body) });
    quizState.attempt = attempt;
    quizState.currentIdx = 0;
    quizState.answers = Array(attempt.total_questions).fill(null);
    quizState.feedback = Array(attempt.total_questions).fill(null);
    quizState.busy = false;
    if (attempt.fallback_reason) toast(attempt.fallback_reason);
    renderQuizRunner();
  } catch (e) {
    toast(e.message, true);
    renderQuizSetup();
  }
}

function renderQuizRunner() {
  const a = quizState.attempt;
  if (!a) return;
  const idx = quizState.currentIdx;
  const q = a.questions[idx];
  const feedback = quizState.feedback[idx];
  const answeredCount = quizState.answers.filter(x => x !== null).length;
  const pct = Math.round(((idx + 1) / a.total_questions) * 100);
  const letters = ['A', 'B', 'C', 'D'];

  document.getElementById('quiz-subtitle').textContent =
    `${a.topic_label || a.topic} · Question ${idx + 1} of ${a.total_questions} · +${a.requested_extra_mins}m on pass`;

  document.getElementById('quiz-modal-body').innerHTML = `
    <div class="quiz-progress-track"><div class="quiz-progress-fill" style="width:${pct}%"></div></div>
    <div class="quiz-dots">
      ${a.questions.map((_q, i) => `<button type="button" class="quiz-dot ${quizState.answers[i] !== null ? 'answered' : ''} ${i === idx ? 'current' : ''}" data-quiz-jump="${i}">${i + 1}</button>`).join('')}
    </div>
    <div class="quiz-question-card">
      <div class="quiz-question-text">${esc(q.question)}</div>
      <div class="quiz-options">
        ${q.options.map((opt, oi) => `
          <button type="button" class="quiz-option ${quizState.answers[idx] === oi ? 'selected' : ''}" data-quiz-q="${idx}" data-quiz-opt="${oi}" ${feedback || quizState.busy ? 'disabled' : ''}>
            <span class="quiz-opt-key">${letters[oi]}</span>
            <span>${esc(opt)}</span>
          </button>`).join('')}
      </div>
      ${feedback ? `<div class="reached-info-box" role="status">
        <strong>${feedback.is_correct ? 'Correct!' : 'Incorrect.'}</strong>
        Correct answer: ${esc(q.options[feedback.correct_index])}
        ${feedback.explanation ? `<div>${esc(feedback.explanation)}</div>` : ''}
      </div>` : ''}
    </div>
    <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap">
      <span style="font-size:11px;font-family:var(--mono);color:var(--text3)">Answered ${answeredCount}/${a.total_questions} · Keys 1–4</span>
      <div style="display:flex;gap:8px">
        <button type="button" class="btn btn-sm" data-quiz-jump="${Math.max(0, idx - 1)}" ${idx === 0 ? 'disabled' : ''}>← Prev</button>
        ${idx < a.total_questions - 1
          ? `<button type="button" class="btn btn-accent btn-sm" data-quiz-jump="${idx + 1}">Next →</button>`
          : `<button type="button" class="btn btn-accent btn-sm" data-quiz-action="submit" ${answeredCount < a.total_questions ? 'disabled' : ''}>Submit Answers</button>`}
      </div>
    </div>
  `;
}

function jumpQuizQ(idx) {
  if (!quizState.attempt) return;
  quizState.currentIdx = Math.max(0, Math.min(quizState.attempt.total_questions - 1, idx));
  renderQuizRunner();
}

async function selectQuizAnswer(qIdx, optIdx) {
  if (!quizState.attempt || quizState.busy || quizState.feedback[qIdx]) return;
  quizState.busy = true;
  try {
    const feedback = await apiFetch(`/limits/quiz/${quizState.attempt.attempt_id}/answer`, {
      method: 'POST', body: JSON.stringify({ index: qIdx, selected: optIdx }),
    });
    quizState.answers[qIdx] = optIdx;
    quizState.feedback[qIdx] = feedback;
  } catch (e) { toast(e.message, true); }
  finally { quizState.busy = false; renderQuizRunner(); }
}

async function submitQuizAttempt() {
  const a = quizState.attempt;
  if (!a) return;
  if (quizState.answers.some(x => x === null)) {
    toast('Please answer all 10 questions before submitting', true);
    return;
  }
  try {
    const res = await apiFetch(`/limits/quiz/${a.attempt_id}/finish`, { method: 'POST' });
    renderQuizResult(res);
    if (res.passed) {
      toast(`Passed ${res.score}/${res.total_questions}! +${res.applied_extra_mins}m added.`);
      refreshAll();
    } else {
      toast(`Score ${res.score}/${res.total_questions} — try again`, true);
    }
  } catch (e) {
    toast(e.message, true);
  }
}

function renderQuizResult(res) {
  const letters = ['A', 'B', 'C', 'D'];
  document.getElementById('quiz-subtitle').textContent = res.passed
    ? `Added ${res.applied_extra_mins} minutes for today.`
    : `Need ${res.pass_threshold}/${res.total_questions} to unlock extra time.`;

  document.getElementById('quiz-modal-body').innerHTML = `
    <div class="quiz-score-banner ${res.passed ? '' : 'failed'}">
      <div>
        <div style="font-size:18px;font-weight:700">${res.score} / ${res.total_questions} ${res.passed ? '· Passed!' : '· Not yet'}</div>
        <div style="font-size:12px;color:var(--text2)">${res.passed ? `Added +${res.applied_extra_mins}m to this timer until midnight.` : 'Review the explanations below and try 10 fresh questions.'}</div>
      </div>
    </div>
    <div class="quiz-review-list">
      ${res.review.map(r => `
        <div class="quiz-review-item ${r.is_correct ? '' : 'wrong'}">
          <div style="font-weight:600;margin-bottom:3px">Q${r.index + 1}. ${esc(r.question)}</div>
          <div style="color:${r.is_correct ? 'var(--accent)' : 'var(--danger)'}">
            Your answer: ${letters[r.selected]} (${esc(r.options[r.selected])})
            ${r.is_correct ? '✓' : ` · Correct: ${letters[r.correct_index]} (${esc(r.options[r.correct_index])})`}
          </div>
          ${r.explanation ? `<div style="color:var(--text2);margin-top:2px">${esc(r.explanation)}</div>` : ''}
        </div>`).join('')}
    </div>
    <div style="margin-top:16px;display:flex;justify-content:flex-end;gap:8px">
      ${res.passed
        ? `<button type="button" class="btn btn-accent" data-action="close-modal" data-modal="quiz-modal">Done</button>`
        : `<button type="button" class="btn" data-action="close-modal" data-modal="quiz-modal">Close</button>
           <button type="button" class="btn btn-accent" data-quiz-action="retry">Retry with 10 New Questions</button>`}
    </div>
  `;
  quizState.attempt = null;
}

(function bindModalBodyEvents() {
  const appBody = document.getElementById('app-modal-body');
  if (appBody) {
    appBody.addEventListener('click', (evt) => {
      const extend = evt.target.closest('button[data-extend-app]');
      if (extend) { closeModal('app-modal'); openQuizModal(extend.dataset.extendApp); return; }
      const btn = evt.target.closest('button[data-save-app]');
      if (btn) saveAppMetadata(btn.dataset.saveApp);
    });
  }
  const timerBody = document.getElementById('timer-sheet-body');
  if (timerBody) {
    timerBody.addEventListener('click', (evt) => {
      const extend = evt.target.closest('button[data-extend-limit]');
      if (extend) { closeModal('timer-sheet-modal'); openQuizModal(extend.dataset.extendLimit); return; }
      const preset = evt.target.closest('button[data-timer-preset]');
      if (preset) {
        const minsIn = document.getElementById('timer-sheet-mins');
        if (minsIn) minsIn.value = preset.dataset.timerPreset;
        timerBody.querySelectorAll('button[data-timer-preset]').forEach(b => b.classList.toggle('selected', b === preset));
        return;
      }
      const saveBtn = evt.target.closest('button[data-save-timer-app]');
      if (saveBtn) { saveTimerSheet(saveBtn.dataset.saveTimerApp); return; }
      const delBtn = evt.target.closest('button[data-delete-timer-app]');
      if (delBtn) deleteTimerFromSheet(delBtn.dataset.deleteTimerApp);
    });
  }
  const quizBody = document.getElementById('quiz-modal-body');
  if (quizBody) {
    quizBody.addEventListener('click', (evt) => {
      const btn = evt.target.closest('button');
      if (!btn) return;
      if (btn.dataset.quizTopic) { setQuizTopic(btn.dataset.quizTopic); return; }
      if (btn.dataset.quizDiff) { setQuizDifficulty(btn.dataset.quizDiff); return; }
      if (btn.dataset.quizExtra) { setQuizExtra(Number(btn.dataset.quizExtra)); return; }
      if (btn.dataset.quizJump !== undefined) { jumpQuizQ(Number(btn.dataset.quizJump)); return; }
      if (btn.dataset.quizQ !== undefined) { selectQuizAnswer(Number(btn.dataset.quizQ), Number(btn.dataset.quizOpt)); return; }
      if (btn.dataset.quizAction === 'reload') { openQuizModal(quizState.appName); return; }
      if (btn.dataset.quizAction === 'start' || btn.dataset.quizAction === 'retry') { startQuizAttempt(); return; }
      if (btn.dataset.quizAction === 'submit') submitQuizAttempt();
    });
    quizBody.addEventListener('change', (evt) => {
      if (evt.target && evt.target.id === 'quiz-scope-select') quizState.scopeIndex = Number(evt.target.value);
      if (evt.target && evt.target.id === 'quiz-country-select') setQuizCountry(evt.target.value);
    });
    quizBody.addEventListener('input', (evt) => {
      if (evt.target && evt.target.id === 'quiz-country-input') quizState.selectedCountry = evt.target.value.trim();
    });
  }
})();

// ── Command Palette (Ctrl+K / Cmd+K) ─────────────────────────────────────────
let cmdkIndex = 0;
let cmdkFiltered = [];

function openTimerSheet(appName) {
  const row = (todayUsageCache || []).find(a => (a.raw_name || a.app_name) === appName || a.app_name === appName);
  const titleEl = document.getElementById('timer-sheet-title');
  const bodyEl = document.getElementById('timer-sheet-body');
  if (!titleEl || !bodyEl) return;

  const displayName = (row && row.app_name) || appName;
  const reached = Boolean(row && row.limit_reached);
  if (reached) {
    titleEl.textContent = `${displayName} — Time limit reached`;
    bodyEl.innerHTML = `
      <p style="font-size:13px;color:var(--text2);line-height:1.5">
        You used <strong>${esc((row && row.formatted) || '')}</strong> today and reached this timer.
      </p>
      <div class="reached-info-box">
        <div><strong>Resets at:</strong> Midnight (12:00 AM)</div>
        <div style="margin-top:6px">
          Reached timers reset at midnight. Use Increase time today to take a quiz for extra time.
        </div>
        <div style="margin-top:6px">
          <strong>Need urgent access?</strong> Switch back to ${esc(displayName)} to open the limit window, then wait 60 seconds to use the 15-minute emergency exit.
        </div>
      </div>
      <div style="margin-top:16px;display:flex;justify-content:flex-end">
        <button type="button" class="btn btn-accent btn-sm" data-extend-limit="${esc(appName)}">Increase time today</button>
      </div>
    `;
    openModal('timer-sheet-modal');
    return;
  }

  const curMins = (row && row.enabled && row.limit_mins > 0) ? row.limit_mins : 30;
  const curMode = (row && row.enforcement_mode) || 'notify';
  const hasExisting = Boolean(row && row.enabled && row.limit_mins > 0);
  titleEl.textContent = hasExisting ? `Edit timer for ${displayName}` : `Set timer for ${displayName}`;
  bodyEl.innerHTML = `
    <p style="font-size:12px;color:var(--text2);margin-bottom:12px">
      Used today: <strong>${esc((row && row.formatted) || '0m')}</strong>. Pick how long you want to allow each day.
    </p>
    <div class="controls-bar">
      ${[15, 30, 60, 120].map(m => `<button type="button" class="preset-btn ${curMins === m ? 'selected' : ''}" data-timer-preset="${m}">${m >= 60 ? (m / 60) + 'h' : m + 'm'}</button>`).join('')}
    </div>
    <div class="kv-row">
      <label for="timer-sheet-mins" class="kv-key">Daily timer (minutes)</label>
      <input class="input input-mono" id="timer-sheet-mins" type="number" min="1" max="1440" value="${curMins}" style="width:92px">
    </div>
    <div class="kv-row">
      <label for="timer-sheet-mode" class="kv-key">When time is up</label>
      <select class="select" id="timer-sheet-mode">
        ${[['notify', 'Remind me'], ['wait', 'Make me wait'], ['block', 'Block']].map(([v, lbl]) =>
          `<option value="${v}" ${curMode === v ? 'selected' : ''}>${lbl}</option>`).join('')}
      </select>
    </div>
    <div style="margin-top:16px;display:flex;justify-content:space-between;gap:8px;flex-wrap:wrap">
      ${hasExisting ? `<button type="button" class="btn btn-danger btn-sm" data-delete-timer-app="${esc(appName)}">Remove timer</button>` : '<span></span>'}
      <div style="display:flex;gap:8px">
        <button type="button" class="btn btn-sm" data-action="close-modal" data-modal="timer-sheet-modal">Cancel</button>
        <button type="button" class="btn btn-accent btn-sm" data-save-timer-app="${esc(appName)}">Save timer</button>
      </div>
    </div>
  `;
  openModal('timer-sheet-modal');
}

async function saveTimerSheet(appName) {
  const minsEl = document.getElementById('timer-sheet-mins');
  const modeEl = document.getElementById('timer-sheet-mode');
  if (!minsEl || !minsEl.reportValidity()) return;
  try {
    await apiFetch('/limits', {
      method: 'POST',
      body: JSON.stringify([{
        app_name: appName,
        limit_mins: Number(minsEl.value),
        enabled: true,
        enforcement_mode: modeEl ? modeEl.value : 'notify',
      }]),
    });
    closeModal('timer-sheet-modal');
    toast(`Timer saved for ${appName}`);
    await refreshAll();
  } catch (e) { toast(e.message, true); }
}

async function deleteTimerFromSheet(appName) {
  try {
    await apiFetch('/limits/' + encodeURIComponent(appName), { method: 'DELETE' });
    closeModal('timer-sheet-modal');
    toast(`Timer removed for ${appName}`);
    await refreshAll();
  } catch (e) { toast(e.message, true); }
}

function getCmdkCommands() {
  const cmds = [
    { label: 'Go to Home', cat: 'Navigation', action: () => showSection('overview') },
    { label: 'Go to Stats & Heatmap', cat: 'Navigation', action: () => showSection('analytics') },
    { label: 'Go to Focus Timer', cat: 'Navigation', action: () => showSection('focus') },
    { label: 'Go to App Timers', cat: 'Navigation', action: () => showSection('limits') },
    { label: 'Go to Settings', cat: 'Navigation', action: () => showSection('settings') },
    { label: 'Go to App Health', cat: 'Navigation', action: () => showSection('diagnostics') },
    { label: 'Start 25m Focus Session', cat: 'Focus', action: () => { showSection('focus'); selectFocusPreset('pomodoro', 25); startTimer(); } },
    { label: currentHealth.paused ? 'Resume Tracking' : 'Pause Tracking (15m)', cat: 'Tracking', action: () => quickPauseToggle() },
    { label: 'Toggle Light / Dark Theme', cat: 'Appearance', action: () => toggleTheme() },
    { label: 'Refresh Current View', cat: 'System', action: () => refreshAll() },
    { label: 'Download Redacted Diagnostics Bundle', cat: 'System', action: () => downloadDiagnostics() },
  ];
  (todayUsageCache || []).slice(0, 8).forEach(a => {
    cmds.push({
      label: `Open ${a.app_name} Details`,
      cat: 'App',
      action: () => openAppDetail(a.raw_name || a.app_name),
    });
  });
  return cmds;
}

function renderCmdk() {
  const q = (document.getElementById('cmdk-input').value || '').trim().toLowerCase();
  const listEl = document.getElementById('cmdk-list');
  cmdkFiltered = getCmdkCommands().filter(c => !q || c.label.toLowerCase().includes(q) || c.cat.toLowerCase().includes(q));
  if (cmdkIndex >= cmdkFiltered.length) cmdkIndex = 0;
  if (!cmdkFiltered.length) {
    listEl.innerHTML = '<div class="empty-state" style="padding:18px">No matching commands</div>';
    return;
  }
  listEl.innerHTML = cmdkFiltered.map((c, i) =>
    `<button class="cmdk-item ${i === cmdkIndex ? 'active' : ''}" data-i="${i}"><span>${esc(c.label)}</span><span class="cmdk-item-cat">${esc(c.cat)}</span></button>`
  ).join('');
  listEl.querySelectorAll('.cmdk-item').forEach(btn => {
    btn.addEventListener('click', () => runCmdk(Number(btn.dataset.i)));
  });
}

function openCmdk() {
  if (document.querySelector('.modal-backdrop.show')) return;
  cmdkIndex = 0;
  document.getElementById('cmdk-input').value = '';
  openModal('cmdk-modal');
  renderCmdk();
  setTimeout(() => document.getElementById('cmdk-input').focus(), 40);
}

function runCmdk(idx) {
  const cmd = cmdkFiltered[idx];
  if (!cmd) return;
  closeModal('cmdk-modal');
  cmd.action();
}

document.getElementById('cmdk-input').addEventListener('input', () => { cmdkIndex = 0; renderCmdk(); });
document.addEventListener('keydown', (evt) => {
  if ((evt.ctrlKey || evt.metaKey) && evt.key.toLowerCase() === 'k') {
    evt.preventDefault();
    const modal = document.getElementById('cmdk-modal');
    if (modal.classList.contains('show')) closeModal('cmdk-modal');
    else openCmdk();
    return;
  }
  if (evt.key === 'Escape') {
    ['cmdk-modal', 'app-modal', 'onboarding-modal', 'quiz-modal', 'timer-sheet-modal'].forEach(id => closeModal(id));
    closeExportMenu();
    return;
  }
  const quizOpen = document.getElementById('quiz-modal').classList.contains('show');
  if (quizOpen && quizState.attempt && !/INPUT|TEXTAREA|SELECT/.test((document.activeElement || {}).tagName || '')) {
    const keyMap = { '1': 0, '2': 1, '3': 2, '4': 3, a: 0, b: 1, c: 2, d: 3 };
    const low = evt.key.toLowerCase();
    if (Object.prototype.hasOwnProperty.call(keyMap, low)) {
      evt.preventDefault();
      selectQuizAnswer(quizState.currentIdx, keyMap[low]);
      return;
    }
    if (evt.key === 'ArrowRight' && quizState.currentIdx < quizState.attempt.total_questions - 1) {
      evt.preventDefault();
      jumpQuizQ(quizState.currentIdx + 1);
      return;
    }
    if (evt.key === 'ArrowLeft' && quizState.currentIdx > 0) {
      evt.preventDefault();
      jumpQuizQ(quizState.currentIdx - 1);
      return;
    }
  }
  if (evt.key === '/' && activeSection === 'limits' && !/INPUT|TEXTAREA|SELECT/.test((document.activeElement || {}).tagName || '')) {
    evt.preventDefault();
    const s = document.getElementById('limit-search');
    if (s) s.focus();
    return;
  }
  const cmdkOpen = document.getElementById('cmdk-modal').classList.contains('show');
  if (cmdkOpen && cmdkFiltered.length) {
    if (evt.key === 'ArrowDown') { evt.preventDefault(); cmdkIndex = (cmdkIndex + 1) % cmdkFiltered.length; renderCmdk(); }
    if (evt.key === 'ArrowUp') { evt.preventDefault(); cmdkIndex = (cmdkIndex - 1 + cmdkFiltered.length) % cmdkFiltered.length; renderCmdk(); }
    if (evt.key === 'Enter') { evt.preventDefault(); runCmdk(cmdkIndex); }
  }
});

// Close modals on backdrop click
['app-modal', 'onboarding-modal', 'cmdk-modal', 'quiz-modal', 'timer-sheet-modal'].forEach(id => {
  const backdrop = document.getElementById(id);
  if (backdrop) {
    backdrop.addEventListener('click', (evt) => {
      if (evt.target === backdrop) closeModal(id);
    });
  }
});
