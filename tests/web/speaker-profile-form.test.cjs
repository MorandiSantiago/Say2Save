const assert = require('node:assert/strict');
const fs = require('node:fs');
const { test } = require('node:test');
const vm = require('node:vm');

const source = fs.readFileSync('src/local_meeting_ai/web/static/js/speaker-profile-form.js', 'utf8');

function setup({ recordingSupported = true, upload = async () => {}, confirm = () => false } = {}) {
  const nodes = new Map();
  const requests = [];
  const permission = [];
  const captures = [];
  const timers = new Map();
  const revoked = [];
  const saved = [];
  let now = 0;
  let previewCount = 0;
  let timerCount = 0;

  function element(selector) {
    if (!nodes.has(selector)) {
      nodes.set(selector, Object.assign(new EventTarget(), {
        disabled: false, hidden: false, checked: false, value: '',
        files: [], open: false, textContent: '', src: '',
        click() { this.dispatchEvent(new Event('click')); },
        focus() { document.activeElement = this; },
        showModal() { this.open = true; },
        close() { this.open = false; this.dispatchEvent(new Event('close')); },
        pause() {}, load() {},
        removeAttribute(name) { this[name] = ''; },
      }));
    }
    return nodes.get(selector);
  }

  const field = (name) => element(`#speaker-sample-${name}`);
  const form = element('#speaker-profile-form');
  const dialog = element('#speaker-profile-dialog');
  const modes = [element('file mode'), element('microphone mode')];
  Object.defineProperty(modes, 'value', { get: () => modes[1].checked ? 'microphone' : 'file' });
  form.elements = { name: element('name'), file: element('file'), sample_source: modes };
  form.querySelector = element;
  form.querySelectorAll = () => [element('dismiss')];
  form.reset = () => {
    form.elements.name.value = '';
    form.elements.file.files = [];
    modes[0].checked = true;
    modes[1].checked = false;
  };
  form.addEventListener('speaker-profile:saved', () => saved.push(true));

  const microphone = field('microphone');
  microphone.choices = [];
  microphone.add = (option) => microphone.choices.push(option);
  Object.defineProperty(microphone, 'length', {
    set() { microphone.choices = []; microphone.value = ''; },
  });

  const media = Object.assign(new EventTarget(), {
    async enumerateDevices() {
      return [
        { kind: 'audiooutput', deviceId: 'speaker', label: 'Speaker' },
        { kind: 'audioinput', deviceId: 'usb', label: 'USB microphone' },
      ];
    },
    getUserMedia(constraints) {
      captures.push(constraints);
      return new Promise((resolve, reject) => permission.push({ resolve, reject }));
    },
  });

  class Recorder extends EventTarget {
    static isTypeSupported(type) { return recordingSupported && type === 'audio/webm;codecs=opus'; }
    constructor(stream, { mimeType }) {
      super();
      this.stream = stream;
      this.mimeType = mimeType;
    }
    start() { this.state = 'recording'; }
    stop() {
      this.state = 'inactive';
      queueMicrotask(() => {
        const data = new Blob([this.stream.sample], { type: this.mimeType });
        this.dispatchEvent(Object.assign(new Event('dataavailable'), { data }));
        this.dispatchEvent(new Event('stop'));
      });
    }
  }

  const document = Object.assign(new EventTarget(), { querySelector: element, body: {} });
  document.activeElement = document.body;
  const window = Object.assign(new EventTarget(), {
    MediaRecorder: Recorder,
    confirm,
    Meet2Notes: {
      api: async (path, options) => {
        requests.push({
          path, ...options, allowHomonym: options?.body?.get?.('allow_homonym'),
        });
        return upload(path, options);
      },
      t: (key) => key,
    },
  });

  function schedule(callback, delay) {
    timers.set(++timerCount, { callback, delay });
    return timerCount;
  }

  vm.runInNewContext(source, {
    document, window, navigator: { mediaDevices: media }, Blob, Event, FormData,
    Option: class { constructor(text, value) { this.text = text; this.value = value; } },
    performance: { now: () => now },
    setInterval: schedule, setTimeout: schedule,
    clearInterval: (id) => timers.delete(id), clearTimeout: (id) => timers.delete(id),
    URL: {
      createObjectURL: () => `blob:sample-${++previewCount}`,
      revokeObjectURL: (url) => revoked.push(url),
    },
  });

  return {
    element, field, form, dialog, requests, permission, captures, timers, revoked, saved, window,
    open() { element('#add-speaker-profile').click(); },
    mode(value) {
      modes[1].checked = value === 'microphone';
      modes[0].checked = !modes[1].checked;
      modes[modes[1].checked ? 1 : 0].dispatchEvent(new Event('change'));
    },
    consent(value = true) {
      field('consent').checked = value;
      field('consent').dispatchEvent(new Event('change'));
    },
    grant(sample = 'synthetic audio') {
      const track = Object.assign(new EventTarget(), {
        stopped: false,
        stop() { this.stopped = true; },
      });
      permission.shift().resolve({ sample, getTracks: () => [track], getAudioTracks: () => [track] });
      return track;
    },
    advance(milliseconds, delay) {
      now += milliseconds;
      for (const timer of [...timers.values()]) {
        if (timer.delay === delay) timer.callback();
      }
    },
    submit() { form.dispatchEvent(new Event('submit', { cancelable: true })); },
  };
}

