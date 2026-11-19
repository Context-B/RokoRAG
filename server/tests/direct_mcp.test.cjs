const {test} = require('node:test');
const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const {runInNewContext} = require('node:vm');
const {join} = require('node:path');

function harness() {
  const handlers = () => ({listeners: {}, addEventListener(event, fn) { this.listeners[event] = fn; }});
  const classes = new Set();
  const save = {disabled: true, classList: {toggle(name, on) { on ? classes.add(name) : classes.delete(name); }}};
  const form = {...handlers(), values: {enabled: 'on'}, dataset: {}, querySelector: () => save};
  const code = {...handlers(), value: ''};
  const confirmation = {checked: false};
  const approve = {disabled: true};
  const fieldset = {disabled: true};
  const approval = {...handlers(), elements: {code, confirm: confirmation}, querySelector: selector => selector === 'button' ? approve : fieldset};
  const refresh = {...handlers(), disabled: false}, copy = handlers();
  const title = {}, detail = {}, copied = {}, url = {textContent: 'https://example.com/mcp'};
  const nodes = {'#direct-approval': approval, '#direct-refresh': refresh, '#direct-copy': copy,
    '#direct-status-title': title, '#direct-status-detail': detail, '#direct-copy-status': copied, '#direct-url': url};
  const page = {isConnected: true, querySelector: id => nodes[id], querySelectorAll: selector => selector === '.dirty-form' ? [form] : []};
  let timer, response = {title: 'Enabled', detail: 'Ready', ready: true}, fetchError = false, clipboard;
  runInNewContext(readFileSync(join(__dirname, '../console/static/direct_mcp.js'), 'utf8'), {
    document: {getElementById: () => page}, URLSearchParams, Date,
    FormData: class { constructor(f) { return Object.entries(f.values); } },
    navigator: {clipboard: {writeText: async value => { clipboard = value; }}},
    fetch: async () => { if(fetchError) throw Error(); return {ok: true, json: async () => response}; },
    setTimeout: callback => { timer = callback; return 1; }, clearTimeout: () => {},
  });
  return {form, save, classes, code, confirmation, approval, approve, fieldset, refresh, copy, title, detail, copied, page,
    poll: () => timer(), fail: () => { fetchError = true; }, get clipboard() { return clipboard; }};
}

// Signal that a save is needed only while the current form differs from persisted
// settings.
test('Save becomes primary only while settings differ from the saved values', () => {
  const h = harness();
  assert.equal(h.save.disabled, true);
  delete h.form.values.enabled;
  h.form.listeners.change();
  assert.equal(h.save.disabled, false);
  assert.equal(h.classes.has('bg-blue-700'), true);
  h.form.values.enabled = 'on';
  h.form.listeners.change();
  assert.equal(h.save.disabled, true);
  assert.equal(h.classes.has('bg-blue-700'), false);
});

// Protect unsaved settings and approval input from polling, and stop trusting status
// when it is unavailable.
test('status polling preserves edits and approval code, and fails closed when unavailable', async () => {
  const h = harness();
  h.form.values.name = 'unsaved name';
  h.code.value = ' \t' + 'a'.repeat(32) + '\n';
  h.approval.listeners.input();
  assert.equal(h.approve.disabled, true);
  h.confirmation.checked = true;
  h.approval.listeners.change();
  assert.equal(h.approve.disabled, false);
  h.code.listeners.blur();
  assert.equal(h.code.value, 'a'.repeat(32));
  await h.poll();
  assert.equal(h.title.textContent, 'Enabled');
  assert.equal(h.fieldset.disabled, false);
  assert.equal(h.code.value, 'a'.repeat(32));
  assert.equal(h.form.values.name, 'unsaved name');
  h.fail();
  await h.refresh.listeners.click();
  assert.equal(h.title.textContent, 'Unable to confirm access');
  assert.equal(h.fieldset.disabled, true);
  assert.equal(h.form.values.name, 'unsaved name');
  h.confirmation.checked = false;
  h.approval.listeners.change();
  assert.equal(h.approve.disabled, true);
});

// Copy the advertised endpoint without surrounding page text and tear down polling
// when the page is left.
test('copy uses only the endpoint text; polling stops after navigating away', async () => {
  const h = harness();
  await h.copy.listeners.click();
  assert.equal(h.clipboard, 'https://example.com/mcp');
  assert.equal(h.copied.textContent, 'Copied');
  h.page.isConnected = false;
  await h.poll();
  assert.equal(h.title.textContent, undefined);
});
