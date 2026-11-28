// SPDX-License-Identifier: GPL-3.0-only
// Copyright (c) 2026 Context B LLC

// Keep the add form's controls in sync as HTMX loads the tree or replaces the dialog.
(() => {
  const host = document.getElementById('folder-dialog-host');
  const formSelector = '[data-add-watched-folder]';
  const selectedFolder = 'input[name="folder_path"]:checked';

  function updateControls(form, saving) {
    form.dataset.saving = String(saving);
    form.querySelector('[type="submit"]').disabled = saving || !form.querySelector(selectedFolder);
    form.closest('dialog').querySelectorAll('[data-folder-dismiss]').forEach(button => {
      button.disabled = saving;
    });
    form.querySelector('[data-folder-save-progress]').textContent = saving ? 'Verifying and saving…' : '';
  }

  host.addEventListener('change', event => {
    if (event.target.name !== 'folder_path') return;
    const form = event.target.closest(formSelector);
    if (form) updateControls(form, form.dataset.saving === 'true');
  });

  host.addEventListener('htmx:afterSwap', () => {
    const form = host.querySelector(formSelector);
    if (form && form.dataset.saving !== 'true') updateControls(form, false);
  });

  host.addEventListener('htmx:beforeRequest', event => {
    const form = event.detail.elt;
    if (!form.matches(formSelector)) return;
    if (form.dataset.saving === 'true' || !form.querySelector(selectedFolder)) {
      event.preventDefault();
      return;
    }
    document.getElementById('watched-folder-add-status').textContent = '';
    form.querySelector('[data-folder-save-error]').hidden = true;
    updateControls(form, true);
  });

  host.addEventListener('htmx:afterRequest', event => {
    const form = event.detail.elt;
    if (form.matches(formSelector) && host.contains(form)) updateControls(form, false);
  });

  for (const name of ['htmx:responseError', 'htmx:sendError', 'htmx:timeout']) {
    host.addEventListener(name, event => {
      const form = event.detail.elt;
      if (!form.matches(formSelector) || !host.contains(form)) return;
      const error = form.querySelector('[data-folder-save-error]');
      error.textContent = 'Console could not confirm that the folder was added. Close this dialog, choose Refresh sources, and check the folder list before trying again.';
      error.hidden = false;
      updateControls(form, false);
    });
  }
})();
