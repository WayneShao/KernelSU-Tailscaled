import { afterEach, beforeEach, describe, expect, it } from "vitest";
import running from "./fixtures/running.json";
import degraded from "./fixtures/degraded.json";
import migration from "./fixtures/migration-required.json";
import needsLogin from "./fixtures/needs-login.json";
import stopped from "./fixtures/stopped.json";
import { setLanguage } from "./i18n";
import { parseRuntimeStatus } from "./model";
import { renderDashboard, renderEngineUpdate, renderLogs, renderMessage } from "./render";

beforeEach(() => setLanguage("zh-CN"));
afterEach(() => setLanguage("zh-CN"));

describe("renderDashboard", () => {
  it("renders status text without interpreting markup", () => {
    const data = structuredClone(running);
    data.tailscale.Self.HostName = '<img src=x onerror="alert(1)">';
    data.tailscale.Self.DNSName = '<img src=x onerror="alert(1)">';
    const root = document.createElement("div");

    renderDashboard(root, parseRuntimeStatus(JSON.stringify(data)));

    expect(root.querySelector("img")).toBeNull();
    expect(root.textContent).toContain('<img src=x onerror="alert(1)">');
  });

  it("exposes an enable-disable control based on current state", () => {
    const root = document.createElement("div");

    renderDashboard(root, parseRuntimeStatus(JSON.stringify(running)));

    expect(root.querySelector<HTMLButtonElement>("[data-action=disable]")?.textContent).toContain(
      "禁用",
    );
    expect(root.querySelector("[data-action=open-panel]")).not.toBeNull();
  });
});

describe("schema 2 dashboard", () => {
  it("shows module identity, real health and runtime generations", () => {
    const root = document.createElement("div");
    renderDashboard(root, parseRuntimeStatus(JSON.stringify(degraded)));
    expect(root.querySelector("h1")?.textContent).toBe("KernelSU-Tailscaled");
    expect(root.querySelector("[data-lifecycle=degraded]")?.textContent).toContain("降级");
    expect(root.querySelector('[data-state="unknown"]')?.textContent).toContain("未知");
    expect(root.textContent).toContain("DNS server is unreachable");
    expect(root.textContent).toContain("2.0.0-beta.2");
    expect(root.textContent).toContain("2.0.0-alpha.1");
    expect(root.querySelector("[data-action=apply-staged]")).not.toBeNull();
    expect(root.querySelector("[data-action=diagnostics]")).not.toBeNull();
  });

  it("exposes explicit migration without offering to start a duplicate identity", () => {
    const root = document.createElement("div");
    renderDashboard(root, parseRuntimeStatus(JSON.stringify(migration)));
    expect(root.querySelector("[data-action=migrate-legacy]")).not.toBeNull();
    expect(root.querySelector("[data-action=enable]")).toBeNull();
    expect(root.querySelector<HTMLButtonElement>("[data-action=restart]")?.disabled).toBe(true);
  });

  it("keeps migration available when lifecycle is the only migration signal", () => {
    const root = document.createElement("div");
    renderDashboard(root, parseRuntimeStatus(JSON.stringify({ ...migration, diagnostics: [] })));
    expect(root.querySelector("[data-action=migrate-legacy]")).not.toBeNull();
  });

  it("offers enable after migration even when the manager intent is enabled", () => {
    const root = document.createElement("div");
    const data = { ...migration, lifecycle: "stopped", diagnostics: [{ code: "migration-awaiting-enable", severity: "info", message: "Explicit enable required" }] };
    renderDashboard(root, parseRuntimeStatus(JSON.stringify(data)));
    expect(root.querySelector("[data-action=enable]")).not.toBeNull();
    expect(root.querySelector("[data-action=disable]")).toBeNull();
    expect(root.querySelector("[data-action=migrate-legacy]")).toBeNull();
  });

  it("renders diagnostic and upstream warning markup as text", () => {
    const root = document.createElement("div");
    const markup = '<img src=x onerror="alert(1)">';
    const data = { ...degraded, diagnostics: [{ code: markup, severity: "error", message: markup }], tailscale: { ...degraded.tailscale, Health: [markup] } };
    renderDashboard(root, parseRuntimeStatus(JSON.stringify(data)));
    expect(root.querySelector("img")).toBeNull();
    expect(root.textContent).toContain(markup);
  });
});

