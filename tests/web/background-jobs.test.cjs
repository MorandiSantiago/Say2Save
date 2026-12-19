const assert = require("node:assert/strict");
const { test } = require("node:test");
const vm = require("node:vm");
const source = require("node:fs").readFileSync("src/local_meeting_ai/web/static/js/app.js", "utf8");

function page(storage = new Map()) {
  const notices = [];
  let update, ready;
  const timers = new Map();
  const responses = new Map();
  const state = vm.createContext({
    api: async path => responses.get(path),
    window: {
      setTimeout: fn => { timers.set(fn, fn); return fn; },
      clearTimeout: fn => timers.delete(fn),
      sessionStorage: { getItem: k => storage.get(k), setItem: (k, v) => storage.set(k, v) } },
    document: { addEventListener: (_, fn) => { ready = fn; } },
    subscribeJobs: fn => { update = fn; },
    toast: (...args) => notices.push(args), t: key => key,
  });
  vm.runInContext(source.slice(source.indexOf("  const backgroundKey"), source.indexOf("  function subscribeActivity")), state);
  return { notices, update, ready, track: state.trackBackgroundJob, timers, responses };
}

function job(job_type, status = "completed", options = { diarization: true, summary: true }) {
  return { job_type, status, uuid: job_type, meeting_id: 1,
    payload: { transcription_id: 4, postprocess: true, postprocess_options: options } };
}

test("background completion waits for selected stages and survives navigation exactly once", () => {
  const storage = new Map();
  const first = page(storage);
  first.ready();
  first.track("transcribe");
  const root = job("transcribe");
  const other = { ...job("diarize"), meeting_id: 2 };
  first.update([root, other, job("summarize")]);
  first.update([root, job("diarize", "completed", { pipeline_id: "previous" }), job("summarize")]);
  first.update([root, job("diarize"), job("summarize", "paused")]);
  assert.deepEqual(first.notices, []);
  const next = page(storage);
  const done = [root, job("diarize"), job("summarize")];
  next.update(done);
  assert.deepEqual(next.notices, []);
  next.ready();
  next.update(done);
  assert.deepEqual(next.notices, [["postprocess.background_completed", "success", true]]);
  const again = page(storage);
  again.ready();
  again.update(done);
  assert.deepEqual(again.notices, []);
});

test("a truncated stream recovers by UUID and meeting, with one timer per workflow", async () => {
  const p = page();
  p.ready();
  p.track("transcribe");
  p.update([]);
  p.update([]);
  assert.equal(p.timers.size, 1);
  p.responses.set("/api/jobs/transcribe", job("transcribe"));
  p.responses.set("/api/jobs?meeting_id=1&limit=500", [job("diarize"), job("summarize")]);
  await [...p.timers.keys()][0]();
  p.update([job("transcribe"), job("diarize"), job("summarize")]);
  assert.deepEqual(p.notices, [["postprocess.background_completed", "success", true]]);
  assert.equal(p.timers.size, 0);
});

test("a disabled summary engine cannot turn missing notes into success", async () => {
  const p = page();
  p.ready();
  p.track("transcribe");
  p.responses.set("/api/jobs/transcribe", job("transcribe"));
  p.responses.set("/api/jobs?meeting_id=1&limit=500", [job("diarize")]);
  p.responses.set("/api/settings", { summary_engine: { provider: "disabled" } });
  await [...p.timers.keys()][0]();
  assert.deepEqual(p.notices, [["postprocess.background_failed", "error", true]]);
});

test("failed speakers still wait for notes, unrelated jobs cannot finish this workflow", () => {
  const p = page();
  p.ready();
  p.track("transcribe");
  const jobs = [job("transcribe"), job("diarize", "failed")];
  p.update([...jobs, { ...job("summarize"), payload: { postprocess: true, transcription_id: 7 } }]);
  assert.equal(p.notices.length, 0);
  p.update([...jobs, job("summarize")]);
  assert.deepEqual(p.notices, [["postprocess.background_failed", "error", true]]);
});

test("cancellation, early failure, integrated speakers and unselected stages terminate correctly", () => {
  for (const [jobs, outcome] of [
    [[job("transcribe", "failed")], "failed"],
    [[job("transcribe"), job("diarize", "cancelled")], "cancelled"],
    [[job("transcribe", "completed", { diarization: false, summary: false })], "completed"],
    [[{ ...job("transcribe"), result: { speaker_count: 2 } }, job("summarize")], "completed"],
    [[job("diarize", "failed")], "failed"],
  ]) {
    const p = page();
    p.ready();
    p.update(jobs);
    p.track(jobs[0].uuid);
    assert.deepEqual(p.notices, [["postprocess.background_" + outcome, outcome === "completed" ? "success" : "error", true]]);
  }
});
