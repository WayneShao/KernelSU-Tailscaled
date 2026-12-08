import { language, setLanguage, t } from "./i18n";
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
  ScrollText,
  Stethoscope,
} from "lucide";
import { toast } from "kernelsu";
import { runAction, type ModuleAction } from "./api";
import { parseRuntimeStatus, type RuntimeStatus } from "./model";
import { renderDashboard, renderLogs, renderMessage, renderEngineUpdate } from "./render";
import { parseEngineStatus } from './engine';
import "./styles.css";

const applicationRoot = document.querySelector<HTMLElement>("#app");
if (!applicationRoot) throw new Error("Missing application root");
const root: HTMLElement = applicationRoot;

let currentStatus: RuntimeStatus | null = null;
let busy = false;
let renderCurrentView = () => renderMessage(root, t("readingStatus"), t("pleaseWait"));
const idleDisabled = new WeakMap<HTMLButtonElement, boolean>();

function drawIcons(): void {
  createIcons({
    icons: { ArrowLeft, Circle, Copy, ExternalLink, Import, ListChecks, PackageCheck, Power, PowerOff, RefreshCw, RotateCw, ScrollText, Stethoscope },
    attrs: { "stroke-width": 2, width: 18, height: 18 },
  });
}

function setBusy(value: boolean): void {
  busy = value;
  root.querySelectorAll<HTMLButtonElement>("button").forEach((button) => {
    if (value) {
      if (!idleDisabled.has(button)) idleDisabled.set(button, button.disabled);
      button.disabled = true;
    } else if (idleDisabled.has(button)) {
      button.disabled = idleDisabled.get(button)!;
      idleDisabled.delete(button);
    }
  });
  root.setAttribute("aria-busy", String(value));
}

function errorMessage(error: unknown): string {
  return error instanceof Error ? error.message : String(error);
}

function announce(message: string, isError = false): void {
  root.querySelector(".notice")?.remove();
  const notice = document.createElement("p");
  notice.className = "notice";
  notice.setAttribute("role", isError ? "alert" : "status");
  notice.textContent = message;
  root.querySelector("header")?.after(notice);
}

async function execute(action: ModuleAction, remainingMs?: number): Promise<string> {
  const result = await runAction(action, remainingMs);
  if (result.exitCode !== 0) {
    throw new Error(result.stderr.trim() || result.stdout.trim() || t("commandFailed", { code: result.exitCode }));
  }
  return result.stdout;
}

async function refreshStatus(): Promise<void> {
  currentStatus = parseRuntimeStatus(await execute("status-json"));
  const status = currentStatus;
  renderCurrentView = () => renderDashboard(root, status);
  renderCurrentView();
  drawIcons();
}

async function showLogs(kind: "logs" | "diagnostics"): Promise<void> {
  const logs = await execute(kind);
  renderCurrentView = () => renderLogs(root, logs, kind);
  renderCurrentView();
  drawIcons();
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
  throw new Error(t("panelTimeout"));
}

async function openPanel(): Promise<void> {
  if (currentStatus?.components.web !== "running") {
    await execute("web-restart");
    await waitForWeb();
  }
  if (!currentStatus) throw new Error(t("statusUnavailable"));
  window.location.href = currentStatus.panelURL;
}

async function handleAction(action: string): Promise<void> {
  if (busy) return;
  if (action === "toggle-language") {
    setBusy(true);
    try {
      await setLanguage(language() === "en" ? "zh-CN" : "en");
      renderCurrentView();
      drawIcons();
      root.querySelector<HTMLButtonElement>(".language-toggle")?.focus();
    } finally {
      setBusy(false);
    }
    return;
  }
  if (action === 'engine-apply' && !window.confirm(t("confirmEngine"))) return;
  if (action === "migrate-legacy" && !window.confirm(t("confirmMigration"))) return;
  if (action === "apply-staged" && !window.confirm(t("confirmStaged"))) return;
  setBusy(true);
  announce(t("processing"));
  try {
    switch (action) {
      case 'engine-page':
      case 'engine-status':
      case 'engine-check':
      case 'engine-prepare':
      case 'engine-apply': {
        const command = action === 'engine-page' ? 'engine-status' : action;
        announce(action === 'engine-prepare' ? t("preparingEngine") : t("processing"));
        const engine = parseEngineStatus(await execute(command));
        renderCurrentView = () => renderEngineUpdate(root, engine);
        renderCurrentView();
        drawIcons();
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
        const labels: Record<string, string> = {
          "migration-incomplete": t("migrationIncomplete"), "awaiting-enable": t("migrationAwaitingEnable"),
          "destination-exists": t("identityExists"), "migration-required": t("migrationRequired"),
          "no-legacy-identity": t("noLegacyIdentity"),
        };
        const data: unknown = JSON.parse(await execute("migration-status"));
        if (!data || typeof data !== "object" || !("state" in data) || typeof data.state !== "string" || !Object.hasOwn(labels, data.state)) throw new Error("Invalid migration status");
        announce(labels[data.state]!);
        break;
      }
      case "copy-ip":
        if (currentStatus?.ipv4) {
          await navigator.clipboard.writeText(currentStatus.ipv4);
          announce(t("ipCopied"));
          toast(t("ipCopied"));
        }
        break;
      case "open-panel":
        await openPanel();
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
    if (!currentStatus) {
      renderCurrentView = () => renderMessage(root, t("statusUnavailable"), errorMessage(error));
      renderCurrentView();
      drawIcons();
    }
    announce(errorMessage(error), true);
  } finally {
    setBusy(false);
  }
}

root.addEventListener("click", (event) => {
  const button = (event.target as Element).closest<HTMLButtonElement>("button[data-action]");
  if (button?.dataset.action) void handleAction(button.dataset.action);
});

renderCurrentView();
drawIcons();
void handleAction("refresh");
