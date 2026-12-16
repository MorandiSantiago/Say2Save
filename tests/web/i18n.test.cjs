const { test } = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const web = path.resolve(__dirname, "../../src/local_meeting_ai/web/static");
const en = require(path.join(web, "locales/en.json"));
const es = require(path.join(web, "locales/es.json"));

test("Spanish UI preserves the parameters of the English messages", () => {
  const parameters = value => [...new Set(JSON.stringify(value).match(/\{\w+\}/g))].sort();
  for (const key of Object.keys(en)) {
    if (key !== "literal") assert.deepEqual(parameters(es[key]), parameters(en[key]), key);
  }
});

test("Spanish controls and errors have readable labels", () => {
  for (const key of ["nav.open", "nav.main", "nav.minimize_sidebar", "import.supported_formats"]) {
    assert.ok(es[key], key);
  }
  for (const [label, translation] of Object.entries({
    Save: "Guardar", Light: "Claro", Live: "En vivo", "Clear view": "Limpiar registro",
    Available: "Disponible", "Not selected": "Sin seleccionar",
    "Meeting not found": "No se encontró la reunión",
    "Saved voice sample not found": "No se encontró la muestra de voz guardada",
  })) assert.equal(es.literal[label], translation);
});

test("a title containing replacement patterns is inserted literally in the rename hint", () => {
  const source = fs.readFileSync(path.join(web, "js/app.js"), "utf8");
  const code = source.slice(source.indexOf("  function t("), source.indexOf("  function formatLocaleDate"));
  const t = vm.runInNewContext(code + "\nt", {
    translations: { en, es }, currentLanguage: "es", defaultLanguage: "en",
    immutableTranslationKeys: new Set(),
  });
  assert.equal(t("transcript.rename_title", { name: "Save $&" }), "Hacé clic para cambiar el nombre de «Save $&»");
  assert.equal(t("audio.play_from", { time: "00:32" }), "Reproducir desde 00:32");
});
