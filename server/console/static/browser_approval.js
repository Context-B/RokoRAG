(() => {
  const form = document.getElementById('browser-approval-form');
  if (!form) return;
  const code = form.elements.code, confirm = form.elements.confirm;
  const button = form.querySelector('button[type="submit"]');
  const status = document.getElementById('browser-approval-result');
  let sending = false, approved = false;
  const update = () => {
    const value = code.value.trim().toUpperCase();
    code.setCustomValidity(value && !/^[0-9A-F]{32}$/.test(value) ? 'Copy the complete 32-character code from the document tab.' : '');
    button.disabled = sending || approved || !form.checkValidity();
  };
  form.addEventListener('input', () => { approved = false; update(); });
  form.addEventListener('change', update);
  form.addEventListener('submit', async event => {
    event.preventDefault();
    code.value = code.value.trim().toUpperCase(); update();
    if (sending || approved || !form.reportValidity()) return;
    sending = true; update(); status.textContent = 'Approving this browser…';
    try {
      const response = await fetch(form.action, {method: 'POST',
        headers: {'X-CSRF-Token': form.elements.csrf_token.value},
        body: new URLSearchParams({code: code.value, confirm: confirm.checked ? 'on' : ''})});
      if (response.redirected) throw new Error('Sign in to the console again, then retry this approval.');
      const result = await response.json();
      if (!response.ok || result.approved !== true) throw new Error(result.error || 'Browser approval is unavailable. Keep this code and retry.');
      approved = true; code.value = ''; confirm.checked = false;
      status.textContent = result.message;
    } catch (error) {
      status.textContent = error.message || 'Could not reach the server. Your code has been retained; retry when the connection is restored.';
    } finally { sending = false; update(); }
  });
  update();
})();
