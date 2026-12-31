// Columns: the picker at the end of the table's heading. The server keeps which
// columns are hidden, so every browser shows the same ones.
import { api } from "../shared/api.js";
import { $ } from "../shared/dom.js";
import { esc } from "../shared/html.js";
import { icon } from "../shared/icons.js";
import { placePopover } from "../shared/popover.js";
import { appState } from "../shared/state.js";

// Cross-feature actions are connected by app.js.
let columnChoices, refreshStatus, renderTable;

let saved = [];                    // what the server last said is hidden
let saving = Promise.resolve();    // saves go one after the other, in the order of the clicks
let unsaved = 0;
let changes = 0;
let saveFailed = false;

function useSaved() {
  appState.hiddenColumns = new Set(saved);
  syncChoices();
}

// The caller repaints the table. A failure keeps the columns as they are.
async function loadColumns() {
  if (unsaved) return;
  const asked = changes;
  const { ok, body } = await api("/api/table-columns");
  // A reply asked for before a change here would undo it.
  if (!ok || !Array.isArray(body.hidden) || asked !== changes) return;
  saved = body.hidden;
  useSaved();
}

function showColumn(key, shown) {
  changes++; unsaved++;
  if (shown) appState.hiddenColumns.delete(key); else appState.hiddenColumns.add(key);
  if (saveFailed) { saveFailed = false; refreshStatus(""); }
  renderTable();
  saving = saving.then(async () => {
    const { ok, body } = await api("/api/table-columns", {
      method: "PATCH", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ [shown ? "show" : "hide"]: [key] }),
    });
    unsaved--;
    if (ok) saved = body.hidden;
    else { saveFailed = true; refreshStatus("Could not save your columns. Try again.", "error"); }
    if (unsaved) return;   // a later click is still to be saved
    useSaved(); renderTable();
  });
}

function syncChoices() {
  for (const input of $("columnChoices").querySelectorAll("input")) input.checked = !appState.hiddenColumns.has(input.value);
}

function pickerOpen() { return !$("columnsPopover").classList.contains("hidden"); }

function placePicker() { placePopover($("columnsPopover"), $("columnsBtn")); }

function openPicker() {
  $("columnChoices").innerHTML = columnChoices().map(({ key, label }) =>
    `<label class="column-choice"><input type="checkbox" value="${esc(key)}">${esc(label)}</label>`).join("");
  syncChoices();
  $("columnsPopover").classList.remove("hidden");
  $("columnsBtn").setAttribute("aria-expanded", "true");
  placePicker();
  $("columnChoices").querySelector("input").focus({ preventScroll: true });
}

function closePicker(refocus = false) {
  $("columnsPopover").classList.add("hidden");
  const button = $("columnsBtn");   // missing while devices are being selected
  if (!button) return;
  button.setAttribute("aria-expanded", "false");
  if (refocus) button.focus({ preventScroll: true });
}

let initialized = false;
function initColumns(actions = {}) {
  if (initialized) return;
  initialized = true;
  ({ columnChoices, refreshStatus, renderTable } = actions);
  $("columnsClose").innerHTML = icon("close");
  $("columnsClose").onclick = () => closePicker(true);
  // The heading is repainted often, so its button is found on each click.
  $("thead").addEventListener("click", (e) => {
    if (!e.target.closest("#columnsBtn")) return;
    if (pickerOpen()) closePicker(true); else openPicker();
  });
  $("columnChoices").addEventListener("change", (e) => showColumn(e.target.value, e.target.checked));
  for (const event of ["click", "focusin"]) document.addEventListener(event, (e) => {
    if (pickerOpen() && !e.target.closest("#columnsPopover, #columnsBtn")) closePicker();
  });
  window.addEventListener("resize", placePicker);
  window.addEventListener("scroll", placePicker, true);
}

export { closePicker, initColumns, loadColumns, pickerOpen, placePicker };
