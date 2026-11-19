const {test} = require('node:test');
const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const {runInNewContext} = require('node:vm');
const {join} = require('node:path');
const settled = () => new Promise(resolve => setImmediate(resolve));
function element() {
  const handlers = {};
  return {value: '', textContent: '', checked: false, disabled: false, hidden: true,
    addEventListener(name, fn) { handlers[name] = fn; },
    emit(name) { return handlers[name]?.({preventDefault() {}}); },
    focus() { this.focused = true; }, select() { this.selected = true; },
    setCustomValidity(value) { this.invalid = value; }};
}
function documentTab() {
  const ids = Object.fromEntries(['approval-code', 'approval-status', 'approval-restart', 'copy-code', 'copy-status'].map(id => [id, element()]));
  ids['approval-code'].value = 'A'.repeat(32);
  let response = {state: 'waiting'}, available = true, callback, redirects = [], copies = [];
  runInNewContext(readFileSync(join(__dirname, '../app/api/routes/browser_approval.js'), 'utf8'), {
    document: {getElementById: id => ids[id]},
    navigator: {clipboard: {writeText: async value => { copies.push(value); }}},
    fetch: async () => ({ok: available, json: async () => response}),
    location: {replace: path => redirects.push(path)}, setTimeout: fn => { callback = fn; }});
  return {ids, redirects, copies,
    async poll(value, ok = true) { response = value; available = ok; const next = callback; callback = null; await next(); },
    pending: () => !!callback};
}
// Keep in-progress entry intact when the approval tab refreshes or the status
// endpoint is temporarily unavailable.
test('document tab preserves code and selection through polling and temporary failures', async () => {
  const ui = documentTab(); await settled();
  ui.ids['approval-code'].select();
  await ui.ids['copy-code'].emit('click');
  assert.equal(ui.copies[0], 'A'.repeat(32));
  await ui.poll({}, false);
  assert.match(ui.ids['approval-status'].textContent, /retrying automatically/);
  assert.equal(ui.ids['approval-code'].value, 'A'.repeat(32));
  assert.equal(ui.ids['approval-code'].selected, true);
  await ui.poll({state: 'waiting'});
  assert.match(ui.ids['approval-status'].textContent, /Waiting for approval/);
  await ui.poll({state: 'approved', redirect: '/d/11111111-1111-1111-1111-111111111111'});
  assert.deepEqual(ui.redirects, ['/d/11111111-1111-1111-1111-111111111111']);
  assert.equal(ui.pending(), false);
});
// End the polling loop at expiry while restricting navigation to expected
// destinations.
test('expiry stops polling and offers a new code; arbitrary redirects never navigate', async () => {
  const ui = documentTab(); await settled();
  await ui.poll({state: 'approved', redirect: 'https://untrusted.example/'});
  assert.deepEqual(ui.redirects, []); assert.equal(ui.pending(), true);
  await ui.poll({state: 'expired'});
  assert.equal(ui.ids['approval-restart'].hidden, false);
  assert.equal(ui.pending(), false);
  assert.equal(ui.ids['approval-code'].value, 'A'.repeat(32));
});

function approvalForm() {
  const code = element(), confirm = element(), button = element(), status = element(), form = element();
  form.elements = {code, confirm, csrf_token: {value: 'csrf-test'}};
  form.action = '/approve'; form.querySelector = () => button;
  form.checkValidity = () => !!code.value.trim() && !code.invalid && confirm.checked;
  form.reportValidity = form.checkValidity;
  let response = {approved: true, message: 'Browser approved.'}, ok = true;
  const requests = [];
  runInNewContext(readFileSync(join(__dirname, '../console/static/browser_approval.js'), 'utf8'), {
    document: {getElementById: id => id === 'browser-approval-form' ? form : status}, URLSearchParams,
    fetch: async (url, options) => { requests.push({url, options}); return {ok, json: async () => response}; }});
  return {form, code, confirm, button, status, requests,
    result(value, success) { response = value; ok = success; }};
}
// Check the distinction between harmless outer whitespace and an invalid code, and
// require CSRF on submission.
test('approval trims codes, rejects internal whitespace, and sends administrator CSRF', async () => {
  const ui = approvalForm();
  ui.code.value = 'a'.repeat(16) + ' ' + 'b'.repeat(16); ui.confirm.checked = true; ui.form.emit('input');
  assert.equal(ui.button.disabled, true);
  ui.code.value = ' \n' + 'ab'.repeat(16) + '\t '; ui.form.emit('input');
  assert.equal(ui.button.disabled, false);
  await ui.form.emit('submit');
  assert.equal(ui.requests[0].options.body.get('code'), 'AB'.repeat(16));
  assert.equal(ui.requests[0].options.headers['X-CSRF-Token'], 'csrf-test');
  assert.equal(ui.button.disabled, true); assert.equal(ui.code.value, '');
  assert.equal(ui.status.textContent, 'Browser approved.');
});
// Leave a failed submission editable so the administrator can retry with the same
// code.
test('failed approval keeps the code and permits a retry', async () => {
  const ui = approvalForm(); ui.code.value = 'A'.repeat(32); ui.confirm.checked = true; ui.form.emit('input');
  ui.result({error: 'Native is unavailable. Retry.'}, false); await ui.form.emit('submit');
  assert.match(ui.status.textContent, /Native/);
  assert.equal(ui.code.value, 'A'.repeat(32)); assert.equal(ui.button.disabled, false);
  ui.result({approved: true, message: 'Browser approved.'}, true); await ui.form.emit('submit');
  assert.equal(ui.code.value, '');
});
