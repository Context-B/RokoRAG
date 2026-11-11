// SPDX-License-Identifier: GPL-3.0-only
// Copyright (c) 2026 Context B LLC
(() => {
  const form = document.getElementById('chat-approval-form');
  const submit = document.getElementById('chat-approve-submit');
  const continuation = document.getElementById('chat-approval-continue');
  if (!form || !submit) return;
  let saving = false;
  function update() {
    const code = form.elements.code;
    const trimmed = code.value.trim();
    if (code.value !== trimmed) code.value = trimmed;
    submit.disabled = saving || !form.elements.code.validity.valid || !form.elements.confirm.checked;
    if (continuation) continuation.hidden = !form.elements.code.value.trim();
  }
  form.addEventListener('input', update);
  form.addEventListener('change', update);
  form.addEventListener('htmx:beforeRequest', () => { saving = true; update(); });
  form.addEventListener('htmx:afterRequest', () => { saving = false; update(); });
  update();
})();
