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
  assert.match(list.innerHTML, /data-i18n="takes.list">Additional samples/);
  ctx.currentLanguage = "es";
  vm.runInContext(app.slice(app.indexOf('    document.querySelectorAll("[data-i18n]")'),
    app.indexOf('    document.querySelectorAll("[data-i18n-placeholder]")')), ctx);
  change();
  assert.equal(button.textContent, "Muestras adicionales");
  assert.equal(info[0].textContent, "Perfil 1 · 2 reuniones vinculadas");
  assert.equal(info[1].textContent, "Perfil 2 · 1 reunión vinculada");
  assert.equal(option.checked, true);
  ctx.render();
  assert.match(list.innerHTML, /Muestras adicionales/);
  assert.match(list.innerHTML, /Perfil 1 · 2 reuniones vinculadas/);
});
