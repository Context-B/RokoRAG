const {test} = require('node:test');
const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const {runInNewContext} = require('node:vm');
const {join} = require('node:path');

function element() {
  const handlers = {};
  return {
    dataset: {}, value: '', hidden: false, disabled: false, children: [], scrollTop: 0,
    addEventListener(name, fn) { (handlers[name] ||= []).push(fn); },
    emit(name, detail = {}) { for (const fn of handlers[name] || []) fn({detail}); },
    replaceChildren() { this.children = []; }, appendChild(child) { this.children.push(child); },
    setCustomValidity(message) { this.validationMessage = message; }, focus() {},
    showModal() { this.open = true; this.openCount = (this.openCount || 0) + 1; },
    close() { this.open = false; },
  };
}
function setup(address = false, activityStep = false, storage = new Map(), loginReady = true) {
  const ids = Object.fromEntries(['claude-wizard', 'wizard-save', 'wizard-next', 'wizard-exit',
    'token-state', 'replace-token', 'token-editor', 'verification-state', 'verification-checks',
    'verification-events', 'wizard-log', 'wizard-copy', 'verify-address'].map(id => [id, element()]));
  if (activityStep) for (const id of ['activity-dialog', 'activity-review', 'activity-dismiss',
    'activity-accept', 'activity-reject', 'activity-evidence', 'activity-summary', 'activity-description', 'activity-error', 'activity-progress']) ids[id] = element();
  if (activityStep === 4) for (const id of ['finish-reason', 'wizard-complete', 'wizard-complete-attempt']) ids[id] = element();
  const page = ids['claude-wizard']; page.dataset = {client: 'client-a', step: '1'}; page.isConnected = true;
  page.dataset.loginReady = String(loginReady);
  const form = ids['wizard-save'], token = element(), submit = element();
  form.elements = {api_key: token}; form.checkValidity = () => !token.validationMessage;
  if (address) {
    const origin = element(), confirm = element();
    origin.value = 'https://rag.example.com'; confirm.checked = true;
    form.elements = {origin, confirm}; form.dataset.savedOrigin = origin.value;
    page.dataset.step = '2';
  }
  form.reportValidity = form.checkValidity; form.querySelector = () => submit;
  if (activityStep) { page.dataset.step = activityStep === 4 ? '4' : '3'; delete ids['wizard-save']; }
  form.requestSubmit = () => { form.submitted = true; };
  ids['wizard-next'].dataset.url = '/next';
  const document = {getElementById: id => ids[id], createElement: element, activeElement: null};
  let evidence = {maximum: 2, status: 'pending', checks: [], events: {}, message: 'log A'};
  let callback;
  const location = {href: ''};
  const requests = [];
  let decisionOK = true;
  let pendingDecision, holdDecision = false, controller;
  runInNewContext(readFileSync(join(__dirname, '../console/static/chat_wizard.js'), 'utf8'), {
    document, location, URLSearchParams,
    AbortSignal: {timeout: () => { controller = new AbortController(); return controller.signal; }},
    sessionStorage: {getItem: key => storage.get(key), setItem: (key, value) => storage.set(key, value)},
    fetch: async (url, options) => {
      requests.push({url, options});
      if (url.endsWith('/track')) return {ok: true, json: async () => ({tracking: true})};
      if (url.endsWith('/activity')) {
        if (holdDecision) await new Promise((resolve, reject) => {
          pendingDecision = resolve;
          options.signal.addEventListener('abort', () => reject(options.signal.reason), {once: true});
        });
        return {ok: decisionOK, json: async () => ({confirmed: options.body.get('decision') === 'accept'})};
      }
      return {ok: !evidence.unavailable, json: async () => evidence};
    },
    setTimeout: fn => { callback = fn; },
  });
  return {ids, form, token, submit, document, location, requests, failDecision() { decisionOK = false; },
    holdDecision() { holdDecision = true; }, releaseDecision() { pendingDecision(); },
    timeoutDecision() { controller.abort(new DOMException('Timed out', 'TimeoutError')); },
    async poll(next) { evidence = next || evidence; await callback(); },
    async settled() { await new Promise(resolve => setImmediate(resolve)); }};
}

