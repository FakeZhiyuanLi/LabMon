// Create/edit dialogs for projects, tasks and notes.

import { api } from "./api.js";
import { esc, label, safeURL, isNum } from "./format.js";
import { $, $$, NON_NODE_LABELS } from "./ui.js";
import { TASK_STATUSES } from "./tasks.js";

const PROJECT_STATUSES = ["active", "planned", "review", "blocked", "paused", "done", "archived"];
const PRIORITIES = ["low", "medium", "high", "urgent"];

const field = (labelText, name, value = "", attrs = "") =>
  `<label class="field"><span>${esc(labelText)}</span><input name="${name}" value="${esc(value)}" ${attrs}></label>`;
const area = (labelText, name, value = "", attrs = "") =>
  `<label class="field"><span>${esc(labelText)}</span><textarea name="${name}" rows="4" ${attrs}>${esc(value)}</textarea></label>`;
const select = (labelText, name, options, selected) =>
  `<label class="field"><span>${esc(labelText)}</span><select name="${name}">` +
  options.map(([value, text]) => `<option value="${esc(value)}"${value === selected ? " selected" : ""}>${esc(text)}</option>`).join("") +
  `</select></label>`;
const linkRow = (l = { label: "", url: "" }) =>
  `<div class="link-edit"><input name="link-label" placeholder="Label (e.g. Website)" value="${esc(l.label)}" maxlength="100" aria-label="Link label">` +
  `<input name="link-url" type="url" placeholder="https://…" value="${esc(l.url)}" aria-label="Link URL">` +
  `<button class="icon-btn" type="button" data-remove-link aria-label="Remove link">×</button></div>`;

function placeOptions(data) {
  const nodes = (data.nodes || []).map((n) => [n.id, n.name || n.id]);
  return [...nodes, ...Object.entries(NON_NODE_LABELS)];
}

// Services this project depends on: its page shows their state and Home flags the project when one fails.
function servicePicker(data, p) {
  const chosen = new Set(p.services || []);
  const refs = (data.nodes || []).flatMap((n) => (n.services || []).filter((s) => s.subState !== "readiness").map((s) => [`${n.id}/${s.name}`, s.name, n.name || n.id]));
  for (const ref of chosen) if (!refs.some(([r]) => r === ref)) refs.push([ref, ref.split("/").slice(1).join("/"), ref.split("/")[0]]);
  if (!refs.length) return "";
  const boxes = refs
    .map(([ref, name, node]) => `<label><input type="checkbox" name="service-ref" value="${esc(ref)}"${chosen.has(ref) ? " checked" : ""}> ${esc(name)} <small>${esc(node)}</small></label>`)
    .join("");
  return `<details class="more-fields"${chosen.size ? " open" : ""}><summary>Services it depends on</summary><div class="service-pick">${boxes}</div></details>`;
}

function projectForm(data, p) {
  return (
    field("Name", "name", p.name, 'required maxlength="120"') +
    `<div class="grid-2">${select("Status", "status", PROJECT_STATUSES.map((s) => [s, label(s)]), p.status)}` +
    `${select("Runs on", "node", placeOptions(data), p.node)}</div>` +
    `<fieldset class="field"><legend>Links</legend><div id="link-rows">${(p.links || []).map(linkRow).join("") || linkRow()}</div>` +
    `<button class="btn ghost small" type="button" data-add-link>Add link</button></fieldset>` +
    servicePicker(data, p) +
    area("Description", "description", p.description, 'maxlength="4000"') +
    area("Next action", "nextAction", p.nextAction, 'maxlength="500" rows="2"') +
    `<details class="more-fields"${(p.workspaces || []).length ? " open" : ""}><summary>Where the work happens</summary>` +
    area("Folders and Git repositories, one per line", "workspaces", (p.workspaces || []).join("\n"), 'rows="3" maxlength="3700" spellcheck="false" placeholder="github.com/owner/repo&#10;ms1:~/code/app"') +
    `<p class="field-help">An agent that starts work in one of these reads this project's state, tasks and latest handoff first.</p></details>` +
    `<details class="more-fields"${p.owner || p.dueDate || isNum(p.progress) || (p.priority && p.priority !== "medium") ? " open" : ""}><summary>Planning details</summary>` +
    `<div class="grid-2">${select("Priority", "priority", PRIORITIES.map((x) => [x, label(x)]), p.priority || "medium")}` +
    `${field("Owner", "owner", p.owner, 'maxlength="120"')}${field("Due date", "dueDate", p.dueDate, 'type="date"')}` +
    `${field("Progress (%)", "progress", isNum(p.progress) ? String(p.progress) : "", 'type="number" min="0" max="100" step="1"')}</div></details>`
  );
}

function taskForm(data, t) {
  return (
    field("Title", "title", t.title, 'required maxlength="200"') +
    `<div class="grid-2">${select("Project", "projectId", (data.projects || []).map((p) => [p.id, p.name]), t.projectId)}` +
    `${select("Status", "status", TASK_STATUSES.map((s) => [s, label(s)]), t.status)}</div>` +
    area("Details", "description", t.description, 'maxlength="4000"') +
    `<div class="grid-2">${select("Priority", "priority", PRIORITIES.map((x) => [x, label(x)]), t.priority || "medium")}` +
    `${field("Owner", "owner", t.owner, 'maxlength="120"')}${field("Due date", "dueDate", t.dueDate, 'type="date"')}</div>`
  );
}

