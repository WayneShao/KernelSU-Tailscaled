import { LocalizedError } from "./i18n";

export interface EngineStatus { current: string; latest: string; staged: string; policy?: 'official' | 'bundled-compatibility' }

export function parseEngineStatus(text: string): EngineStatus {
  let data: unknown;
  try {
    data = JSON.parse(text);
  } catch {
    throw new LocalizedError("invalidEngineStatus");
  }
  if (!data || typeof data !== 'object' || Array.isArray(data)) throw new LocalizedError("invalidEngineStatus");
  const result = data as Record<string, unknown>;
  for (const key of ['current', 'latest', 'staged']) {
    if (typeof result[key] !== 'string' || !/^(?:\d{1,5}\.\d{1,5}\.\d{1,5})?$/.test(result[key])) {
      throw new LocalizedError("invalidEngineVersion");
    }
  }
  if (result.policy !== undefined && result.policy !== 'official' && result.policy !== 'bundled-compatibility') {
    throw new LocalizedError("invalidEnginePolicy");
  }
  return result as unknown as EngineStatus;
}
