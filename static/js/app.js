// Application composition and shared event routing.
import { api } from "./shared/api.js";
import * as auth from "./features/auth.js";
import * as columns from "./features/columns.js";
import { copyOnClick } from "./shared/clipboard.js";
import * as details from "./features/details.js";
import * as deviceMenu from "./features/device-menu.js";
import * as devices from "./features/devices.js";
import { $, initDom } from "./shared/dom.js";
import * as filters from "./features/filters.js";
import * as header from "./features/header.js";
import * as history from "./features/history.js";
import * as network from "./features/network.js";
import * as notices from "./features/notices.js";
import * as panel from "./features/panel.js";
import * as setup from "./features/setup.js";
import * as shell from "./features/shell.js";
import * as support from "./features/support.js";
import * as troubleshoot from "./features/troubleshoot.js";
import * as values from "./features/values.js";
import * as updates from "./features/updates.js";
import { appState } from "./shared/state.js";

function renderTable() {
  devices.renderHead();
  devices.renderRows(devices.computeList());
  columns.placePicker();
}

export function render() {
  filters.renderHomeFilter();
  notices.renderNotices();
  renderTable();
  panel.renderPanel();
}

function goHome() {
  if ($("devices").classList.contains("hidden")) return;
  const excluded = appState.deviceView === "excluded";
  if (!excluded && !appState.panelPage && !appState.selectionMode) return;
  if ((excluded || appState.selectionMode) && (!appState.exclusionsLoaded || appState.exclusionBusy)) return;
  panel.closePanel();
  if (excluded) filters.setDeviceView("active");
  else if (appState.selectionMode) filters.setSelectionMode(false);
  $("homeLink").focus({ preventScroll: true });
}

async function boot() {
  const { body } = await api("/api/state");
  if (body.logged_in) devices.loadDevices(); else shell.show("login");
}

