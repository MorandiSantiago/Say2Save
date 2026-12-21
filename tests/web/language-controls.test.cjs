const assert = require("node:assert/strict");
const fs = require("node:fs");
const { test } = require("node:test");
const vm = require("node:vm");
const web = "src/local_meeting_ai/web/";
const read = file => fs.readFileSync(web + file, "utf8");

test("only the native language selector activates, with an accessible name and description", () => {
  const html = read("templates/settings.html");
  const row = html.match(/<div class="setting-row">\s*<span><strong id="ui-language-label">[\s\S]*?<\/div>/)[0];
  assert.match(row, /<small id="ui-language-help">/);
  assert.match(row, /<select id="ui-language" data-ui-language aria-labelledby="ui-language-label" aria-describedby="ui-language-help">/);
  assert.doesNotMatch(row, /<label|onclick|disabled|tabindex/);
});

test("general settings keep activation inside the two selects and the switch", () => {
  const html = read("templates/settings.html");
  for (const id of ["ui-theme", "retention-days", "confirm-delete"]) {
    const row = [...html.matchAll(/<div class="setting-row">[\s\S]*?<\/div>/g)]
      .find(([text]) => text.includes('id="' + id + '"'))?.[0];
    assert.ok(row, id);
    assert.ok(row.includes(`<strong id="${id}-label">`));
    assert.ok(row.includes(`<small id="${id}-help">`));
    assert.ok(row.includes(`aria-labelledby="${id}-label" aria-describedby="${id}-help"`));
    assert.doesNotMatch(row, /onclick|disabled|tabindex/);
    if (id === "confirm-delete") {
      assert.match(row, /<label class="switch"><input id="confirm-delete" [^>]*type="checkbox"><i><\/i><\/label>/);
    } else {
      assert.doesNotMatch(row, /<label/);
      assert.ok(row.includes(`<select id="${id}"`));
    }
  }
});

test("voice cards follow late language settings without resetting filters", () => {
  const source = read("static/js/speakers.js");
  const app = read("static/js/app.js");
  const translations = Object.fromEntries(["es", "en"].map(lang =>
    [lang, JSON.parse(read("static/locales/" + lang + ".json"))]));
  const profiles = [{ id: 1, name: "Demo", meeting_count: 2 }, { id: 2, name: "Test", meeting_count: 1 }];
  const info = [{}, {}], option = { checked: true }, button = { dataset: { i18n: "takes.list" } };
  const list = { querySelector: selector => info[selector.includes('"1"') ? 0 : 1] };
  const options = { querySelector: () => option };
  let change;
  const ctx = vm.createContext({
    list, options, results: {}, profiles, icon: () => "", playingProfileId: 1, escape: String,
    translations, currentLanguage: "en", defaultLanguage: "en", immutableTranslationKeys: new Set(),
    document: { addEventListener(name, fn) { if (name === "localmeet:languagechange") change = fn; },
      querySelectorAll: selector => selector === "[data-i18n]" ? [button] : [] },
  });
  vm.runInContext(app.slice(app.indexOf("  function t("), app.indexOf("  function formatLocaleDate")), ctx);
  vm.runInContext(source.slice(source.indexOf("  function profileInfo"), source.indexOf('  document.querySelectorAll("[data-speaker-tab]')), ctx);
  ctx.render();
  assert.match(list.innerHTML, /Profile 1 · 2 linked meetings/);
  assert.match(list.innerHTML, /data-i18n="takes.list">Add samples/);
  ctx.currentLanguage = "es";
  vm.runInContext(app.slice(app.indexOf('    document.querySelectorAll("[data-i18n]")'),
    app.indexOf('    document.querySelectorAll("[data-i18n-placeholder]")')), ctx);
  change();
  assert.equal(button.textContent, "Agregar muestras");
  assert.equal(info[0].textContent, "Perfil 1 · 2 reuniones vinculadas");
  assert.equal(info[1].textContent, "Perfil 2 · 1 reunión vinculada");
  assert.equal(option.checked, true);
  ctx.render();
  assert.match(list.innerHTML, /Agregar muestras/);
  assert.match(list.innerHTML, /Perfil 1 · 2 reuniones vinculadas/);
});

test("both speaker dialogs recommend one minute and allow shorter samples", () => {
  const html = read("templates/speakers.html");
  for (const id of ["speaker-profile-dialog", "manage-takes"]) {
    const dialog = html.split('id="' + id + '"')[1].split("</dialog>")[0];
    assert.match(dialog, /data-i18n="speakers.sample_tip"/);
    assert.match(dialog, /data-i18n="speakers.sample_limit"/);
  }
  assert.equal(html.match(/class="voice-sample-tips"/g).length, 2);
  for (const lang of ["es", "en"]) {
    const strings = JSON.parse(read("static/locales/" + lang + ".json"));
    assert.match(strings["speakers.sample_tip"], /1 minut/);
    assert.match(strings["speakers.sample_tip"], /más cortas|shorter samples/);
    assert.match(strings["speakers.sample_limit"], /habla muy poco|speaks very little/);
  }
});

test("legacy RAG links fall back to General while MCP links remain available", () => {
  const source = read("static/js/settings.js");
  const ids = ["general", "mcp"];
  const settingsTabs = ids.map(settingsTab => ({ dataset: { settingsTab }, setAttribute() {} }));
  const panels = [...ids, "rag"].map(id => ({ id, classList: { toggle() {} } }));
  const context = {
    settingsTabs, $: () => settingsTabs[0],
    document: { querySelectorAll: selector => selector === "[data-settings-tab]" ? settingsTabs : panels },
  };
  vm.runInNewContext(source.slice(source.indexOf("  function activateSettingsTab("),
    source.indexOf("  function setSavedState(")), context);
  context.activateSettingsTab("mcp-clients-title");
  assert.deepEqual(panels.map(panel => panel.hidden), [true, false, true]);
  context.activateSettingsTab("rag");
  assert.deepEqual(panels.map(panel => panel.hidden), [false, true, true]);
  assert.deepEqual(settingsTabs.map(tab => tab.tabIndex), [0, -1]);
});