// Keep the verified continuation path usable when optional login guidance cannot be
// loaded.
test('login configuration warning does not stop tracking or verified Next', async () => {
  const ui = setup(false, true, new Map(), false);
  await ui.settled();
  assert.ok(ui.requests.some(request => request.url.endsWith('/track')));
  await ui.poll({maximum: 4, status: 'verified', login_ready: false, checks: [], events: {}, message: ''});
  assert.equal(ui.ids['wizard-next'].disabled, false);
});

// Require the operator to save an edited setup before proceeding on the basis of
// earlier evidence.
test('dirty inputs block Next even when polling reports success', async () => {
  const ui = setup(); await ui.settled();
  assert.equal(ui.ids['wizard-next'].disabled, false);
  ui.token.value = 'pasted-token'; ui.form.emit('input');
  await ui.poll();
  assert.equal(ui.token.value, 'pasted-token');
  assert.equal(ui.ids['wizard-next'].disabled, true);
  ui.ids['wizard-exit'].emit('click');
  assert.equal(ui.form.submitted, true);
  assert.equal(ui.location.href, '');
});

const candidateEvidence = (attempt = 'attempt-a', event = 'event-a') => ({maximum: 3, status: 'pending',
  checks: [], events: {}, message: '', attempt,
  activity: {id: event, operation: 'tools/list', at: '2026-10-31T03:00:00Z'}});

// The finish action submits the attempt that passed verification.
test('Finish follows the current checks and submits their attempt', async () => {
  const ui = setup(false, 4); await ui.settled();
  assert.equal(ui.ids['wizard-complete'].disabled, true);
  const evidence = {...candidateEvidence(), maximum: 4, activity: null, document_delivered: true,
    complete_allowed: true, next_action: 'Confirm your document', events: {document: {at: '2026-10-31T03:00:00Z'}}};
  await ui.poll(evidence);
  assert.equal(ui.ids['wizard-complete'].disabled, false);
  assert.equal(ui.ids['wizard-complete-attempt'].value, 'attempt-a');
  assert.equal(ui.ids['finish-reason'].textContent, 'Confirm your document');
  await ui.poll({unavailable: true});
  assert.equal(ui.ids['wizard-complete'].disabled, true);
  assert.equal(ui.ids['wizard-complete-attempt'].value, '');
  assert.match(ui.ids['verification-state'].textContent, /Cannot refresh verification/);
  await ui.poll({...evidence, attempt: 'new-attempt', complete_allowed: false, next_action: 'Test the new attempt'});
  assert.equal(ui.ids['wizard-complete-attempt'].value, '');
  assert.equal(ui.ids['finish-reason'].textContent, 'Test the new attempt');
  assert.equal(ui.ids['wizard-complete'].disabled, true);
});

// Tie automatic display to the attempt so polling cannot repeatedly take focus.
test('activity dialog opens once per attempt, survives polling, and can be reopened explicitly', async () => {
  const storage = new Map(), ui = setup(false, true, storage); await ui.settled();
  assert.equal(ui.requests.filter(r => r.url.endsWith('/track')).length, 1);
  await ui.poll(candidateEvidence());
  const dialog = ui.ids['activity-dialog'];
  assert.equal(dialog.open, true); assert.equal(dialog.openCount, 1);
  await ui.poll(); assert.equal(dialog.openCount, 1);
  ui.ids['activity-dismiss'].emit('click'); await ui.poll();
  assert.equal(dialog.open, false);
  assert.equal(ui.ids['activity-evidence'].hidden, false);
  assert.equal(ui.ids['wizard-next'].disabled, true);
  ui.ids['activity-review'].emit('click'); assert.equal(dialog.open, true);
  const reloaded = setup(false, true, storage); await reloaded.settled();
  await reloaded.poll(candidateEvidence());
  assert.notEqual(reloaded.ids['activity-dialog'].open, true);
  await reloaded.poll(candidateEvidence('attempt-b'));
  assert.equal(reloaded.ids['activity-dialog'].open, true);
});

