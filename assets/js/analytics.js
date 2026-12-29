// ── Analytics & Real Heatmap ──────────────────────────────────────────────────
let analyticsCustomRange = false;
let analyticsQuery = 'days=7';
let analyticsRequest = 0;
async function loadAnalytics(useCustomDates = undefined) {
  const days = Number(document.getElementById('range-select').value) || 7;
  const startIn = document.getElementById('analytics-start').value;
  const endIn = document.getElementById('analytics-end').value;
  if (useCustomDates === true && (!startIn || !endIn || startIn > endIn)) {
    toast('Choose a valid start and end date', true); return;
  }
  if (useCustomDates !== undefined) {
    analyticsCustomRange = useCustomDates;
    analyticsQuery = useCustomDates ? `start=${encodeURIComponent(startIn)}&end=${encodeURIComponent(endIn)}` : `days=${days}`;
  } else if (!analyticsCustomRange) analyticsQuery = `days=${days}`;
  const query = analyticsQuery;
  const requestId = ++analyticsRequest;
  const params = new URLSearchParams(query);
  const rangeLabel = analyticsCustomRange ? `${params.get('start')} → ${params.get('end')}` : `${days} days`;
  document.getElementById('trend-badge').textContent = rangeLabel;
  document.getElementById('apps-range-badge').textContent = rangeLabel;
  const catElPre = document.getElementById('cat-list');
  const appElPre = document.getElementById('week-app-list');
  if (catElPre && !catElPre.children.length) catElPre.innerHTML = skeletonRows(3);
  if (appElPre && !appElPre.children.length) appElPre.innerHTML = skeletonRows(4);
  try {
    const [data, hourly] = await Promise.all([
      apiFetch(`/analytics?${query}`),
      apiFetch('/hourly'),
    ]);
    if (requestId !== analyticsRequest) return;
    lastHourlyCache = hourly;
    renderHourly(hourly);
    const heatEnd = data.end;
    const heatStart = new Date(Math.max(Date.parse(data.start), Date.parse(heatEnd) - 13 * 86400000)).toISOString().slice(0, 10);
    const grid = await apiFetch(`/heatmap?start=${heatStart}&end=${heatEnd}`);
    if (requestId !== analyticsRequest) return;
    document.getElementById('heatmap-range-badge').textContent = `${heatStart} → ${heatEnd}`;
    animateMetric(document.getElementById('w-total'), data.total_seconds / 60, (v) => fmt(v));
    const cmp = data.comparison;
    document.getElementById('w-compare').textContent = (cmp && cmp.delta_pct !== null)
      ? `Total (${cmp.delta_pct > 0 ? '+' : ''}${cmp.delta_pct}% vs preceding period)`
      : 'Total screen time';
    animateMetric(document.getElementById('w-avg'), data.avg_daily_seconds / 60, (v) => fmt(v));
    animateMetric(document.getElementById('w-streak'), data.streak_days || 0, (v) => `${Math.round(v)} day(s)`);

    lastDailyTotalsCache = data.daily_totals || [];
    const canvas = document.getElementById('dayChart');
    if (canvas && window.LocalCharts) {
      canvas.dataset.responsive = '1';
      const drawFn = () => {
        const isLight = document.documentElement.getAttribute('data-theme') === 'light';
        window.LocalCharts.drawLine(
          canvas,
          lastDailyTotalsCache.map(d => d.date),
          lastDailyTotalsCache.map(d => Math.round(d.total_minutes)),
          isLight ? '#0f9f5f' : '#7ee8a2',
          isLight ? 'rgba(15,159,95,.14)' : 'rgba(126,232,162,.14)'
        );
      };
      drawFn();
      window.LocalCharts.observeResize(canvas, drawFn);
    }

    // Categories
    const catEl = document.getElementById('cat-list');
    if (!data.categories.length) {
      catEl.innerHTML = '<div class="empty-state">No category data yet</div>';
    } else {
      const maxC = Math.max(...data.categories.map(c => c.seconds), 1);
      catEl.innerHTML = data.categories.map(c => {
        const col = getColor(c.category);
        return `<div class="app-row">
          <div class="app-meta">
            <div class="app-name-line"><span class="app-name">${esc(c.category)}</span></div>
            <div class="app-bar-track"><div class="app-bar-fill" data-ui-style="width:${Math.round(c.seconds/maxC*100)}%;background:${col}"></div></div>
          </div>
          <div class="app-right"><div class="app-time">${esc(c.formatted)}</div></div>
        </div>`;
      }).join('');
    }

    // App totals
    const appEl = document.getElementById('week-app-list');
    if (!data.apps.length) {
      appEl.innerHTML = '<div class="empty-state">No data in this range</div>';
    } else {
      const maxA = Math.max(...data.apps.map(a => a.seconds), 1);
      appEl.innerHTML = data.apps.slice(0, 10).map(a => {
        const col = getColor(a.app_name);
        return `<div class="app-row">
          <div class="app-meta">
            <div class="app-name-line"><span class="app-name">${esc(a.app_name)}</span><span class="cat-tag">${esc(a.category)}</span></div>
            <div class="app-bar-track"><div class="app-bar-fill" data-ui-style="width:${Math.round(a.seconds/maxA*100)}%;background:${col}"></div></div>
          </div>
          <div class="app-right"><div class="app-time">${esc(a.formatted)}</div></div>
        </div>`;
      }).join('');
    }

    document.getElementById('insights-list').innerHTML = data.insights
      .map(msg => `<div class="kv-row"><span>${esc(msg)}</span></div>`).join('');

    renderHeatmap(grid);
    loadCategorySettings();
  } catch (e) {
    toast('Failed to load analytics: ' + e.message, true);
  }
}

