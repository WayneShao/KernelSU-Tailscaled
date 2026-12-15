import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { exec, toast } from "kernelsu";
import running from "./fixtures/running.json";
import degraded from "./fixtures/degraded.json";
import migration from "./fixtures/migration-required.json";
import stopped from "./fixtures/stopped.json";
import needsLogin from "./fixtures/needs-login.json";

vi.mock("kernelsu", () => ({ exec: vi.fn(), toast: vi.fn() }));
const result = (stdout: string, errno = 0) => ({ stdout, stderr: "", errno });
const button = (action: string) => document.querySelector<HTMLButtonElement>(`[data-action="${action}"]`)!;
const settled = async () => vi.waitFor(() => expect(document.querySelector("#app")?.getAttribute("aria-busy")).toBe("false"));

async function boot(data: unknown = running) {
  vi.mocked(exec).mockResolvedValue(result(JSON.stringify(data)));
  await import("./main");
  await settled();
}

beforeEach(() => {
  vi.resetModules();
  vi.resetAllMocks();
  localStorage.clear();
  document.documentElement.lang = "";
  document.body.innerHTML = '<main id="app"></main>';
});
afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
  localStorage.clear();
  document.documentElement.lang = "";
});

describe("dashboard actions", () => {
  it('checks and prepares engines through fixed actions without applying automatically', async () => {
    await boot();
    vi.mocked(exec).mockResolvedValueOnce(result('{"current":"1.104.2","latest":"","staged":""}'));
    button('engine-page').click();
    await settled();
    vi.mocked(exec).mockResolvedValueOnce(result('{"current":"1.104.2","latest":"1.106.0","staged":""}'));
    button('engine-check').click();
    await settled();
    vi.mocked(exec).mockResolvedValueOnce(result('{"current":"1.104.2","latest":"1.106.0","staged":"1.106.0"}'));
    button('engine-prepare').click();
    await settled();
    expect(button('engine-apply')).not.toBeNull();
    expect(vi.mocked(exec).mock.calls.some(([command]) => command.endsWith(' engine-apply'))).toBe(false);
    vi.spyOn(window, 'confirm').mockReturnValue(false);
    button('engine-apply').click();
    await settled();
    expect(vi.mocked(exec).mock.calls.some(([command]) => command.endsWith(' engine-apply'))).toBe(false);
  });
  it("restores valid buttons after a failing command without losing the dashboard", async () => {
    await boot();
    vi.mocked(exec).mockResolvedValueOnce(result("restart failed", 1));
    button("restart").click();
    await settled();
    expect(document.querySelector('[role="alert"]')?.textContent).toContain("restart failed");
    expect(button("restart")?.disabled).toBe(false);
    expect(button("refresh")?.disabled).toBe(false);
    expect(button("copy-ip")?.disabled).toBe(false);
  });

  it("keeps intrinsic disabled controls disabled after failure", async () => {
    await boot(stopped);
    vi.mocked(exec).mockResolvedValueOnce(result("enable failed", 1));
    button("enable").click();
    await settled();
    expect(button("enable")?.disabled).toBe(false);
    expect(button("restart")?.disabled).toBe(true);
    expect(button("copy-ip")?.disabled).toBe(true);
  });

  it("copies the custom local panel address with feedback and never exposes auth data", async () => {
    const data = {
      ...needsLogin,
      webListen: "127.0.0.1:9099",
      authURL: "https://login.tailscale.com/a/SECRET123",
      tailscale: { ...needsLogin.tailscale, AuthURL: "https://login.tailscale.com/a/SECRET123" },
    };
    await boot(data);
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, "clipboard", { configurable: true, value: { writeText } });
    const callsBefore = vi.mocked(exec).mock.calls.length;
    button("copy-panel-url").click();
    await settled();
    expect(writeText).toHaveBeenCalledWith("http://127.0.0.1:9099/");
    expect(document.querySelector('[role="status"]')?.textContent).toContain("本地面板地址已复制");
    expect(toast).toHaveBeenCalledWith("本地面板地址已复制");
    expect(vi.mocked(exec).mock.calls).toHaveLength(callsBefore);
    expect(document.body.textContent).not.toContain("login.tailscale.com");
    expect(document.body.textContent).not.toContain("SECRET123");
  });

  it.each([
    ["missing clipboard", () => undefined, "剪贴板不可用"],
    ["rejected clipboard", () => ({ writeText: vi.fn().mockRejectedValue(new Error("clipboard denied")) }), "clipboard denied"],
  ] as Array<[string, () => unknown, string]>)("keeps the selectable address as manual fallback for %s", async (_label, clipboard, expected) => {
    await boot(needsLogin);
    Object.defineProperty(navigator, "clipboard", { configurable: true, value: clipboard() });
    button("copy-panel-url").click();
    await settled();
    const alert = document.querySelector('[role="alert"]')?.textContent ?? "";
    expect(alert).toContain("手动复制");
    expect(alert).toContain(expected);
    expect(document.querySelector(".panel-url")?.textContent).toBe("http://127.0.0.1:8088/");
    expect(button("copy-panel-url")?.disabled).toBe(false);
    expect(toast).not.toHaveBeenCalled();
  });

  it("catches clipboard rejection and retains working controls", async () => {
    await boot();
    Object.defineProperty(navigator, "clipboard", { configurable: true, value: { writeText: vi.fn().mockRejectedValue(new Error("clipboard denied")) } });
    button("copy-ip").click();
    await settled();
    await vi.waitFor(() => expect(document.querySelector('[role="alert"]')?.textContent).toContain("clipboard denied"));
    expect(button("copy-ip")?.disabled).toBe(false);
    expect(toast).not.toHaveBeenCalled();
  });

  it.each([
    ["migrate-legacy", migration], ["apply-staged", degraded],
  ] as const)("cancels confirmation for %s without executing", async (action, data) => {
    await boot(data);
    const confirm = vi.spyOn(window, "confirm").mockReturnValue(false);
    const previousCalls = vi.mocked(exec).mock.calls.length;
    button(action).click();
    await settled();
    expect(confirm).toHaveBeenCalledOnce();
    expect(vi.mocked(exec).mock.calls).toHaveLength(previousCalls);
    expect(button(action)?.disabled).toBe(false);
  });

  it("migrates only after confirmation and never starts the imported identity", async () => {
    await boot(migration);
    vi.spyOn(window, "confirm").mockReturnValue(true);
    const imported = { ...migration, lifecycle: "stopped", diagnostics: [{ code: "migration-awaiting-enable", severity: "info", message: "Explicit enable required" }] };
    vi.mocked(exec).mockResolvedValueOnce(result("copied")).mockResolvedValueOnce(result(JSON.stringify(imported)));
    button("migrate-legacy").click();
    await settled();
    expect(vi.mocked(exec).mock.calls.some(([command]) => command.endsWith(" migrate-legacy"))).toBe(true);
    expect(vi.mocked(exec).mock.calls.some(([command]) => / (enable|restart|start)$/.test(command))).toBe(false);
    expect(button("enable")?.disabled).toBe(false);
  });

  it("applies a staged runtime only after confirmation and refreshes actual state", async () => {
    await boot(degraded);
    vi.spyOn(window, "confirm").mockReturnValue(true);
    vi.mocked(exec).mockResolvedValueOnce(result("applied")).mockResolvedValueOnce(result(JSON.stringify(running)));
    button("apply-staged").click();
    await settled();
    expect(vi.mocked(exec).mock.calls.some(([command]) => command.endsWith(" apply-staged"))).toBe(true);
    expect(button("apply-staged")).toBeNull();
    expect(button("restart")?.disabled).toBe(false);
  });

  it("shows logs as text and retains them when log refresh fails", async () => {
    await boot();
    vi.mocked(exec).mockResolvedValueOnce(result("<script>bad()</script>\nlog line"));
    button("logs").click();
    await settled();
    expect(document.querySelector("pre")?.textContent).toContain("<script>bad()</script>");
    expect(document.querySelector("script")).toBeNull();
    vi.mocked(exec).mockResolvedValueOnce(result("logs failed", 1));
    button("refresh-logs").click();
    await settled();
    expect(document.querySelector("pre")?.textContent).toContain("log line");
    expect(document.querySelector('[role="alert"]')?.textContent).toContain("logs failed");
    expect(button("refresh-logs")?.disabled).toBe(false);
    expect(button("back")?.disabled).toBe(false);
  });

  it("renders diagnostic output and structured migration state", async () => {
    await boot();
    vi.mocked(exec).mockResolvedValueOnce(result("{\"schemaVersion\":2}\nredacted diagnostic log"));
    button("diagnostics").click();
    await settled();
    expect(document.querySelector("pre")?.textContent).toContain("redacted diagnostic log");
    button("back").click();
    await settled();
    vi.mocked(exec).mockResolvedValueOnce(result('{"state":"awaiting-enable"}'));
    button("migration-status").click();
    await settled();
    expect(document.querySelector('[role="status"]')?.textContent).toContain("待启用");
  });

  it("shows malformed status as an error with a usable retry", async () => {
    vi.mocked(exec).mockResolvedValue(result("not json"));
    await import("./main");
    await settled();
    expect(document.body.textContent).toContain("运行状态数据格式错误");
    expect(button("refresh").disabled).toBe(false);
    const callsBefore = vi.mocked(exec).mock.calls.length;
    button("toggle-language").click();
    expect(document.body.textContent).toContain("Invalid runtime status");
    expect(document.documentElement.lang).toBe("en");
    expect(vi.mocked(exec).mock.calls).toHaveLength(callsBefore);
    expect(button("refresh").disabled).toBe(false);
  });

  it("recovers buttons after a mutation callback exceeds its deadline", async () => {
    await boot();
    vi.useFakeTimers();
    vi.mocked(exec).mockReturnValueOnce(new Promise(() => {}));
    button("restart").click();
    expect(button("refresh").disabled).toBe(true);
    await vi.advanceTimersByTimeAsync(90_000);
    expect(document.querySelector('[role="alert"]')?.textContent).toContain("超时");
    expect(button("restart")?.disabled).toBe(false);
  });

  it("bounds the complete wait for the panel even when status never returns", async () => {
    await boot(degraded);
    vi.useFakeTimers();
    vi.mocked(exec).mockResolvedValueOnce(result("web started")).mockReturnValueOnce(new Promise(() => {}));
    button("open-panel").click();
    await vi.advanceTimersByTimeAsync(20_000);
    expect(document.querySelector('[role="alert"]')?.textContent).toContain("超时");
    expect(button("open-panel")?.disabled).toBe(false);
    expect(vi.mocked(exec).mock.calls.filter(([command]) => command.endsWith(" status-json"))).toHaveLength(2);
  });

  it("stops polling after the panel budget expires without restarting the VPN", async () => {
    await boot(degraded);
    vi.useFakeTimers();
    vi.mocked(exec).mockResolvedValueOnce(result("web started")).mockResolvedValue(result(JSON.stringify(degraded)));
    button("open-panel").click();
    await vi.advanceTimersByTimeAsync(20_000);
    expect(document.querySelector('[role="alert"]')?.textContent).toContain("超时");
    const calls = vi.mocked(exec).mock.calls.length;
    await vi.advanceTimersByTimeAsync(90_000);
    expect(vi.mocked(exec).mock.calls).toHaveLength(calls);
    expect(vi.mocked(exec).mock.calls.some(([command]) => command.endsWith(" restart"))).toBe(false);
    expect(button("open-panel")?.disabled).toBe(false);
  });
});

