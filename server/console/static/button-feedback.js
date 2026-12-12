// Native :active handles a held pointer. Keep quick taps and keyboard presses
// visible for a beat, including on controls inserted by a Console refresh.
(() => {
  const controls = 'button, input[type="submit"], input[type="button"], input[type="reset"], input[type="image"], [role="button"], .button-link';
  const timers = new WeakMap();
  function acknowledge(event) {
    const control = event.target.closest?.(controls);
    if (!control || control.matches(':disabled, [aria-disabled="true"]')) return;
    if (event.type === 'keydown' && !(event.key === 'Enter' ||
        (event.key === ' ' && !control.matches('a[href]:not([role="button"])')))) return;
    control.setAttribute('data-press-feedback', '');
    clearTimeout(timers.get(control));
    timers.set(control, setTimeout(() => control.removeAttribute('data-press-feedback'), 160));
  }
  document.addEventListener('keydown', acknowledge, true);
  document.addEventListener('click', acknowledge, true);

  // Polls and automatic fragment loads can run for as long as the page is open.
  // The first-index wizard supplies its own action-specific status.
  const gestures = new Set(['click', 'submit', 'change', 'input', 'keydown', 'keyup']);
  const pending = new Set();
  document.addEventListener('htmx:beforeSend', ({detail}) => {
    if (detail.elt.closest('#first-index-page') || !gestures.has(detail.requestConfig.triggeringEvent?.type)) return;
    const status = document.getElementById('console-request-status');
    if (!status) return;
    const xhr = detail.xhr;
    pending.add(xhr);
    status.hidden = false;
    // The initiating form can be replaced before the response finishes.
    xhr.addEventListener('loadend', () => {
      pending.delete(xhr);
      if (!pending.size) status.hidden = true;
    }, {once: true});
  });
})();