// Bind the confirmation request to the evidence the operator saw and wait for the
// server to accept it.
test('accept uses event and attempt IDs; Next waits for server verification', async () => {
  const ui = setup(false, true); await ui.settled(); await ui.poll(candidateEvidence());
  ui.ids['activity-accept'].emit('click'); await ui.settled();
  const request = ui.requests.find(r => r.url.endsWith('/activity'));
  assert.equal(request.options.body.get('attempt'), 'attempt-a');
  assert.equal(request.options.body.get('event'), 'event-a');
  assert.equal(request.options.body.get('decision'), 'accept');
  assert.equal(ui.ids['activity-dialog'].open, false);
  assert.equal(ui.ids['wizard-next'].disabled, true);
  await ui.poll({...candidateEvidence(), maximum: 4, status: 'verified', activity: null});
  assert.equal(ui.ids['wizard-next'].disabled, false);
  assert.equal(ui.location.href, '');
});

// Disable duplicate submissions during a slow request and dismiss the dialog once
// confirmation succeeds.
test('slow confirmation shows busy feedback, ignores repeated clicks, and closes on success', async () => {
  const ui = setup(false, true); await ui.settled(); await ui.poll(candidateEvidence());
  ui.holdDecision(); ui.ids['activity-accept'].emit('click');
  assert.equal(ui.ids['activity-dialog'].dataset.busy, 'true');
  assert.equal(ui.ids['activity-dialog'].ariaBusy, 'true');
  assert.equal(ui.ids['activity-progress'].textContent, 'Saving confirmation…');
  for (const id of ['activity-accept', 'activity-reject', 'activity-dismiss']) assert.equal(ui.ids[id].disabled, true);
  for (let n = 0; n < 12; n++) ui.ids['activity-accept'].emit('click');
  assert.equal(ui.requests.filter(r => r.url.endsWith('/activity')).length, 1);
  await ui.poll(candidateEvidence());
  assert.equal(ui.ids['activity-dialog'].open, true);
  ui.releaseDecision(); await ui.settled();
  assert.equal(ui.ids['activity-dialog'].open, false);
  assert.equal(ui.ids['activity-dialog'].ariaBusy, 'false');
  assert.equal(ui.ids['activity-progress'].textContent, '');
});

// Allow a retry after a transport timeout without reporting an unverified save
// outcome.
test('timed out confirmation restores controls without claiming it failed to save', async () => {
  const ui = setup(false, true); await ui.settled(); await ui.poll(candidateEvidence());
  ui.holdDecision(); ui.ids['activity-accept'].emit('click');
  ui.timeoutDecision(); await ui.settled();
  assert.equal(ui.ids['activity-dialog'].open, true);
  assert.equal(ui.ids['activity-dialog'].dataset.busy, 'false');
  assert.equal(ui.ids['activity-accept'].disabled, false);
  assert.match(ui.ids['activity-error'].textContent, /may have been saved/);
  await ui.poll({...candidateEvidence(), maximum: 4, activity: null});
  assert.equal(ui.ids['activity-dialog'].open, false);
});

// After a rejection, keep listening for new activity without reopening the dialog
// automatically.
test('rejection waits for another request without another automatic popup', async () => {
  const ui = setup(false, true); await ui.settled(); await ui.poll(candidateEvidence());
  ui.ids['activity-reject'].emit('click'); await ui.settled();
  assert.equal(ui.requests.at(-1).options.body.get('decision'), 'reject');
  await ui.poll(candidateEvidence('attempt-a', 'event-b'));
  assert.equal(ui.ids['activity-dialog'].open, false);
  assert.equal(ui.ids['activity-evidence'].hidden, false);
  ui.ids['activity-review'].emit('click');
  ui.failDecision(); ui.ids['activity-accept'].emit('click'); await ui.settled();
  assert.match(ui.ids['activity-error'].textContent, /Could not confirm/);
  assert.equal(ui.ids['wizard-next'].disabled, true);
  await ui.poll({...candidateEvidence('attempt-b'), activity: null});
  assert.equal(ui.ids['activity-dialog'].open, false);
});

