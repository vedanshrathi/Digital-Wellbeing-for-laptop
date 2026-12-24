/* Offline-first interactive Canvas chart engine for Digital Wellbeing.
 * Zero external CDN dependencies — eased rAF tweens, pointer hit-testing,
 * crosshair tooltips, doughnut ↔ legend hover sync, and ResizeObserver reflow.
 */
(function (global) {
  const reducedMotion = () =>
    Boolean(global.matchMedia && global.matchMedia('(prefers-reduced-motion: reduce)').matches);

  const easeOutCubic = (t) => 1 - Math.pow(1 - Math.min(1, Math.max(0, t)), 3);

  let sharedTooltip = null;
  function getTooltip() {
    if (sharedTooltip && sharedTooltip.isConnected) return sharedTooltip;
    const el = document.createElement('div');
    el.className = 'chart-tooltip';
    el.setAttribute('role', 'tooltip');
    document.body.appendChild(el);
    sharedTooltip = el;
    return el;
  }

  function showTooltip(clientX, clientY, html) {
    const el = getTooltip();
    el.innerHTML = html;
    const margin = 12;
    const clampedX = Math.max(76, Math.min(global.innerWidth - 76, clientX));
    const clampedY = Math.max(52, Math.min(global.innerHeight - margin, clientY));
    el.style.left = clampedX + 'px';
    el.style.top = clampedY + 'px';
    el.classList.add('show');
  }

  function hideTooltip() {
    if (sharedTooltip) sharedTooltip.classList.remove('show');
  }

  function escapeText(v) {
    return String(v ?? '')
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;');
  }

  function fmtMins(m) {
    const val = Math.max(0, Number(m) || 0);
    if (val < 1) return '0m';
    if (val < 60) return Math.round(val) + 'm';
    return Math.floor(val / 60) + 'h ' + String(Math.round(val % 60)).padStart(2, '0') + 'm';
  }

  function getColors() {
    const light = document.documentElement.getAttribute('data-theme') === 'light';
    return {
      text: light ? '#4b5563' : '#9c9b93',
      activeText: light ? '#111827' : '#f0efe8',
      grid: light ? 'rgba(15,23,42,0.08)' : 'rgba(255,255,255,0.07)',
      bg: light ? '#ffffff' : '#141417',
      crosshair: light ? 'rgba(2,132,199,0.5)' : 'rgba(91,196,245,0.55)',
    };
  }

  function prepCanvas(canvas) {
    const dpr = Math.max(1, global.devicePixelRatio || 1);
    const parent = canvas.parentElement;
    const width = canvas.hasAttribute('width') && !canvas.dataset.responsive
      ? Number(canvas.getAttribute('width'))
      : Math.max(200, (parent && parent.clientWidth) || 360);
    const height = canvas.hasAttribute('height') && !canvas.dataset.responsive
      ? Number(canvas.getAttribute('height'))
      : Math.max(120, (parent && parent.clientHeight) || 200);
    canvas.width = Math.round(width * dpr);
    canvas.height = Math.round(height * dpr);
    canvas.style.width = width + 'px';
    canvas.style.height = height + 'px';
    const ctx = canvas.getContext('2d');
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, width, height);
    return { ctx, width, height };
  }

  function runTween(canvas, durationMs, drawFrame) {
    if (canvas.__animId) {
      global.cancelAnimationFrame(canvas.__animId);
      canvas.__animId = 0;
    }
    if (reducedMotion() || document.hidden || durationMs <= 0) {
      drawFrame(1);
      return;
    }
    const start = performance.now();
    const step = (now) => {
      if (document.hidden) {
        canvas.__animId = 0;
        drawFrame(1);
        return;
      }
      const raw = (now - start) / durationMs;
      const t = Math.min(1, Math.max(0, raw));
      drawFrame(t);
      if (t < 1) {
        canvas.__animId = global.requestAnimationFrame(step);
      } else {
        canvas.__animId = 0;
      }
    };
    canvas.__animId = global.requestAnimationFrame(step);
  }

  // ── Animated Interactive Bar Chart ──────────────────────────────────────────
  function drawBar(canvas, labels, values, barColor) {
    if (!canvas) return;
    let hoverIdx = -1;
    let barRects = [];

    const render = (rawT) => {
      const { ctx, width, height } = prepCanvas(canvas);
      const palette = getColors();
      const padL = 34, padR = 10, padT = 12, padB = 26;
      const plotW = Math.max(10, width - padL - padR);
      const plotH = Math.max(10, height - padT - padB);
      const maxVal = Math.max(1, ...values);

      ctx.font = '10px ui-monospace, monospace';
      ctx.strokeStyle = palette.grid;
      ctx.fillStyle = palette.text;
      ctx.lineWidth = 1;

      for (let i = 0; i <= 3; i++) {
        const y = padT + (plotH * i) / 3;
        const val = Math.round(maxVal * (1 - i / 3));
        ctx.beginPath();
        ctx.moveTo(padL, y);
        ctx.lineTo(width - padR, y);
        ctx.stroke();
        ctx.textAlign = 'right';
        ctx.fillText(String(val), padL - 5, y + 3);
      }

      const n = Math.max(1, values.length);
      const slot = plotW / n;
      const barW = Math.max(4, Math.min(28, slot * 0.68));
      const stepLabel = n > 12 ? Math.ceil(n / 8) : 1;
      barRects = [];

      values.forEach((v, i) => {
        const stagger = Math.min(0.45, i * 0.03);
        const localT = rawT >= 1 ? 1 : easeOutCubic(Math.max(0, (rawT - stagger) / Math.max(0.25, 1 - stagger)));
        const h = Math.max(0, (v / maxVal) * plotH * localT);
        const x = padL + i * slot + (slot - barW) / 2;
        const y = padT + plotH - h;
        const col = typeof barColor === 'function' ? barColor(v, maxVal, i) : (barColor || '#5bc4f5');

        ctx.save();
        if (hoverIdx !== -1 && hoverIdx !== i) ctx.globalAlpha = 0.4;
        ctx.fillStyle = col;
        const r = Math.min(4, barW / 2, h);
        ctx.beginPath();
        ctx.moveTo(x, y + h);
        ctx.lineTo(x, y + r);
        ctx.quadraticCurveTo(x, y, x + r, y);
        ctx.lineTo(x + barW - r, y);
        ctx.quadraticCurveTo(x + barW, y, x + barW, y + r);
        ctx.lineTo(x + barW, y + h);
        ctx.closePath();
        ctx.fill();
        ctx.restore();

        barRects.push({ x: padL + i * slot, w: slot, y: padT, h: plotH, label: labels[i], value: v, maxVal });

        if (i % stepLabel === 0 || i === n - 1) {
          ctx.fillStyle = hoverIdx === i ? palette.activeText : palette.text;
          ctx.textAlign = 'center';
          ctx.fillText(String(labels[i] || ''), x + barW / 2, height - 8);
        }
      });
    };

    runTween(canvas, 500, render);

    canvas.onpointermove = (evt) => {
      const rect = canvas.getBoundingClientRect();
      const px = evt.clientX - rect.left;
      const idx = barRects.findIndex(b => px >= b.x && px <= b.x + b.w);
      if (idx !== -1) {
        if (hoverIdx !== idx) {
          hoverIdx = idx;
          render(1);
        }
        const b = barRects[idx];
        const pct = Math.round((b.value / Math.max(1, b.maxVal)) * 100);
        showTooltip(
          evt.clientX,
          evt.clientY,
          `<div class="tt-accent">${escapeText(b.label)}</div><div>${escapeText(fmtMins(b.value))} active</div><div class="tt-sub">${pct}% of peak hour</div>`
        );
      } else if (hoverIdx !== -1) {
        hoverIdx = -1;
        hideTooltip();
        render(1);
      }
    };
    canvas.onpointerleave = () => {
      hoverIdx = -1;
      hideTooltip();
      render(1);
    };
  }

  // ── Animated Interactive Line/Area Chart ────────────────────────────────────
  function drawLine(canvas, labels, values, lineColor, fillColor) {
    if (!canvas) return;
    let hoverIdx = -1;
    let points = [];

    const render = (rawT) => {
      const p = easeOutCubic(rawT);
      const { ctx, width, height } = prepCanvas(canvas);
      const palette = getColors();
      const padL = 38, padR = 14, padT = 14, padB = 26;
      const plotW = Math.max(10, width - padL - padR);
      const plotH = Math.max(10, height - padT - padB);
      const maxVal = Math.max(1, ...values);

      ctx.font = '10px ui-monospace, monospace';
      ctx.strokeStyle = palette.grid;
      ctx.fillStyle = palette.text;
      ctx.lineWidth = 1;

      for (let i = 0; i <= 3; i++) {
        const y = padT + (plotH * i) / 3;
        const val = Math.round(maxVal * (1 - i / 3));
        ctx.beginPath();
        ctx.moveTo(padL, y);
        ctx.lineTo(width - padR, y);
        ctx.stroke();
        ctx.textAlign = 'right';
        ctx.fillText(val + 'm', padL - 5, y + 3);
      }

      if (!values.length) {
        ctx.textAlign = 'center';
        ctx.fillText('No data in selected range', width / 2, height / 2);
        points = [];
        return;
      }

      points = values.map((v, i) => {
        const x = values.length === 1 ? padL + plotW / 2 : padL + (i / (values.length - 1)) * plotW;
        const y = padT + plotH - (v / maxVal) * plotH;
        return { x, y, v, label: labels[i] };
      });

      // Clip left-to-right during entry animation
      ctx.save();
      ctx.beginPath();
      ctx.rect(padL - 4, 0, (plotW + 12) * p, height);
      ctx.clip();

      // Area fill
      ctx.beginPath();
      ctx.moveTo(points[0].x, padT + plotH);
      points.forEach(pt => ctx.lineTo(pt.x, pt.y));
      ctx.lineTo(points[points.length - 1].x, padT + plotH);
      ctx.closePath();
      ctx.fillStyle = fillColor || 'rgba(126,232,162,0.14)';
      ctx.fill();

      // Stroke
      ctx.beginPath();
      points.forEach((pt, i) => i === 0 ? ctx.moveTo(pt.x, pt.y) : ctx.lineTo(pt.x, pt.y));
      ctx.strokeStyle = lineColor || '#7ee8a2';
      ctx.lineWidth = 2.2;
      ctx.stroke();
      ctx.restore();

      // Vertical crosshair when hovering
      if (hoverIdx >= 0 && hoverIdx < points.length) {
        const hp = points[hoverIdx];
        ctx.save();
        ctx.strokeStyle = palette.crosshair;
        ctx.setLineDash([4, 4]);
        ctx.lineWidth = 1;
        ctx.beginPath();
        ctx.moveTo(hp.x, padT);
        ctx.lineTo(hp.x, padT + plotH);
        ctx.stroke();
        ctx.restore();
      }

      // Nodes & X labels
      const stepLabel = points.length > 10 ? Math.ceil(points.length / 7) : 1;
      points.forEach((pt, i) => {
        const isActive = i === hoverIdx;
        ctx.beginPath();
        ctx.arc(pt.x, pt.y, isActive ? 5.5 : 3 * Math.min(1, p * 1.1), 0, Math.PI * 2);
        ctx.fillStyle = lineColor || '#7ee8a2';
        ctx.fill();
        if (isActive) {
          ctx.lineWidth = 2.5;
          ctx.strokeStyle = palette.bg;
          ctx.stroke();
        }
        if (i % stepLabel === 0 || i === points.length - 1) {
          ctx.fillStyle = isActive ? palette.activeText : palette.text;
          ctx.textAlign = 'center';
          ctx.fillText(String(pt.label || '').slice(5), pt.x, height - 8);
        }
      });
    };

    runTween(canvas, 560, render);

    canvas.onpointermove = (evt) => {
      if (!points.length) return;
      const rect = canvas.getBoundingClientRect();
      const px = evt.clientX - rect.left;
      let nearest = 0;
      let bestDist = Infinity;
      points.forEach((pt, i) => {
        const d = Math.abs(pt.x - px);
        if (d < bestDist) { bestDist = d; nearest = i; }
      });
      if (hoverIdx !== nearest) {
        hoverIdx = nearest;
        render(1);
      }
      const pt = points[nearest];
      showTooltip(
        evt.clientX,
        evt.clientY,
        `<div class="tt-accent">${escapeText(pt.label)}</div><div>${escapeText(fmtMins(pt.v))} total</div>`
      );
    };
    canvas.onpointerleave = () => {
      hoverIdx = -1;
      hideTooltip();
      render(1);
    };
  }

  // ── Animated Interactive Doughnut Ring ──────────────────────────────────────
  function drawDoughnut(canvas, values, colors, opts) {
    if (!canvas) return;
    const options = opts || {};
    const labels = options.labels || [];
    const onHover = typeof options.onHover === 'function' ? options.onHover : null;
    let activeIdx = -1;
    let arcs = [];
    const total = values.reduce((s, v) => s + Math.max(0, v), 0);

    const render = (rawT) => {
      const p = easeOutCubic(rawT);
      const { ctx, width, height } = prepCanvas(canvas);
      const cx = width / 2;
      const cy = height / 2;
      const baseR = Math.min(cx, cy) - 9;
      const thickness = Math.max(12, baseR * 0.28);

      if (total <= 0) {
        ctx.beginPath();
        ctx.arc(cx, cy, baseR - thickness / 2, 0, Math.PI * 2);
        ctx.strokeStyle = getColors().grid;
        ctx.lineWidth = thickness;
        ctx.stroke();
        arcs = [];
        return;
      }

      const sweepTotal = Math.PI * 2 * p;
      let angle = -Math.PI / 2;
      arcs = [];

      values.forEach((v, i) => {
        if (v <= 0) return;
        const fullSlice = (v / total) * Math.PI * 2;
        const used = angle + Math.PI / 2;
        const drawSlice = Math.max(0, Math.min(fullSlice, sweepTotal - used));
        const isActive = i === activeIdx;
        const radius = isActive ? baseR + 4 : baseR;

        if (drawSlice > 0) {
          ctx.save();
          if (activeIdx !== -1 && !isActive) ctx.globalAlpha = 0.42;
          ctx.beginPath();
          ctx.arc(cx, cy, radius - thickness / 2, angle, angle + drawSlice);
          ctx.strokeStyle = colors[i] || '#5bc4f5';
          ctx.lineWidth = isActive ? thickness + 3 : thickness;
          ctx.stroke();
          ctx.restore();
        }
        arcs.push({ idx: i, start: angle, end: angle + fullSlice, value: v, label: labels[i] || '' });
        angle += fullSlice;
      });
    };

    runTween(canvas, 520, render);

    canvas.__setHighlight = (idx) => {
      activeIdx = typeof idx === 'number' ? idx : -1;
      render(1);
    };

    canvas.onpointermove = (evt) => {
      if (total <= 0 || !arcs.length) return;
      const rect = canvas.getBoundingClientRect();
      const x = evt.clientX - rect.left - rect.width / 2;
      const y = evt.clientY - rect.top - rect.height / 2;
      const dist = Math.hypot(x, y);
      const outer = Math.min(rect.width, rect.height) / 2;
      if (dist < outer * 0.42 || dist > outer) {
        if (activeIdx !== -1) {
          activeIdx = -1;
          render(1);
          if (onHover) onHover(-1);
        }
        hideTooltip();
        return;
      }
      let ang = Math.atan2(y, x);
      if (ang < -Math.PI / 2) ang += Math.PI * 2;
      const hit = arcs.find(a => ang >= a.start && ang <= a.end);
      if (hit) {
        if (activeIdx !== hit.idx) {
          activeIdx = hit.idx;
          render(1);
          if (onHover) onHover(hit.idx);
        }
        const pct = Math.round((hit.value / total) * 100);
        showTooltip(
          evt.clientX,
          evt.clientY,
          `<div class="tt-accent">${escapeText(hit.label)}</div><div>${escapeText(fmtMins(hit.value))} · ${pct}%</div>`
        );
      }
    };
    canvas.onpointerleave = () => {
      activeIdx = -1;
      hideTooltip();
      render(1);
      if (onHover) onHover(-1);
    };
  }

  // ── Responsive ResizeObserver Helper ────────────────────────────────────────
  function observeResize(canvas, redrawFn) {
    if (!canvas || typeof ResizeObserver === 'undefined') return;
    if (canvas.__ro) canvas.__ro.disconnect();
    const parent = canvas.parentElement || canvas;
    let raf = 0;
    const ro = new ResizeObserver(() => {
      if (raf) cancelAnimationFrame(raf);
      raf = requestAnimationFrame(() => {
        if (canvas.offsetParent !== null) redrawFn();
      });
    });
    ro.observe(parent);
    canvas.__ro = ro;
  }

  global.LocalCharts = {
    drawBar,
    drawLine,
    drawDoughnut,
    observeResize,
    hideTooltip,
  };
})(window);
