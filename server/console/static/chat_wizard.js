(() => {
  const picker = document.getElementById('client-picker');
  if (picker) {
    const next = document.getElementById('picker-next');
    const extension = document.getElementById('picker-claude-extension');
    const downloads = document.getElementById('picker-extension-downloads');
    const hint = document.getElementById('picker-extension-hint');
    let selection = 0;
    async function updateExtension() {
      const visit = ++selection;
      extension.hidden = picker.elements.provider.value !== 'claude' || picker.elements.method.value !== 'local';
      downloads.hidden = true;
      hint.hidden = false;
      if (extension.hidden) return;
      // A fresh connection needs the wizard to create its installation ID first.
      // The download endpoint checks the saved setup again when a link is used.
      try {
        const response = await fetch('/admin/chat-clients/local/status', { cache: 'no-store' });
        if (!response.ok) return;
        const state = await response.json();
        if (visit === selection && state.supported && state.address_ready && state.valid && state.direct.enabled) {
          downloads.hidden = false;
          hint.hidden = true;
        }
      } catch { /* Next still opens local setup if the status request fails. */ }
    }
    let suggested = '';
    const suggestedNames = new Set(['Claude - Cloudflare', 'Claude - Local Windows', 'ChatGPT - Cloudflare', 'ChatGPT - Local Windows',
      'Claude \u2014 Cloudflare', 'Claude \u2014 Local Windows']);
    picker.elements.provider.addEventListener('change', () => {
      picker.elements.method.value = '';
      picker.elements.method.disabled = !picker.elements.provider.value;
      picker.elements.method.querySelector('[value="local"]').textContent =
        picker.elements.provider.value === 'openai' ? 'ChatGPT Desktop local plugin (Windows)' :
        'Claude Desktop local extension (Windows)';
      picker.elements.method.querySelector('[value="local"]').disabled = false;
      picker.elements.method.querySelector('[value="cloudflare"]').disabled =
        (picker.elements.provider.value === 'claude' && picker.dataset.claudeRemote === 'true') ||
        (picker.elements.provider.value === 'openai' && picker.dataset.chatgptRemote === 'true');
      next.disabled = true;
      updateExtension();
    });
    picker.elements.method.addEventListener('change', () => {
      if (!picker.elements.name.value.trim() || picker.elements.name.value === suggested ||
          suggestedNames.has(picker.elements.name.value)) {
        picker.elements.name.value = picker.elements.method.value === 'local' ? (picker.elements.provider.value === 'openai' ? 'ChatGPT - Local Windows' : 'Claude - Local Windows') : picker.elements.method.value ? (picker.elements.provider.value === 'openai' ? 'ChatGPT - Cloudflare' : 'Claude - Cloudflare') : '';
        suggested = picker.elements.name.value;
      }
      updateExtension();
    });
    picker.addEventListener('input', () => { next.disabled = !picker.checkValidity() || !picker.elements.name.value.trim(); });
    picker.addEventListener('change', () => { next.disabled = !picker.checkValidity() || !picker.elements.name.value.trim(); });
    return;
  }
  const page = document.getElementById('claude-wizard');
  if (!page) return;
  const form = document.getElementById('wizard-save');
  const next = document.getElementById('wizard-next');
  const finish = document.getElementById('wizard-complete');
  const finishAttempt = document.getElementById('wizard-complete-attempt');
  const step = Number(page.dataset.step);
  for (const name of ['htmx:responseError', 'htmx:sendError', 'htmx:timeout']) {
    page.addEventListener(name, () => {
      document.getElementById('wizard-request-error').textContent = 'The request could not be completed. Check the server connection and retry. Your entries remain on this page; a save may have reached the server.';
    });
  }
  let dirty = false, evidence;
  const csrfHeaders = () => ({'X-CSRF-Token': document.querySelector?.('meta[name="csrf-token"]')?.content || ''});
  function updateFinish() {
    if (!finish) return;
    const attempt = evidence?.complete_allowed ? evidence.attempt : '';
    finishAttempt.value = attempt || '';
    finish.disabled = !attempt;
    document.getElementById('finish-reason').textContent = evidence?.next_action || '';
  }
  let trackingStarted = step !== 3, activity, deciding = false;
  const dialog = document.getElementById('activity-dialog');
  const shown = new Set();
  const activityName = operation => operation === 'tools/list' ? 'Refresh tools' : 'Tool call';
  const wasShown = key => {
    try { return shown.has(key) || sessionStorage.getItem(key) === 'shown'; } catch { return shown.has(key); }
  };
  const remember = key => {
    shown.add(key);
    try { sessionStorage.setItem(key, 'shown'); } catch { /* Private storage can be unavailable. */ }
  };
  function showActivity() {
    if (!activity || !dialog || deciding) return;
    document.getElementById('activity-description').textContent = activity.description;
    document.getElementById('activity-error').textContent = '';
    if (!dialog.open) dialog.showModal();
  }
  function updateActivity() {
    if (!dialog || deciding) return;
    const candidate = evidence.activity;
    if (!candidate || activity?.id !== candidate.id || activity?.attempt !== evidence.attempt) {
      if (dialog.open) dialog.close();
    }
    activity = candidate ? {...candidate, attempt: evidence.attempt,
      description: `RokoRAG successfully processed a ${activityName(candidate.operation)} request at ${new Date(candidate.at).toLocaleString()}.`} : null;
    document.getElementById('activity-evidence').hidden = !activity;
    if (!activity) return;
    document.getElementById('activity-summary').textContent = activity.description;
    const key = `rokorag-activity-dialog:${page.dataset.client}:${activity.attempt}`;
    if (!wasShown(key)) { remember(key); showActivity(); }
  }
  document.getElementById('activity-review')?.addEventListener('click', showActivity);
  document.getElementById('activity-dismiss')?.addEventListener('click', () => dialog.close());
  async function decideActivity(decision) {
    if (!activity || deciding) return;
    deciding = true;
    const candidate = activity;
    const buttons = ['activity-accept', 'activity-reject', 'activity-dismiss'];
    for (const id of buttons) document.getElementById(id).disabled = true;
    dialog.dataset.busy = 'true';
    dialog.ariaBusy = 'true';
    document.getElementById('activity-error').textContent = '';
    const progress = document.getElementById('activity-progress');
    progress.textContent = decision === 'accept' ? 'Saving confirmation…' : 'Saving your answer…';
    try {
      const response = await fetch(`/admin/chat-clients/${page.dataset.client}/wizard/activity`, {
        method: 'POST', headers: csrfHeaders(), signal: AbortSignal.timeout(30000),
        body: new URLSearchParams({attempt: candidate.attempt, event: candidate.id, decision})});
      if (response.redirected) throw new Error('Sign in to RokoRAG again, then reopen setup to check this request.');
      const result = await response.json();
      if (!response.ok) throw new Error(result.error || 'Could not confirm this request. Check the current evidence and retry.');
      if (result.confirmed !== (decision === 'accept')) throw new Error();
      dialog.close(); activity = null; evidence = null; canContinue();
      updateFinish();
      document.getElementById('activity-evidence').hidden = true;
      document.getElementById('verification-state').textContent = decision === 'accept' ?
        'Request confirmed. Refreshing verification…' : 'Waiting for another successful authenticated request.';
    } catch (error) {
      document.getElementById('activity-error').textContent = error.name === 'TimeoutError' || error.name === 'AbortError' ?
        'Saving took too long. Your answer may have been saved. Check the current verification before retrying.' :
        error.message || 'Could not confirm this request. Review the current evidence and retry.';
    } finally {
      deciding = false;
      dialog.dataset.busy = 'false';
      dialog.ariaBusy = 'false';
      progress.textContent = '';
      for (const id of buttons) document.getElementById(id).disabled = false;
    }
  }
  document.getElementById('activity-accept')?.addEventListener('click', () => decideActivity('accept'));
  document.getElementById('activity-reject')?.addEventListener('click', () => decideActivity('reject'));
  const canContinue = () => {
    document.getElementById('wizard-exit').textContent = dirty ? 'Save and close' : 'Close';
    if (next) next.disabled = dirty || !evidence || evidence.maximum <= step;
    if (dirty) document.getElementById('verification-state').textContent = 'Unsaved changes. These results apply to the saved settings; save and verify your changes before continuing.';
  };
  form?.addEventListener('input', () => { dirty = true; canContinue(); });
  form?.addEventListener('change', () => { dirty = true; canContinue(); });
  const origin = form?.elements.origin;
  if (origin) {
    const normalize = value => value.trim().replace(/\/+$/, '');
    const saved = normalize(form.dataset.savedOrigin || '');
    const confirmation = form.elements.confirm;
    let previous = normalize(origin.value);
    const updateAddress = edited => {
      const current = normalize(origin.value);
      const unchanged = !!saved && current === saved;
      if (unchanged) confirmation.checked = true;
      else if (edited && current !== previous) confirmation.checked = false;
      confirmation.disabled = unchanged;
      document.getElementById('verify-address').textContent = unchanged ? 'Verify Public Address' : 'Save and verify public address';
      dirty = !unchanged;
      previous = current;
      canContinue();
    };
    origin.addEventListener('input', () => updateAddress(true));
    form.addEventListener('input', () => updateAddress(false));
    form.addEventListener('change', () => updateAddress(false));
    updateAddress(false);
  }
  const token = form?.elements.api_key;
  if (token) {
    const update = () => {
      const value = token.value.trim();
      const invalid = /\s/.test(value);
      token.setCustomValidity(invalid ? 'The key contains spaces or line breaks. You may have pasted Cloudflare’s installation command. Paste it into a text editor, then copy only the raw key.' : '');
      document.getElementById('token-state').textContent = invalid ? token.validationMessage : value ? 'Token entered - not yet verified.' : 'Paste your Cloudflare tunnel token.';
      form.querySelector('button:not([type="button"])').disabled = invalid || !form.checkValidity();
    };
    token.addEventListener('input', update);
    form.addEventListener('input', update);
    document.getElementById('replace-token')?.addEventListener('click', () => {
      document.getElementById('token-editor').hidden = false; token.focus();
    });
    update();
  }
  next?.addEventListener('click', () => { if (!next.disabled) location.href = next.dataset.url; });
  document.getElementById('wizard-exit').addEventListener('click', () => {
    if (form && dirty) {
      if (!form.reportValidity()) return;
      form.dataset.exit = 'true'; form.requestSubmit();
    } else location.href = '/admin/chat-clients';
  });
  form?.addEventListener('htmx:beforeSwap', event => {
    if (form.dataset.exit === 'true' && event.detail.xhr.status < 400 && !event.detail.xhr.responseText.includes('data-wizard-save-error')) {
      event.detail.shouldSwap = false; location.href = '/admin/chat-clients';
    }
  });
  async function poll() {
    if (!page.isConnected || !page.dataset.client) return;
    try {
      if (!trackingStarted) {
        const tracking = await fetch(`/admin/chat-clients/${page.dataset.client}/wizard/track`, {method: 'POST', headers: csrfHeaders()});
        if (!tracking.ok || tracking.redirected || (await tracking.json()).tracking !== true) throw new Error();
        trackingStarted = true;
      }
      const response = await fetch(`/admin/chat-clients/${page.dataset.client}/wizard/status?step=${step}`, {cache: 'no-store'});
      if (!response.ok || response.redirected) throw new Error();
      evidence = await response.json();
      if (!page.isConnected) return;
      if (page.dataset.loginReady === 'false' && evidence.login_ready === true) {
        location.reload(); return;
      }
      const state = document.getElementById('verification-state');
      state.textContent = evidence.prerequisite || (evidence.status === 'complete' ? 'Setup complete.' : evidence.status === 'checking' ? 'Checking public HTTPS and OAuth discovery…' :
        evidence.previous_attempt ? `Previous attempt${evidence.checked_at ? ' (' + new Date(evidence.checked_at).toLocaleString() + ')' : ''} failed. Correct the problem and select Verify Public Address to run a new check.` :
        evidence.status === 'failed' ? 'This step failed. Correct the indicated problem and retry.' : evidence.status === 'verified' ? 'This step passed.' : 'Waiting for this step’s checks.');
      const checks = document.getElementById('verification-checks'); checks.replaceChildren();
      for (const check of evidence.checks) { const li = document.createElement('li'); li.textContent = `${check.ok ? '✓' : '○'} ${check.label}${check.at ? ' (' + new Date(check.at).toLocaleTimeString() + ')' : ''}`; checks.appendChild(li); }
      const events = document.getElementById('verification-events'); events.replaceChildren();
      const names = {discovery: 'Discovery request received', register: 'OAuth client registered', authorize: 'Authorization request received', approval: 'Approval accepted', token: 'Token exchange completed', activity_confirmed: 'Chat connection verified', search: 'Search completed', source: 'Original-document link requested', document: 'Original document delivered', oauth_error: 'Authorization failure'};
      for (const [key, value] of Object.entries(evidence.events)) { const li = document.createElement('li'); li.textContent = `${names[key] || key}: ${value.message || activityName(value.operation)} (${new Date(value.at).toLocaleTimeString()})`; events.appendChild(li); }
      updateActivity();
      const log = document.getElementById('wizard-log');
      if (log && document.activeElement !== log && log.value !== evidence.message) {
        const position = log.scrollTop; log.value = evidence.message; log.scrollTop = position;
        document.getElementById('wizard-copy').dataset.copyValue = evidence.message;
      }
      updateFinish();
      canContinue();
    } catch {
      evidence = null; canContinue(); updateFinish();
      document.getElementById('verification-state').textContent = 'Cannot refresh verification. Check the server connection; retrying automatically.';
    } finally { if (page.isConnected) setTimeout(poll, 3000); }
  }
  poll();
})();
