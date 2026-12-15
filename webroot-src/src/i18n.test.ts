import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import en from "./locales/en.json";
import zhCN from "./locales/zh-CN.json";

beforeEach(() => {
  vi.restoreAllMocks();
  localStorage.clear();
  document.documentElement.lang = "";
});
afterEach(() => {
  vi.restoreAllMocks();
  localStorage.clear();
  document.documentElement.lang = "";
});

async function loadI18n() {
  vi.resetModules();
  return import("./i18n");
}

function placeholders(value: string): string[] {
  return [...value.matchAll(/\{\{(\w+)\}\}/g)].map((match) => match[1]!).sort();
}

describe("locale catalogs", () => {
  it("keeps identical keys with non-empty translations", () => {
    expect(Object.keys(zhCN).sort()).toEqual(Object.keys(en).sort());
    for (const [key, value] of Object.entries(en)) {
      expect(value.trim().length, key).toBeGreaterThan(0);
    }
    for (const [key, value] of Object.entries(zhCN)) {
      expect(value.trim().length, key).toBeGreaterThan(0);
    }
  });

  it("keeps interpolation placeholders aligned between languages", () => {
    for (const key of Object.keys(en)) {
      expect(placeholders(zhCN[key as keyof typeof zhCN]), key).toEqual(placeholders(en[key as keyof typeof en]));
    }
  });
});

describe("language selection", () => {
  it("defaults to zh-CN and sets the document language", async () => {
    const i18n = await loadI18n();
    expect(i18n.DEFAULT_LANGUAGE).toBe("zh-CN");
    expect(i18n.LANGUAGE_STORAGE_KEY).toBe("kst-language");
    expect(i18n.language()).toBe("zh-CN");
    expect(document.documentElement.lang).toBe("zh-CN");
    expect(i18n.t("lanRouting")).toBe("局域网路由");
    expect(i18n.t("refresh")).toBe("刷新");
  });

  it("loads a saved English preference on startup", async () => {
    localStorage.setItem("kst-language", "en");
    const i18n = await loadI18n();
    expect(i18n.language()).toBe("en");
    expect(document.documentElement.lang).toBe("en");
    expect(i18n.t("refresh")).toBe("Refresh");
    expect(i18n.t("switchLanguage")).toBe("Switch to Chinese");
  });

  it.each(["fr", "", "EN", "zh"])("falls back to zh-CN for unsupported stored values (%j)", async (value) => {
    localStorage.setItem("kst-language", value);
    const i18n = await loadI18n();
    expect(i18n.language()).toBe("zh-CN");
    expect(document.documentElement.lang).toBe("zh-CN");
  });

  it("switches live, updates the document language, and persists the choice", async () => {
    const i18n = await loadI18n();
    i18n.setLanguage("en");
    expect(i18n.language()).toBe("en");
    expect(document.documentElement.lang).toBe("en");
    expect(localStorage.getItem("kst-language")).toBe("en");
    expect(i18n.t("panelAddressCopied")).toBe("Local panel address copied");

    i18n.setLanguage("zh-CN");
    expect(i18n.language()).toBe("zh-CN");
    expect(document.documentElement.lang).toBe("zh-CN");
    expect(localStorage.getItem("kst-language")).toBe("zh-CN");
    expect(i18n.t("panelAddressCopied")).toBe("本地面板地址已复制");
  });

  it("keeps switching live when storage access is denied", async () => {
    vi.spyOn(Storage.prototype, "getItem").mockImplementation(() => {
      throw new Error("denied");
    });
    vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
      throw new Error("denied");
    });
    const i18n = await loadI18n();
    expect(i18n.language()).toBe("zh-CN");
    expect(document.documentElement.lang).toBe("zh-CN");
    expect(() => i18n.setLanguage("en")).not.toThrow();
    expect(i18n.language()).toBe("en");
    expect(document.documentElement.lang).toBe("en");
    expect(i18n.t("retry")).toBe("Retry");
  });
});

describe("messages and localized errors", () => {
  it("interpolates parameters and nested message references in both languages", async () => {
    const i18n = await loadI18n();
    expect(i18n.t("commandFailed", { code: 7 })).toBe("命令失败 (7)");
    expect(i18n.t("operationDeadline", { seconds: 90 })).toBe("操作超时 (90s)，请刷新状态确认结果");
    expect(i18n.messageText({ key: "copyPanelFailed", params: { reason: { key: "clipboardUnavailable" } } }))
      .toBe("复制失败，请长按选择地址手动复制（剪贴板不可用）");

    i18n.setLanguage("en");
    expect(i18n.t("operationDeadline", { seconds: 90 })).toBe("Operation timed out (90s). Refresh status to check the result.");
    expect(i18n.messageText({ key: "copyPanelFailed", params: { reason: { key: "clipboardUnavailable" } } }))
      .toBe("Copy failed. Touch and hold to select the address and copy it manually (Clipboard unavailable).");
    expect(i18n.messageText({ text: "raw backend failure" })).toBe("raw backend failure");
  });

  it("retranslates stored errors and messages after a language switch", async () => {
    const i18n = await loadI18n();
    const error = new i18n.LocalizedError("operationDeadline", { seconds: 4 });
    const raw = new Error("backend said no");
    expect(error.message).toBe("操作超时 (4s)，请刷新状态确认结果");
    const ref = i18n.errorMessageRef(error);
    const rawRef = i18n.errorMessageRef(raw);
    expect(i18n.messageText(ref)).toBe("操作超时 (4s)，请刷新状态确认结果");

    i18n.setLanguage("en");
    expect(i18n.messageText(ref)).toBe("Operation timed out (4s). Refresh status to check the result.");
    expect(i18n.messageText(rawRef)).toBe("backend said no");
    expect(i18n.errorText(error)).toBe("Operation timed out (4s). Refresh status to check the result.");
  });
});
