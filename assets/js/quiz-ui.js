// The server owns answers, scores, and grants.
const quizState = { appName: '', scopes: [], scopeIndex: 0, extraMins: 15,
  choices: [], attempt: null, answers: [], feedback: [], currentIdx: 0, busy: false };

async function openQuizModal(appName, scope, target) {
  Object.assign(quizState, { appName, attempt: null, currentIdx: 0, scopeIndex: 0 });
  document.getElementById('quiz-modal-title').textContent = 'Increase time today · ' + appName;
  document.getElementById('quiz-subtitle').textContent = 'Loading quiz options…';
  document.getElementById('quiz-modal-body').innerHTML = skeletonRows(3);
  openModal('quiz-modal');
  try {
    const data = await apiFetch('/limits/quiz/options?app_name=' + encodeURIComponent(appName));
    quizState.scopes = data.scopes;
    const index = data.scopes.findIndex(s => s.scope === scope && s.target === target);
    quizState.scopeIndex = Math.max(0, index);
    quizState.choices = data.allowance.choices;
    if (!quizState.choices.includes(quizState.extraMins)) quizState.extraMins = quizState.choices[0];
    renderQuizSetup();
  } catch (e) {
    document.getElementById('quiz-modal-body').textContent = e.message;
  }
}

window.openDesktopQuiz = function(app, scope, target) {
  if (hasUnsavedLimits &&
      !confirm('Discard unsaved timer changes and open the quiz?')) return;
  document.querySelectorAll('.modal-backdrop:not([hidden])').forEach(el => closeModal(el.id));
  openQuizModal(app, scope, target);
};

function renderQuizSetup() {
  const s = quizState;
  document.getElementById('quiz-subtitle').textContent = 'Answer 6 of 10 correctly to earn extra time until midnight.';
  document.getElementById('quiz-modal-body').innerHTML =
    '<p>Choose how much time to add to this timer.</p>' +
    (s.scopes.length > 1 ? '<label>Timer <select class="select" id="quiz-scope-select">' +
      s.scopes.map((x, i) => '<option value="' + i + '" ' + (i === s.scopeIndex ? 'selected' : '') + '>' +
        esc(x.scope === 'app' ? 'App timer' : 'Category: ' + x.target) + '</option>').join('') + '</select></label>' : '') +
    '<div class="quiz-chips">' + s.choices.map(m => '<button class="quiz-chip ' +
      (m === s.extraMins ? 'active' : '') + '" data-quiz-extra="' + m + '">+' + m + ' min</button>').join('') +
    '</div><p>Questions are graded as you answer. You may skip up to two, which count as incorrect.</p>' +
    (!s.choices.length || !s.scopes.length ? '<p>No time is available for this timer right now.</p>' : '') +
    '<button class="btn btn-accent" data-quiz-action="start" ' +
    (s.choices.length && s.scopes.length ? '' : 'disabled') + '>Start 10-question quiz</button>';
}

async function startQuizAttempt() {
  const s = quizState, scope = s.scopes[s.scopeIndex];
  if (!scope || s.busy) return;
  s.busy = true;
  try {
    s.attempt = await apiFetch('/limits/quiz/start', { method: 'POST', body: JSON.stringify({
      app_name: s.appName, scope: scope.scope, target: scope.target, requested_extra_mins: s.extraMins
    }) });
    s.answers = Array(s.attempt.total_questions).fill(null);
    s.feedback = Array(s.attempt.total_questions).fill(null);
    s.currentIdx = 0;
  } catch (e) { toast(e.message, true); return; }
  finally { s.busy = false; }
  renderQuizRunner();
}

function copyQuizSource(url) {
  if (navigator.clipboard) navigator.clipboard.writeText(url).then(() => toast('Source link copied'))
    .catch(() => prompt('Copy source link', url));
  else prompt('Copy source link', url);
}

