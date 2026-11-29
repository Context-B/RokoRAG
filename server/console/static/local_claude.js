(() => {
  const page = document.getElementById('local-claude');
  if (!page) return;
  const base = page.dataset.base;
  const get = id => document.getElementById(id);
  let state, busy = false, timer, activityId = '';
  const error = text => { get('local-error').textContent = text; };
  function controls() {
    const current = state?.valid && state?.ready && state?.supported && state?.address_ready &&
      state?.row?.attempt === page.dataset.attempt;
    if (get('local-confirm')) get('local-confirm').disabled = !current || !state.events.activity;
    const confirmation = get('local-document-confirm');
    if (confirmation) {
      confirmation.disabled = !(current && state.events.search && (page.dataset.client === 'claude' || state.events.document));
      if (state && state.row?.attempt !== page.dataset.attempt) confirmation.checked = false;
    }
    for (const form of page.querySelectorAll('.local-form')) {
      const action = form.elements.action.value;
      if (action === 'prepare') {
        const button = form.querySelector('button');
        button.disabled = !state?.address_ready || !!(state?.valid && state?.direct?.enabled);
        continue;
      }
      let enabled = current;
      if (action === 'confirm') enabled &&= !!state.events.activity && get('local-confirm').checked;
      if (action === 'complete') enabled &&= !!state.events.search &&
        (!state.citations || (!!confirmation && !confirmation.disabled && confirmation.checked));
      form.querySelector('button').disabled = !enabled;
    }
    const reason = get('local-next-check');
    if (!reason) return;
    let message;
    if (!state) message = 'Verification is unavailable. Refresh status to check again.';
    else if (!state.address_ready) message = state.address_issue || 'Check the server HTTPS address.';
    else if (!state.valid || !state.direct.enabled) message = 'Complete HTTPS setup here before testing the desktop connection.';
    else if (!current) message = state.ready ? 'Reload setup to use the current connection settings.' : 'Waiting for the server to apply direct HTTPS access.';
    else if (state.row.complete) message = 'Desktop setup is complete.';
    else if (state.phase <= 2) message = 'Install the download on your desktop, then continue to the connection test.';
    else if (state.phase === 3) message = state.events.activity ? 'Confirm the detected request if you initiated it.' : 'Waiting for a request from your desktop app.';
    else if (!state.events.search) message = 'Run a RokoRAG search from the desktop app.';
    else if (state.citations && page.dataset.client !== 'claude' && !state.events.document) message = 'Open a citation from the search results.';
    else message = state.citations ? 'Confirm the expected document opened to finish setup.' : 'Search verified. You can finish setup.';
    reason.textContent = message;
    const diagnostics = [
      'Endpoint: ' + (state?.endpoint || 'Unavailable'),
      'HTTPS: ' + (state?.access?.title || 'Unavailable'),
      'Desktop request: ' + (state?.events?.activity ? 'Detected' : 'Unconfirmed'),
      'Search: ' + (state?.events?.search ? 'Verified' : 'Unconfirmed'),
      'Document: ' + (state?.events?.document ? 'Delivered' : state?.citations === false ? 'Citations disabled' : 'Unconfirmed'),
      message
    ].join('\n');
    get('local-diagnostics').value = diagnostics;
    get('local-copy-diagnostics').dataset.copyValue = diagnostics;
    get('local-copy-diagnostics').disabled = false;
  }
  async function poll() {
    if (busy || !page.isConnected) return;
    busy = true;
    try {
      const response = await fetch(base + '/status', {cache: 'no-store', signal: AbortSignal.timeout(10000)});
      if (!response.ok) throw new Error('Status unavailable. Check connectivity and press Refresh status.');
      state = await response.json();
      error('');
      if (get('local-status')) get('local-status').textContent = state.access.title + ' - ' + state.access.detail;
      if (get('local-checked')) get('local-checked').textContent = new Date(state.checked_at).toLocaleTimeString();
      if (page.dataset.attempt && (!state.valid || state.row.attempt !== page.dataset.attempt)) {
        error('Setup changed. Reload this page to resume with the current configuration.');
      }
      const activity = state.events.activity;
      if (get('local-activity') && activity) {
        if (activityId !== activity.id) get('local-confirm').checked = false;
        activityId = activity.id;
        get('local-activity-id').value = activity.id;
        get('local-activity').textContent = 'Windows identity verified: ' + activity.subject +
          '. Successful local request at ' + new Date(state.events.activity_time.at).toLocaleTimeString();
      }
      if (get('local-search')) get('local-search').textContent = state.events.search ? 'Document lookup succeeded.' : 'Waiting for a document search, list, or retrieval.';
      if (get('local-document')) get('local-document').textContent = state.events.document ? 'Document delivered. Confirm it opened correctly.' :
        page.dataset.client === 'claude' ? 'Confirm below when the expected document opens.' : 'Waiting for a document to be delivered.';
      controls();
    } catch (exception) {
      state = null;
      if (get('local-status')) get('local-status').textContent = 'Unable to verify current HTTPS status.';
      controls();
      error(exception.message || 'Unable to refresh status. Retry when the server is reachable.');
    } finally {
      busy = false;
      clearTimeout(timer);
      if (page.isConnected) timer = setTimeout(poll, 3000);
    }
  }
  for (const form of page.querySelectorAll('.local-form')) {
    form.setAttribute('hx-post', base);
    form.setAttribute('hx-target', 'body');
    form.setAttribute('hx-disabled-elt', 'find button');
    window.htmx?.process(form);
  }
  page.addEventListener('change', controls);
  for (const event of ['htmx:responseError', 'htmx:sendError', 'htmx:timeout']) {
    page.addEventListener(event, () => error('The request failed. Your entries remain on screen; refresh status before retrying.'));
  }
  get('local-refresh')?.addEventListener('click', poll);
  poll();
})();