describe("language switching", () => {
  const lanSelect = () => document.querySelector<HTMLSelectElement>("select[data-lan-mode]")!;
  const commandActions = () => vi.mocked(exec).mock.calls.map(([command]) => command.split(" ").at(-1));

  it("switches live without backend calls and keeps the unapplied LAN draft", async () => {
    await boot({ ...running, lanMode: "auto" });
    expect(document.documentElement.lang).toBe("zh-CN");
    expect(button("toggle-language").textContent).toBe("English");
    expect(button("toggle-language").getAttribute("aria-label")).toBe("切换到英文");
    lanSelect().value = "local";
    lanSelect().dispatchEvent(new Event("change", { bubbles: true }));
    const callsBefore = commandActions();

    button("toggle-language").click();
    await settled();

    expect(commandActions()).toEqual(callsBefore);
    expect(document.documentElement.lang).toBe("en");
    expect(localStorage.getItem("kst-language")).toBe("en");
    expect(button("toggle-language").textContent).toBe("中文");
    expect(button("toggle-language").getAttribute("aria-label")).toBe("Switch to Chinese");
    expect(document.querySelector(".lan-settings h2")?.textContent).toBe("LAN routing");
    expect(document.querySelector('[data-action="refresh"]')?.getAttribute("aria-label")).toBe("Refresh status");
    expect(lanSelect().value).toBe("local");

    button("toggle-language").click();
    await settled();
    expect(commandActions()).toEqual(callsBefore);
    expect(document.documentElement.lang).toBe("zh-CN");
    expect(localStorage.getItem("kst-language")).toBe("zh-CN");
    expect(document.querySelector(".lan-settings h2")?.textContent).toBe("局域网路由");
    expect(lanSelect().value).toBe("local");
    expect(button("toggle-language").disabled).toBe(false);
  });

  it("boots in a previously saved language", async () => {
    localStorage.setItem("kst-language", "en");
    await boot();
    expect(document.documentElement.lang).toBe("en");
    expect(button("toggle-language").textContent).toBe("中文");
    expect(document.querySelector('[data-action="refresh"]')?.getAttribute("aria-label")).toBe("Refresh status");
    expect(document.querySelector(".lan-settings h2")?.textContent).toBe("LAN routing");
    expect(localStorage.getItem("kst-language")).toBe("en");
  });

  it("still switches the visible language when browser storage is denied", async () => {
    await boot();
    vi.spyOn(Storage.prototype, "getItem").mockImplementation(() => {
      throw new Error("storage denied");
    });
    vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
      throw new Error("storage denied");
    });
    expect(() => button("toggle-language").click()).not.toThrow();
    await settled();
    expect(document.documentElement.lang).toBe("en");
    expect(button("toggle-language").textContent).toBe("中文");
    expect(document.querySelector('[data-action="refresh"]')?.getAttribute("aria-label")).toBe("Refresh status");
    expect(document.querySelector("#app")?.getAttribute("aria-busy")).toBe("false");
  });

  it("retranslates logs, engine updates and stored notices live while keeping raw content", async () => {
    await boot({ ...running, lanMode: "auto" });
    vi.mocked(exec).mockResolvedValueOnce(result('{"state":"awaiting-enable"}'));
    button("migration-status").click();
    await settled();
    expect(document.querySelector('[role="status"]')?.textContent).toContain("已迁移，待启用");

    const noticeCalls = commandActions();
    button("toggle-language").click();
    await settled();
    expect(commandActions()).toEqual(noticeCalls);
    expect(document.querySelector('[role="status"]')?.textContent).toBe("Migrated, awaiting enable");
    expect(lanSelect().value).toBe("auto");

    vi.mocked(exec).mockResolvedValueOnce(result("raw log line\n<script>bad()</script>"));
    button("logs").click();
    await settled();
    expect(document.querySelector("h1")?.textContent).toBe("Runtime logs");
    expect(document.querySelector(".notice")).toBeNull();
    expect(document.querySelector("pre")?.textContent).toBe("raw log line\n<script>bad()</script>");
    const logCalls = commandActions();
    button("toggle-language").click();
    await settled();
    expect(commandActions()).toEqual(logCalls);
    expect(document.querySelector("h1")?.textContent).toBe("运行日志");
    expect(document.querySelector("pre")?.textContent).toBe("raw log line\n<script>bad()</script>");

    button("back").click();
    await settled();
    vi.mocked(exec).mockResolvedValueOnce(result('{"current":"1.104.2","latest":"","staged":""}'));
    button("engine-page").click();
    await settled();
    expect(document.querySelector("h1")?.textContent).toBe("Tailscale 引擎更新");
    const engineCalls = commandActions();
    button("toggle-language").click();
    await settled();
    expect(commandActions()).toEqual(engineCalls);
    expect(document.querySelector("h1")?.textContent).toBe("Tailscale engine update");
    expect(document.querySelector('[data-action="engine-check"]')?.textContent).toContain("Check for updates");
  });

  it("keeps busy state and control locks while switching language during an operation", async () => {
    await boot();
    vi.useFakeTimers();
    vi.mocked(exec).mockReturnValueOnce(new Promise(() => {}));
    button("restart").click();
    expect(document.querySelector("#app")?.getAttribute("aria-busy")).toBe("true");
    expect(button("refresh").disabled).toBe(true);
    expect(button("toggle-language").disabled).toBe(false);

    button("toggle-language").click();
    expect(document.documentElement.lang).toBe("en");
    expect(document.querySelector("#app")?.getAttribute("aria-busy")).toBe("true");
    expect(button("refresh").disabled).toBe(true);
    expect(button("restart").disabled).toBe(true);
    expect(button("toggle-language").disabled).toBe(false);
    expect(document.querySelector('[role="status"]')?.textContent).toBe("Processing");

    await vi.advanceTimersByTimeAsync(90_000);
    expect(document.querySelector('[role="alert"]')?.textContent).toContain("Operation timed out (90s)");
    expect(button("restart").disabled).toBe(false);

    button("toggle-language").click();
    expect(document.querySelector('[role="alert"]')?.textContent).toContain("操作超时 (90s)");
    expect(button("toggle-language").disabled).toBe(false);
  });

  it("localizes malformed migration state and retranslates it live", async () => {
    await boot();
    vi.mocked(exec).mockResolvedValueOnce(result("not json"));
    button("migration-status").click();
    await settled();
    expect(document.querySelector('[role="alert"]')?.textContent).toBe("迁移状态数据格式错误");
    button("toggle-language").click();
    expect(document.querySelector('[role="alert"]')?.textContent).toBe("Invalid migration status");
  });
});

