const assert = require('node:assert/strict');
const fs = require('node:fs');
const { test } = require('node:test');
const vm = require('node:vm');

const source = fs.readFileSync('src/local_meeting_ai/web/static/js/settings.js', 'utf8');

function setup(matcher) {
  const nodes = new Map();
  const requests = [];
  const select = { value: matcher.embedding_model };
  const context = {
    $: (selector) => {
      if (selector === '#voice-recognition-model') return select;
      if (!nodes.has(selector)) nodes.set(selector, {});
      return nodes.get(selector);
    },
    latestCapabilities: { diarization: { speaker_profile_matcher: matcher } },
    t: (key, args) => args ? `${key}: ${args.file}` : key,
    toast() {},
    URLSearchParams,
    api: async (route, options) => {
      requests.push({ route, options });
      return { model_file: matcher.model_file };
    },
    refreshEngineCapability: async () => {},
  };
  const start = source.indexOf('  let preparingVoiceRecognition');
  const end = source.indexOf('  async function runtimeAction', start);
  const handlers = new Map();
  const find = context.$;
  context.$ = (selector) => {
    const node = find(selector);
    node.addEventListener = (event, handler) => handlers.set(`${selector}:${event}`, handler);
    return node;
  };
  vm.runInNewContext(
    source.slice(start, end) + '\nrenderVoiceRecognition(latestCapabilities.diarization.speaker_profile_matcher);',
    context,
  );
  return { select, nodes, requests, handlers };
}

test('status reports the effective weight separately and blocks an unsaved choice', () => {
  const ui = setup({
    embedding_model: '3d-speaker', model_file: '3d-weight.onnx', available: true, installed: true,
  });
  const status = ui.nodes.get('#voice-recognition-status');
  const prepare = ui.nodes.get('#voice-recognition-prepare');
  assert.equal(prepare.disabled, false);
  assert.match(status.textContent, /installed: 3d-weight\.onnx/);
  ui.select.value = 'nemo-titanet';
  ui.handlers.get('#voice-recognition-model:change')();
  assert.equal(prepare.disabled, true);
  assert.match(status.textContent, /save_first: 3d-weight\.onnx/);
});

test('verifies the saved local weight without download and keeps browser origin options', async () => {
  const ui = setup({
    embedding_model: 'nemo-titanet', model_file: 'nemo_en_titanet_small.onnx',
    available: true, installed: true,
  });
  await ui.handlers.get('#voice-recognition-prepare:click')();
  const [request] = ui.requests;
  assert.match(request.route, /expected_model=nemo-titanet&download=false$/);
  assert.equal(request.options.method, 'POST');
  assert.equal(request.options.mode, 'same-origin');
  assert.equal(request.options.referrerPolicy, 'same-origin');
});
