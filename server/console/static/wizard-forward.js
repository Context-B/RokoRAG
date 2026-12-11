// Keep feedback tied to the navigation request even while child fragments poll.
(() => {
  document.addEventListener('htmx:confirm', event => {
    if (event.detail.elt.closest('#first-index-page[data-forward-pending]')) event.preventDefault();
  });

  document.addEventListener('htmx:beforeSwap', event => {
    if (event.detail.target.parentElement?.closest('#first-index-page[data-forward-pending]')) {
      event.detail.shouldSwap = false;
    }
  });

  document.addEventListener('htmx:beforeSend', ({detail}) => {
    const form = detail.elt;
    if (!form.matches('#wizard-answer, #download-panel form')) return;
    if (form.closest('#download-panel') && detail.requestConfig.parameters.action !== 'continue') return;

    const page = form.closest('#first-index-page');
    const button = form.querySelector('[data-pending-label]');
    const status = page.querySelector('[data-forward-status]');
    const error = page.querySelector('[data-forward-error]');
    const original = button.textContent;
    page.dataset.forwardPending = '';
    error.hidden = true;
    button.textContent = button.dataset.pendingLabel;
    status.textContent = button.dataset.pendingLabel;

    form.addEventListener('htmx:afterRequest', function finished(event) {
      if (event.detail.xhr !== detail.xhr) return;
      form.removeEventListener('htmx:afterRequest', finished);
      if (!page.isConnected) return; // A successful step normally replaces the entire page section.
      delete page.dataset.forwardPending;
      status.textContent = '';
      button.textContent = original;
      if (!event.detail.successful) {
        error.textContent = 'Could not confirm that this step finished. Try again.';
        error.hidden = false;
      }
    });
  });
})();