const flush = () => new Promise((resolve) => setImmediate(resolve));

test('creates a separate homonym only after explicit confirmation', async () => {
  for (const approved of [false, true]) {
    const ui = setup({
      confirm: () => approved,
      upload: async (path, options) => {
        if (path === '/api/speaker-profiles/candidates') return [{ id: 7, name: 'Test Voice' }];
        if (!options.body.has('allow_homonym')) {
          throw Object.assign(new Error('Duplicate'), { code: 'ConfirmationRequiredError' });
        }
      },
    });
    ui.open();
    ui.form.elements.name.value = '  test voice ';
    ui.form.elements.file.files = [new File(['synthetic WAV'], 'sample.wav', { type: 'audio/wav' })];
    ui.submit();
    await flush();
    assert.equal(ui.requests[0].allowHomonym, null);
    assert.equal(ui.requests[1].path, '/api/speaker-profiles/candidates');
    assert.equal(ui.requests[1].method, 'POST');
    assert.equal(ui.requests[1].mode, 'same-origin');
    assert.deepEqual(JSON.parse(ui.requests[1].body), { name: 'test voice' });
    assert.equal(ui.requests.length, approved ? 3 : 2);
    assert.equal(ui.requests[2]?.allowHomonym, approved ? 'true' : undefined);
    assert.equal(ui.dialog.open, !approved);
  }
});

test('records from the selected microphone and only posts reviewed audio on explicit save', async () => {
  const ui = setup();
  ui.open();
  ui.mode('microphone');
  await flush();
  assert.deepEqual(ui.field('microphone').choices.map(({ value }) => value), ['usb']);
  assert.equal(ui.form.elements.file.disabled, true);
  assert.equal(ui.field('start').disabled, true);
  ui.field('start').click();
  assert.equal(ui.captures.length, 0);

  ui.consent();
  ui.field('microphone').value = 'usb';
  ui.form.elements.name.value = 'Synthetic profile';
  ui.field('start').click();
  assert.equal(ui.captures[0].audio.deviceId.exact, 'usb');
  assert.equal(ui.captures[0].video, false);
  const track = ui.grant();
  await flush();
  ui.advance(16_300, 250);
  assert.equal(ui.field('duration').textContent, '00:16');
  ui.submit();
  assert.equal(ui.requests.length, 0);

  ui.field('stop').click();
  assert.equal(track.stopped, true);
  assert.equal(ui.timers.size, 0);
  await flush();
  assert.equal(ui.field('review').hidden, false);
  assert.equal(ui.field('preview').src, 'blob:sample-1');
  assert.equal(ui.requests.length, 0);

  ui.submit();
  await flush();
  assert.equal(ui.requests.length, 1);
  const { path, method, body, mode, referrerPolicy } = ui.requests[0];
  assert.equal(path, '/api/speaker-profiles');
  assert.equal(method, 'POST');
  assert.equal(mode, 'same-origin');
  assert.equal(referrerPolicy, 'same-origin');
  assert.equal(body.get('name'), 'Synthetic profile');
  assert.equal(body.get('file').name, 'voice-sample.webm');
  assert.equal(body.get('file').type, 'audio/webm;codecs=opus');
  assert.equal(await body.get('file').text(), 'synthetic audio');
  assert.equal(body.get('microphone_consent'), 'true');
  assert.equal(ui.dialog.open, false);
  assert.deepEqual(ui.revoked, ['blob:sample-1']);
  assert.deepEqual(ui.saved, [true]);
});

