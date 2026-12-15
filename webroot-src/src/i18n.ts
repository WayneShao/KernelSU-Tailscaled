import en from "./locales/en.json";
import zhCN from "./locales/zh-CN.json";

export type Language = "zh-CN" | "en";
export const DEFAULT_LANGUAGE: Language = "zh-CN";
export const LANGUAGE_STORAGE_KEY = "kst-language";

export type TranslationKey = keyof typeof en;
export type TranslationParams = Record<string, string | number | MessageRef>;
export type MessageRef = { key: TranslationKey; params?: TranslationParams } | { text: string };

const catalogs: Record<Language, Record<TranslationKey, string>> = { en, "zh-CN": zhCN };

function normalizeLanguage(value: unknown): Language {
  return value === "en" ? "en" : DEFAULT_LANGUAGE;
}

function savedLanguage(): Language {
  try {
    return normalizeLanguage(localStorage.getItem(LANGUAGE_STORAGE_KEY));
  } catch {
    return DEFAULT_LANGUAGE;
  }
}

let currentLanguage = savedLanguage();
if (typeof document !== "undefined") {
  document.documentElement.lang = currentLanguage;
}

export function language(): Language {
  return currentLanguage;
}

export function setLanguage(value: Language): void {
  currentLanguage = normalizeLanguage(value);
  if (typeof document !== "undefined") {
    document.documentElement.lang = currentLanguage;
  }
  try {
    localStorage.setItem(LANGUAGE_STORAGE_KEY, currentLanguage);
  } catch {
    // Language switching still works when WebView storage is unavailable.
  }
}

function interpolate(template: string, params?: TranslationParams): string {
  if (!params) return template;
  return template.replace(/\{\{(\w+)\}\}/g, (match, name: string) => {
    const value = params[name];
    if (value === undefined) return match;
    return typeof value === "object" ? messageText(value) : String(value);
  });
}

export function t(key: TranslationKey, params?: TranslationParams): string {
  const template = catalogs[currentLanguage][key] ?? catalogs.en[key] ?? key;
  return interpolate(template, params);
}

export function messageText(message: MessageRef): string {
  return "text" in message ? message.text : t(message.key, message.params);
}

export class LocalizedError extends Error {
  readonly translationKey: TranslationKey;
  readonly params?: TranslationParams;

  constructor(key: TranslationKey, params?: TranslationParams) {
    super(t(key, params));
    this.name = "LocalizedError";
    this.translationKey = key;
    this.params = params;
  }
}

export function errorMessageRef(error: unknown): MessageRef {
  if (error instanceof LocalizedError) {
    return { key: error.translationKey, params: error.params };
  }
  return { text: error instanceof Error ? error.message : String(error) };
}

export function errorText(error: unknown): string {
  return messageText(errorMessageRef(error));
}
