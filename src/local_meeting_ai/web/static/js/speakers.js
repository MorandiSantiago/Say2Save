(() => {
  const api = (...args) => window.Meet2Notes.api(...args);
  const t = (...args) => window.Meet2Notes.t(...args);
  const list = document.querySelector("#speaker-profile-list"), options = document.querySelector("#speaker-filter-options"), results = document.querySelector("#speaker-meeting-results");
  const deleteDialog = document.querySelector("#delete-speaker-profile-dialog");
  const deleteForm = document.querySelector("#delete-speaker-profile-form");
  let pendingDelete = null;
  let profiles = [];
  const voiceAudio = new Audio();
  let playingProfileId = null;
  const escape = (v) => String(v).replace(/[&<>'"]/g, (x) => ({ "&":"&amp;", "<":"&lt;", ">":"&gt;", "'":"&#39;", '"':"&quot;" }[x]));
  const icon = (name) => ({
    play: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="m8 5 11 7-11 7V5Z"/></svg>',
    stop: '<svg viewBox="0 0 24 24" aria-hidden="true"><rect x="7" y="6" width="10" height="12" rx="1"/></svg>',
    rename: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="m4 16-.5 4.5L8 20l11-11-4-4L4 16Z"/><path d="m13 7 4 4"/></svg>',
    delete: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M4 7h16M10 11v6M14 11v6M6 7l1 14h10l1-14M9 7V4h6v3"/></svg>',
  })[name];
  async function load() { profiles = await api("/api/speaker-profiles"); render(); }
  function profileInfo(profile) {
    const key = profile.meeting_count === 1 ? "identity.voice_count_one" : "identity.voice_count";
    return `${t("identity.profile_ref", { id: profile.id })} · ${t(key, { count: profile.meeting_count })}`;
  }

  // Profiles and settings load independently. Keep selections and playback intact.
  document.addEventListener("localmeet:languagechange", () => {
    for (const profile of profiles) {
      const info = list.querySelector(`[data-profile-info="${profile.id}"]`);
      const option = options.querySelector(`input[value="${profile.id}"] + span`);
      if (info) info.textContent = profileInfo(profile);
      if (option) option.textContent = t("identity.profile_option", profile);
    }
  });

  function render() {
    list.innerHTML = profiles.length ? profiles.map(p => {
      return `<article class="saved-voice"><span class="saved-voice-mark">${escape(p.name[0]?.toUpperCase() || "V")}</span><div><strong>${escape(p.name)}</strong><small data-profile-info="${p.id}">${escape(profileInfo(p))}</small></div><div class="saved-voice-actions"><button class="text-button" data-play-profile="${p.id}" aria-pressed="${p.id === playingProfileId}" title="${p.id === playingProfileId ? "Stop" : "Play saved voice"}">${icon(p.id === playingProfileId ? "stop" : "play")} ${p.id === playingProfileId ? "Stop" : "Play"}</button><button class="text-button" data-takes="${p.id}" data-i18n="takes.list">${escape(t("takes.list"))}</button><button class="text-button" data-rename="${p.id}">${icon("rename")} Rename</button><button class="text-button danger" data-delete="${p.id}">${icon("delete")} Delete</button></div></article>`;
    }).join("") : `<div class="result-empty"><strong>No saved voices yet</strong><span>Remember a speaker from a meeting or add a voice sample.</span></div>`;
    options.innerHTML = profiles.length ? profiles.map(p => `<label><input type="checkbox" value="${p.id}"><span>${escape(t("identity.profile_option", p))}</span></label>`).join("") : `<span class="muted">Save a voice first to filter meetings.</span>`;
    results.innerHTML = `<div class="result-empty"><strong>Select speakers</strong><span>Choose one or more people above to search their meetings.</span></div>`;
  }
  document.querySelectorAll("[data-speaker-tab]").forEach(button => button.addEventListener("click", () => { document.querySelectorAll("[data-speaker-tab]").forEach(x => x.classList.toggle("active", x === button)); document.querySelectorAll("[data-speaker-panel]").forEach(x => x.hidden = x.dataset.speakerPanel !== button.dataset.speakerTab); }));
  document.querySelector("#add-speaker-profile").addEventListener("click", () => {
    if (playingProfileId !== null) stopVoice();
  });
  document.querySelector("#speaker-profile-form").addEventListener("speaker-profile:saved", () => {
    load().catch(e => { list.textContent = e.message; });
  });
  function syncPlaybackControls() { list.querySelectorAll("[data-play-profile]").forEach(button => { const active = Number(button.dataset.playProfile) === playingProfileId; button.setAttribute("aria-pressed", String(active)); button.title = window.Meet2Notes.translateLiteral(active ? "Stop" : "Play saved voice"); button.innerHTML = `${icon(active ? "stop" : "play")} ${active ? "Stop" : "Play"}`; }); }
  function stopVoice() { voiceAudio.pause(); voiceAudio.currentTime = 0; playingProfileId = null; syncPlaybackControls(); }
  async function toggleVoice(profileId) { if (playingProfileId === profileId && !voiceAudio.paused) { stopVoice(); return; } voiceAudio.pause(); voiceAudio.src = `/api/speaker-profiles/${profileId}/audio`; playingProfileId = profileId; try { await voiceAudio.play(); syncPlaybackControls(); } catch { playingProfileId = null; syncPlaybackControls(); alert(t("speakers.play_error")); } }
  voiceAudio.addEventListener("ended", () => { playingProfileId = null; syncPlaybackControls(); });
  voiceAudio.addEventListener("error", () => { if (playingProfileId !== null) { playingProfileId = null; syncPlaybackControls(); } });
  async function manageTakes(profile) {
    const dialog = document.querySelector("#manage-takes");
    const list = document.querySelector("#manage-takes-list");
    const endpoint = `/api/speaker-profiles/${profile.id}/takes`;
    const ids = await api(endpoint);
    stopVoice();
    document.querySelector("#manage-takes-title").textContent = `${t("takes.list")} · ${profile.name}`;
    const form = document.querySelector("#upload-take");
    const input = document.querySelector("#take-file");
    const audio = document.querySelector("#take-file-preview");
    const consent = document.querySelector("#take-file-consent");
    const save = form.querySelector("button");
    const status = document.querySelector("#take-file-status");
    let url = null, saving = false;
    function resetPreview() {
      audio.pause();
      audio.removeAttribute("src");
      audio.load();
      audio.hidden = true;
      if (url) URL.revokeObjectURL(url);
      url = null;
      consent.checked = false;
      consent.disabled = save.disabled = true;
    }
    resetPreview();
    input.disabled = false;
    input.value = status.textContent = "";
    input.onchange = () => {
      resetPreview();
      status.textContent = "";
      if (!input.files[0]) return;
      url = URL.createObjectURL(input.files[0]);
      audio.src = url;
      audio.hidden = false;
      status.textContent = t("takes.listen");
    };
    audio.onplaying = () => {
      if (url && audio.currentSrc === url && !saving) consent.disabled = false;
    };
    consent.onchange = () => { save.disabled = !consent.checked || consent.disabled; };
    form.onsubmit = async event => {
      event.preventDefault();
      if (!url || saving || !consent.checked || consent.disabled) return;
      const body = new FormData();
      body.set("file", input.files[0]);
      body.set("consent", "true");
      saving = input.disabled = consent.disabled = save.disabled = true;
      status.textContent = t("takes.saving");
      try {
        const id = await api(endpoint, {
          method: "POST", mode: "same-origin", referrerPolicy: "same-origin", body,
        });
        if (list.onclick !== removeTake) return;
        if (!list.children.length) list.textContent = "";
        list.insertAdjacentHTML("beforeend", row(id));
        resetPreview();
        input.value = "";
        status.textContent = t("takes.saved");
      } catch (error) {
        if (list.onclick !== removeTake) return;
        status.textContent = error.message;
        consent.disabled = save.disabled = false;
      } finally {
        saving = false;
        if (list.onclick === removeTake) input.disabled = false;
      }
    };
    const row = id => `<div>
      <strong>${escape(id < 0 ? t("takes.uploaded") : t("takes.source", { id }))}</strong>
      <audio controls preload="none" src="${endpoint}/${id}"></audio>
      <button type="button" class="text-button danger" data-remove-take="${id}">${escape(t("takes.remove"))}</button>
    </div>`;
    list.innerHTML = ids.map(row).join("");
    if (!ids.length) list.textContent = t("takes.none");
    const removeTake = async event => {
      const button = event.target.closest("[data-remove-take]");
      if (!button || !confirm(t("takes.ask"))) return;
      button.disabled = true;
      try {
        await api(`${endpoint}/${button.dataset.removeTake}`, {
          method: "DELETE", mode: "same-origin", referrerPolicy: "same-origin",
        });
        button.parentElement.querySelector("audio").pause();
        button.parentElement.remove();
        if (!list.children.length) list.textContent = t("takes.none");
      } catch (error) {
        button.disabled = false;
        alert(error.message);
      }
    };
    list.onclick = removeTake;
    dialog.onclose = () => {
      list.onclick = null;
      resetPreview();
      input.value = "";
      list.querySelectorAll("audio").forEach(audio => audio.pause());
      list.replaceChildren();
    };
    dialog.showModal();
  }

  async function renameProfile(profile) {
    const name = prompt(t("identity.rename_prompt"), profile.name)?.trim();
    if (!name || name === profile.name) return;
    const matches = await api("/api/speaker-profiles/candidates", {
      method: "POST", mode: "same-origin", referrerPolicy: "same-origin",
      body: JSON.stringify({ name }),
    });
    if (matches.some(item => item.id !== profile.id)) return alert(t("identity.duplicate_name"));
    try {
      await api(`/api/speaker-profiles/${profile.id}`, {
        method: "PATCH", mode: "same-origin", referrerPolicy: "same-origin",
        body: JSON.stringify({ name }),
      });
    } catch (error) {
      if (error.code === "ConfirmationRequiredError") return alert(t("identity.duplicate_name"));
      throw error;
    }
    await load();
  }

  document.addEventListener("click", async (event) => {
    const manage = event.target.closest("[data-takes]");
    if (manage) {
      const profile = profiles.find(item => item.id === Number(manage.dataset.takes));
      if (profile) await manageTakes(profile).catch(error => alert(error.message));
      return;
    }
    const play = event.target.closest("[data-play-profile]");
    const rename = event.target.closest("[data-rename]");
    const del = event.target.closest("[data-delete]");
    if (play) {
      await toggleVoice(Number(play.dataset.playProfile));
    } else if (rename) {
      const profile = profiles.find((item) => item.id === Number(rename.dataset.rename));
      if (profile) await renameProfile(profile).catch((error) => alert(error.message));
    } else if (del) {
      pendingDelete = profiles.find((item) => item.id === Number(del.dataset.delete));
      if (!pendingDelete) return;
      deleteForm.reset();
      document.querySelector("#delete-speaker-profile-name").textContent =
        t("identity.profile_option", pendingDelete);
      document.querySelector("#delete-speaker-profile-error").textContent = "";
      deleteDialog.showModal();
    }
  });
  document.querySelector("#cancel-delete-speaker-profile").addEventListener("click", () => deleteDialog.close());
  deleteForm.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (!pendingDelete) return;
    const profileId = pendingDelete.id;
    const confirmButton = deleteForm.querySelector('[type="submit"]');
    if (confirmButton.disabled) return;
    confirmButton.disabled = true;
    try {
      if (playingProfileId === profileId) stopVoice();
      await api(`/api/speaker-profiles/${profileId}?history=${deleteForm.elements.history.value}`,
        { method: "DELETE", mode: "same-origin", referrerPolicy: "same-origin" });
      deleteDialog.close();
      pendingDelete = null;
      await load();
    } catch (error) {
      document.querySelector("#delete-speaker-profile-error").textContent = error.message;
    } finally {
      confirmButton.disabled = false;
    }
  });
  options.addEventListener("change", async () => { const ids = [...options.querySelectorAll("input:checked")].map(x => x.value); if (!ids.length) return render(); const meetings = await api(`/api/speaker-profiles/meetings?${ids.map(id => `profile_ids=${id}`).join("&")}`); results.innerHTML = meetings.length ? meetings.map(m => `<a class="speaker-meeting-row" href="/?meeting=${m.id}"><strong>${escape(m.title)}</strong><span>${new Date(m.started_at || m.created_at).toLocaleString()}</span></a>`).join("") : `<div class="result-empty"><strong>No matching meetings</strong><span>No saved meeting contains every selected speaker yet.</span></div>`; });
  load().catch(e => { list.textContent = e.message; });
})();
