// The wizard polls by replacing its download panel. The form's hx-sync cancels
// an outstanding poll and hx-disabled-elt locks navigation during submission.
(() => {
  document.addEventListener('htmx:beforeSend', ({detail}) => {
    const form = detail.elt;
    const panel = form.closest('#download-panel');
    if (!panel || !form.matches('form') || detail.requestConfig.parameters.action !== 'stop') return;

    const button = form.querySelector('[value="stop"]');
    const status = panel.querySelector('[role="status"]');
    const alert = document.getElementById('download-request-error');
    const previousStatus = status.textContent;
    alert.hidden = true;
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
      // The replaced or skipped poll cannot schedule its successor.
      setTimeout(() => panel.dispatchEvent(new Event('refreshDownload')), 0);
    }, {once: true});
  });

  // A scheduled poll can fire after Stop has already taken the request lock.
  document.addEventListener('htmx:beforeRequest', event => {
    if (event.detail.elt.matches('#download-panel[data-stop-pending]')) event.preventDefault();
  });
})();
