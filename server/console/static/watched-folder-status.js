// SPDX-License-Identifier: GPL-3.0-only
// Copyright (c) 2026 Context B LLC

// Keep existing elements alive when only their text or attributes change.
// Keep an initial list failure visible instead of leaving a loading message forever.
for (const eventName of ['htmx:responseError', 'htmx:sendError', 'htmx:timeout']) {
  document.body.addEventListener(eventName, (event) => {
    if (event.detail.target?.id !== 'storage-source-list') return;
    const loading = document.querySelector('#storage-source-list [data-locations-loading]');
    if (!loading) return;
    loading.setAttribute('role', 'alert');
    loading.textContent = 'Could not load locations. Use Refresh sources to retry. The Native Agent connection may be unavailable.';
  });
}

function updateFolderStatus(current, incoming) {
  if (current.isEqualNode(incoming)) return;
  if (current.nodeType !== incoming.nodeType || current.nodeName !== incoming.nodeName) {
    const replacement = incoming.cloneNode(true);
    current.replaceWith(replacement);
    if (replacement.nodeType === Node.ELEMENT_NODE) htmx.process(replacement);
    return;
  }
  if (current.nodeType !== Node.ELEMENT_NODE) {
    current.nodeValue = incoming.nodeValue;
    return;
  }
  let behaviorChanged = false;
  for (const attribute of [...current.attributes]) {
    if (!incoming.hasAttribute(attribute.name)) {
      current.removeAttribute(attribute.name);
      behaviorChanged ||= attribute.name.startsWith('hx-');
    }
  }
  for (const attribute of incoming.attributes) {
    if (current.getAttribute(attribute.name) !== attribute.value) {
      current.setAttribute(attribute.name, attribute.value);
      behaviorChanged ||= attribute.name.startsWith('hx-');
    }
  }
  if (current instanceof HTMLInputElement) current.checked = incoming.checked;
  const existing = [...current.childNodes];
  const children = [...incoming.childNodes];
  for (let index = 0; index < Math.max(existing.length, children.length); index++) {
    if (!children[index]) existing[index].remove();
    else if (!existing[index]) {
      const added = children[index].cloneNode(true);
      current.append(added);
      if (added.nodeType === Node.ELEMENT_NODE) htmx.process(added);
    } else updateFolderStatus(existing[index], children[index]);
  }
  if (behaviorChanged) htmx.process(current);
}

document.getElementById('folder-status-poll').addEventListener('htmx:beforeSwap', (event) => {
  if (event.detail.xhr.status !== 200) return;
  const snapshot = new DOMParser().parseFromString(event.detail.xhr.responseText, 'text/html');
  for (const incoming of snapshot.querySelectorAll('[data-folder-live]')) {
    const current = document.getElementById(incoming.id);
    if (!current) continue;
    // Leave focused controls and pending user actions alone until the next poll.
    if (current.contains(document.activeElement) || current.matches('.htmx-request') || current.querySelector('.htmx-request')) continue;
    updateFolderStatus(current, incoming);
  }
});
