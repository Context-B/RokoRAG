const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const template = fs.readFileSync('console/templates/admin/partials/embedding_config.html', 'utf8');

function setup(nodes = {}) {
  const context = {document: {getElementById: id => nodes[id]}, setTimeout, clearTimeout, AbortController};
  context.window = context;
  vm.createContext(context);
  vm.runInContext(template.match(/<script>([\s\S]*)<\/script>/)[1], context);
  return context;
}

// Verify boundary and display behavior for both known and unknown embedding limits.
test('strict threshold, shorthand, unknown limits and hidden advisory', () => {
  const ui = setup(), warning = {};
  for (const [limit, target, visible] of [[479,400,true], [480,400,false], [508,400,false], [300,400,true], [8192,8000,true]]) {
    ui.showEmbeddingCapacityWarning(warning, limit, target);
    assert.equal(warning.hidden, !visible);
  }
  ui.showEmbeddingCapacityWarning(warning, 8192, ui.parseEmbeddingCount('8k'));
  assert.match(warning.textContent, /8000 reference tokens/);
  ui.showEmbeddingCapacityWarning(warning, '', 400);
  assert.match(warning.textContent, /could not be verified/);
  ui.showEmbeddingCapacityWarning(warning, 479, null);
  assert.equal(warning.hidden, true);
});

// Ignore local capacity data that arrives after the selection that requested it has
// changed.
test('local late response cannot overwrite a newly selected model', async () => {
  const first = {dataset: {}}, second = {dataset: {limitRequested: 'true', tokenLimit: '480'}};
  const model = {value: 'first', selectedOptions: [first]};
  const warning = {};
  const nodes = {'local_embedding_model': model, 'local-chunk-warning': warning,
    embedding_route: {value:'local_fastembed'}, chunk_target_tokens: {value:'400'}};
  const ui = setup(nodes);
  let resolve;
  ui.fetch = () => new Promise(done => { resolve = done; });
  ui.updateLocalCapacityWarning(model, 400);
  model.value = 'second'; model.selectedOptions = [second];
  ui.updateLocalCapacityWarning(model, 400);
  assert.equal(warning.hidden, true);
  resolve({ok: true, json: async () => ({max_tokens: 100})});
  await new Promise(setImmediate);
  assert.equal(warning.hidden, true);
  assert.equal(first.dataset.tokenLimit, 100);
});

// Keep capacity diagnostics separate from applying an embedding model.
test('local failure is advisory and has no Apply side effects', async () => {
  const model = {value:'model', selectedOptions:[{dataset:{}}]}, warning = {};
  const apply = {disabled:false};
  const ui = setup({'local_embedding_model':model, 'local-chunk-warning':warning,
    embedding_route:{value:'local_fastembed'}, chunk_target_tokens:{value:'400'},
    'apply-embedding-configuration':apply});
  ui.fetch = async () => { throw new Error('Unavailable'); };
  ui.updateLocalCapacityWarning(model, 400);
  await new Promise(setImmediate);
  assert.match(warning.textContent, /could not be verified/);
  assert.equal(apply.disabled, false);
});
