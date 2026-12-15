import {
  ArrowLeft,
  Circle,
  Copy,
  createIcons,
  ExternalLink,
  Import,
  ListChecks,
  PackageCheck,
  Power,
  PowerOff,
  RefreshCw,
  RotateCw,
  Route,
  ScrollText,
  Stethoscope,
} from "lucide";
import { toast } from "kernelsu";
import { runAction, type ModuleAction } from "./api";
import { parseEngineStatus, type EngineStatus } from "./engine";
import {
  LocalizedError,
  errorMessageRef,
  language,
  messageText,
  setLanguage,
  t,
  type MessageRef,
  type TranslationKey,
} from "./i18n";
import { LAN_MODES, parseRuntimeStatus, type LanMode, type RuntimeStatus } from "./model";
import {
  lanRoutingState,
  renderDashboard,
  renderEngineUpdate,
  renderLogs,
  renderMessage,
} from "./render";
import "./styles.css";

const applicationRoot = document.querySelector<HTMLElement>("#app");
if (!applicationRoot) throw new Error("Missing application root");
const root: HTMLElement = applicationRoot;

const MIGRATION_LABELS: Record<string, TranslationKey> = {
  "migration-incomplete": "migrationIncomplete",
  "awaiting-enable": "migrationAwaitingEnable",
  "destination-exists": "identityExists",
  "migration-required": "migrationRequired",
  "no-legacy-identity": "noLegacyIdentity",
};

type View =
  | { kind: "message"; title: MessageRef; message: MessageRef; retryAction: string }
  | { kind: "dashboard"; status: RuntimeStatus; lanDraft: LanMode }
  | { kind: "logs"; logKind: "logs" | "diagnostics"; content: string }
  | { kind: "engine"; status: EngineStatus };

interface Notice {
  message: MessageRef;
  isError: boolean;
}

let currentStatus: RuntimeStatus | null = null;
let currentView: View = {
  kind: "message",
  title: { key: "readingStatus" },
  message: { key: "pleaseWait" },
  retryAction: "refresh",
};
let currentNotice: Notice | null = null;
let busy = false;
const idleDisabled = new WeakMap<HTMLButtonElement, boolean>();

function isLanMode(value: string): value is LanMode {
  return (LAN_MODES as readonly string[]).includes(value);
}

function drawIcons(): void {
  createIcons({
    icons: { ArrowLeft, Circle, Copy, ExternalLink, Import, ListChecks, PackageCheck, Power, PowerOff, RefreshCw, RotateCw, Route, ScrollText, Stethoscope },
    attrs: { "stroke-width": 2, width: 18, height: 18 },
  });
}

function applyBusyState(): void {
  root.querySelectorAll<HTMLButtonElement>("button").forEach((button) => {
    if (button.dataset.action === "toggle-language") {
      button.disabled = false;
      return;
    }
    if (busy) {
      if (!idleDisabled.has(button)) idleDisabled.set(button, button.disabled);
      button.disabled = true;
    } else if (idleDisabled.has(button)) {
      button.disabled = idleDisabled.get(button)!;
      idleDisabled.delete(button);
    }
  });
  root.setAttribute("aria-busy", String(busy));
}

function setBusy(value: boolean): void {
  busy = value;
  applyBusyState();
}

function paintNotice(): void {
  root.querySelector(".notice")?.remove();
  if (!currentNotice) return;
  const notice = document.createElement("p");
  notice.className = "notice";
  notice.setAttribute("role", currentNotice.isError ? "alert" : "status");
  notice.textContent = messageText(currentNotice.message);
  const header = root.querySelector("header");
  if (header) header.after(notice);
  else root.prepend(notice);
}

function clearNotice(): void {
  currentNotice = null;
  root.querySelector(".notice")?.remove();
}

function announce(message: MessageRef, isError = false): void {
  currentNotice = { message, isError };
  paintNotice();
}

function renderView(): void {
  switch (currentView.kind) {
    case "message":
      renderMessage(
        root,
        messageText(currentView.title),
        messageText(currentView.message),
        currentView.retryAction,
      );
      break;
    case "dashboard":
      renderDashboard(root, currentView.status, { lanDraft: currentView.lanDraft });
      break;
    case "logs":
      renderLogs(root, currentView.content, currentView.logKind);
      break;
    case "engine":
      renderEngineUpdate(root, currentView.status);
      break;
  }
  drawIcons();
  paintNotice();
  applyBusyState();
}

function toggleLanguage(): void {
  setLanguage(language() === "en" ? "zh-CN" : "en");
  const select = root.querySelector<HTMLSelectElement>("select[data-lan-mode]");
  if (currentView.kind === "dashboard" && select && isLanMode(select.value)) {
    currentView = { ...currentView, lanDraft: select.value };
  }
  renderView();
  root.querySelector<HTMLButtonElement>('[data-action="toggle-language"]')?.focus();
}

async function execute(action: ModuleAction, remainingMs?: number): Promise<string> {
  const result = await runAction(action, remainingMs);
  if (result.exitCode !== 0) {
    const raw = result.stderr.trim() || result.stdout.trim();
    if (raw) throw new Error(raw);
    throw new LocalizedError("commandFailed", { code: result.exitCode });
  }
  return result.stdout;
}

function defaultLanDraft(status: RuntimeStatus): LanMode {
  return status.lanMode ?? "auto";
}

async function refreshStatus(): Promise<void> {
  const status = parseRuntimeStatus(await execute("status-json"));
  currentStatus = status;
  currentView = { kind: "dashboard", status, lanDraft: defaultLanDraft(status) };
  clearNotice();
  renderView();
}

