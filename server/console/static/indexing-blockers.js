// SPDX-License-Identifier: GPL-3.0-only
// Copyright (c) 2026 Context B LLC

(() => {
  const overview = document.getElementById('indexing-overview');
  const dialog = document.getElementById('indexing-blockers-dialog');
  if (!overview || !dialog) return;

  overview.addEventListener('click', (event) => {
    const button = event.target.closest('[data-index-blockers]');
    if (!button || !overview.contains(button)) return;
    const template = document.getElementById(button.dataset.indexBlockers);
    if (!template) return;
    document.getElementById('indexing-blockers-folder').textContent = button.dataset.folderName;
    document.getElementById('indexing-blockers-content').replaceChildren(template.content.cloneNode(true));
    dialog.showModal();
  });
})();
