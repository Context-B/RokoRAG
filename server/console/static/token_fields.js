// Shared behavior for pasted credentials and values intended for copying.
(() => {
  if (window.rokoragTokenFieldsInstalled) return;
  window.rokoragTokenFieldsInstalled = true;
  // Explicit token names only: passwords and protocol-generated hidden fields
  // must not be normalized by this UI helper.
  const names = new Set(['api_key', 'client_secret', 'managedSecret', 'secret', 'code', 'tunnel_id']);
  function normalize(field) {
    if (!field || !names.has(field.name) || field.type === 'hidden') return;
    const value = field.value.trim();
    if (value !== field.value) {
      field.value = value;
      field.dispatchEvent(new Event('input', {bubbles: true}));
    }
  }
  document.addEventListener('paste', event => {
    const field = event.target;
    setTimeout(() => normalize(field), 0);
  });
  document.addEventListener('blur', event => normalize(event.target), true);
  document.addEventListener('click', async event => {
    const button = event.target.closest('[data-copy-value]');
    if (!button) return;
    const value = button.dataset.copyValue.trim();
    const group = button.closest('[data-copy-group]');
    const status = group.querySelector('[data-copy-status]');
    try {
      await navigator.clipboard.writeText(value);
      status.textContent = 'Copied.';
    } catch {
      // This remains usable on HTTP consoles and when clipboard permission is denied.
      let field = group.querySelector('[data-copy-fallback]');
      if (!field) {
        field = document.createElement('textarea');
        field.setAttribute('data-copy-fallback', '');
        field.setAttribute('aria-label', 'Value to copy');
        field.readOnly = true;
        group.appendChild(field);
      }
      field.value = value;
      field.focus();
      field.select();
      status.textContent = 'Press Ctrl+C (Command+C on Mac) to copy the selected value.';
    }
  });
  // Do not replace a copy fallback or selected value during status polling.
  document.addEventListener('htmx:beforeSwap', event => {
    if (!event.detail.requestConfig?.elt?.hasAttribute('data-preserve-copy-selection')) return;
    const target = event.detail.target;
    const selection = window.getSelection();
    if (target && (target.contains(document.activeElement) && document.activeElement.matches('[data-copy-fallback]') ||
        selection && !selection.isCollapsed && target?.contains(selection.anchorNode))) {
      event.detail.shouldSwap = false;
    }
  });
})();
