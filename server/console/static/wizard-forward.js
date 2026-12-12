// Keep feedback tied to the navigation request even while child fragments poll.
(() => {
  document.addEventListener('htmx:configRequest', ({detail}) => {
    if (detail.elt.matches('#wizard-answer') && detail.elt.querySelector('[data-probe-stage]')) {
      // Use a fresh ID even when retrying the same rendered form after a network error.
      if (globalThis.crypto?.randomUUID) detail.parameters.attempt = crypto.randomUUID();
    }
  });

  function followProbe(form, detail) {
    const label = form.querySelector('[data-probe-stage]');
    if (!label) return;
    const attempt = detail.requestConfig.parameters.attempt;
    const labels = {
      parsing: 'Reading the test document and extracting its text…',
      embedding: 'Creating an embedding for the extracted text. This step can take several minutes.',
      checked: 'Embedding verified. Finishing setup for this step…'
    };
    const controller = new AbortController();
    let timer;
    detail.xhr.addEventListener('loadend', () => {
      controller.abort();
      clearTimeout(timer);
    }, {once: true});
    async function update() {
      try {
        const response = await fetch('/admin/first-index/progress/' + attempt, {signal: controller.signal});
        if (response.ok) {
          const {stage} = await response.json();
          if (labels[stage] && label.textContent !== labels[stage]) label.textContent = labels[stage];
        }
      } catch {
        // A missed status update must not interrupt the verification request.
      }
      if (!controller.signal.aborted && form.isConnected) timer = setTimeout(update, 2000);
    }
    label.textContent = 'Applying your pipeline settings…';
    // Two seconds keeps the label responsive without polling on every rendering frame.
    timer = setTimeout(update, 2000);
  }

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
    followProbe(form, detail);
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
