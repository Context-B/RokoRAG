// Runs only in the public document tab. Polling never replaces the approval code.
(() => {
  const code = document.getElementById('approval-code');
  const status = document.getElementById('approval-status');
  const restart = document.getElementById('approval-restart');
  document.getElementById('copy-code').addEventListener('click', async () => {
    const message = document.getElementById('copy-status');
    try { await navigator.clipboard.writeText(code.value); message.textContent = 'Code copied. Paste it into step 4 of the RokoRAG setup wizard.'; }
    catch (_) { code.focus(); code.select(); message.textContent = 'Press Ctrl+C (Command+C on Mac) to copy the selected code.'; }
  });
  async function poll() {
    let again = true;
    try {
      const response = await fetch('/documents/session?format=json', {cache: 'no-store', credentials: 'same-origin'});
      if (!response.ok || response.redirected) throw new Error();
      const result = await response.json();
      if (result.state === 'approved' && /^\/d\/[0-9a-f-]{36}$/i.test(result.redirect || '')) {
        again = false; status.textContent = 'Browser approved. Opening your document…'; location.replace(result.redirect);
      } else if (result.state === 'expired') {
        again = false; status.textContent = 'This code has expired or access was revoked. Get a new code and approve it in RokoRAG.'; restart.hidden = false;
      } else if (result.state === 'waiting') {
        status.textContent = 'Waiting for approval. Your document will open automatically.';
      } else throw new Error();
    } catch (_) { status.textContent = 'Cannot check approval right now. Keeping this code and retrying automatically…'; }
    finally { if (again) setTimeout(poll, 3000); }
  }
  poll();
})();
