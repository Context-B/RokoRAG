const {test} = require('node:test');
const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const {runInNewContext} = require('node:vm');
const {join} = require('node:path');

function element() {
  const handlers = {};
  return {value: '', textContent: '', dataset: {}, checked: false, disabled: false,
    classList: {toggle() {}}, setAttribute() {},
    addEventListener(n, fn) { handlers[n] = fn; }, emit(n) { handlers[n]?.(); }};
}
async function fixture(action='confirm') {
  const ids = Object.fromEntries(['local-claude','local-error','local-status','local-checked',
    'local-activity','local-activity-id','local-confirm','local-refresh','local-copy',
    'local-search','local-document','local-document-confirm'].map(id => [id, element()]));
  const page = ids['local-claude'], button = element(), form = element();
  page.isConnected = true; page.dataset.attempt = 'attempt'; page.dataset.base = '/admin/chat-clients/local';
  form.elements = {action: {value:action}}; form.querySelector = () => button;
  page.querySelectorAll = () => [form]; page.querySelector = () => null;
  let next, fail=false;
  let state = {valid:true, ready:true, supported:true, address_ready:true, citations:true, row:{attempt:'attempt'},
    access:{title:'Enabled', detail:'Ready'}, checked_at:'2026-11-02T01:00:00Z', events:{}};
  runInNewContext(readFileSync(join(__dirname,'../console/static/local_claude.js'),'utf8'), {
    document:{getElementById:id=>ids[id]}, window:{htmx:{process(){}}},
    AbortSignal:{timeout(){}}, setTimeout:fn=>{next=fn;}, clearTimeout(){},
    fetch: async()=>{if(fail) throw new Error('Offline'); return {ok:true,json:async()=>state};}
  });
  await new Promise(setImmediate);
  return {ids, button, page, state, async poll(){await next();}, fail(){fail=true;}};
}
// Require observed activity and explicit confirmation, and preserve the confirmation
// through polling.
test('confirmation requires observed activity and checkbox; polling preserves confirmation', async()=>{
  const f = await fixture();
  assert.equal(f.button.disabled,true);
  f.state.events = {activity:{id:'one',subject:'S-1-5-21-1'},activity_time:{at:'2026-11-02T01:00:00Z'}};
  await f.poll(); assert.equal(f.button.disabled,true);
  f.ids['local-confirm'].checked=true; f.page.emit('change');
  assert.equal(f.button.disabled,false);
  await f.poll(); assert.equal(f.button.disabled,false);
  f.state.row.attempt='other'; await f.poll(); assert.equal(f.button.disabled,true);
});
// Gate completion on required delivery evidence and disable it when current status
// cannot be verified.
test('finish needs search, document delivery and confirmation; disabled on refresh failure',async()=>{
  const f=await fixture('complete');
  f.state.events.search={at:'now'}; await f.poll(); assert.equal(f.button.disabled,true);
  f.state.events.document={at:'now'}; await f.poll(); assert.equal(f.button.disabled,true);
  f.ids['local-document-confirm'].checked=true; f.page.emit('change'); assert.equal(f.button.disabled,false);
  f.fail(); await f.poll(); assert.equal(f.button.disabled,true);
  assert.equal(f.ids['local-error'].textContent,'Offline');
});
