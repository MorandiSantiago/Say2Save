const assert = require("node:assert/strict");
const fs = require("node:fs");
const { test } = require("node:test");
const vm = require("node:vm");

const script = fs.readFileSync("src/local_meeting_ai/web/static/js/transcript.js", "utf8");

function setup({ profiles = [{ id: 7, name: "Voz de prueba" }] } = {}) {
  const buttons = new Map();
  function node(selector) {
    if (buttons.has(selector)) return buttons.get(selector);
    const events = new Map();
    const element = {
      value: "", open: false,
      addEventListener: (type, callback) => events.set(type, callback),
      emit: (type, event) => events.get(type)?.(event),
      showModal() { this.open = true; },
      close() { this.open = false; this.emit("close"); },
      querySelector: node,
      querySelectorAll: (selector) => [node(selector)],
      closest: () => element,
      replaceChildren() {}, add() {}, pause() {}, removeAttribute() {}, load() {},
    };
    buttons.set(selector, element);
    return element;
  }
  const requests = [];
  const detail = {
    speakers: [{ id: 1, display_name: "Speaker 1", profile_id: null, identity_manual: false }],
    speaker_turns: [{ id: 2, speaker_id: 1, start_ms: 0, end_ms: 4000 }],
    segments: [{ id: 3, speaker_id: 1, text: "Prueba sintética" }],
  };
  const original = structuredClone({ detail, profiles });
  const context = {
    document: node("document"),
    speakerIdentityDialog: node("#speaker-identity-dialog"),
    rememberVoiceDialog: node("#remember-voice-dialog"),
    pendingRememberVoice: null, editingSpeakerIdentity: null,
    activeTranscriptionId: 2, lastDetail: detail,
    Option: function Option(text, value) { Object.assign(this, { text, value }); },
    api: async (route, options) => {
      requests.push({ route, method: options?.method ?? "GET", body: options?.body });
      if (options?.method === "PATCH") {
        const { display_name } = JSON.parse(options.body);
        return { ...detail.speakers[0], display_name, identity_manual: true };
      }
      return profiles;
    },
    t: (key, data) => data?.name ?? key, renderTranscript() {}, toast() {},
  };
  function slice(start, end) {
    const first = script.indexOf(start);
    return script.slice(first, script.indexOf(end, first));
  }
  const change = script.lastIndexOf('  document.addEventListener("change",',
    script.indexOf('if (!event.target.matches("[data-speaker-name]")) return;'));
  vm.runInNewContext(
    slice("  function meetingIdentityRequest(", "  function setAudioPlaybackButton(")
    + slice('  document.querySelectorAll("[data-close-remember-voice]")',
      '  document.querySelector("#speaker-summary-close")')
    + script.slice(change, script.indexOf('  document.addEventListener("keydown",', change)),
    context,
  );
  return {
    detail, profiles, original, requests, node,
    async editName() {
      const input = {
        value: "voz de prueba",
        matches: (selector) => selector === "[data-speaker-name]",
        dataset: { originalName: "Speaker 1", generatedSpeaker: "true", speakerName: "1" },
      };
      await node("document").emit("change", { target: input });
      return input;
    },
  };
}

test("canceling a duplicate name keeps the original label, link, segments, and profiles", async () => {
  const ui = setup();
  const input = await ui.editName();
  assert.equal(ui.node("#speaker-identity-dialog").open, true);
  assert.equal(ui.node("#speaker-identity-description").textContent, "voz de prueba");
  ui.node("[data-close-speaker-identity]").emit("click");

  assert.equal(ui.node("#speaker-identity-dialog").open, false);
  assert.equal(input.value, "Speaker 1");
  assert.deepEqual({ detail: ui.detail, profiles: ui.profiles }, ui.original);
  assert.deepEqual(ui.requests, [
    { route: "/api/speaker-profiles/candidates", method: "POST",
      body: JSON.stringify({ name: "voz de prueba" }) },
    { route: "/api/speaker-profiles", method: "GET", body: undefined },
  ]);
});

test("canceling a new name also leaves it as a draft", async () => {
  const ui = setup({ profiles: [] });
  const input = await ui.editName();
  assert.equal(ui.node("#remember-voice-dialog").open, true);
  ui.node("[data-close-remember-voice]").emit("click");

  assert.equal(input.value, "Speaker 1");
  assert.deepEqual({ detail: ui.detail, profiles: ui.profiles }, ui.original);
  assert.deepEqual(ui.requests, [
    { route: "/api/speaker-profiles/candidates", method: "POST",
      body: JSON.stringify({ name: "voz de prueba" }) },
  ]);
});

test("rename only persists the label after the separate confirmation", async () => {
  const ui = setup();
  await ui.editName();
  await ui.node("#speaker-identity-rename-only").emit("click");

  assert.deepEqual(ui.requests.map(({ method }) => method), ["POST", "GET", "PATCH"]);
  assert.equal(ui.requests.at(-1).route, "/api/speakers/1?transcription_id=2");
  assert.equal(ui.detail.speakers[0].display_name, "voz de prueba");
  assert.equal(ui.detail.speakers[0].profile_id, null);
});

test("blocking a duplicate saved voice rename sends the draft only in the read-only lookup body", async () => {
  const speakers = fs.readFileSync("src/local_meeting_ai/web/static/js/speakers.js", "utf8");
  const start = speakers.indexOf("  async function renameProfile(");
  const end = speakers.indexOf('  document.addEventListener("click"', start);
  const requests = [];
  const context = {
    prompt: () => "otra voz",
    alert: message => assert.equal(message, "identity.duplicate_name"),
    confirm: () => false,
    t: (key) => key,
    api: async (route, options) => {
      requests.push({ route, method: options.method, mode: options.mode, body: options.body });
      return [{ id: 2, name: "Otra voz" }];
    },
  };
  vm.runInNewContext(speakers.slice(start, end), context);
  await context.renameProfile({ id: 1, name: "Voz anterior" });

  assert.deepEqual(requests, [{
    route: "/api/speaker-profiles/candidates",
    method: "POST",
    mode: "same-origin",
    body: JSON.stringify({ name: "otra voz" }),
  }]);
});