function renderQuizRunner() {
  const s = quizState, a = s.attempt;
  if (!a) return;
  const i = s.currentIdx, q = a.questions[i], f = s.feedback[i];
  const count = s.answers.filter(x => x !== null).length;
  document.getElementById('quiz-subtitle').textContent = 'Question ' + (i + 1) + ' of 10 · +' + s.extraMins + ' min on pass';
  document.getElementById('quiz-modal-body').innerHTML =
    '<div class="quiz-dots">' + a.questions.map((_, n) => '<button class="quiz-dot ' +
      (s.answers[n] !== null ? 'answered ' : '') + (n === i ? 'current' : '') +
      '" data-quiz-jump="' + n + '">' + (n + 1) + '</button>').join('') + '</div>' +
    '<div class="quiz-question-card"><div class="quiz-question-text">' + esc(q.question) + '</div>' +
    '<div class="quiz-options">' + q.options.map((opt, n) =>
      '<button class="quiz-option ' + (s.answers[i] === n ? 'selected' : '') +
      '" data-quiz-q="' + i + '" data-quiz-opt="' + n + '" ' +
      (s.answers[i] !== null || s.busy ? 'disabled' : '') + '><span class="quiz-opt-key">' +
      'ABCD'[n] + '</span><span>' + esc(opt) + '</span></button>').join('') + '</div>' +
    (f ? '<div class="reached-info-box" role="status"><strong>' +
      (f.skipped ? 'Skipped' : f.is_correct ? 'Correct!' : 'Incorrect.') + '</strong>' +
      (f.correct_index !== undefined ? '<div>Correct answer: ' + esc(q.options[f.correct_index]) + '</div>' : '') +
      '<div>' + esc(f.explanation || '') + '</div>' + (f.date ? '<div>Date: ' + esc(f.date) + '</div>' : '') +
      (f.why ? '<div>' + esc(f.why) + '</div>' : '') +
      (f.source ? '<div>Source: ' + esc(f.source) + ' <button class="btn btn-sm" data-quiz-action="copy">Copy link</button></div>' : '') +
      (f.topic ? '<button class="btn btn-sm" data-quiz-signal="like">Like</button> <button class="btn btn-sm" data-quiz-signal="less">Less like this</button>' : '') +
      '</div>' : '') +
    '<div><button class="btn btn-sm" data-quiz-action="report">Report question</button> ' +
    (s.answers[i] === null && s.answers.filter(x => x === -1).length < 2 ?
      '<button class="btn btn-sm" data-quiz-action="skip">Skip</button>' : '') + '</div></div>' +
    '<div>Answered ' + count + '/10</div><div>' +
    '<button class="btn btn-sm" data-quiz-jump="' + Math.max(0, i - 1) + '" ' + (i ? '' : 'disabled') + '>Previous</button> ' +
    (i < 9 ? '<button class="btn btn-sm" data-quiz-jump="' + (i + 1) + '">Next</button> ' : '') +
    '<button class="btn btn-accent btn-sm" data-quiz-action="submit" ' + (count === 10 ? '' : 'disabled') + '>Finish quiz</button></div>';
}

function jumpQuizQ(i) {
  if (!quizState.attempt || quizState.busy) return;
  quizState.currentIdx = Math.max(0, Math.min(9, i));
  renderQuizRunner();
}

async function quizRequest(action, body) {
  const s = quizState;
  if (!s.attempt || s.busy) return null;
  s.busy = true;
  try {
    return await apiFetch('/limits/quiz/' + s.attempt.attempt_id + '/' + action,
      { method: 'POST', body: JSON.stringify(body || {}) });
  } catch (e) { toast(e.message, true); return null; }
  finally { s.busy = false; }
}

async function selectQuizAnswer(i, n) {
  const s = quizState;
  if (s.answers[i] !== null) return;
  const f = await quizRequest('answer', { index: i, selected: n });
  if (f) { s.answers[i] = n; s.feedback[i] = f; renderQuizRunner(); }
}

async function quizAction(action) {
  const s = quizState, i = s.currentIdx;
  if (action === 'start' || action === 'retry') { await startQuizAttempt(); return; }
  if (action === 'copy') { if (s.feedback[i]) copyQuizSource(s.feedback[i].source); return; }
  if (action === 'skip') {
    const r = await quizRequest('skip', { index: i });
    if (r) { s.answers[i] = -1; s.feedback[i] = { skipped: true }; renderQuizRunner(); }
  }
  if (action === 'report') {
    const reason = prompt('What is wrong with this question? It will be replaced without penalty.');
    if (!reason || !reason.trim()) return;
    const r = await quizRequest('report', { index: i, reason: reason.trim().slice(0, 200) });
    if (r) { s.attempt.questions[i] = r; s.answers[i] = null; s.feedback[i] = null; renderQuizRunner(); }
  }
  if (action === 'submit') {
    const r = await quizRequest('finish');
    if (r) { renderQuizResult(r); if (r.passed) refreshAll(); }
  }
}

