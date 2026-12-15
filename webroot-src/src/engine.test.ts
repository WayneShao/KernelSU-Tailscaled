import { afterEach, beforeEach, describe, expect, it } from 'vitest';
import { parseEngineStatus } from './engine';
import { setLanguage } from './i18n';
import { renderEngineUpdate } from './render';

beforeEach(() => setLanguage('zh-CN'));
afterEach(() => setLanguage('zh-CN'));

describe('engine updates', () => {
  it('localizes engine status validation errors', () => {
    expect(() => parseEngineStatus('not json')).toThrow('引擎状态格式错误');
    expect(() => parseEngineStatus('{"current":"1.104.4","latest":"","staged":"","policy":"typo"}')).toThrow('引擎更新策略格式错误');
    expect(() => parseEngineStatus('{"current":"1.104.2","latest":"1.2.3;id","staged":""}')).toThrow('引擎版本格式错误');
    setLanguage('en');
    expect(() => parseEngineStatus('not json')).toThrow('Invalid engine status');
    expect(() => parseEngineStatus('{"current":"1.104.4","latest":"","staged":"","policy":"typo"}')).toThrow('Invalid engine update policy');
    expect(() => parseEngineStatus('{"current":"1.104.2","latest":"1.2.3;id","staged":""}')).toThrow('Invalid engine version');
  });
  it('renders the compatibility notice in English', () => {
    setLanguage('en');
    const root = document.createElement('div');
    renderEngineUpdate(root, parseEngineStatus('{"current":"1.104.4","latest":"1.106.0","staged":"1.106.0","policy":"bundled-compatibility"}'));
    expect(root.textContent).toContain('Android compatibility fixes');
    expect(root.textContent).toContain('module ZIP');
    expect(root.querySelector('[data-action=engine-check]')).not.toBeNull();
  });
  it('rejects unknown policy', () => {
    expect(() => parseEngineStatus('{"current":"1.104.4","latest":"","staged":"","policy":"typo"}')).toThrow();
  });
  it('explains compatibility pin and hides engine replacement actions', () => {
    const root = document.createElement('div');
    renderEngineUpdate(root, parseEngineStatus('{"current":"1.104.4","latest":"1.106.0","staged":"1.106.0","policy":"bundled-compatibility"}'));
    expect(root.querySelector('[data-action=engine-prepare]')).toBeNull();
    expect(root.querySelector('[data-action=engine-apply]')).toBeNull();
    expect(root.textContent).toContain('兼容性');
    expect(root.textContent).toContain('模块 ZIP');
    expect(root.textContent).not.toContain('beta');
    expect(root.querySelector('[data-action=engine-check]')).not.toBeNull();
  });
  it('rejects unexpected version content', () => {
    expect(() => parseEngineStatus('{"current":"1.104.2","latest":"1.2.3;id","staged":""}')).toThrow();
  });
  it('only offers applying a verified staged version', () => {
    const root = document.createElement('div');
    renderEngineUpdate(root, parseEngineStatus('{"current":"1.104.2","latest":"1.106.0","staged":""}'));
    expect(root.querySelector('[data-action=engine-prepare]')).not.toBeNull();
    expect(root.querySelector('[data-action=engine-apply]')).toBeNull();
    renderEngineUpdate(root, parseEngineStatus('{"current":"1.104.2","latest":"1.106.0","staged":"1.106.0"}'));
    expect(root.querySelector('[data-action=engine-apply]')).not.toBeNull();
  });
});
