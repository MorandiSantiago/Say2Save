const assert = require('node:assert/strict');
const fs = require('node:fs');
const { test } = require('node:test');
const vm = require('node:vm');

const source = fs.readFileSync('src/local_meeting_ai/web/static/js/transcript.js', 'utf8');

test('live transcription is an opt-in checkbox in the capture dialog', () => {
  const template = fs.readFileSync('src/local_meeting_ai/web/templates/transcript.html', 'utf8');
  const dialog = template.slice(template.indexOf('id="transcription-dialog"'), template.indexOf('id="postprocess-dialog"'));
  assert.match(dialog, /<label[^>]*for="capture-live-transcription"[^>]*>\s*<input type="checkbox" id="capture-live-transcription">/);
  assert.doesNotMatch(dialog, /<details\b/);

  const { node, state } = workspace(['#capture-advanced']);
  let reset = false;
  node('#transcription-form').reset = () => { reset = true; };
  state.captureStartError = node('#capture-start-error');
  state.startDialog = { showModal() { this.open = true; } };
  state.refreshSources = () => {};
  vm.runInContext(source.slice(source.indexOf('  function openStartDialog('),
    source.indexOf('  function showTranscriptionError(')), state);
  state.openStartDialog();
  assert.equal(reset, true);
  assert.equal(state.startDialog.open, true);
});

test('the initial capture title follows the selected language and preserves explicit titles', () => {
  const state = vm.createContext({
    page: { dataset: { defaultTitle: 'New Transcription 2', defaultTitleEs: 'Nueva transcripción 2' } },
    window: { Meet2Notes: { currentLanguage: 'es' } },
    titleDisplay: {},
    t: key => key,
  });
  vm.runInContext(source.slice(source.indexOf('  function defaultDraftTitle('),
    source.indexOf('  function beginRename(')) + '\nlet draftTitle = defaultDraftTitle();', state);
  assert.equal(vm.runInContext('draftTitle', state), 'Nueva transcripción 2');
  state.setTitle('Título manual');
  assert.equal(state.titleDisplay.textContent, 'Título manual');
  state.window.Meet2Notes.currentLanguage = 'en';
  state.setTitle();
  assert.equal(state.titleDisplay.textContent, 'New Transcription 2');
});

function workspace(missing = []) {
  const nodes = new Map();
  const node = (selector) => {
    if (missing.includes(selector)) return null;
    if (!nodes.has(selector)) {
      const classes = new Set();
      nodes.set(selector, {
        dataset: {}, value: '', checked: false, disabled: false, open: false,
        get valueAsNumber() { return this.value === '' ? NaN : Number(this.value); },
        classList: {
          add: (name) => classes.add(name),
          remove: (name) => classes.delete(name),
          contains: (name) => classes.has(name),
          toggle: (name, state) => state ? classes.add(name) : classes.delete(name),
        },
      });
    }
    return nodes.get(selector);
  };
  const state = vm.createContext({
    document: { querySelector: node },
    postprocessDialog: { showModal() { this.open = true; } },
    preferences: {}, engineCapabilities: {}, noteFormats: [], lastDetail: null,
    aiRebuildDialog: null, meetingSummaries: [], activeTranscriptionId: 1,
    workflowVisible: false, workflowCompleted: false, pendingPostprocessKind: null,
    t: (value) => value, escapeHTML: (value) => String(value),
    audioSources: [], captureCapability: { available: true },
    selectedDevices: { microphone: null, system: null }, expandedSourceKinds: new Set(),
    selectedLiveModes: () => ['microphone'], rememberSelectedDevices() {},
    syncCaptureSelection() {}, scheduleSourcePreview() {},
  });
  for (const [start, end] of [
    ['renderSourceMode', 'selectedLiveModes'],
    ['syncPostprocessSpeakerControls', 'setWorkflowStep'],
    ['selectedMeetingSummary', 'renderSummaryPanel'],
  ]) {
    vm.runInContext(source.slice(source.indexOf(`  function ${start}(`), source.indexOf(`  function ${end}(`)), state);
  }
  return { node, state };
}