async function showLogs(kind: "logs" | "diagnostics"): Promise<void> {
  const content = await execute(kind);
  currentView = { kind: "logs", logKind: kind, content };
  clearNotice();
  renderView();
}

function delay(milliseconds: number): Promise<void> {
  return new Promise((resolve) => window.setTimeout(resolve, milliseconds));
}

async function waitForWeb(): Promise<void> {
  const deadline = Date.now() + 20_000;
  while (Date.now() < deadline - 2_000) {
    const status = parseRuntimeStatus(await execute("status-json", deadline - Date.now()));
    currentStatus = status;
    if (status.components.web === "running") return;
    await delay(Math.min(500, Math.max(0, deadline - Date.now())));
  }
  throw new LocalizedError("panelTimeout");
}

async function openPanel(): Promise<void> {
  if (currentStatus?.components.web !== "running") {
    await execute("web-restart");
    await waitForWeb();
  }
  if (!currentStatus) throw new LocalizedError("statusUnavailable");
  window.location.href = currentStatus.panelURL;
}

function selectedLanMode(fallback: LanMode): LanMode {
  const select = root.querySelector<HTMLSelectElement>("select[data-lan-mode]");
  return select && isLanMode(select.value) ? select.value : fallback;
}

async function handleAction(action: string): Promise<void> {
  if (action === "toggle-language") {
    toggleLanguage();
    return;
  }
  if (busy) return;
  if (action === "engine-apply" && !window.confirm(t("confirmEngine"))) return;
  if (action === "migrate-legacy" && !window.confirm(t("confirmMigration"))) return;
  if (action === "apply-staged" && !window.confirm(t("confirmStaged"))) return;

  let lanCommand: ModuleAction | null = null;
  if (action === "lan-apply") {
    if (currentView.kind !== "dashboard") return;
    const availability = lanRoutingState(currentView.status);
    if (!availability.available) {
      announce({ key: availability.reason === "strictExit" ? "lanStrictExit" : "lanUnavailable" }, true);
      return;
    }
    const mode = selectedLanMode(currentView.lanDraft);
    currentView = { ...currentView, lanDraft: mode };
    lanCommand = `lan-${mode}` as ModuleAction;
  }

  setBusy(true);
  announce({ key: "processing" });
  try {
    switch (action) {
      case "engine-page":
      case "engine-status":
      case "engine-check":
      case "engine-prepare":
      case "engine-apply": {
        const command = action === "engine-page" ? "engine-status" : action;
        announce({ key: action === "engine-prepare" ? "preparingEngine" : "processing" });
        const engine = parseEngineStatus(await execute(command));
        currentView = { kind: "engine", status: engine };
        clearNotice();
        renderView();
        break;
      }
      case "refresh":
      case "back":
        await refreshStatus();
        break;
      case "logs":
      case "refresh-logs":
        await showLogs("logs");
        break;
      case "diagnostics":
      case "refresh-diagnostics":
        await showLogs("diagnostics");
        break;
      case "migration-status": {
        const output = await execute("migration-status");
        let data: unknown;
        try {
          data = JSON.parse(output);
        } catch {
          throw new LocalizedError("invalidMigrationStatus");
        }
        const state = data !== null && typeof data === "object" && !Array.isArray(data) && "state" in data
          ? (data as { state: unknown }).state
          : null;
        if (typeof state !== "string" || !Object.hasOwn(MIGRATION_LABELS, state)) {
          throw new LocalizedError("invalidMigrationStatus");
        }
        announce({ key: MIGRATION_LABELS[state]! });
        break;
      }
      case "copy-ip":
        if (currentStatus?.ipv4) {
          if (!navigator.clipboard?.writeText) throw new LocalizedError("clipboardUnavailable");
          await navigator.clipboard.writeText(currentStatus.ipv4);
          announce({ key: "ipCopied" });
          toast(t("ipCopied"));
        }
        break;
      case "copy-panel-url":
        if (currentStatus) {
          if (!navigator.clipboard?.writeText) throw new LocalizedError("clipboardUnavailable");
          await navigator.clipboard.writeText(currentStatus.panelURL);
          announce({ key: "panelAddressCopied" });
          toast(t("panelAddressCopied"));
        }
        break;
      case "open-panel":
        await openPanel();
        break;
      case "lan-apply":
        if (lanCommand) {
          announce({ key: "lanProcessing" });
          await execute(lanCommand);
          await refreshStatus();
          announce({ key: "lanApplied" });
        }
        break;
      case "enable":
      case "disable":
      case "restart":
      case "migrate-legacy":
      case "apply-staged":
        await execute(action);
        await refreshStatus();
        break;
    }
  } catch (error) {
    const reason = errorMessageRef(error);
    if (!currentStatus) {
      currentView = {
        kind: "message",
        title: { key: "statusUnavailable" },
        message: reason,
        retryAction: "refresh",
      };
      clearNotice();
      renderView();
    }
    const message: MessageRef = action === "copy-panel-url"
      ? { key: "copyPanelFailed", params: { reason } }
      : reason;
    announce(message, true);
  } finally {
    setBusy(false);
  }
}

root.addEventListener("click", (event) => {
  const button = (event.target as Element).closest<HTMLButtonElement>("button[data-action]");
  if (button?.dataset.action) void handleAction(button.dataset.action);
});

root.addEventListener("change", (event) => {
  const select = (event.target as Element).closest<HTMLSelectElement>("select[data-lan-mode]");
  if (!select || !isLanMode(select.value)) return;
  if (currentView.kind === "dashboard") {
    currentView = { ...currentView, lanDraft: select.value };
  }
});

renderMessage(root, t("readingStatus"), t("pleaseWait"));
drawIcons();
applyBusyState();
void handleAction("refresh");