async function loadCategorySettings() {
  try {
    const [limits, rules] = await Promise.all([apiFetch('/category-limits'), apiFetch('/category-rules')]);
    const limitsEl = document.getElementById('category-limits-list');
    limitsEl.innerHTML = limits.length ? limits.map(l => `<div class="kv-row">
      <span>${esc(l.category)} · ${esc(({notify:'Remind me',wait:'Make me wait',block:'Block'})[l.level] || 'Remind me')} · ${l.used_minutes} / ${l.limit_mins} min today ${l.over_limit ? '· Reached (resets at midnight)' : ''}</span>
      <span><button class="btn btn-sm" data-toggle="${esc(l.category)}">${l.enabled ? 'On' : 'Off'}</button>
      <button class="btn btn-danger btn-sm" data-remove="${esc(l.category)}">Remove</button></span></div>`).join('')
      : '<div class="empty-state">No category budgets</div>';
    limitsEl.querySelectorAll('[data-toggle]').forEach(b => b.onclick = () => {
      const l = limits.find(x => x.category === b.dataset.toggle);
      changeCategoryLimit(l.category, l.limit_mins, !l.enabled, l.level);
    });
    limitsEl.querySelectorAll('[data-remove]').forEach(b => b.onclick = () =>
      removeCategoryItem(`/category-limits/${encodeURIComponent(b.dataset.remove)}`));
    const rulesEl = document.getElementById('category-rules-list');
    rulesEl.innerHTML = rules.length ? rules.map(r => `<div class="kv-row"><span>Contains ${esc(r.pattern)} → ${esc(r.category)}</span>
      <button class="btn btn-danger btn-sm" data-rule="${r.id}">Remove</button></div>`).join('')
      : '<div class="empty-state">No custom category rules</div>';
    rulesEl.querySelectorAll('[data-rule]').forEach(b => b.onclick = () => removeCategoryItem(`/category-rules/${b.dataset.rule}`));
  } catch (e) { toast('Could not load category settings: ' + e.message, true); }
}
async function changeCategoryLimit(category, limit_mins, enabled, level) {
  try {
    await apiFetch('/category-limits', { method: 'POST', body: JSON.stringify({ category, limit_mins, enabled, level }) });
    toast('Category budget saved'); loadCategorySettings();
  } catch (e) { toast(e.message, true); }
}
function saveCategoryLimit() {
  const category = document.getElementById('category-limit-name').value.trim();
  const mins = document.getElementById('category-limit-mins');
  if (!category || !mins.reportValidity()) return;
  changeCategoryLimit(category, mins.valueAsNumber, true, document.getElementById('category-limit-level').value);
}
async function saveCategoryRule() {
  const pattern = document.getElementById('category-rule-pattern').value.trim();
  const category = document.getElementById('category-rule-name').value.trim();
  if (!pattern || !category) return;
  try {
    await apiFetch('/category-rules', { method: 'POST', body: JSON.stringify({ pattern, category }) });
    toast('Category rule saved'); loadAnalytics();
  } catch (e) { toast(e.message, true); }
}
async function removeCategoryItem(path) {
  try { await apiFetch(path, { method: 'DELETE' }); toast('Removed'); loadAnalytics(); }
  catch (e) { toast(e.message, true); }
}

