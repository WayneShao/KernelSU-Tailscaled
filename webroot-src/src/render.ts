import { language, t } from "./i18n";
import type { ComponentState, Lifecycle, RuntimeStatus } from "./model";
import type { EngineStatus } from './engine';

function appendText(parent: HTMLElement, tagName: keyof HTMLElementTagNameMap, text: string, className?: string): HTMLElement {
  const element = document.createElement(tagName);
  element.textContent = text;
  if (className) element.className = className;
  parent.append(element);
  return element;
}

function valueOrDash(value: string | null): string {
  return value && value.length > 0 ? value : "--";
}

function preference(value: boolean | null): string {
  if (value === null) return t("unknown");
  return value ? t("accept") : t("reject");
}

function addFact(parent: HTMLElement, label: string, value: string): void {
  const row = document.createElement("div");
  row.className = "fact-row";
  appendText(row, "dt", label);
  appendText(row, "dd", value);
  parent.append(row);
}

function addComponent(parent: HTMLElement, label: string, state: ComponentState): void {
  const row = document.createElement("div");
  row.className = "component-row";
  row.dataset.state = state;
  appendText(row, "span", label);
  appendText(row, "span", state === "running" ? t("running") : state === "stopped" ? t("stopped") : t("unknown"), "component-value");
  parent.append(row);
}

function addButton(parent: HTMLElement, action: string, label: string, title: string): HTMLButtonElement {
  const icons: Record<string, string> = {
    enable: "power",
    disable: "power-off",
    refresh: "refresh-cw",
    "copy-ip": "copy",
    restart: "rotate-cw",
    logs: "scroll-text",
    "refresh-logs": "refresh-cw",
    back: "arrow-left",
    "open-panel": "external-link",
    diagnostics: "stethoscope",
    "refresh-diagnostics": "refresh-cw",
    "migration-status": "list-checks",
    "migrate-legacy": "import",
    "apply-staged": "package-check",
  };
  const button = document.createElement("button");
  button.type = "button";
  button.dataset.action = action;
  button.title = title;
  button.setAttribute("aria-label", title);
  const icon = document.createElement("i");
  icon.setAttribute("data-lucide", icons[action] ?? "circle");
  icon.setAttribute("aria-hidden", "true");
  button.append(icon);
  const iconOnly = ["refresh", "copy-ip", "restart", "refresh-logs", "refresh-diagnostics"].includes(action);
  if (iconOnly) button.className = "icon-button";
  appendText(button, "span", label, iconOnly ? "visually-hidden" : undefined);
  parent.append(button);
  return button;
}

export function renderDashboard(root: HTMLElement, status: RuntimeStatus): void {
  const lifecycleLabels: Record<Lifecycle, string> = {
    disabled: t("disabled"), stopped: t("stopped"), starting: t("starting"), running: t("running"),
    degraded: t("degraded"), failed: t("failed"), "migration-required": t("migrationRequired"),
  };
  root.replaceChildren();

  const header = createHeader();
  appendText(header, "h1", "KernelSU-Tailscaled");
  appendText(header, "p", status.hostname ?? t("unknownDevice"), "device-name");
  const state = appendText(header, "p", `${lifecycleLabels[status.lifecycle]} · ${status.backendState}`, "backend-state");
  state.dataset.lifecycle = status.lifecycle;
  root.append(header);

  const actions = document.createElement("nav");
  actions.className = "primary-actions";
  actions.setAttribute("aria-label", t("runtimeControls"));
  const migrationRequired = status.lifecycle === "migration-required" || status.diagnostics.some((item) => item.code === "migration-required");
  const awaitingEnable = status.diagnostics.some((item) => item.code === "migration-awaiting-enable");
  const enable = !status.enabled || awaitingEnable;
  if (!migrationRequired) addButton(actions, enable ? "enable" : "disable", enable ? t("enable") : t("disable"), enable ? t("enableTailscale") : t("disableTailscale"));
  addButton(actions, "refresh", t("refresh"), t("refreshStatus"));
  addButton(actions, "copy-ip", t("copyIP"), t("copyIPv4")).disabled = status.ipv4 === null;
  addButton(actions, "restart", t("restart"), t("restartModule")).disabled = !status.enabled || migrationRequired || awaitingEnable;
  root.append(actions);

  const updateControls = document.createElement("section");
  appendText(updateControls, "h2", t("updateControls"));
  const updateFacts = document.createElement("dl");
  addFact(updateFacts, t("currentRuntime"), status.runtime.activeVersion ?? t("unknown"));
  addFact(updateFacts, t("stagedVersion"), status.runtime.stagedVersion ?? t("none"));
  updateControls.append(updateFacts);
  addButton(updateControls, 'engine-page', t("engineUpdate"), t("engineUpdateDescription"));
  if (status.runtime.stagedVersion) {
    appendText(updateControls, "p", t("stagedNotice"), "notice");
    addButton(updateControls, "apply-staged", t("applyStaged"), t("applyStaged"));
  }
  root.append(updateControls);

  if (migrationRequired || status.diagnostics.length > 0 || status.health.length > 0) {
    const warnings = document.createElement("section");
    warnings.className = "diagnostics";
    appendText(warnings, "h2", t("diagnostics"));
    for (const diagnostic of status.diagnostics) {
      const item = document.createElement("div");
      item.className = "diagnostic";
      item.dataset.severity = diagnostic.severity;
      appendText(item, "span", diagnostic.code, "diagnostic-code");
      appendText(item, "p", diagnostic.message);
      warnings.append(item);
    }
    for (const message of status.health) {
      const item = appendText(warnings, "p", message, "upstream-health");
      item.dataset.severity = "warning";
    }
    if (migrationRequired) addButton(warnings, "migrate-legacy", t("migrate"), t("migrateDescription"));
    root.append(warnings);
  }

  const network = document.createElement("section");
  appendText(network, "h2", t("network"));
  const facts = document.createElement("dl");
  addFact(facts, t("enabledIntent"), status.enabled ? t("enabled") : t("disabled"));
  addFact(facts, "Tailscale IPv4", valueOrDash(status.ipv4));
  addFact(facts, t("mode"), status.mode === "native" ? "Native TUN" : "Userspace");
  addFact(facts, t("acceptRoutes"), preference(status.acceptRoutes));
  addFact(facts, t("acceptDNS"), preference(status.acceptDNS));
  addFact(facts, t("exitNode"), valueOrDash(status.exitNode));
  network.append(facts);
  root.append(network);

  const health = document.createElement("section");
  appendText(health, "h2", t("components"));
  const components = document.createElement("div");
  components.className = "component-list";
  addComponent(components, "Supervisor", status.components.supervisor);
  addComponent(components, "tailscaled", status.components.daemon);
  addComponent(components, t("dataPlane"), status.components.dataPlane);
  addComponent(components, t("localPanel"), status.components.web);
  health.append(components);
  root.append(health);

  const versions = document.createElement("section");
  appendText(versions, "h2", t("versions"));
  const versionFacts = document.createElement("dl");
  addFact(versionFacts, t("module"), status.moduleVersion);
  addFact(versionFacts, "Tailscale", status.tailscaleVersion);
  addFact(versionFacts, t("activeRuntime"), status.runtime.activeVersion ?? t("unknown"));
  addFact(versionFacts, t("stagedRuntime"), status.runtime.stagedVersion ?? t("none"));
  addFact(versionFacts, t("previousRuntime"), status.runtime.previousVersion ?? t("none"));
  versions.append(versionFacts);
  root.append(versions);

  const secondary = document.createElement("nav");
  secondary.className = "secondary-actions";
  secondary.setAttribute("aria-label", t("detailsActions"));
  addButton(secondary, "logs", t("logs"), t("viewLogs"));
  addButton(secondary, "diagnostics", t("diagnosticRecords"), t("viewDiagnostics"));
  addButton(secondary, "migration-status", t("migrationStatus"), t("viewMigrationStatus"));
  addButton(secondary, "open-panel", t("openPanel"), t("openTailscalePanel")).disabled = migrationRequired || awaitingEnable;
  root.append(secondary);
}

