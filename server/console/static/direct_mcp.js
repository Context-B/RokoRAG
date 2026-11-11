(() => {
  const page = document.getElementById('direct-access-page');
  if (!page) return;
  for (const form of page.querySelectorAll('.dirty-form')) {
    const before = new URLSearchParams(new FormData(form)).toString();
    const button = form.querySelector('[data-save]');
    const update = () => {
      const dirty = form.dataset.unsaved === 'true' || new URLSearchParams(new FormData(form)).toString() !== before;
      button.disabled = !dirty;
      button.classList.toggle('bg-blue-700', dirty);
      button.classList.toggle('text-white', dirty);
    };
    form.addEventListener('input', update);
    form.addEventListener('change', update);
    update();
  }
  page.querySelector('#direct-copy')?.addEventListener('click', async () => {
    const result = page.querySelector('#direct-copy-status');
    try { await navigator.clipboard.writeText(page.querySelector('#direct-url').textContent.trim()); result.textContent = 'Copied'; }
    catch { result.textContent = 'Select the URL above and copy it manually.'; }
  });
  for (const date of page.querySelectorAll('time')) {
    const value = new Date(date.dateTime);
    if (!Number.isNaN(value.getTime())) date.textContent = value.toLocaleString();
  }
  const refresh = page.querySelector('#direct-refresh');
  if (!refresh) return;
  let timer, busy = false;
  const started = Date.now();
  async function poll() {
    clearTimeout(timer);
    if (!page.isConnected || busy) return;
    busy = true;
    refresh.disabled = true;
    try {
      const response = await fetch('/admin/chat-clients/direct/status', {cache: 'no-store', headers: {Accept: 'application/json'}});
      if (!response.ok || response.redirected) throw new Error();
      const status = await response.json();
      if (!page.isConnected) return;
      if (status.title === 'Applying changes' && Date.now() - started > 60000) {
        status.title = 'Unable to confirm access';
        status.detail = 'Native has not confirmed the saved settings yet. Check the Windows Native app and network connectivity; status will keep updating.';
      }
      page.querySelector('#direct-status-title').textContent = status.title;
      page.querySelector('#direct-status-detail').textContent = status.detail;
    } catch {
      if (!page.isConnected) return;
      page.querySelector('#direct-status-title').textContent = 'Unable to confirm access';
      page.querySelector('#direct-status-detail').textContent = 'Status could not be refreshed. Check server connectivity; reload the page if sign-in has expired.';
    } finally {
      busy = false;
      refresh.disabled = false;
      // Refresh status only; names and unsaved integration fields stay intact.
      if (page.isConnected) timer = setTimeout(poll, 5000);
    }
  }
  refresh.addEventListener('click', poll);
  timer = setTimeout(poll, 5000);
})();
