import { t } from "./i18n";
export interface EngineStatus { current: string; latest: string; staged: string }

export function parseEngineStatus(text: string): EngineStatus {
  const data: unknown = JSON.parse(text);
  if (!data || typeof data !== 'object') throw new Error(t("invalidEngineStatus"));
  const result = data as Record<string, unknown>;
  for (const key of ['current', 'latest', 'staged']) {
    if (typeof result[key] !== 'string' || !/^(?:\d{1,5}\.\d{1,5}\.\d{1,5})?$/.test(result[key])) {
      throw new Error(t("invalidEngineVersion"));
    }
  }
  return result as unknown as EngineStatus;
}
