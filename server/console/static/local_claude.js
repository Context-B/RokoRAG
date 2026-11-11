(() => {
  const page = document.getElementById('local-claude');
  if (!page) return;
  const base = page.dataset.base;
  const get = id => document.getElementById(id);
  let state, busy = false, timer, activityId = '', documentEvidence = '';
  const error = text => { get('local-error').textContent = text; };
  function controls() {
    const current = state?.valid && state?.ready && state?.supported && state?.address_ready &&
      state?.row?.attempt === page.dataset.attempt;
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
        (!state.citations || (!!state.events.document && !!get('local-document-confirm')?.checked));
      form.querySelector('button').disabled = !enabled;
    }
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
      if (get('local-search')) get('local-search').textContent = state.events.search ? 'Direct search succeeded.' : 'Waiting for a successful direct search.';
      if (get('local-document')) get('local-document').textContent = state.events.document ? 'Document delivered. Confirm it opened correctly.' : 'Waiting for a document to be delivered.';
      if (get('local-document-confirm')) {
        const evidence = state.events.document ? state.row.attempt + ':' + state.events.document.at : '';
        if (evidence !== documentEvidence) get('local-document-confirm').checked = false;
        documentEvidence = evidence;
        get('local-document-confirm').disabled = !evidence;
      }
      controls();
    } catch (exception) {
      state = null;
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
  get('local-copy')?.addEventListener('click', async () => {
    try { await navigator.clipboard.writeText(get('local-endpoint').textContent); get('local-copy').textContent = 'Copied'; }
    catch { error('Select the endpoint text and copy it manually.'); }
  });
  poll();
})();
