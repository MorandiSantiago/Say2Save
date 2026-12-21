const { test } = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");

function part(file, first, last) {
  const js = fs.readFileSync("src/local_meeting_ai/web/static/js/" + file + ".js", "utf8");
  return js.slice(js.indexOf(first), js.indexOf(last, js.indexOf(first)));
}

function setup() {
  const calls = [];
  const nodes = new Map();
  const el = id => {
    if (!nodes.has(id)) nodes.set(id, {
      querySelector: el, querySelectorAll: () => [],
      showModal() { this.open = true; },
      close() { this.open = false; this.onclose?.(); },
      pause() {}, removeAttribute() {}, load() {},
    });
    return nodes.get(id);
  };
  const context = {
    document: { querySelector: el }, activeTranscriptionId: 2,
    editingSpeakerIdentity: { transcriptionId: 2, speakerId: 3,
      profiles: [{ id: 4, name: "Demo", sample_path: "demo.wav" }] },
    api: async (url, opts) => { calls.push([url, opts]); return [2]; },
    fetch: async (url, opts) => {
      calls.push([url, opts]);
      return { ok: true, blob: async () => ({}), headers: { get: () => "digest" } };
    },
    URL: { createObjectURL: () => "blob:test", revokeObjectURL: url => calls.push([url]) },
    selectTranscription: async () => {}, speakerIdentityDialog: el("link"),
    t: key => key, toast() {}, stopVoice() {}, escape: String, confirm: () => false,
  };
  vm.runInNewContext([
    part("transcript", "  function meetingIdentityRequest", "  async function openSpeakerIdentity"),
    part("transcript", "  async function offerAdditionalTake", "  function findSavedVoiceCandidates"),
    part("speakers", "  async function manageTakes", "  async function renameProfile"),
  ].join("\n"), context);
  return { context, el, calls };
}

test("manual link persists when preview is dismissed and unlink never proposes a take", async () => {
  const { context, calls, el } = setup();
  await context.updateSpeakerIdentity(4);
  assert.equal(calls[0][1].method, "PATCH");
  assert.equal(calls[1][0], "/api/transcriptions/2/speakers/3/takes/4/preview");
  assert.ok(el("#extra-take").open);
  el("#take-skip").onclick();
  assert.equal(calls.length, 3);
  assert.equal(calls[2][0], "blob:test");
  await context.updateSpeakerIdentity(null);
  assert.equal(calls.length, 4);
  assert.equal(JSON.parse(calls[3][1].body).profile_id, null);
});

test("playback and consent gate saving the exact preview", async () => {
  const { context, calls, el } = setup();
  await context.updateSpeakerIdentity(4);
  const save = el("#take-save"), consent = el("#take-consent");
  assert.ok(consent.disabled && save.disabled);
  el("audio").onplaying();
  assert.ok(!consent.disabled && save.disabled);
  consent.checked = true;
  consent.onchange();
  assert.equal(save.disabled, false);
  await save.onclick();
  assert.equal(calls[2][0], "/api/transcriptions/2/speakers/3/takes/4");
  assert.deepEqual(JSON.parse(calls[2][1].body), { consent: true, digest: "digest" });
  assert.equal(el("#extra-take").open, false);
});

test("removing a take requires confirmation and targets only that meeting", async () => {
  const { context, calls, el } = setup();
  await context.manageTakes({ id: 4, name: "Demo" });
  const list = el("#manage-takes-list");
  list.children = [];
  const button = { dataset: { removeTake: 2 }, parentElement: { querySelector: el, remove() {} } };
  const event = { target: { closest: () => button } };
  await list.onclick(event);
  assert.equal(calls.length, 1);
  context.confirm = () => true;
  await list.onclick(event);
  assert.equal(calls[1][0], "/api/speaker-profiles/4/takes/2");
  assert.equal(calls[1][1].method, "DELETE");
  assert.equal(list.textContent, "takes.none");
});

test("direct upload needs playback and consent, uses the selected profile and resets", async () => {
  const { context, calls, el } = setup();
  context.FormData = FormData;
  context.api = async (url, opts) => { calls.push([url, opts]); return opts ? -25 : []; };
  await context.manageTakes({ id: 7, name: "Demo" });
  const form = el("#upload-take"), list = el("#manage-takes-list");
  list.children = [];
  list.insertAdjacentHTML = (_, row) => { list.html = row; };
  const input = el("#take-file"), audio = el("#take-file-preview");
  const consent = el("#take-file-consent");
  input.files = [new File(["synthetic"], "take.mp3")];
  input.onchange();
  const submit = () => form.onsubmit({ preventDefault() {} });
  await submit();
  assert.equal(calls.length, 1);
  audio.currentSrc = audio.src;
  audio.onplaying();
  await submit();
  assert.equal(calls.length, 1);
  consent.checked = true;
  consent.onchange();
  await submit();
  assert.equal(calls[1][0], "/api/speaker-profiles/7/takes");
  assert.equal(calls[1][1].body.get("consent"), "true");
  assert.equal(calls[1][1].body.get("file").name, "take.mp3");
  assert.match(list.html, /takes\/-25/);
  assert.equal(consent.checked, false);
  assert.equal(audio.hidden, true);
  assert.equal(calls[2][0], "blob:test");
});
