(() => {
  "use strict";
  const { api, t, toast, escapeHTML } = window.Meet2Notes;
  const form = document.querySelector("#group-form");
  const list = document.querySelector("#group-list");
  const headers = { "X-Say2Save": "groups" };
  let request = 0;

  async function refresh() {
    const id = ++request;
    try {
      const { groups } = await api("/api/groups");
      if (id !== request) return;
      const html = groups.map(group => `<div class="group-row">
        <div><strong translate="no">${escapeHTML(group.name)}</strong>
        <small translate="no">${escapeHTML(group.directory)}</small>
        <span>${escapeHTML(t(`groups.${group.status}`))}</span></div>
        <button class="button secondary" data-toggle-group="${group.id}" data-enable="${!group.enabled}">
          ${escapeHTML(t(group.enabled ? "groups.pause" : "groups.resume"))}
        </button></div>`).join("");
      if (list.dataset.last !== html) {
        list.innerHTML = html;
        list.dataset.last = html;
      }
    } catch (error) {
      list.textContent = error.message;
      delete list.dataset.last;
    }
  }

  form.addEventListener("submit", async event => {
    event.preventDefault();
    const buttons = form.querySelectorAll("button");
    buttons.forEach(button => { button.disabled = true; });
    try {
      await api("/api/groups", { method: "POST", headers, body: JSON.stringify({
        name: form.elements.groupName.value.trim(),
        directory: form.elements.directory.value.trim(),
        action: event.submitter?.value || "join",
      }) });
      form.reset();
      await refresh();
    } catch (error) { toast(error.message, "error"); }
    finally { buttons.forEach(button => { button.disabled = false; }); }
  });
  list.addEventListener("click", async event => {
    const button = event.target.closest("[data-toggle-group]");
    if (!button) return;
    const enable = button.dataset.enable;
    if (enable === "false" && !window.confirm(t("groups.pause_notice"))) return;
    button.disabled = true;
    try {
      await api(`/api/groups/${button.dataset.toggleGroup}?enabled=${enable}`, { method: "PUT", headers });
      await refresh();
    } catch (error) { toast(error.message, "error"); }
    finally { button.disabled = false; }
  });
  document.addEventListener("localmeet:languagechange", refresh);
  setInterval(() => { if (!document.hidden && list.getClientRects().length) refresh(); }, 10000);
  refresh();
})();