function renderQuizResult(r) {
  document.getElementById('quiz-subtitle').textContent = r.passed ?
    'Added ' + r.applied_extra_mins + ' minutes until midnight.' : 'You need 6 correct. You can try again.';
  document.getElementById('quiz-modal-body').innerHTML =
    '<div class="quiz-score-banner">' + r.score + '/10 · ' + (r.passed ? 'Passed' : 'Not yet') + '</div>' +
    '<div class="quiz-review-list">' + r.review.map(q => '<div class="quiz-review-item">' +
      '<strong>' + esc(q.question) + '</strong><div>Correct answer: ' + esc(q.options[q.correct_index]) +
      '</div><div>' + esc(q.explanation || '') + '</div></div>').join('') + '</div>' +
    (r.passed ? '' : '<button class="btn btn-accent" data-quiz-action="retry">Retry with fresh questions</button> ') +
    '<button class="btn" data-action="close-modal" data-modal="quiz-modal">Close</button>';
  quizState.attempt = null;
}

async function quizTopicFeedback(signal) {
  const f = quizState.feedback[quizState.currentIdx];
  if (!f || !f.topic) return;
  try {
    await apiFetch('/quiz/feedback', { method: 'POST', body: JSON.stringify({ topic: f.topic, signal }) });
    delete f.topic;
    renderQuizRunner();
    toast('Interest feedback saved');
  } catch (e) { toast(e.message, true); }
}

async function loadQuizPreferences() {
  try {
    const p = await apiFetch('/quiz/preferences');
    document.getElementById('affairs-consent').checked = p.consent;
    document.getElementById('quiz-cap-enabled').checked = p.allowance.enabled;
    document.getElementById('quiz-cap-minutes').value = p.allowance.cap_minutes;
    document.getElementById('quiz-topics').innerHTML = p.topics.map(t =>
      '<label class="kv-row"><span>' + esc(t.label) + '</span><input type="checkbox" data-topic="' +
      esc(t.id) + '" ' + (t.selected ? 'checked' : '') + '></label>').join('');
    document.getElementById('quiz-preference-status').textContent = p.pack_status;
  } catch (e) { toast(e.message, true); }
}

async function saveQuizPreferences() {
  const topics = Array.from(document.querySelectorAll('#quiz-topics input:checked')).map(x => x.dataset.topic);
  const body = { consent: document.getElementById('affairs-consent').checked, topics,
    cap_enabled: document.getElementById('quiz-cap-enabled').checked,
    cap_minutes: Number(document.getElementById('quiz-cap-minutes').value) };
  try {
    await apiFetch('/quiz/preferences', { method: 'POST', body: JSON.stringify(body) });
    toast('Quiz settings saved');
    loadQuizPreferences();
  } catch (e) { toast(e.message, true); }
}

async function resetQuizInterests(remove) {
  if (!confirm(remove ? 'Delete all local interest data and turn off current affairs?' : 'Reset learned interests?')) return;
  try {
    await apiFetch('/quiz/interests/reset', { method: 'POST', body: JSON.stringify({ delete: remove }) });
    loadQuizPreferences();
  } catch (e) { toast(e.message, true); }
}

document.addEventListener('DOMContentLoaded', () => {
  document.getElementById('save-quiz-settings').addEventListener('click', saveQuizPreferences);
  document.getElementById('reset-interests').addEventListener('click', () => resetQuizInterests(false));
  document.getElementById('delete-interests').addEventListener('click', () => resetQuizInterests(true));
  document.getElementById('quit-desktop').addEventListener('click', async () => {
    if (!confirm('Quit Digital Wellbeing and stop tracking?')) return;
    try { await apiFetch('/desktop/quit', { method: 'POST' }); }
    catch (e) { toast(e.message, true); }
  });
});
