const { test } = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const web = path.resolve(__dirname, "../../src/local_meeting_ai/web");
const read = (name) => fs.readFileSync(path.join(web, name), "utf8");

test("the activity log loads only on demand in Settings and supports retry", async () => {
  assert.doesNotMatch(read("templates/transcript.html"), /id="(?:activity-log-output|postprocess-log)"/);
  assert.match(read("templates/settings.html"), /<details[^>]+id="activity-diagnostics"/);

  const nodes = new Map();
  const select = (name) => {
    if (!nodes.has(name)) {
      nodes.set(name, {
        listeners: {},
        addEventListener(type, listener) { this.listeners[type] = listener; },
      });
    }
    return nodes.get(name);
  };
  const requests = [];
  const message = "Technical diagnostic <details>";
  let fail = true;
  const source = read("static/js/settings.js");
  const block = source.slice(source.indexOf("  async function refreshActivity("),
    source.indexOf("  let diagnosticsFilename"));
  vm.runInNewContext(block, {
    $: select,
    window: { Meet2Notes: { formatLocaleDate: () => "15:00" } },
    t: (key) => key,
    api: async (url) => {
      requests.push(url);
      if (fail) throw new Error("technical error");
      return [{ timestamp: "2026-12-20T18:00:00Z", level: "info", source: "engine", message }];
    },
  });
  const details = select("#activity-diagnostics");
  details.listeners.toggle({ currentTarget: { open: false } });
  assert.deepEqual(requests, []);
  details.listeners.toggle({ currentTarget: { open: true } });
  await new Promise(setImmediate);
  assert.equal(select("#activity-status").textContent, "activity.error");
  assert.equal(select("#refresh-activity").disabled, false);
  fail = false;
  await select("#refresh-activity").listeners.click();
  assert.deepEqual(requests, ["/api/activity", "/api/activity"]);
  assert.equal(select("#activity-log-output").value, "[15:00] INFO engine · " + message);
  assert.equal(select("#activity-status").textContent, "activity.updated");
  await select("#refresh-activity").listeners.click();
  assert.equal(select("#activity-status").textContent, "activity.updated");
  assert.equal(requests.length, 3);
});
