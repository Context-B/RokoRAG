const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const browser = fs.readFileSync(path.join(__dirname, '../app/api/routes/source_browser.py'), 'utf8');
const native = fs.readFileSync(path.join(__dirname, '../../win-native/src/RokoRAG.Agent.Host/ChatApprovalPage.cs'), 'utf8');
const scripts = [browser.match(/COPY_APPROVAL = """([\s\S]*?)"""/)[1],
    native.match(/<script nonce="[^\n]+">([\s\S]*?)<\/script>/)[1]];
for (const [index, script] of scripts.entries()) {
    for (const available of [true, false]) {
        // Check the copy path with and without the asynchronous clipboard API.
        test(`approval page ${index}: clipboard available=${available}`, async () => {
            let click, copied, focused = false, selected = false;
            const code = {value: 'A'.repeat(32), focus() { focused = true; }, select() { selected = true; }};
            const status = {textContent: ''};
            const document = {getElementById(id) {
                return {'approval-code': code, 'copy-status': status,
                    'copy-code': {addEventListener(event, handler) { assert.equal(event, 'click'); click = handler; }}}[id];
            }};
            const navigator = available ? {clipboard: {async writeText(value) { copied = value; }}} : {};
            vm.runInNewContext(script, {document, navigator});
            await click();
            if (available) {
                assert.equal(copied, code.value);
                assert.equal(status.textContent, 'Code copied.');
            } else {
                assert.equal(focused && selected, true);
                assert.match(status.textContent, /Ctrl\+C/);
            }
        });
    }
}
