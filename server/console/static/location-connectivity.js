// SPDX-License-Identifier: GPL-3.0-only
// Copyright (c) 2026 Context B LLC

// Explain a location's connectivity check without interrupting it with a confirmation.
(() => {
  const dialog = document.getElementById('location-connectivity-dialog');
  const title = document.getElementById('location-connectivity-title');
  const message = document.getElementById('location-connectivity-message');
  if (!dialog || !title || !message) return;

  let sourceId = null;
  let locationName = '';
  let requestPending = false;
  let failureMessage = '';

  document.getElementById('location-connectivity-close').addEventListener('click', () => dialog.close());
  dialog.addEventListener('close', () => { sourceId = null; failureMessage = ''; });

  function showStatus() {
    if (!sourceId || requestPending) return;
    if (failureMessage) {
      title.textContent = 'Location request could not be confirmed';
      message.textContent = failureMessage;
      return;
    }
    if (document.getElementById('credential-title')) {
      dialog.close();
      return;
    }
    const status = document.getElementById(`source-status-${sourceId}`);
    const detail = document.getElementById(`source-health-${sourceId}`)?.textContent.trim();
    const state = status?.dataset.connectionStatus;
    if (state === 'Checking connectivity') {
      title.textContent = state;
      message.textContent = `The Native Agent is checking access to ${locationName}.`;
    } else if (state === 'Connected') {
      title.textContent = 'Connected';
      message.textContent = `${locationName} is ready. Only its selected, enabled watched folders will sync.`;
    } else if (state === 'Connection issue') {
      title.textContent = state;
      message.textContent = `${locationName} remains enabled, but the Native Agent cannot access it. ${detail || 'Check that the path and Native Agent connection are available.'}`;
    } else {
      title.textContent = 'Could not confirm connectivity';
      message.textContent = document.querySelector('#storage-source-list [role="alert"]')?.textContent.trim()
        || 'Refresh the locations to check the current status, then retry if needed.';
    }
  }

  document.addEventListener('htmx:beforeRequest', (event) => {
    const control = event.detail.elt;
    if (!control?.dataset.locationCheck) return;
    sourceId = control.dataset.sourceId;
    locationName = control.dataset.locationName;
    requestPending = true;
    failureMessage = '';
    title.textContent = 'Checking connectivity';
    message.textContent = `The Native Agent is checking access to ${locationName}.`;
    if (!dialog.open) dialog.showModal();
  });

  document.addEventListener('htmx:afterSwap', (event) => {
    if (!sourceId || event.detail.target?.id !== 'storage-source-list') return;
    requestPending = false;
    failureMessage ||= document.querySelector('#storage-source-list [role="alert"]')?.textContent.trim() || '';
    showStatus();
  });

  for (const eventName of ['htmx:responseError', 'htmx:sendError']) {
    document.addEventListener(eventName, (event) => {
      if (!sourceId || !event.detail.elt?.dataset.locationCheck) return;
      requestPending = false;
      const xhr = event.detail.xhr;
      failureMessage = xhr?.getResponseHeader('X-RokoRAG-Audit-Error') === 'true'
        ? xhr.responseText.trim()
        : 'The request did not complete. Refresh the locations to check their current status, then retry if needed.';
      showStatus();
    });
  }

  document.getElementById('folder-status-poll')?.addEventListener('htmx:afterRequest', () => {
    if (dialog.open && !requestPending) queueMicrotask(showStatus);
  });
})();