test('capture shows the available default and keeps alternative devices expandable', () => {
  const { node, state } = workspace();
  state.audioSources = [
    { id: 'unavailable', kind: 'microphone', name: 'Unavailable', available: false, is_default: true },
    { id: 'native', kind: 'microphone', name: 'Native', is_default: true },
    { id: 'usb', kind: 'interface', name: 'USB' },
    { id: 'loopback', kind: 'system', name: 'Loopback' },
  ];
  state.renderSourceMode();
  const list = node('#native-source-list');
  assert.match(list.innerHTML, /value="native"\s+checked/);
  assert.match(list.innerHTML, /aria-expanded="false"/);
  assert.doesNotMatch(list.innerHTML, /value="(?:unavailable|loopback)"/);

  state.selectedDevices.microphone = 'usb';
  state.expandedSourceKinds.add('microphone');
  state.renderSourceMode();
  assert.match(list.innerHTML, /value="usb"\s+checked/);
  assert.match(list.innerHTML, /aria-expanded="true"/);

  state.audioSources = state.audioSources.filter((device) => device.id !== 'usb');
  state.renderSourceMode();
  assert.match(list.innerHTML, /value="native"\s+checked/);
  assert.doesNotMatch(list.innerHTML, /data-toggle-source-options/);
});

test('Say2Save finishes capture and import with summary controls absent', () => {
  const { node, state } = workspace([
    '#postprocess-summary', '#postprocess-summary-option', '#postprocess-summary-template',
  ]);
  for (const kind of ['live', 'import']) {
    state.openPostprocessOptions(kind);
    const options = state.selectedPostprocessOptions();
    assert.equal(options.diarization, true);
    assert.equal(options.summary, false);
    assert.equal(options.summary_template_id, null);
    assert.equal(node('#postprocess-final-pass').checked, true);
  }
});

test('saved completed notes remain selectable when a later attempt failed', () => {
  const { state } = workspace();
  state.meetingSummaries = [
    { id: 1, transcription_id: 1, status: 'failed' },
    { id: 2, transcription_id: 2, status: 'completed' },
  ];
  assert.equal(state.selectedMeetingSummary().id, 2);
  state.meetingSummaries.push({ id: 3, transcription_id: 1, status: 'completed' });
  assert.equal(state.selectedMeetingSummary().id, 3);
});

test('finishing keeps a final pass and speaker identification while notes require opt-in', () => {
  const { node, state } = workspace();
  const notes = node('#postprocess-summary');
  state.preferences.summary_engine = { provider: 'disabled' };
  state.openPostprocessOptions('live');
  assert.equal(node('#postprocess-advanced').open, false);
  assert.equal(node('#postprocess-final-pass').checked, true);
  assert.equal(node('#postprocess-options-start').textContent, 'postprocess.finish');
  assert.equal(notes.disabled, true);
  assert.equal(node('#postprocess-summary-option').classList.contains('hidden'), true);
  notes.checked = true;
  assert.equal(state.selectedPostprocessOptions().summary, false);
  assert.equal(state.selectedPostprocessOptions().speaker_count, null);

  state.preferences.summary_engine.provider = 'remote';
  state.openPostprocessOptions('import');
  assert.equal(node('#postprocess-options-start').textContent, 'postprocess.transcribe_recording');
  assert.equal(node('#postprocess-final-pass').disabled, true);
  assert.equal(node('#postprocess-final-pass').checked, true);
  assert.equal(notes.disabled, false);
  assert.equal(notes.checked, false);
  node('#postprocess-speaker-count').value = '3';
  assert.equal(state.selectedPostprocessOptions().speaker_count, 3);
  notes.checked = true;
  node('#postprocess-summary-template').value = '7';
  assert.equal(state.selectedPostprocessOptions().summary_template_id, 7);
});

