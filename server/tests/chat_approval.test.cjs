// SPDX-License-Identifier: GPL-3.0-only
// Copyright (c) 2026 Context B LLC
const {test} = require('node:test');
const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const {runInNewContext} = require('node:vm');
const {join} = require('node:path');

// Keep approval disabled until the operator provides both valid input and explicit
// confirmation.
test('approval requires a valid code and confirmation, including after requests', () => {
  const handlers = {};
  const code = {value: '', get validity() { return {valid: /^[0-9a-fA-F]{32}$/.test(this.value)}; }};
  const confirm = {checked: false};
  const submit = {};
  const continuation = {};
  const form = {elements: {code, confirm}, addEventListener(name, fn) { handlers[name] = fn; }};
  runInNewContext(readFileSync(join(__dirname, '../console/static/chat_approval.js'), 'utf8'), {
    document: {getElementById: id => ({'chat-approval-form': form, 'chat-approve-submit': submit, 'chat-approval-continue': continuation})[id]},
  });
  assert.equal(submit.disabled, true);
  assert.equal(continuation.hidden, true);
  confirm.checked = true;
  handlers.change();
  assert.equal(submit.disabled, true);
  code.value = ' \t' + 'a'.repeat(32) + '\r\n ';
  handlers.input();
  assert.equal(code.value, 'a'.repeat(32));
  assert.equal(submit.disabled, false);
  assert.equal(continuation.hidden, false);
  confirm.checked = false;
  handlers.change();
  assert.equal(submit.disabled, true);
  confirm.checked = true;
  handlers.change();
  handlers['htmx:beforeRequest']();
  assert.equal(submit.disabled, true);
  handlers.input();
  assert.equal(submit.disabled, true);
  code.value = ' \t ';
  handlers['htmx:afterRequest']();
  assert.equal(submit.disabled, true);
  assert.equal(continuation.hidden, true);
  assert.equal(code.value, '');
  code.value = 'a'.repeat(16) + ' ' + 'a'.repeat(16);
  handlers.input();
  assert.equal(submit.disabled, true);
  code.value = 'a'.repeat(33);
  handlers.input();
  assert.equal(submit.disabled, true);
  code.value = 'a'.repeat(32);
  handlers.input();
  assert.equal(submit.disabled, false);
});
