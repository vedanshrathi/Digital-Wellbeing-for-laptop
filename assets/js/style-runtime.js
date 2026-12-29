// Apply dashboard presentation through CSSOM under the strict style policy.
(() => {
  const allowed = new Set(('display flex flex-direction flex-wrap align-items justify-content gap ' +
    'width min-width max-width height min-height max-height margin margin-top margin-bottom margin-left ' +
    'margin-right padding padding-top padding-bottom font-size font-weight font-family color background ' +
    'background-color line-height text-align text-decoration grid-template-columns opacity border ' +
    'border-radius position top left right bottom transform overflow white-space cursor z-index --stagger').split(' '));
  function apply(el) {
    if (!el.dataset || !el.dataset.uiStyle) return;
    for (const declaration of el.dataset.uiStyle.split(';')) {
      const i = declaration.indexOf(':');
      if (i < 0) continue;
      const key = declaration.slice(0, i).trim().toLowerCase();
      const value = declaration.slice(i + 1).trim();
      if (allowed.has(key) && !/url\s*\(|expression\s*\(|[<>]/i.test(value)) {
        el.style.setProperty(key, value);
      }
    }
    delete el.dataset.uiStyle;
  }
  function scan(root) {
    if (root.nodeType !== 1 && root.nodeType !== 9) return;
    if (root.matches && root.matches('[data-ui-style]')) apply(root);
    root.querySelectorAll('[data-ui-style]').forEach(apply);
  }
  scan(document);
  new MutationObserver(records => records.forEach(r => r.addedNodes.forEach(scan)))
    .observe(document.documentElement, { childList: true, subtree: true });
})();