describe("LAN routing mode", () => {
  const lanSelect = () => document.querySelector<HTMLSelectElement>("select[data-lan-mode]")!;
  const commandActions = () => vi.mocked(exec).mock.calls.map(([command]) => command.split(" ").at(-1));

  it.each(["auto", "local", "tailscale"] as const)("applies the %s mode only after pressing Apply", async (mode) => {
    await boot({ ...running, lanMode: "auto" });
    expect(commandActions()).toEqual(["status-json"]);

    lanSelect().value = mode;
    lanSelect().dispatchEvent(new Event("change", { bubbles: true }));
    expect(commandActions()).toEqual(["status-json"]);

    const confirm = vi.spyOn(window, "confirm");
    vi.mocked(exec)
      .mockResolvedValueOnce(result("done"))
      .mockResolvedValueOnce(result(JSON.stringify({ ...running, lanMode: mode })));
    button("lan-apply").click();
    await settled();

    expect(confirm).not.toHaveBeenCalled();
    expect(commandActions()).toEqual(["status-json", `lan-${mode}`, "status-json"]);
    expect(lanSelect().value).toBe(mode);
    expect(document.querySelector('[role="status"]')?.textContent).toBe("局域网路由模式已应用");
    expect(button("lan-apply").disabled).toBe(false);
  });

  it("keeps the selected draft and reports raw backend failures without refreshing status", async () => {
    await boot({ ...running, lanMode: "auto" });
    lanSelect().value = "local";
    lanSelect().dispatchEvent(new Event("change", { bubbles: true }));
    vi.mocked(exec).mockResolvedValueOnce(result("lanctl denied", 1));
    button("lan-apply").click();
    await settled();

    expect(commandActions()).toEqual(["status-json", "lan-local"]);
    expect(lanSelect().value).toBe("local");
    expect(document.querySelector('[role="alert"]')?.textContent).toBe("lanctl denied");
    expect(button("lan-apply").disabled).toBe(false);
    expect(document.querySelector("#app")?.getAttribute("aria-busy")).toBe("false");

    button("toggle-language").click();
    expect(document.querySelector('[role="alert"]')?.textContent).toBe("lanctl denied");
    expect(document.querySelector(".lan-settings h2")?.textContent).toBe("LAN routing");
    expect(lanSelect().value).toBe("local");
  });

  it("disables LAN controls when the backend has not reported a mode", async () => {
    await boot(running);
    expect(document.querySelector(".lan-settings")?.getAttribute("data-lan-state")).toBe("unavailable");
    expect(lanSelect().disabled).toBe(true);
    expect(button("lan-apply").disabled).toBe(true);
    expect(commandActions()).toEqual(["status-json"]);
  });

  it("disables LAN controls when an exit node is active without explicit LAN access", async () => {
    await boot({ ...degraded, lanMode: "auto" });
    expect(document.querySelector(".lan-settings")?.getAttribute("data-lan-state")).toBe("strictExit");
    expect(lanSelect().disabled).toBe(true);
    expect(button("lan-apply").disabled).toBe(true);
    expect(document.querySelector(".lan-hint")?.textContent).toContain("严格出口");
    expect(commandActions()).toEqual(["status-json"]);
  });

  it("applies a LAN mode when an exit node explicitly allows LAN access", async () => {
    const exitPrefs = { ...running.prefs, ExitNodeID: "exit-node-id", ExitNodeAllowLANAccess: true };
    await boot({ ...running, lanMode: "auto", prefs: exitPrefs });
    expect(document.querySelector(".lan-settings")?.getAttribute("data-lan-state")).toBe("available");
    expect(lanSelect().disabled).toBe(false);
    expect(button("lan-apply").disabled).toBe(false);

    lanSelect().value = "tailscale";
    lanSelect().dispatchEvent(new Event("change", { bubbles: true }));
    vi.mocked(exec)
      .mockResolvedValueOnce(result("done"))
      .mockResolvedValueOnce(result(JSON.stringify({ ...running, lanMode: "tailscale", prefs: exitPrefs })));
    button("lan-apply").click();
    await settled();

    expect(commandActions()).toEqual(["status-json", "lan-tailscale", "status-json"]);
    expect(lanSelect().value).toBe("tailscale");
    expect(document.querySelector('[role="status"]')?.textContent).toBe("局域网路由模式已应用");
    expect(button("lan-apply").disabled).toBe(false);
  });
});
