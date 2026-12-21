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

test("job progress formats dynamic messages in both languages and keeps diagnostics out of status", () => {
  const source = fs.readFileSync(path.join(web, "js/app.js"), "utf8");
  const translation = source.slice(source.indexOf("  function t("), source.indexOf("  function formatLocaleDate"));
  const progress = source.slice(source.indexOf("  function jobProgressMessage("), source.indexOf("  function renderJobCard("));
  for (const currentLanguage of ["en", "es"]) {
    const show = vm.runInNewContext(translation + progress + "jobProgressMessage", {
      translations: { en, es }, currentLanguage, defaultLanguage: "en",
      immutableTranslationKeys: new Set(),
    });
    const spanish = currentLanguage === "es";
    assert.equal(show({ status: "running", message: "Loading the turbo model" }),
      spanish ? "Cargando el modelo turbo" : "Loading the turbo model");
    assert.equal(show({ status: "running", message: "Transcribed 22 segments" }),
      spanish ? "22 segmentos transcriptos" : "Transcribed 22 segments");
    assert.equal(show({ status: "running", message: "Transcribed 1 segments" }),
      spanish ? "1 segmento transcripto" : "Transcribed 1 segment");
    const privateMessage = "Failure in an internal directory";
    assert.equal(show({ status: "failed", error_text: privateMessage }),
      (spanish ? es : en)["job.failed"]);
    assert.equal(show({ status: "running", job_type: "transcribe", message: privateMessage }),
      (spanish ? es : en)["job.transcribing"]);
  }
});


test("meeting exports translate generated speaker labels and keep chosen names", () => {
  const script = fs.readFileSync(path.join(web, "js/transcript.js"), "utf8");
  const labelSource = script.slice(script.indexOf("  function visibleSpeakerName("),
    script.indexOf("  function offerToRememberRenamedVoice("));
  const body = script.slice(script.indexOf("  function transcriptForExport("),
    script.indexOf("  function aiNotesForExport("));
  const lastDetail = {
    speakers: [
      { id: 1, display_name: "Speaker 1" },
      { id: 2, display_name: "Speaker 2", identity_manual: true },
      { id: 3, display_name: "Speaker 3", profile_id: 12 },
    ],
    segments: [
      { speaker_id: 1, text: "Primer fragmento", start_ms: 0 },
      { speaker_id: 2, text: "Segundo fragmento", start_ms: 1000 },
      { speaker_id: 3, text: "Tercer fragmento", start_ms: 2000 },
    ],
  };
  for (const [catalogue, label] of [[es, "Hablante 1"], [en, "Speaker 1"]]) {
    const run = vm.runInNewContext(body + "transcriptForExport", {
      lastDetail,
      visibleSpeakerName: vm.runInNewContext(labelSource + "visibleSpeakerName", {
        t: (key, args) => catalogue[key].replace("{number}", args?.number),
      }),
      formatTimestamp: (milliseconds) => "00:0" + milliseconds / 1000,
    });
    assert.equal(run({ layout: "time", timestamps: true, speakers: true }),
      `[00:00] ${label}: Primer fragmento\n\n[00:01] Speaker 2: Segundo fragmento\n\n[00:02] Speaker 3: Tercer fragmento`);
  }
});
