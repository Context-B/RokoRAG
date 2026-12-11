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
})();