describe("login guidance", () => {
  it("offers concise browser login instructions and the local address near the top", () => {
    const root = document.createElement("div");
    renderDashboard(root, parseRuntimeStatus(JSON.stringify(needsLogin)));
    const guide = root.querySelector(".login-guide");
    expect(root.children[1]).toBe(guide);
    expect(guide?.textContent).toContain("浏览器");
    expect(guide?.textContent).toContain("Log In");
    expect(guide?.textContent).toContain("手动复制");
    expect(guide?.querySelector(".panel-url")?.textContent).toBe("http://127.0.0.1:8088/");
    expect(guide?.querySelector("[data-action=copy-panel-url]")).not.toBeNull();
    expect(root.querySelector("[data-action=open-panel]")).not.toBeNull();
  });

  it("shows the validated custom loopback panel port", () => {
    const root = document.createElement("div");
    renderDashboard(root, parseRuntimeStatus(JSON.stringify({ ...needsLogin, webListen: "127.0.0.1:9099" })));
    expect(root.querySelector(".panel-url")?.textContent).toBe("http://127.0.0.1:9099/");
    expect(root.querySelector(".login-guide")?.textContent).toContain("127.0.0.1:9099");
  });

  it.each([
    ["stopped", { ...needsLogin, components: { ...needsLogin.components, web: "stopped" } }, "已停止"],
    ["unknown", { ...needsLogin, components: { ...needsLogin.components, web: "unknown" } }, "状态未知"],
  ] as const)("gives accurate guidance when the local panel is %s", (_label, data, expected) => {
    const root = document.createElement("div");
    renderDashboard(root, parseRuntimeStatus(JSON.stringify(data)));
    const guide = root.querySelector(".login-guide");
    expect(guide?.textContent).toContain(expected);
    expect(guide?.textContent).toContain("打开完整面板");
    expect(guide?.querySelector(".panel-url")?.textContent).toBe("http://127.0.0.1:8088/");
    expect(guide?.querySelector("[data-action=copy-panel-url]")).not.toBeNull();
  });

  it.each([
    ["connected", running],
    ["degraded while Running", degraded],
    ["stopped", stopped],
    ["migration", migration],
    ["disabled lifecycle", { ...needsLogin, enabled: false, lifecycle: "disabled" }],
    ["migration lifecycle", { ...needsLogin, lifecycle: "migration-required" }],
    ["migration diagnostic", { ...needsLogin, diagnostics: [{ code: "migration-required", severity: "warning", message: "Migrate" }] }],
    ["awaiting enable", { ...needsLogin, diagnostics: [{ code: "migration-awaiting-enable", severity: "info", message: "Enable" }] }],
    ["daemon stopped", { ...needsLogin, components: { ...needsLogin.components, daemon: "stopped" } }],
    ["daemon unknown", { ...needsLogin, components: { ...needsLogin.components, daemon: "unknown" } }],
    ["machine auth", { ...needsLogin, tailscale: { ...needsLogin.tailscale, BackendState: "NeedsMachineAuth" } }],
  ] as Array<[string, unknown]>)("does not show login guidance for %s", (_label, data) => {
    const root = document.createElement("div");
    renderDashboard(root, parseRuntimeStatus(JSON.stringify(data)));
    expect(root.querySelector(".login-guide")).toBeNull();
    expect(root.querySelector("[data-action=copy-panel-url]")).toBeNull();
  });

  it("never renders auth URLs or tokens from the status", () => {
    const root = document.createElement("div");
    const data = {
      ...needsLogin,
      authURL: "https://login.tailscale.com/a/SECRET123",
      tailscale: { ...needsLogin.tailscale, AuthURL: "https://login.tailscale.com/a/SECRET123", AuthToken: "TOKEN456" },
    };
    renderDashboard(root, parseRuntimeStatus(JSON.stringify(data)));
    expect(root.querySelector(".login-guide")?.textContent).not.toContain("login.tailscale.com");
    expect(root.textContent).not.toContain("SECRET123");
    expect(root.textContent).not.toContain("TOKEN456");
  });
});

describe("renderLogs", () => {
  it("renders logs as text", () => {
    const root = document.createElement("div");

    renderLogs(root, "<script>bad()</script>");

    expect(root.querySelector("script")).toBeNull();
    expect(root.textContent).toContain("<script>bad()</script>");
  });
});

