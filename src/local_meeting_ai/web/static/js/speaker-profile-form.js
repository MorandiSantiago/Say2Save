(() => {
  const { api, t } = window.Meet2Notes;
  const dialog = document.querySelector("#speaker-profile-dialog");
  const form = document.querySelector("#speaker-profile-form");
  const nameInput = form.elements.name;
  const fileInput = form.elements.file;
  const sources = [...form.elements.sample_source];
  const fileSection = document.querySelector("#speaker-sample-file");
  const fileSelection = document.querySelector("#speaker-file-selection");
  const recordingSection = document.querySelector("#speaker-sample-recording");
  const microphone = document.querySelector("#speaker-sample-microphone");
  const consent = document.querySelector("#speaker-sample-consent");
  const start = document.querySelector("#speaker-sample-start");
  const stop = document.querySelector("#speaker-sample-stop");
  const duration = document.querySelector("#speaker-sample-duration");
  const status = document.querySelector("#speaker-sample-status");
  const error = document.querySelector("#speaker-sample-error");
  const review = document.querySelector("#speaker-sample-review");
  const preview = document.querySelector("#speaker-sample-preview");
  const repeat = document.querySelector("#speaker-sample-repeat");
  const save = form.querySelector('button[type="submit"]');
  const dismiss = form.querySelectorAll("[data-close-speaker-profile]");
  const media = navigator.mediaDevices;
  const recordingType = "audio/webm;codecs=opus";
  const maxRecordingMs = 60_000;
  const canRecord = Boolean(media?.getUserMedia
    && window.MediaRecorder?.isTypeSupported?.(recordingType));
  const fromMicrophone = () => form.elements.sample_source.value === "microphone";
  let take = null;
  let saving = false;
  let deviceRequest = 0;

  function showDuration(milliseconds) {
    const seconds = Math.floor(Math.min(milliseconds, maxRecordingMs) / 1000);
    const minutes = String(Math.floor(seconds / 60)).padStart(2, "0");
    duration.textContent = `${minutes}:${String(seconds % 60).padStart(2, "0")}`;
    duration.dateTime = `PT${seconds}S`;
  }

  function recordingStatus() {
    if (saving) return t("speakers.record_saving");
    switch (take?.state) {
      case "requesting": return t("speakers.record_requesting");
      case "recording": return t("speakers.record_active");
      case "stopping": return t("speakers.record_preparing");
      case "ready": return t("speakers.record_ready");
      default: return "";
    }
  }

  function render() {
    const usingMic = fromMicrophone();
    const ready = take?.state === "ready";
    const active = Boolean(take && !ready);
    recordingSection.hidden = !usingMic;
    fileSection.hidden = usingMic;
    fileInput.disabled = usingMic || saving;
    fileSelection.textContent = usingMic ? "" : Array.from(fileInput.files, f => f.name).join(" · ");
    microphone.disabled = !usingMic || !canRecord || active || saving;
    consent.disabled = microphone.disabled;
    start.hidden = take?.state === "recording" || ready;
    start.disabled = microphone.disabled || !consent.checked;
    stop.hidden = take?.state !== "recording";
    review.hidden = !ready;
    repeat.disabled = saving;
    save.disabled = saving || (usingMic ? !ready || !consent.checked : fileInput.files.length > 2);
    nameInput.disabled = saving;
    sources.forEach((input) => { input.disabled = saving; });
    dismiss.forEach((button) => { button.disabled = saving; });
    status.textContent = recordingStatus();
  }

  async function refreshMicrophones() {
    if (!canRecord || !media.enumerateDevices || !dialog.open || !fromMicrophone()) return;
    const request = ++deviceRequest;
    let devices;
    try {
      devices = await media.enumerateDevices();
    } catch {
      return;
    }
    if (request !== deviceRequest || !dialog.open || !fromMicrophone()) return;
    const selectedId = microphone.value;
    // Some browsers only expose alternate devices and their labels while capture is active.
    const inputs = devices.filter(({ kind, deviceId }) =>
      kind === "audioinput" && deviceId && deviceId !== "default");
    if (!inputs.length) return;
    microphone.length = 1;
    inputs.forEach(({ label, deviceId }, index) => {
      microphone.add(new Option(label || t("speakers.numbered_microphone", { number: index + 1 }), deviceId));
    });
    microphone.value = inputs.some(({ deviceId }) => deviceId === selectedId) ? selectedId : "";
  }

  function releaseMicrophone(recording) {
    clearInterval(recording.clock);
    clearTimeout(recording.limit);
    recording.stream?.getTracks().forEach((track) => track.stop());
    recording.stream = null;
  }

  function discardTake() {
    if (take) {
      const recording = take;
      take = null;
      if (recording.recorder?.state === "recording") recording.recorder.stop();
      releaseMicrophone(recording);
      if (recording.url) {
        preview.pause();
        preview.removeAttribute("src");
        preview.load();
        URL.revokeObjectURL(recording.url);
      }
    }
    showDuration(0);
  }

  function failRecording(message) {
    discardTake();
    render();
    error.textContent = message;
  }

  function finishRecording() {
    if (take?.state !== "recording") return;
    take.state = "stopping";
    showDuration(performance.now() - take.startedAt);
    take.recorder.stop();
    releaseMicrophone(take);
    render();
  }

  async function startRecording() {
    if (start.disabled || !dialog.open || take || !fromMicrophone()) return;
    error.textContent = "";
    const recording = { state: "requesting", chunks: [] };
    take = recording;
    const deviceId = microphone.value;
    const audio = deviceId ? { deviceId: { exact: deviceId } } : true;
    render();
    try {
      const stream = await media.getUserMedia({ audio, video: false });
      if (take !== recording || !dialog.open || !fromMicrophone()) {
        stream.getTracks().forEach((track) => track.stop());
        return;
      }
      recording.stream = stream;
      const recorder = new window.MediaRecorder(stream, { mimeType: recordingType });
      recording.recorder = recorder;
      recorder.addEventListener("dataavailable", ({ data }) => {
        if (take === recording && data.size) recording.chunks.push(data);
      });
      recorder.addEventListener("error", () => {
        if (take === recording) failRecording(t("speakers.record_failed"));
      });
      recorder.addEventListener("stop", () => {
        if (take !== recording) return;
        if (recording.state !== "stopping" || !recording.chunks.length) {
          failRecording(t("speakers.record_failed"));
          return;
        }
        recording.blob = new Blob(recording.chunks, { type: recorder.mimeType || recordingType });
        recording.chunks = [];
        recording.url = URL.createObjectURL(recording.blob);
        preview.src = recording.url;
        recording.state = "ready";
        render();
        if (document.activeElement === document.body || document.activeElement === stop) repeat.focus();
      });
      stream.getAudioTracks().forEach((track) => {
        track.addEventListener("ended", () => {
          if (take === recording && recording.state === "recording") {
            failRecording(t("speakers.record_failed"));
          }
        }, { once: true });
      });
      recorder.start();
      recording.startedAt = performance.now();
      recording.state = "recording";
      recording.clock = setInterval(() => showDuration(performance.now() - recording.startedAt), 250);
      recording.limit = setTimeout(finishRecording, maxRecordingMs);
      render();
      if (document.activeElement === document.body || document.activeElement === start) stop.focus();
      refreshMicrophones();
    } catch (failure) {
      if (take === recording) {
        failRecording(failure.name === "NotAllowedError"
          ? t("speakers.record_denied")
          : t("speakers.record_failed"));
      }
    }
  }

  function reset() {
    ++deviceRequest;
    discardTake();
    form.reset();
    consent.checked = false;
    microphone.length = 1;
    error.textContent = "";
    render();
  }

  function close() {
    if (saving) return;
    reset();
    dialog.close();
  }

  document.querySelector("#add-speaker-profile").addEventListener("click", () => {
    reset();
    dialog.showModal();
  });
  dismiss.forEach((button) => button.addEventListener("click", close));
  dialog.addEventListener("click", (event) => { if (event.target === dialog) close(); });
  dialog.addEventListener("cancel", (event) => {
    event.preventDefault();
    close();
  });
  dialog.addEventListener("close", () => { if (!dialog.open && !saving) reset(); });
  sources.forEach((input) => input.addEventListener("change", () => {
    ++deviceRequest;
    discardTake();
    consent.checked = false;
    error.textContent = fromMicrophone() && !canRecord ? t("speakers.record_unavailable") : "";
    render();
    refreshMicrophones();
  }));
  media?.addEventListener?.("devicechange", refreshMicrophones);
  fileInput.addEventListener("change", () => {
    error.textContent = fileInput.files.length > 2 ? t("speakers.too_many_files") : "";
    render();
  });
  consent.addEventListener("change", () => {
    if (!consent.checked) discardTake();
    error.textContent = "";
    render();
  });
  start.addEventListener("click", startRecording);
  stop.addEventListener("click", finishRecording);
  repeat.addEventListener("click", () => {
    discardTake();
    error.textContent = "";
    render();
    (consent.checked ? start : consent).focus();
  });
  window.addEventListener("pagehide", reset);
  document.addEventListener("localmeet:languagechange", () => {
    render();
    refreshMicrophones();
  });

  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (saving || !dialog.open) return;
    const usingMic = fromMicrophone();
    const file = usingMic ? take?.blob : fileInput.files[0];
    if (!file || (usingMic && (take.state !== "ready" || !consent.checked))) return;
    const body = new FormData();
    body.set("name", nameInput.value);
    const options = { method: "POST", mode: "same-origin", referrerPolicy: "same-origin", body };
    if (usingMic) {
      preview.pause();
      body.set("file", file, "voice-sample.webm");
      body.set("microphone_consent", "true");
    } else {
      if (fileInput.files.length > 2) {
        error.textContent = t("speakers.too_many_files");
        return;
      }
      body.set("file", file);
      if (fileInput.files[1]) body.set("second_file", fileInput.files[1]);
    }
    error.textContent = "";
    saving = true;
    render();
    try {
      try {
        await api("/api/speaker-profiles", options);
      } catch (failure) {
        if (failure.code !== "ConfirmationRequiredError") throw failure;
        const candidates = await api("/api/speaker-profiles/candidates", {
          method: "POST", mode: "same-origin", referrerPolicy: "same-origin",
          body: JSON.stringify({ name: nameInput.value.trim() }),
        });
        const profiles = candidates.map((profile) => t("identity.profile_option", profile)).join(", ");
        if (!window.confirm(t("identity.duplicate_name", { profiles }))) return;
        body.set("allow_homonym", "true");
        await api("/api/speaker-profiles", options);
      }
    } catch (failure) {
      error.textContent = failure.message || t("speakers.record_save_failed");
      return;
    } finally {
      saving = false;
      render();
    }
    close();
    form.dispatchEvent(new Event("speaker-profile:saved"));
  });
})();