let initialized = false;
export function initApp() {
  if (initialized) return;
  initialized = true;
  initDom();
  const config = JSON.parse($("app-config").textContent);
  appState.gatewayCategories = new Set(config.gatewayCategories);
  appState.historyEnabled = config.changeHistory === true;
  panel.registerPanelPage("menu", {
    body: "menuBody", backLabel: "Back to device",
    title: d => d.name || "(unnamed)",
    render: deviceMenu.menuSection, focus: "[data-panel-page]",
  });
  panel.registerPanelPage("details", {
    body: "panelBody", backLabel: "Back to device information",
    title: () => "Device information", render: details.fieldSections,
  });
  panel.registerPanelPage("raw", {
    body: "rawBody", backLabel: "Back to raw JSON",
    title: () => "Raw JSON", render: details.rawSection, focus: "[data-copy]",
  });
  panel.registerPanelPage("setup", {
    body: "setupBody", backLabel: "Back to set up in…",
    title: () => "Set up in…", render: setup.setupSection,
    focus: '[aria-selected="true"]',
  });
  panel.registerPanelPage("network", {
    body: "networkBody", backLabel: "Back to local network",
    title: () => "Local network", render: network.networkSection,
    focus: "[data-lan-check] input, [data-network-action='recheck']",
  });
  panel.registerPanelPage("fix", {
    body: "fixBody", backLabel: "Back to fix connection",
    title: () => "Fix connection", render: troubleshoot.fixSection,
    focus: "[data-fix-heading]",
    back: troubleshoot.backFix, stepBackLabel: troubleshoot.fixBackLabel,
  });
  panel.registerPanelPage("values", {
    body: "valuesBody", backLabel: "Back to current values",
    title: () => "Current values", render: values.valuesSection,
    focus: "[data-values-action]",
  });
  if (appState.historyEnabled) {
    panel.registerPanelPage("history", {
      body: "historyBody", backLabel: "Back to change history", title: () => "Change history",
      subtitle: history.historySubtitle, contextLabel: "History", context: history.historyContext,
      staticBody: true, enter: history.enterHistory, leave: history.resetHistory,
      capture: history.captureHistory,
    });
  }
  shell.initShell({
    closePanel: panel.closePanel,
    closePicker: columns.closePicker,
    layoutActions: header.layoutActions,
    positionFiltersPopover: filters.positionFiltersPopover,
    resetHistory: history.resetHistory,
  });
  history.initHistory({ openPanel: panel.openPanel,
    renderPanel: panel.renderPanel, focusPanelPage: panel.focusPanelPage,
    renderNotices: notices.renderNotices, loadDevices: devices.loadDevices });
  auth.initAuth({
    banner: shell.banner,
    loadDevices: devices.loadDevices,
    refreshStatus: devices.refreshStatus,
    resetExclusions: filters.resetExclusions,
    resetLan: network.resetLan,
    show: shell.show,
    stopCacheStatusTimer: devices.stopCacheStatusTimer,
  });
  devices.initDevices({
    applyExclusions: filters.applyExclusions,
    banner: shell.banner,
    changeBadge: notices.changeBadge,
    closePanel: panel.closePanel,
    exclusionError: filters.exclusionError,
    inCurrentView: filters.inCurrentView,
    indexChanges: notices.indexChanges,
    isWatchingScan: network.isWatchingScan,
    loadColumns: columns.loadColumns,
    loadHomes: filters.loadHomes,
    loadLan: network.loadLan,
    matchesFilters: filters.matchesFilters,
    openPanel: panel.openPanel,
    render,
    renderPanel: panel.renderPanel,
    resetExclusions: filters.resetExclusions,
    resetLan: network.resetLan,
    selectAllDevices: filters.selectAllDevices,
    selectionIds: filters.selectionIds,
    setDeviceSelected: filters.setDeviceSelected,
    show: shell.show,
    syncSelectionUi: filters.syncSelectionUi,
    validExclusions: filters.validExclusions,
    watchScan: network.watchScan,
  });
  columns.initColumns({
    columnChoices: devices.columnChoices,
    refreshStatus: devices.refreshStatus,
    renderTable,
  });
  filters.initFilters({
    closeMoreMenu: header.closeMoreMenu,
    closePanel: panel.closePanel,
    computeList: devices.computeList,
    focusPanelPage: panel.focusPanelPage,
    groupedRows: devices.groupedRows,
    loadColumns: columns.loadColumns,
    loadDevices: devices.loadDevices,
    render,
    renderHead: devices.renderHead,
    renderRows: devices.renderRows,
    resetLan: network.resetLan,
    syncTableSelection: devices.syncTableSelection,
  });
  notices.initNotices({
    inCurrentView: filters.inCurrentView,
    openPanel: panel.openPanel,
    show: shell.show,
    openHistory: history.openHistory,
  });
  panel.initPanel({
    loadDevices: devices.loadDevices,
    repaintSetup: setup.repaintSetup,
    resetSupport: support.resetSupport,
    saveExclusions: filters.saveExclusions,
    showScanBox: network.showScanBox,
  });
  setup.initSetup({
    inCurrentView: filters.inCurrentView,
    matchesFilters: filters.matchesFilters,
    renderPanel: panel.renderPanel,
  });
  network.initNetwork({
    exclusionError: filters.exclusionError,
    indexChanges: notices.indexChanges,
    indexDevices: devices.indexDevices,
    loadDevices: devices.loadDevices,
    render,
    renderPanel: panel.renderPanel,
    resetValues: values.resetValues,
  });
  values.initValues({ loadDevices: devices.loadDevices, navigatePanel: panel.navigatePanel, renderPanel: panel.renderPanel });
  support.initSupport({ renderPanel: panel.renderPanel });
  troubleshoot.initTroubleshoot({
    cancelScan: network.cancelScan,
    checkDevice: network.checkDevice,
    loadDevices: devices.loadDevices,
    navigatePanel: panel.navigatePanel,
    renderPanel: panel.renderPanel,
    scanFailure: network.scanFailure,
    show: shell.show,
    startScan: network.startScan,
    watchScan: network.watchScan,
  });
  header.initHeader({ goHome });
  if (config.checkForUpdates !== false) updates.initUpdates({ layoutActions: header.layoutActions });
  // Each eye controls only its own area, without repainting the other one.
  document.addEventListener("click", (e) => {
    const toggle = e.target.closest("[data-key-toggle]");
    if (!toggle) return;
    if (toggle.dataset.keyToggle === "panel") {
      appState.panelKeyVisible = !appState.panelKeyVisible;
      panel.renderPanel();
    } else {
      appState.tableKeysVisible = !appState.tableKeysVisible;
      renderTable();
      $("thead").querySelector("[data-key-toggle]").focus({ preventScroll: true });
    }
  });
  copyOnClick($("rows"));
  copyOnClick($("panelBody"));
  copyOnClick($("rawBody"));
  copyOnClick($("setupBody"));
  copyOnClick($("networkBody"));
  copyOnClick($("fixBody"));
  copyOnClick($("valuesBody"));
  document.addEventListener("keydown", (e) => {
    // Let Escape close a modal without changing the view behind it.
    if (e.key === "Escape" && document.querySelector("dialog[open]")) return;
    if (e.key === "Escape" && !$("filtersPopover").classList.contains("hidden")) {
      e.preventDefault(); e.stopPropagation(); filters.closeFilters(true); return;
    }
    if (e.key === "Escape" && columns.pickerOpen()) {
      e.preventDefault(); e.stopPropagation(); columns.closePicker(true); return;
    }
    if (e.key === "Escape") {
      if (appState.selectionMode && !appState.panelPage) { e.preventDefault(); filters.setSelectionMode(false); }
      else panel.backPanel();
    }
  });
  boot();
}

initApp();