describe("language toggle and English rendering", () => {
  it("offers the language toggle on every view", () => {
    const root = document.createElement("div");
    const toggle = () => root.querySelector<HTMLButtonElement>("[data-action=toggle-language]")!;

    renderDashboard(root, parseRuntimeStatus(JSON.stringify(running)));
    expect(toggle().textContent).toBe("English");
    expect(toggle().lang).toBe("en");
    expect(toggle().getAttribute("aria-label")).toBe("切换到英文");

    renderLogs(root, "");
    expect(toggle()).not.toBeNull();
    expect(root.querySelector("pre")?.textContent).toBe("暂无日志");

    renderEngineUpdate(root, { current: "1.104.2", latest: "", staged: "" });
    expect(toggle()).not.toBeNull();

    setLanguage("en");
    renderMessage(root, "Status unavailable", "Invalid runtime status");
    expect(toggle().textContent).toBe("中文");
    expect(toggle().lang).toBe("zh-CN");
    expect(toggle().getAttribute("aria-label")).toBe("Switch to Chinese");
    expect(root.querySelector(".message")?.textContent).toBe("Invalid runtime status");
  });

  it("renders English dashboard labels while keeping protocol values and raw diagnostics", () => {
    setLanguage("en");
    const root = document.createElement("div");
    renderDashboard(root, parseRuntimeStatus(JSON.stringify(degraded)));

    expect(root.querySelector("h1")?.textContent).toBe("KernelSU-Tailscaled");
    expect(root.querySelector("[data-lifecycle=degraded]")?.textContent).toContain("Degraded");
    expect(root.querySelector('dt')?.textContent).toBe("Current runtime");
    expect(root.textContent).toContain("Network");
    expect(root.textContent).toContain("Native TUN");
    expect(root.textContent).toContain("Supervisor");
    expect(root.textContent).toContain("tailscaled");
    expect(root.textContent).toContain("DNS server is unreachable");
    expect(root.querySelector("[data-action=disable]")?.textContent).toContain("Disable");
    expect(root.querySelector("[data-action=apply-staged]")?.textContent).toContain("Apply staged update");
    expect(root.querySelector("[data-action=open-panel]")?.textContent).toContain("Open full panel");
    expect(root.textContent).not.toContain("更新控制");
  });

  it("renders English login guidance and engine compatibility notice", () => {
    setLanguage("en");
    const root = document.createElement("div");
    renderDashboard(root, parseRuntimeStatus(JSON.stringify(needsLogin)));
    const guide = root.querySelector(".login-guide");
    expect(guide?.querySelector("h2")?.textContent).toBe("Login help");
    expect(guide?.textContent).toContain("browser");
    expect(guide?.textContent).toContain("Log In");
    expect(guide?.textContent).toContain("touch and hold");
    expect(guide?.querySelector("[data-action=copy-panel-url]")?.getAttribute("aria-label")).toBe("Copy local panel address");
    expect(guide?.querySelector(".panel-url")?.getAttribute("aria-label")).toBe("Local panel address http://127.0.0.1:8088/");

    renderEngineUpdate(root, { current: "1.104.4", latest: "1.106.0", staged: "1.106.0", policy: "bundled-compatibility" });
    expect(root.textContent).toContain("Android compatibility fixes");
    expect(root.textContent).toContain("module ZIP");
    expect(root.querySelector("[data-action=engine-prepare]")).toBeNull();
    expect(root.querySelector("[data-action=engine-apply]")).toBeNull();
  });
});