export function renderEngineUpdate(root: HTMLElement, status: EngineStatus): void {
  root.replaceChildren();
  const header = createHeader();
  appendText(header, 'h1', t("engineUpdate"));
  root.append(header);
  const section = document.createElement('section');
  const facts = document.createElement('dl');
  addFact(facts, t("currentEngine"), status.current || t("unknown"));
  addFact(facts, t("stableRelease"), status.latest || t("notChecked"));
  addFact(facts, t("verifiedEngine"), status.staged || t("none"));
  section.append(facts);
  appendText(section, 'p', t("engineNotice"));
  addButton(section, 'engine-check', t("checkUpdates"), t("checkStable"));
  if (status.latest) addButton(section, 'engine-prepare',
    status.latest === status.current ? t("redownload") : t("download"), t("downloadEngine"));
  if (status.staged) addButton(section, 'engine-apply', t("applyEngine"), t("applyVerified"));
  addButton(section, 'back', t("back"), t("backToStatus"));
  root.append(section);
}

export function renderLogs(root: HTMLElement, logs: string, kind: "logs" | "diagnostics" = "logs"): void {
  root.replaceChildren();
  const header = createHeader();
  appendText(header, "p", "KernelSU-Tailscaled", "eyebrow");
  appendText(header, "h1", kind === "logs" ? t("runtimeLogs") : t("diagnosticRecords"));
  root.append(header);
  const pre = document.createElement("pre");
  pre.textContent = logs || t("noLogs");
  root.append(pre);
  const actions = document.createElement("nav");
  actions.className = "secondary-actions";
  addButton(actions, kind === "logs" ? "refresh-logs" : "refresh-diagnostics", t("refresh"), t("refreshRecords"));
  addButton(actions, "back", t("back"), t("backToStatus"));
  root.append(actions);
}

export function renderMessage(root: HTMLElement, title: string, message: string, retryAction = "refresh"): void {
  root.replaceChildren();
  const header = createHeader();
  appendText(header, "p", "KernelSU-Tailscaled", "eyebrow");
  appendText(header, "h1", title);
  root.append(header);
  appendText(root, "p", message, "message");
  const actions = document.createElement("nav");
  actions.className = "secondary-actions";
  addButton(actions, retryAction, t("retry"), t("retryAction"));
  if (retryAction !== "refresh") addButton(actions, "back", t("back"), t("backToStatus"));
  root.append(actions);
}

function createHeader(): HTMLElement {
  const header = document.createElement("header");
  const toggle = document.createElement("button");
  toggle.type = "button";
  toggle.className = "language-toggle";
  toggle.dataset.action = "toggle-language";
  toggle.textContent = language() === "en" ? "中文" : "English";
  toggle.lang = language() === "en" ? "zh-CN" : "en";
  toggle.title = t("switchLanguage");
  toggle.setAttribute("aria-label", t("switchLanguage"));
  header.append(toggle);
  return header;
}