test('cancels delayed permission and releases live devices and review URLs on discard', async () => {
  const ui = setup();
  ui.open();
  ui.mode('microphone');
  ui.consent();
  ui.field('start').click();
  ui.dialog.dispatchEvent(new Event('cancel', { cancelable: true }));
  const lateTrack = ui.grant();
  await flush();
  assert.equal(lateTrack.stopped, true);
  assert.equal(ui.dialog.open, false);

  ui.open();
  ui.mode('microphone');
  ui.consent();
  ui.field('start').click();
  const reviewTrack = ui.grant();
  await flush();
  ui.advance(60_000, 60_000);
  await flush();
  assert.equal(reviewTrack.stopped, true);
  assert.equal(ui.field('duration').textContent, '01:00');
  ui.field('repeat').click();
  assert.deepEqual(ui.revoked, ['blob:sample-1']);
  assert.equal(ui.field('preview').src, '');
  assert.equal(ui.field('duration').textContent, '00:00');

  ui.field('start').click();
  const liveTrack = ui.grant();
  await flush();
  ui.mode('file');
  await flush();
  assert.equal(liveTrack.stopped, true);
  assert.equal(ui.timers.size, 0);
  assert.equal(ui.field('review').hidden, true);
  assert.equal(ui.requests.length, 0);
});

test('reports denial and permits import when recording is unavailable', async () => {
  const denied = setup();
  denied.open();
  denied.mode('microphone');
  denied.consent();
  denied.field('start').click();
  denied.permission.shift().reject(new DOMException('denied', 'NotAllowedError'));
  await flush();
  assert.equal(denied.field('error').textContent, 'speakers.record_denied');
  assert.equal(denied.field('start').disabled, false);

  const ui = setup({ recordingSupported: false });
  ui.open();
  ui.mode('microphone');
  assert.equal(ui.field('error').textContent, 'speakers.record_unavailable');
  assert.equal(ui.field('start').disabled, true);
  ui.mode('file');
  assert.equal(ui.form.elements.file.disabled, false);
  ui.form.elements.file.files = [new File(['synthetic WAV'], 'sample.wav', { type: 'audio/wav' })];
  ui.submit();
  await flush();
  assert.equal(ui.requests.length, 1);
  assert.equal(ui.requests[0].body.get('file').name, 'sample.wav');
  assert.equal(ui.requests[0].body.has('microphone_consent'), false);
});

test('retains the preview for retry after a failed save and discards it if consent is withdrawn', async () => {
  const ui = setup({ upload: async () => { throw new Error('Name already saved'); } });
  ui.open();
  ui.mode('microphone');
  ui.consent();
  ui.field('start').click();
  ui.grant();
  await flush();
  ui.field('stop').click();
  await flush();
  ui.submit();
  await flush();
  assert.equal(ui.field('error').textContent, 'Name already saved');
  assert.equal(ui.field('preview').src, 'blob:sample-1');
  assert.equal(ui.dialog.open, true);
  ui.consent(false);
  ui.submit();
  assert.equal(ui.requests.length, 1);
  assert.deepEqual(ui.revoked, ['blob:sample-1']);
});

test('accepts two takes for one profile and refuses a third', async () => {
  const ui = setup();
  ui.open();
  const files = ['a.wav', 'b.wav', 'c.wav'].map(name => new File([name], name));
  ui.form.elements.file.files = files;
  ui.submit();
  await flush();
  assert.equal(ui.requests.length, 0);
  ui.form.elements.file.files = files.slice(0, 2);
  ui.submit();
  await flush();
  assert.equal(ui.requests[0].body.get('second_file').name, 'b.wav');
});