test('standard capture starts without live text and stops directly into final processing', async () => {
  const { node, state } = workspace();
  const sent = [];
  const selected = [];
  let liveOptions = 0;
  Object.assign(state, {
    selectedNativeSources: () => [{ value: 'native' }],
    transcriptionOptions: () => ({}),
    api: async (_url, request) => {
      const body = JSON.parse(request.body);
      sent.push(body.live_transcription);
      return { meeting_id: 1, transcription_id: body.live_transcription ? 7 : null };
    },
    page: node('#page'),
    setTitle() {},
    setLiveState() {},
    window: { history: { replaceState() {} } },
    toast() {},
    selectTranscription: (id) => selected.push(id),
    finalizeLiveCapture: (options, final) => {
      assert.equal(final, true);
      assert.equal(options.diarization, true);
      assert.equal(options.summary, false);
    },
    openPostprocessOptions: () => { ++liveOptions; },
  });
  for (const [start, end] of [
    ['startNativeCapture', 'startImportedTranscription'],
    ['stopCapture', 'finalizeLiveCapture'],
  ]) {
    vm.runInContext(source.slice(source.indexOf(`  async function ${start}(`),
      source.indexOf(`  async function ${end}(`)), state);
  }
  await state.startNativeCapture();
  assert.equal(state.activeTranscriptionId, null);
  await state.stopCapture();
  assert.equal(liveOptions, 0);

  node('#capture-live-transcription').checked = true;
  await state.startNativeCapture();
  await state.stopCapture();
  assert.deepEqual(sent, [false, true]);
  assert.deepEqual(selected, [7]);
  assert.equal(liveOptions, 1);
});

test('a saved capture with only failed versions can be processed again', () => {
  const { state } = workspace();
  Object.assign(state, {
    currentMeeting: { source_type: 'manual' }, captureSession: null,
    recordings: [{ role: 'original' }], versions: [{ status: 'failed' }],
    audioWasDeleted: () => false,
  });
  vm.runInContext(source.slice(source.indexOf('  function canTranscribeSavedRecording('),
    source.indexOf('  function renderLoadError(')), state);
  assert.equal(state.canTranscribeSavedRecording(), true);
  state.versions.push({ status: 'running' });
  assert.equal(state.canTranscribeSavedRecording(), false);
});

test('a failed transcription keeps its partial text alongside the retry action', async () => {
  const { node, state } = workspace();
  const inserted = [];
  Object.assign(state, {
    transcriptRenderGeneration: 0, captureSession: null, searchSegmentId: null,
    currentMeeting: {}, recordings: [{ role: 'original' }], versions: [{ status: 'failed' }],
    audioWasDeleted: () => false,
    segmentContainer: {
      setAttribute() {}, removeAttribute() {}, replaceChildren() {},
      insertAdjacentHTML: (_where, html) => inserted.push(html),
    },
    Meet2Notes: { t: (key) => key },
    setTitle() {}, renderMeetingResults() {}, formatTimestamp: () => '0:00',
    applySearch() {}, applyAudioAvailability() {}, configureAudio() {}, yieldToBrowser() {},
  });
  for (const [start, end] of [
    ['  async function renderTranscript(', '  function renderMeetingResults('],
    ['  function canTranscribeSavedRecording(', '  function renderLoadError('],
  ]) {
    vm.runInContext(source.slice(source.indexOf(start), source.indexOf(end)), state);
  }
  node('#transcript-speaker-filter').value = 'all';
  await state.renderTranscript({
    transcription: { status: 'failed', title: 'Test', model: 'small' },
    segments: [{ id: 1, segment_index: 0, speaker_id: null, is_final: false, text: 'Texto parcial.' }],
  });
  assert.match(inserted.join(''), /data-transcribe-import/);
  assert.match(inserted.join(''), /Texto parcial\./);
});
