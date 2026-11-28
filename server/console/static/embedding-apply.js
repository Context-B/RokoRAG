// SPDX-License-Identifier: GPL-3.0-only
// Copyright (c) 2026 Context B LLC

// The panel survives HTMX swaps, so one set of listeners handles both apply forms.
(() => {
  const panel = document.getElementById('embedding-config');
  const refreshGeneration = new WeakMap();
  let generation = 0;
  let pending = null;

  panel.addEventListener('htmx:beforeRequest', event => {
    const {elt, target, xhr} = event.detail;
    if (target !== panel) return;
    if (pending) {
      event.preventDefault();
      return;
    }
    if (!elt.matches('[data-embedding-apply]')) {
      refreshGeneration.set(xhr, generation);
      return;
    }

    const dialog = elt.closest('[role="alertdialog"]');
    const feedback = (dialog || elt).querySelector('[data-embedding-feedback]');
    const controls = [elt.querySelector('button[type="submit"]')];
    if (dialog) controls.push(dialog.querySelector('[data-embedding-decline]'));
    pending = {xhr, form: elt, feedback, controls};
    generation += 1;
    elt.dataset.applying = 'true';
    controls.forEach(button => { button.disabled = true; });
    feedback.querySelector('[data-embedding-request-error]').textContent = '';
    feedback.querySelector('[data-embedding-progress]').textContent = 'Applying configuration… This can take a minute.';
  });

  panel.addEventListener('htmx:beforeSwap', event => {
    const {target, xhr, requestConfig} = event.detail;
    if (target !== panel || xhr === pending?.xhr) return;
    // A refresh started before Apply can arrive after the POST has already settled.
    const stale = refreshGeneration.get(xhr) < generation;
    const poll = requestConfig?.elt?.id === 'embedding-rebuild-status';
    const editing = panel.querySelector('#embedding-configuration-form')?.dataset.dirty === 'true';
    if (pending || stale || (poll && (editing || panel.querySelector('#embedding-rebuild-errors[open], #embedding-change-title')))) {
      event.detail.shouldSwap = false;
    }
  });

  document.body.addEventListener('htmx:afterRequest', event => {
    if (event.detail.xhr !== pending?.xhr || !pending) return;
    const {form, feedback, controls} = pending;
    pending = null;
    if (!panel.contains(form)) return;

    delete form.dataset.applying;
    controls.forEach(button => { button.disabled = false; });
    feedback.querySelector('[data-embedding-progress]').textContent = '';
    window.updateEmbeddingApplyState?.();
    if (!event.detail.successful) {
      feedback.querySelector('[data-embedding-request-error]').textContent =
        'Console couldn’t confirm whether the configuration was applied. Check the saved configuration before trying again.';
    }
  });
})();