function renderHeatmap(grid) {
  const container = document.getElementById('heatmap-grid');
  if (!grid.length) { container.innerHTML = '<div class="empty-state">No hourly data recorded yet</div>'; return; }
  const maxMins = Math.max(...grid.map(c => c.minutes), 1);
  const days = [...new Set(grid.map(c => c.date))].sort();
  const hours = [...Array(24).keys()];
  const map = new Map(grid.map(c => [`${c.date}|${c.hour}`, c.minutes]));
  const colorFor = m => {
    if (m <= 0) return 'var(--bg3)';
    const r = m / maxMins;
    if (r < 0.25) return '#0C447C';
    if (r < 0.5) return '#185FA5';
    if (r < 0.75) return '#378ADD';
    return '#5bc4f5';
  };
  let html = `<table class="heatmap-table" id="hm-table"><thead><tr><th></th>${days.map(d => `<th class="hm-day-head">${esc(d.slice(5))}</th>`).join('')}</tr></thead><tbody>`;
  hours.forEach(h => {
    html += `<tr><td class="hm-hour-label">${esc(fmtHour(h))}</td>`;
    days.forEach(d => {
      const m = map.get(`${d}|${h}`) || 0;
      const lvl = m <= 0 ? 'Idle' : (m / maxMins) < 0.25 ? 'Low' : (m / maxMins) < 0.5 ? 'Moderate' : (m / maxMins) < 0.75 ? 'High' : 'Peak';
      html += `<td data-ui-style="padding:2px"><button type="button" class="hm-cell" tabindex="-1" data-date="${esc(d)}" data-hour="${h}" data-mins="${m}" data-lvl="${lvl}" data-ui-style="background:${colorFor(m)}" aria-label="${esc(d)} ${esc(fmtHour(h))}: ${m}m"></button></td>`;
    });
    html += '</tr>';
  });
  html += '</tbody></table>';
  container.innerHTML = html;

  const tbl = document.getElementById('hm-table');
  const tip = document.getElementById('hm-tooltip');
  if (tbl && tip) {
    let pinned = null;
    const applyHighlight = (d, h) => {
      tbl.classList.add('has-hover');
      tbl.querySelectorAll('.hm-cell').forEach(c => {
        c.classList.toggle('hl', c.dataset.date === d || Number(c.dataset.hour) === h);
      });
    };
    const clearHighlight = () => {
      if (pinned) {
        applyHighlight(pinned.d, pinned.h);
        return;
      }
      tbl.classList.remove('has-hover');
      tbl.querySelectorAll('.hm-cell.hl').forEach(c => c.classList.remove('hl'));
    };
    const cells = [...tbl.querySelectorAll('.hm-cell')];
    if (cells.length) cells[0].tabIndex = 0;
    cells.forEach((cell, index) => {
      cell.addEventListener('focus', () => {
        cells.forEach(c => c.tabIndex = -1);
        cell.tabIndex = 0;
        applyHighlight(cell.dataset.date, Number(cell.dataset.hour));
      });
      cell.addEventListener('blur', clearHighlight);
      cell.addEventListener('keydown', e => {
        const offsets = { ArrowLeft: -1, ArrowRight: 1, ArrowUp: -days.length, ArrowDown: days.length };
        if (!(e.key in offsets)) return;
        e.preventDefault();
        const next = index + offsets[e.key];
        if (next >= 0 && next < cells.length &&
            (Math.abs(offsets[e.key]) !== 1 || days.length === 1 || Math.floor(next / days.length) === Math.floor(index / days.length))) cells[next].focus();
      });
      cell.addEventListener('pointermove', (evt) => {
        const d = cell.dataset.date;
        const h = Number(cell.dataset.hour);
        const m = Number(cell.dataset.mins);
        const lvl = cell.dataset.lvl;
        applyHighlight(d, h);
        const pinTag = pinned && pinned.d === d && pinned.h === h ? ' · pinned' : '';
        tip.innerHTML = `<div class="tt-accent">${esc(d)} · ${esc(fmtHour(h))}${pinTag}</div><div>${m}m active · ${esc(lvl)}</div>`;
        tip.style.left = Math.max(76, Math.min(window.innerWidth - 76, evt.clientX)) + 'px';
        tip.style.top = Math.max(52, evt.clientY) + 'px';
        tip.classList.add('show');
      });
      cell.addEventListener('click', () => {
        const d = cell.dataset.date;
        const h = Number(cell.dataset.hour);
        if (pinned && pinned.d === d && pinned.h === h) {
          pinned = null;
          clearHighlight();
          toast('Heatmap pin cleared');
        } else {
          pinned = { d, h };
          applyHighlight(d, h);
          toast(`Pinned ${d} · ${fmtHour(h)}`);
        }
      });
    });
    tbl.addEventListener('pointerleave', () => {
      tip.classList.remove('show');
      clearHighlight();
    });
  }
}