// Normalize only the outer whitespace of a pasted token so malformed token interiors
// cannot be submitted.
test('pasted token rejects internal whitespace but permits trimmed surrounding whitespace', async () => {
  const ui = setup(); await ui.settled();
  ui.token.value = ' abc\ndef '; ui.token.emit('input');
  assert.equal(ui.submit.disabled, true);
  assert.match(ui.token.validationMessage, /You may have pasted Cloudflare’s installation command/);
  ui.token.value = ' \r\nabc-def\t '; ui.token.emit('input');
  assert.equal(ui.submit.disabled, false);
  assert.equal(ui.token.validationMessage, '');
});

// Keep diagnostics readable during polling by preserving the selection and scroll
// position.
test('polling leaves diagnostic selection and scroll intact', async () => {
  const ui = setup(); await ui.settled();
  const log = ui.ids['wizard-log']; log.scrollTop = 42;
  ui.document.activeElement = log;
  await ui.poll({maximum: 2, status: 'pending', checks: [], events: {}, message: 'log B'});
  assert.equal(log.value, 'log A'); assert.equal(log.scrollTop, 42);
  ui.document.activeElement = null; await ui.poll();
  assert.equal(log.value, 'log B'); assert.equal(log.scrollTop, 42);
  assert.equal(ui.ids['wizard-copy'].dataset.copyValue, 'log B');
});

// Invalidate the earlier confirmation only when the proposed address differs from
// the saved address.
test('saved address retains confirmation; changing it requires fresh confirmation', async () => {
  const ui = setup(true); await ui.settled();
  const {origin, confirm} = ui.form.elements;
  assert.equal(confirm.checked, true); assert.equal(confirm.disabled, true);
  assert.equal(ui.ids['verify-address'].textContent, 'Verify Public Address');
  await ui.poll();
  assert.equal(confirm.checked, true);
  origin.value = 'https://new.example.com'; origin.emit('input'); ui.form.emit('input');
  assert.equal(confirm.checked, false); assert.equal(confirm.disabled, false);
  assert.equal(ui.ids['verify-address'].textContent, 'Save and verify public address');
  confirm.checked = true; ui.form.emit('change'); await ui.poll();
  assert.equal(confirm.checked, true);
  origin.value = 'https://another.example.com'; origin.emit('input');
  assert.equal(confirm.checked, false);
  origin.value = ' https://rag.example.com/ '; origin.emit('input');
  assert.equal(confirm.checked, true);
  assert.equal(ui.ids['verify-address'].textContent, 'Verify Public Address');
});

// Continue offering provider-specific suggestions while preserving an explicit user
// edit.
test('picker changes suggested names but preserves a custom name', () => {
  const picker = element();
  const provider = element(), method = element(), name = element(), next = element();
  const localOption = element();
  const remoteOption = element();
  method.querySelector = selector => selector === '[value="local"]' ? localOption : remoteOption;
  picker.elements = {provider, method, name};
  picker.checkValidity = () => !!provider.value && !!method.value && !!name.value;
  runInNewContext(readFileSync(join(__dirname, '../console/static/chat_wizard.js'), 'utf8'), {
    document: {getElementById: id => id === 'client-picker' ? picker : id === 'picker-next' ? next : null},
  });
  provider.value = 'claude'; provider.emit('change');
  assert.equal(localOption.disabled, false);
  method.value = 'cloudflare'; method.emit('change');
  assert.equal(name.value, 'Claude - Cloudflare');
  method.value = 'local'; method.emit('change');
  assert.equal(name.value, 'Claude - Local Windows');
  provider.value = 'openai'; provider.emit('change');
  assert.equal(localOption.disabled, false);
  method.value = 'local'; method.emit('change');
  assert.equal(name.value, 'ChatGPT - Local Windows');
  method.value = 'cloudflare'; method.emit('change');
  assert.equal(name.value, 'ChatGPT - Cloudflare');
  provider.value = 'claude'; provider.emit('change');
  name.value = 'My desktop';
  method.value = 'cloudflare'; method.emit('change');
  assert.equal(name.value, 'My desktop');
  name.value = 'Claude \u2014 Cloudflare';
  method.value = 'local'; method.emit('change');
  assert.equal(name.value, 'Claude - Local Windows');
});