describe("LAN routing settings", () => {
  const statusWithLan = (lanMode = "auto", extra: Record<string, unknown> = {}) =>
    parseRuntimeStatus(JSON.stringify({ ...running, lanMode, ...extra }));

  it("offers three modes with auto selected and warns that connections may drop", () => {
    const root = document.createElement("div");
    renderDashboard(root, statusWithLan());
    const section = root.querySelector(".lan-settings")!;
    const select = section.querySelector<HTMLSelectElement>("select[data-lan-mode]")!;
    const label = section.querySelector("label")!;
    const hint = section.querySelector(".lan-hint")!;
    const apply = section.querySelector<HTMLButtonElement>("[data-action=lan-apply]")!;

    expect(section.getAttribute("data-lan-state")).toBe("available");
    expect(select.disabled).toBe(false);
    expect(select.value).toBe("auto");
    expect(Array.from(select.options).map((option) => option.value)).toEqual(["auto", "local", "tailscale"]);
    expect(Array.from(select.options).map((option) => option.textContent)).toEqual([
      "自动（验证子网发布节点）",
      "本地优先（优先物理局域网直连）",
      "Tailscale 默认（保持上游路由）",
    ]);
    expect(label.getAttribute("for")).toBe(select.id);
    expect(select.getAttribute("aria-describedby")).toBe(hint.id);
    expect(hint.textContent).toContain("中断现有连接");
    expect(apply.disabled).toBe(false);
    expect(apply.getAttribute("aria-label")).toBe("应用局域网路由模式");
  });

  it("shows the reported mode and preserves an unapplied draft selection", () => {
    const root = document.createElement("div");
    renderDashboard(root, statusWithLan("local"));
    const select = () => root.querySelector<HTMLSelectElement>("select[data-lan-mode]")!;
    expect(select().value).toBe("local");
    renderDashboard(root, statusWithLan("auto"), { lanDraft: "tailscale" });
    expect(select().value).toBe("tailscale");
  });

  it.each([
    ["userspace", { ...running, mode: "userspace" }],
    ["native without reported mode", running],
  ] as Array<[string, unknown]>)("disables LAN controls for %s", (_label, data) => {
    const root = document.createElement("div");
    renderDashboard(root, parseRuntimeStatus(JSON.stringify(data)));
    const section = root.querySelector(".lan-settings")!;
    const select = section.querySelector<HTMLSelectElement>("select[data-lan-mode]")!;
    const apply = section.querySelector<HTMLButtonElement>("[data-action=lan-apply]")!;
    expect(section.getAttribute("data-lan-state")).toBe("unavailable");
    expect(select.disabled).toBe(true);
    expect(select.value).toBe("auto");
    expect(apply.disabled).toBe(true);
    expect(section.querySelector(".lan-hint")?.textContent).toContain("当前模式下无法设置");
  });

  it("disables LAN controls when an exit node is active", () => {
    const root = document.createElement("div");
    const withExit = statusWithLan("local", { prefs: { ...running.prefs, ExitNodeID: "exit-node-id" } });
    renderDashboard(root, withExit);
    let section = root.querySelector(".lan-settings")!;
    expect(section.getAttribute("data-lan-state")).toBe("strictExit");
    expect(section.querySelector<HTMLSelectElement>("select")?.disabled).toBe(true);
    expect(section.querySelector<HTMLButtonElement>("[data-action=lan-apply]")?.disabled).toBe(true);
    expect(section.querySelector(".lan-hint")?.textContent).toContain("严格出口");

    const withDiagnostic = statusWithLan("local", {
      diagnostics: [{ code: "exit-node-configured", severity: "warning", message: "Effective preferences select an exit node" }],
    });
    renderDashboard(root, withDiagnostic);
    section = root.querySelector(".lan-settings")!;
    expect(section.getAttribute("data-lan-state")).toBe("strictExit");
    expect(section.querySelector<HTMLSelectElement>("select")?.disabled).toBe(true);
  });

  it("enables LAN controls when an exit node explicitly allows LAN access and keeps strict exit blocked", () => {
    const root = document.createElement("div");
    const exitPrefs = { ...running.prefs, ExitNodeID: "exit-node-id" };
    renderDashboard(root, statusWithLan("local", { prefs: { ...exitPrefs, ExitNodeAllowLANAccess: true } }));
    let section = root.querySelector(".lan-settings")!;
    let select = section.querySelector<HTMLSelectElement>("select[data-lan-mode]")!;
    expect(section.getAttribute("data-lan-state")).toBe("available");
    expect(select.disabled).toBe(false);
    expect(select.value).toBe("local");
    expect(section.querySelector<HTMLButtonElement>("[data-action=lan-apply]")?.disabled).toBe(false);
    expect(section.querySelector(".lan-hint")?.textContent).toContain("中断现有连接");

    renderDashboard(root, statusWithLan("local", { prefs: { ...exitPrefs, ExitNodeAllowLANAccess: false } }));
    section = root.querySelector(".lan-settings")!;
    select = section.querySelector<HTMLSelectElement>("select[data-lan-mode]")!;
    expect(section.getAttribute("data-lan-state")).toBe("strictExit");
    expect(select.disabled).toBe(true);
    expect(section.querySelector<HTMLButtonElement>("[data-action=lan-apply]")?.disabled).toBe(true);
    expect(section.querySelector(".lan-hint")?.textContent).toContain("严格出口");
  });

  it("renders LAN labels and the interruption warning in English", () => {
    setLanguage("en");
    const root = document.createElement("div");
    renderDashboard(root, statusWithLan());
    const select = root.querySelector<HTMLSelectElement>("select[data-lan-mode]")!;
    expect(Array.from(select.options).map((option) => option.textContent)).toEqual([
      "Auto · verify advertiser",
      "Local network first",
      "Tailscale default",
    ]);
    expect(root.querySelector(".lan-settings h2")?.textContent).toBe("LAN routing");
    expect(root.querySelector(".lan-label")?.textContent).toBe("LAN routing mode");
    expect(root.querySelector(".lan-hint")?.textContent).toBe("Applying a mode may interrupt existing connections.");
    expect(root.querySelector("[data-action=lan-apply]")?.getAttribute("aria-label")).toBe("Apply LAN routing mode");
  });
});
