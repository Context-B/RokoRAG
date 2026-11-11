// SPDX-License-Identifier: GPL-3.0-only
// Copyright (c) 2026 Context B LLC

// The folder cards arrive after the page loads, so the browser cannot resolve
// their fragment links until the indexing overview has been inserted.
(() => {
  const overview = document.getElementById('indexing-overview');
  if (!overview) return;

  let pendingFragment = window.location.hash.slice(1);

  function jumpToFolder() {
    if (!/^folder-job-[\da-f-]+$/i.test(pendingFragment)) return;
    const card = document.getElementById(pendingFragment);
    if (!card || !overview.contains(card)) return;

    pendingFragment = '';
    card.scrollIntoView({ block: 'start', behavior: 'auto' });
    card.focus({ preventScroll: true });
    card.style.outline = '3px solid #2563eb';
    card.style.outlineOffset = '3px';
    window.setTimeout(() => {
      card.style.removeProperty('outline');
      card.style.removeProperty('outline-offset');
    }, 2500);
  }

  overview.addEventListener('htmx:afterSwap', jumpToFolder);
  window.addEventListener('hashchange', () => {
    pendingFragment = window.location.hash.slice(1);
    jumpToFolder();
  });
  jumpToFolder();
})();