function noteForm(data, projectId) {
  return (
    select("Project", "projectId", (data.projects || []).map((p) => [p.id, p.name]), projectId) +
    area("Note", "text", "", 'required maxlength="4000" rows="6"')
  );
}

function collectLinks(form) {
  const labels = $$('input[name="link-label"]', form).map((i) => i.value.trim());
  const urls = $$('input[name="link-url"]', form).map((i) => i.value.trim());
  const links = [];
  urls.forEach((url, i) => {
    if (!url && !labels[i]) return;
    if (!safeURL(url)) throw new Error(`"${url || labels[i]}" isn't a complete http:// or https:// address.`);
    links.push({ label: labels[i] || "Link", url });
  });
  return links;
}

function payload(kind, form, editing) {
  const v = Object.fromEntries(new FormData(form));
  delete v["link-label"];
  delete v["link-url"];
  delete v["service-ref"];
  if (kind === "project") {
    v.links = collectLinks(form);
    if ($$('input[name="service-ref"]', form).length) v.services = $$('input[name="service-ref"]:checked', form).map((i) => i.value);
    v.progress = v.progress === "" || v.progress == null ? null : Number(v.progress);
    v.workspaces = String(v.workspaces || "").split("\n").map((line) => line.trim()).filter(Boolean);
  }
  if (editing) v.revision = editing.revision;
  return v;
}

export function createEditor({ getData, onSaved, toast }) {
  const dialog = $("#editor");
  const form = $("#editor-form");
  let current = null;
  let returnFocus = null;

  function open(kind, record, defaults = {}) {
    const data = getData();
    if (!data) return toast("Still connecting to the tracker. Try again in a moment.", true);
    if ((kind === "task" || kind === "note") && !(data.projects || []).length) return toast("Add a project first.", true);
    current = { kind, record };
    returnFocus = document.activeElement;
    const titles = { project: record ? "Edit project" : "New project", task: record ? "Edit task" : "New task", note: "Add note" };
    $("#editor-title").textContent = titles[kind];
    const firstProject = (data.projects || [])[0]?.id;
    let html = "";
    if (kind === "project") html = projectForm(data, record || { status: "active", node: "unassigned", priority: "medium" });
    if (kind === "task") html = taskForm(data, record || { status: defaults.status || "todo", projectId: defaults.projectId || firstProject, priority: "medium" });
    if (kind === "note") html = noteForm(data, defaults.projectId || firstProject);
    $("#editor-fields").innerHTML = html;
    $("#editor-error").hidden = true;
    $("#editor-delete").hidden = !(kind === "task" && record);
    $("#editor-save").disabled = false;
    $("#editor-save").textContent = kind === "note" ? "Add note" : record ? "Save" : "Create";
    dialog.showModal();
    $("#editor-fields input, #editor-fields textarea, #editor-fields select")?.focus();
  }

  function close() {
    dialog.close();
    current = null;
    returnFocus?.focus?.();
  }

  function fail(error) {
    const box = $("#editor-error");
    box.textContent = error.status === 409 ? "Someone else changed this while you were editing. Close the dialog to see the latest version, then try again." : error.message;
    box.hidden = false;
    $("#editor-save").disabled = false;
    $("#editor-save").textContent = "Try again";
    if (error.status === 409) onSaved();
  }

  async function save(event) {
    event.preventDefault();
    if (!current || !form.reportValidity()) return;
    const { kind, record } = current;
    let body;
    try {
      body = payload(kind, form, record);
    } catch (error) {
      return fail(error);
    }
    $("#editor-save").disabled = true;
    $("#editor-save").textContent = "Saving…";
    try {
      if (kind === "project") record ? await api.updateProject(record.id, body) : await api.createProject(body);
      if (kind === "task") record ? await api.updateTask(record.id, body) : await api.createTask(body);
      if (kind === "note") await api.addNote(body);
      close();
      toast(kind === "note" ? "Note added" : record ? "Saved" : "Created");
      onSaved();
    } catch (error) {
      fail(error);
    }
  }

  async function removeTask() {
    if (!current?.record || !confirm(`Delete the task "${current.record.title}"? This can't be undone.`)) return;
    try {
      await api.deleteTask(current.record.id, current.record.revision);
      close();
      toast("Task deleted");
      onSaved();
    } catch (error) {
      fail(error);
    }
  }

  form.addEventListener("submit", save);
  form.addEventListener("click", (event) => {
    if (event.target.closest("[data-add-link]")) {
      $("#link-rows").insertAdjacentHTML("beforeend", linkRow());
      $$("#link-rows .link-edit").at(-1).querySelector("input").focus();
    }
    const remove = event.target.closest("[data-remove-link]");
    if (remove) remove.closest(".link-edit").remove();
  });
  $("#editor-cancel").addEventListener("click", close);
  $("#editor-close").addEventListener("click", close);
  $("#editor-delete").addEventListener("click", removeTask);
  dialog.addEventListener("cancel", (event) => {
    event.preventDefault();
    close();
  });

  return { open };
}
