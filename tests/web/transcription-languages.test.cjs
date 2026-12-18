const assert = require("node:assert/strict");
const fs = require("node:fs");
const { test } = require("node:test");
const vm = require("node:vm");

const source = fs.readFileSync("src/local_meeting_ai/web/static/js/settings.js", "utf8");
const codes = ["ja", "it", "es", "pt", "en", "de", "fr", "ko"];
function setup(selected) {
  const select = {
    replaceChildren(...items) { this.options = items; },
    add(item) { this.options.push(item); },
    focus() {},
  };
  const toggle = {
    setAttribute(key, value) { this[key] = value; },
    getAttribute(key) { return this[key]; },
  };
  const document = {
    documentElement: { lang: "es" },
    addEventListener(event, fn) { this[event] = fn; },
  };
  const context = {
    document, codes, selected, latestCapabilities: { transcription: { languages: codes } },
    $: id => id === "#fw-language" ? select : toggle,
    t: key => key,
    Option: class { constructor(text, value) { Object.assign(this, { text, value }); } },
  };
  vm.runInNewContext(source.slice(source.indexOf("  function populateLanguages("),
    source.indexOf("  function selectedRuntimeDevice")) + "populateLanguages(codes, selected);", context);
  return { select, toggle, document, values: () => select.options.map(item => item.value) };
}

test("short list, auto detection and full language catalog preserve selection", () => {
  const { select, toggle, values } = setup("es");
  assert.deepEqual(values(), ["es", "en", "pt", "fr", "it", "de", ""]);
  assert.equal(select.options[0].text, "Español");
  assert.equal(select.value, "es");
  select.value = "";
  toggle.onclick();
  assert.equal(select.value, "");
  assert.deepEqual(new Set(values()), new Set([...codes, ""]));
  assert.equal(toggle["aria-expanded"], "true");
  select.value = "ja";
  toggle.onclick();
  assert.equal(select.value, "ja");
  assert.equal(values().filter(code => code === "ja").length, 1);
  assert.equal(toggle["aria-expanded"], "false");
});

test("saved language outside shortlist survives UI language changes", () => {
  const { select, toggle, document, values } = setup("ko");
  assert.ok(values().includes("ko"));
  toggle.onclick();
  document.documentElement.lang = "en";
  document["localmeet:languagechange"]();
  assert.equal(select.value, "ko");
  assert.equal(select.options.find(item => item.value === "ko").text, "Korean");
  assert.equal(toggle["aria-expanded"], "true");
  assert.equal(setup(null).select.value, "");
});
