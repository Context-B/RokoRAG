const {test} = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');
const fs = require('node:fs');
const path = require('node:path');
const script = fs.readFileSync(path.join(__dirname, '../console/static/token_fields.js'), 'utf8');
function setup(clipboard = true) {
  const handlers = {}, copied = [];
  const document = {addEventListener(name, handler) { handlers[name] = handler; },
    createElement() { return {setAttribute() {}, focus() { this.focused = true; }, select() { this.selected = true; }}; }};
  const window = {getSelection() { return {isCollapsed: true}; }};
  vm.runInNewContext(script, {document, window, Event: class {}, setTimeout: fn => fn(),
    navigator: clipboard ? {clipboard: {writeText: async text => copied.push(text)}} : {}});
  return {handlers, copied, document, window};
}
// Trim visible token inputs while preserving the exact content of passwords and
// hidden fields.
test('pasted tokens trim surrounding whitespace but passwords and hidden tokens do not', () => {
  const {handlers} = setup();
  for (const name of ['api_key', 'client_secret', 'managedSecret', 'secret', 'code', 'tunnel_id']) {
    const field = {name, value: ' \tvalue\n', dispatchEvent() {}};
    handlers.paste({target: field});
    assert.equal(field.value, 'value');
  }
  for (const field of [{name: 'local_password'}, {name: 'code', type: 'hidden'}]) {
    field.value = ' password ';
    handlers.blur({target: field});
    assert.equal(field.value, ' password ');
  }
});
for (const available of [true, false]) {
  // Exercise both the browser clipboard API and its fallback for the same copy
  // control.
  test(`copy button supports clipboard available=${available}`, async () => {
    const {handlers, copied} = setup(available);
    const status = {}, group = {querySelector: name => name === '[data-copy-status]' ? status : null,
      appendChild(field) { this.field = field; }};
    const button = {dataset: {copyValue: ' tunnel_123 '}, closest: () => group};
    await handlers.click({target: {closest: () => button}});
    if (available) assert.deepEqual(copied, ['tunnel_123']);
    else {
      assert.equal(group.field.value, 'tunnel_123');
      assert.equal(group.field.focused && group.field.selected, true);
    }
  });
}
// Keep the current text selection stable as status information refreshes.
test('status polling preserves selected values', () => {
  const {handlers, window} = setup();
  window.getSelection = () => ({isCollapsed: false, anchorNode: {}});
  const event = {detail: {target: {contains: node => !!node}, shouldSwap: true,
    requestConfig: {elt: {hasAttribute: name => name === 'data-preserve-copy-selection'}}}};
  handlers['htmx:beforeSwap'](event);
  assert.equal(event.detail.shouldSwap, false);
});

test('selected text does not suppress a user-initiated dialog swap', () => {
  const {handlers, window} = setup();
  window.getSelection = () => ({isCollapsed: false, anchorNode: {}});
  const event = {detail: {target: {contains: node => !!node}, shouldSwap: true,
    requestConfig: {elt: {hasAttribute: () => false}}}};
  handlers['htmx:beforeSwap'](event);
  assert.equal(event.detail.shouldSwap, true);
});
