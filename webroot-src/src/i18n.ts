import i18next, { type TOptions } from "i18next";
import en from "./locales/en.json";
import zhCN from "./locales/zh-CN.json";

export type Language = "zh-CN" | "en";
export const LANGUAGE_STORAGE_KEY = "kst-language";

function savedLanguage(): Language {
  try {
    return localStorage.getItem(LANGUAGE_STORAGE_KEY) === "en" ? "en" : "zh-CN";
  } catch {
    return "zh-CN";
  }
}

const i18n = i18next.createInstance();
void i18n.init({
  lng: savedLanguage(),
  fallbackLng: "zh-CN",
  supportedLngs: ["zh-CN", "en"],
  resources: { en: { translation: en }, "zh-CN": { translation: zhCN } },
  initAsync: false,
  // Translations are rendered through textContent or native text APIs, never HTML.
  interpolation: { escapeValue: false },
});
document.documentElement.lang = i18n.language;

export function t(key: keyof typeof zhCN, options: TOptions = {}): string {
  return i18n.t(key, options);
}

export function language(): Language {
  return i18n.language === "en" ? "en" : "zh-CN";
}

export async function setLanguage(value: Language): Promise<void> {
  await i18n.changeLanguage(value);
  document.documentElement.lang = value;
  try {
    localStorage.setItem(LANGUAGE_STORAGE_KEY, value);
  } catch {
    // Language switching still works when WebView storage is unavailable.
  }
}
