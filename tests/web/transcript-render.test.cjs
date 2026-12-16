const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const source = fs.readFileSync('src/local_meeting_ai/web/static/js/transcript.js', 'utf8');
const render = source.slice(source.indexOf('  async function renderTranscript('), source.indexOf('  function renderMeetingResults('));
function workspace() {
  const elements = new Map();
  const node = () => ({ value: 'all', textContent: '', classList: { toggle() {} } });
  const state = {
    transcriptRenderGeneration: 0, lastDetail: null, captureSession: null, searchSegmentId: null,
    document: { querySelector: selector => {
      if (!elements.has(selector)) elements.set(selector, node());
      return elements.get(selector);
    } },
    t: key => key, Meet2Notes: { t: key => key }, escapeHTML: text => text,
    formatTimestamp: value => value, setTitle() {}, renderMeetingResults() {},
    visibleSpeakerName: speaker => speaker.display_name,
    applySearch() {}, applyAudioAvailability() {}, configureAudio() {}, batches: [], waits: [],
    segmentContainer: {
      setAttribute() {}, removeAttribute() {},
      replaceChildren() { state.batches = []; },
      insertAdjacentHTML(position, html) { state.batches.push(html); },
    },
    yieldToBrowser: () => new Promise(resolve => state.waits.push(resolve)),
  };
  vm.createContext(state);
  vm.runInContext(render, state);
  return state;
}
const detail = (count, prefix) => ({ transcription: { model: 'small', language: 'en' },
  speakers: [], segments: Array.from({ length: count }, (_, id) => ({ id, text: `${prefix}${id}`,
    speaker_id: null, start_ms: id * 1000, segment_index: id, is_final: true })) });

test('long transcript yields while rendering and replacing it cancels remaining old rows', async () => {
  const state = workspace();
  const oldRender = state.renderTranscript(detail(1247, 'OLD'));
  assert.equal(state.batches.length, 1);
  assert.equal((state.batches[0].match(/<article/g) || []).length, 40);
  const newRender = state.renderTranscript(detail(2, 'NEW'));
  state.waits.splice(0).forEach(resolve => resolve());
  await Promise.all([oldRender, newRender]);
  assert.equal(state.batches.length, 1);
  assert.match(state.batches[0], /NEW1/);
  assert.doesNotMatch(state.batches[0], /OLD/);
});

test('only finalized segments offer a speaker selector and display their saved choice', async () => {
  const state = workspace();
  const transcript = detail(3, 'TEXT');
  transcript.transcription.status = 'completed';
  transcript.speakers = [{ id: 42, display_name: 'Confirmed voice' }];
  transcript.segments[1].speaker_id = 42;
  transcript.segments[2].is_final = false;
  const rendering = state.renderTranscript(transcript);
  state.waits.splice(0).forEach(resolve => resolve());
  await rendering;
  const rows = state.batches[0].split('<article').slice(1);
  assert.match(rows[0], /data-segment-speaker=""/);
  assert.match(rows[0], /<option value="" selected>/);
  assert.match(rows[1], /<option value="42" selected>Confirmed voice<\/option>/);
  assert.doesNotMatch(rows[2], /data-segment-speaker/);
});

test('speaker playback uses the corrected ranges served by the API', async () => {
  const script = source.slice(source.indexOf('  async function playAllSpeakerFragments('),
    source.indexOf('  function markdownToPlainText('));
  const state = {
    activeTranscriptionId: 3, speakerPlaybackRequest: 0,
    audio: { getAttribute: () => '/audio', play: async () => {} },
    stopAudioPlayback() { state.speakerPlaybackRequest += 1; },
    setAudioPlaybackButton() {},
    api: async (url) => {
      assert.equal(url, '/api/transcriptions/3/speakers/42/audio-ranges');
      return [{ start_ms: 700, end_ms: 1500 }];
    },
  };
  vm.createContext(state);
  vm.runInContext(script, state);
  await state.playAllSpeakerFragments(42, {});
  assert.equal(state.audio.currentTime, 0.7);
  assert.equal(state.audioStopAtSeconds, 1.5);
});

test('seeking uses the selected version recording even when a newer WAV exists', () => {
  const script = source.slice(source.indexOf('  function playbackRecording('),
    source.indexOf('  function configureAudio('));
  const state = {
    activeTranscriptionId: 4,
    lastDetail: { transcription: {
      id: 4, diarization_recording_id: 2, normalized_recording_id: 1,
    } },
    recordings: [1, 2, 3].map(id => ({ id, role: 'normalized' })),
    audioWasDeleted: () => false,
  };
  vm.createContext(state);
  vm.runInContext(script, state);
  assert.equal(state.playbackRecording().id, 2);
  state.lastDetail.transcription.diarization_recording_id = null;
  assert.equal(state.playbackRecording().id, 1);
  state.lastDetail.transcription.normalized_recording_id = null;
  assert.equal(state.playbackRecording().id, 3);
});
