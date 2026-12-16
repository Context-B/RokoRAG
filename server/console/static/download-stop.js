// The wizard polls by replacing its download panel. The form's hx-sync cancels
// an outstanding poll and hx-disabled-elt locks navigation during submission.
(() => {
  // A lost response must release the request lock. Allow room beyond the
  // Console's five-second service timeout without limiting navigation POSTs.
  document.addEventListener('htmx:configRequest', ({detail}) => {
    if (detail.elt.matches('#download-panel')) detail.timeout = 15000;
  });

  // The shared Console error handler can replace the whole page on a server
  // error. Keep the wizard in place for transient failures of a status GET.
  document.addEventListener('htmx:beforeSwap', ({detail}) => {
    if (detail.elt.matches('#download-panel') && detail.xhr.status >= 500) {
      detail.shouldSwap = false;
      detail.isError = true;
    }
  });

  document.addEventListener('htmx:afterRequest', ({detail}) => {
    const panel = detail.elt;
    // A successful swap removes the old panel. Stop deliberately aborts a poll.
    if (!panel.matches('#download-panel') || !panel.isConnected || detail.successful) return;
    panel.querySelector('[data-poll-error]').hidden = false;
  });

  document.addEventListener('click', event => {
    const button = event.target.closest('[data-refresh-download]');
    if (button) button.closest('#download-panel').dispatchEvent(new Event('refreshDownload'));
  });

  document.addEventListener('htmx:beforeSend', ({detail}) => {
    const form = detail.elt;
    const panel = form.closest('#download-panel');
    if (!panel || !form.matches('form') || detail.requestConfig.parameters.action !== 'stop') return;

    const button = form.querySelector('[value="stop"]');
    const status = panel.querySelector('[role="status"]');
    const alert = document.getElementById('download-request-error');
    const previousStatus = status.textContent;
    alert.hidden = true;
    panel.querySelector('[data-poll-error]').hidden = true;
    panel.dataset.stopPending = '';
    button.textContent = 'Stopping…';
    status.textContent = 'Stopping the download…';

    form.addEventListener('htmx:afterRequest', ({detail: result}) => {
      delete panel.dataset.stopPending;
      if (result.successful || !panel.isConnected) return;
      button.textContent = 'Stop';
      status.textContent = previousStatus;
      alert.textContent = 'Could not confirm the stop request. Check the download status and try again if it is still running.';
      alert.hidden = false;
      // Recheck as soon as htmx releases the navigation lock.
      setTimeout(() => panel.dispatchEvent(new Event('refreshDownload')), 0);
    }, {once: true});
  });

  // A scheduled poll can fire after Stop has already taken the request lock.
  document.addEventListener('htmx:beforeRequest', event => {
    if (event.detail.elt.matches('#download-panel[data-stop-pending]')) event.preventDefault();
  });
})();
