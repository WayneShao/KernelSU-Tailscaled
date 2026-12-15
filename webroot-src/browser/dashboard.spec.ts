import { expect, test, type Page } from "@playwright/test";
import running from "../src/fixtures/running.json" with { type: "json" };
import degraded from "../src/fixtures/degraded.json" with { type: "json" };
import migration from "../src/fixtures/migration-required.json" with { type: "json" };
import needsLogin from "../src/fixtures/needs-login.json" with { type: "json" };

interface Fixture {
  status: unknown;
  commands: string[];
  failures: Record<string, string>;
  hanging: string[];
}
declare global { interface Window { __kst: Fixture } }

async function mockBridge(page: Page, status: unknown, failures: Record<string, string> = {}) {
  await page.addInitScript(({ status, running, failures }) => {
    const fixture: Fixture = { status, commands: [], failures: { ...failures }, hanging: [] };
    window.__kst = fixture;
    Object.defineProperty(navigator, "clipboard", { configurable: true, value: { writeText: () => Promise.reject(new Error("clipboard denied")) } });
    Object.defineProperty(window, "ksu", { value: {
      exec(command: string, _options: string, callbackName: string) {
        const action = command.split(" ").at(-1)!;
        fixture.commands.push(action);
        if (fixture.hanging.includes(action)) return;
        const error = fixture.failures[action];
        let output = "done";
        if (action === "status-json") output = JSON.stringify(fixture.status);
        if (action === 'engine-status') output = '{"current":"1.104.2","latest":"","staged":""}';
        if (action === 'engine-check') output = '{"current":"1.104.2","latest":"1.106.0","staged":""}';
        if (action === 'engine-prepare') output = '{"current":"1.104.2","latest":"1.106.0","staged":"1.106.0"}';
        if (action === 'engine-apply') output = '{"current":"1.106.0","latest":"1.106.0","staged":""}';
        if (action === "logs") output = '<script>bad()</script>\nfixture log line';
        if (action === "diagnostics") output = `${JSON.stringify(fixture.status)}\nredacted log`;
        if (action === "migration-status") output = '{"state":"migration-required"}';
        if (action === "migrate-legacy") fixture.status = {
          ...running, lifecycle: "stopped", tailscale: null, prefs: null,
          components: { supervisor: "stopped", daemon: "stopped", dataPlane: "stopped", web: "stopped" },
          diagnostics: [{ code: "migration-awaiting-enable", severity: "info", message: "Migrated identity is preserved; explicit enable or start is required" }],
        };
        if (action === "apply-staged" || action === "enable") fixture.status = running;
        if (!error && action.startsWith("lan-") && fixture.status && typeof fixture.status === "object") {
          fixture.status = { ...(fixture.status as Record<string, unknown>), lanMode: action.slice(4) };
        }
        setTimeout(() => {
          const callback = (window as unknown as Record<string, (code: number, stdout: string, stderr: string) => void>)[callbackName];
          callback?.(error ? 1 : 0, error ? "" : output, error ?? "");
        }, 10);
      },
      toast() {},
    } });
  }, { status, running, failures });
  await page.goto("/");
  await expect(page.locator("#app")).toHaveAttribute("aria-busy", "false");
}

async function checkLayout(page: Page) {
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
  expect(await page.locator("button").evaluateAll((buttons) => buttons.every((button) => {
    const box = button.getBoundingClientRect();
    return box.width >= 44 && box.height >= 44 && button.scrollWidth <= button.clientWidth + 1;
  }))).toBe(true);
  await expect(page.locator("i[data-lucide]")).toHaveCount(0);
}

test('engine update requires explicit apply after download', async ({ page }) => {
  await mockBridge(page, running);
  await page.locator('[data-action=engine-page]').click();
  await expect(page.getByRole('heading', {name: 'Tailscale 引擎更新'})).toBeVisible();
  await page.locator('[data-action=engine-check]').click();
  await expect(page.locator('[data-action=engine-prepare]')).toBeVisible();
  await page.locator('[data-action=engine-prepare]').click();
  await expect(page.locator('[data-action=engine-apply]')).toBeVisible();
  await checkLayout(page);
  expect(await page.evaluate(() => window.__kst.commands)).not.toContain('engine-apply');
  page.once('dialog', dialog => dialog.accept());
  await page.locator('[data-action=engine-apply]').click();
  await expect(page.locator('[data-action=engine-apply]')).toHaveCount(0);
  await expect(page.getByText('重新下载并校验')).toBeVisible();
});

test("connected status and stable toolbar", async ({ page }, info) => {
  const errors: string[] = [];
  page.on("pageerror", (error) => errors.push(error.message));
  await mockBridge(page, running);
  await expect(page.getByRole("heading", { name: "KernelSU-Tailscaled" })).toBeVisible();
  await expect(page.locator(".device-name")).toHaveText("pkx110");
  await checkLayout(page);
  await page.screenshot({ path: info.outputPath("running.png"), fullPage: true });
  await page.locator('[data-action="copy-ip"]').click();
  await expect(page.getByRole("alert")).toContainText("clipboard denied");
  await expect(page.locator('[data-action="copy-ip"]')).toBeEnabled();
  expect(errors).toEqual([]);
});

test("degraded status and confirmed staged activation", async ({ page }, info) => {
  await mockBridge(page, degraded);
  await expect(page.locator('[data-lifecycle="degraded"]')).toContainText("降级");
  await expect(page.locator('[data-state="unknown"]')).toContainText("未知");
  await expect(page.locator(".upstream-health")).toContainText("DNS server is unreachable");
  await checkLayout(page);
  await page.screenshot({ path: info.outputPath("degraded.png"), fullPage: true });
  page.once("dialog", (dialog) => dialog.dismiss());
  await page.locator('[data-action="apply-staged"]').click();
  expect(await page.evaluate(() => window.__kst.commands)).not.toContain("apply-staged");
  page.once("dialog", (dialog) => dialog.accept());
  await page.locator('[data-action="apply-staged"]').click();
  await expect(page.locator('[data-lifecycle="running"]')).toBeVisible();
  expect(await page.evaluate(() => window.__kst.commands)).toContain("apply-staged");
});

test("explicit migration waits for a separate enable", async ({ page }, info) => {
  await mockBridge(page, migration);
  await checkLayout(page);
  await page.screenshot({ path: info.outputPath("migration.png"), fullPage: true });
  page.once("dialog", (dialog) => dialog.dismiss());
  await page.locator('[data-action="migrate-legacy"]').click();
  expect(await page.evaluate(() => window.__kst.commands)).not.toContain("migrate-legacy");
  page.once("dialog", (dialog) => dialog.accept());
  await page.locator('[data-action="migrate-legacy"]').click();
  await expect(page.locator('[data-action="enable"]')).toBeEnabled();
  expect(await page.evaluate(() => window.__kst.commands)).not.toContain("enable");
  await expect(page.locator('[data-action="open-panel"]')).toBeDisabled();
  await page.locator('[data-action="enable"]').click();
  await expect(page.locator('[data-lifecycle="running"]')).toBeVisible();
});

test("command and log failures preserve the current view and recover buttons", async ({ page }, info) => {
  await mockBridge(page, running);
  await page.evaluate(() => { window.__kst.failures.restart = '<img src=x onerror="bad()"> restart failed'; });
  await page.locator('[data-action="restart"]').click();
  await expect(page.getByRole("alert")).toContainText("restart failed");
  await expect(page.locator("img")).toHaveCount(0);
  await expect(page.locator('[data-action="restart"]')).toBeEnabled();
  await page.locator('[data-action="logs"]').click();
  await expect(page.locator("pre")).toContainText("<script>bad()</script>");
  await page.evaluate(() => { window.__kst.failures.logs = "logs failed"; });
  await page.locator('[data-action="refresh-logs"]').click();
  await expect(page.getByRole("alert")).toContainText("logs failed");
  await expect(page.locator("pre")).toContainText("fixture log line");
  await expect(page.locator('[data-action="refresh-logs"]')).toBeEnabled();
  await checkLayout(page);
  await page.screenshot({ path: info.outputPath("logs-error.png"), fullPage: true });
  await page.locator('[data-action="back"]').click();
  await expect(page.locator('[data-lifecycle="running"]')).toBeVisible();
});

test("login fallback keeps the local address visible when copying is denied", async ({ page }, info) => {
  await mockBridge(page, { ...needsLogin, webListen: "127.0.0.1:9099" });
  await expect(page.locator(".login-guide")).toContainText("Log In");
  await expect(page.locator('[data-action="toggle-language"]')).toBeVisible();
  await page.locator('[data-action="copy-panel-url"]').click();
  await expect(page.getByRole("alert")).toContainText("手动复制");
  await expect(page.locator(".panel-url")).toHaveText("http://127.0.0.1:9099/");
  await expect(page.locator('[data-action="open-panel"]')).toBeEnabled();
  await checkLayout(page);
  await page.screenshot({ path: info.outputPath("needs-login.png"), fullPage: true });
  await page.locator('[data-action="toggle-language"]').click();
  await expect(page.locator(".login-guide")).toContainText("Login help");
  await expect(page.locator(".login-guide")).toContainText("Log In");
  await expect(page.getByRole("alert")).toContainText("Copy failed");
  await checkLayout(page);
});

test("official panel navigation stays on the fixed loopback address", async ({ page }) => {
  await mockBridge(page, running);
  await page.route("http://127.0.0.1:8088/**", (route) => route.fulfill({ body: "Official panel fixture", contentType: "text/plain" }));
  await page.locator('[data-action="open-panel"]').click();
  await expect(page).toHaveURL("http://127.0.0.1:8088/");
});

test("language toggle switches live, persists after reload, and keeps the LAN draft", async ({ page }, info) => {
  await mockBridge(page, { ...running, lanMode: "auto" });
  const toggle = page.locator('[data-action="toggle-language"]');
  const html = page.locator("html");
  const select = page.locator("select[data-lan-mode]");
  await expect(toggle).toBeVisible();
  await expect(toggle).toHaveText("English");
  await expect(html).toHaveAttribute("lang", "zh-CN");
  await expect(page.getByRole("heading", { name: "局域网路由" })).toBeVisible();
  await expect(page.locator(".lan-hint")).toContainText("中断现有连接");
  await checkLayout(page);
  await page.screenshot({ path: info.outputPath("dashboard-zh.png"), fullPage: true });

  await select.selectOption("local");
  const callsBefore = await page.evaluate(() => window.__kst.commands.length);
  await toggle.click();
  await expect(toggle).toHaveText("中文");
  await expect(html).toHaveAttribute("lang", "en");
  await expect(page.getByRole("heading", { name: "LAN routing" })).toBeVisible();
  await expect(page.locator(".lan-hint")).toHaveText("Applying a mode may interrupt existing connections.");
  await expect(page.locator('[data-action="disable"]')).toContainText("Disable");
  await expect(select).toHaveValue("local");
  expect(await page.evaluate(() => window.__kst.commands.length)).toBe(callsBefore);
  expect(await page.evaluate(() => localStorage.getItem("kst-language"))).toBe("en");
  await checkLayout(page);
  await page.screenshot({ path: info.outputPath("dashboard-en.png"), fullPage: true });

  await page.reload();
  await expect(page.locator("#app")).toHaveAttribute("aria-busy", "false");
  await expect(html).toHaveAttribute("lang", "en");
  await expect(toggle).toHaveText("中文");
  await expect(page.getByRole("heading", { name: "LAN routing" })).toBeVisible();
  await checkLayout(page);
  await page.screenshot({ path: info.outputPath("dashboard-en-reload.png"), fullPage: true });
});

test("language toggle is available in logs, engine update, and error feedback", async ({ page }, info) => {
  await mockBridge(page, running);
  const toggle = page.locator('[data-action="toggle-language"]');
  await page.locator('[data-action="logs"]').click();
  await expect(page.locator("pre")).toContainText("<script>bad()</script>");
  await expect(toggle).toHaveText("English");
  await toggle.click();
  await expect(page.getByRole("heading", { name: "Runtime logs" })).toBeVisible();
  await expect(page.locator("pre")).toContainText("<script>bad()</script>");
  await checkLayout(page);

  await page.locator('[data-action="back"]').click();
  await page.locator('[data-action="engine-page"]').click();
  await expect(toggle).toHaveText("中文");
  await expect(page.getByRole("heading", { name: "Tailscale engine update" })).toBeVisible();
  await checkLayout(page);
  await toggle.click();
  await expect(page.getByRole("heading", { name: "Tailscale 引擎更新" })).toBeVisible();

  await page.locator('[data-action="back"]').click();
  await page.evaluate(() => { window.__kst.failures.restart = "restart failed"; });
  await page.locator('[data-action="restart"]').click();
  await expect(page.getByRole("alert")).toContainText("restart failed");
  await toggle.click();
  await expect(page.getByRole("alert")).toContainText("restart failed");
  await expect(toggle).toHaveText("中文");
  await checkLayout(page);
  await page.screenshot({ path: info.outputPath("error-en.png"), fullPage: true });
});

test("language toggle stays available on the initial error view", async ({ page }, info) => {
  await mockBridge(page, running, { "status-json": "status failed" });
  const toggle = page.locator('[data-action="toggle-language"]');
  await expect(page.getByRole("heading", { name: "状态不可用" })).toBeVisible();
  await expect(page.locator(".message")).toContainText("status failed");
  await expect(toggle).toBeVisible();
  await checkLayout(page);
  await toggle.click();
  await expect(page.getByRole("heading", { name: "Status unavailable" })).toBeVisible();
  await expect(page.locator(".message")).toContainText("status failed");
  await expect(page.locator('[data-action="refresh"]')).toContainText("Retry");
  await checkLayout(page);
  await page.screenshot({ path: info.outputPath("error-en.png"), fullPage: true });
});

test("LAN routing mode applies explicitly and keeps its draft on failure", async ({ page }, info) => {
  await mockBridge(page, { ...running, lanMode: "auto" });
  const select = page.locator("select[data-lan-mode]");
  const apply = page.locator('[data-action="lan-apply"]');
  await expect(select).toHaveValue("auto");
  await expect(select).toBeEnabled();
  await expect(apply).toBeEnabled();
  await expect(page.locator(".lan-hint")).toContainText("中断现有连接");
  expect(await page.evaluate(() => window.__kst.commands)).toEqual(["status-json"]);
  await checkLayout(page);
  await page.screenshot({ path: info.outputPath("lan-settings-zh.png"), fullPage: true });

  await select.selectOption("local");
  expect(await page.evaluate(() => window.__kst.commands)).toEqual(["status-json"]);
  await apply.click();
  await expect(page.locator('.notice[role="status"]')).toContainText("局域网路由模式已应用");
  await expect(select).toHaveValue("local");
  expect(await page.evaluate(() => window.__kst.commands)).toEqual(["status-json", "lan-local", "status-json"]);
  await checkLayout(page);
  await page.screenshot({ path: info.outputPath("lan-local-zh.png"), fullPage: true });

  await page.locator('[data-action="toggle-language"]').click();
  await expect(page.locator(".lan-settings h2")).toHaveText("LAN routing");
  await expect(page.locator(".lan-hint")).toHaveText("Applying a mode may interrupt existing connections.");
  await expect(page.locator('.notice[role="status"]')).toContainText("LAN routing mode applied");
  await checkLayout(page);
  await page.screenshot({ path: info.outputPath("lan-local-en.png"), fullPage: true });

  await select.selectOption("tailscale");
  await page.evaluate(() => { window.__kst.failures["lan-tailscale"] = "lanctl denied"; });
  await apply.click();
  await expect(page.getByRole("alert")).toContainText("lanctl denied");
  await expect(select).toHaveValue("tailscale");
  await expect(apply).toBeEnabled();
  expect(await page.evaluate(() => window.__kst.commands)).toEqual(["status-json", "lan-local", "status-json", "lan-tailscale"]);
  await page.locator('[data-action="toggle-language"]').click();
  await expect(page.getByRole("alert")).toContainText("lanctl denied");
  await expect(select).toHaveValue("tailscale");
});

test("LAN controls stay disabled when native mode has not reported a LAN mode", async ({ page }, info) => {
  await mockBridge(page, running);
  await expect(page.locator(".lan-settings")).toHaveAttribute("data-lan-state", "unavailable");
  await expect(page.locator("select[data-lan-mode]")).toBeDisabled();
  await expect(page.locator('[data-action="lan-apply"]')).toBeDisabled();
  await expect(page.locator(".lan-hint")).toContainText("当前模式下无法设置");
  expect(await page.evaluate(() => window.__kst.commands)).toEqual(["status-json"]);
  await checkLayout(page);
  await page.screenshot({ path: info.outputPath("lan-unavailable.png"), fullPage: true });
});

test("LAN controls stay disabled when an exit node is active", async ({ page }, info) => {
  await mockBridge(page, { ...degraded, lanMode: "auto" });
  await expect(page.locator(".lan-settings")).toHaveAttribute("data-lan-state", "strictExit");
  await expect(page.locator("select[data-lan-mode]")).toBeDisabled();
  await expect(page.locator('[data-action="lan-apply"]')).toBeDisabled();
  await expect(page.locator(".lan-hint")).toContainText("严格出口");
  await page.locator('[data-action="toggle-language"]').click();
  await expect(page.locator(".lan-hint")).toContainText("Strict exit routing disables LAN access");
  expect(await page.evaluate(() => window.__kst.commands)).toEqual(["status-json"]);
  await checkLayout(page);
  await page.screenshot({ path: info.outputPath("lan-strict-exit.png"), fullPage: true });
});

test("LAN controls stay enabled when an exit node explicitly allows LAN access", async ({ page }, info) => {
  const allowPrefs = { ...running.prefs, ExitNodeID: "exit-node-id", ExitNodeAllowLANAccess: true };
  await mockBridge(page, {
    ...running,
    lanMode: "local",
    prefs: allowPrefs,
    diagnostics: [{ code: "exit-node-configured", severity: "warning", message: "Effective preferences select an exit node" }],
  });
  const select = page.locator("select[data-lan-mode]");
  const apply = page.locator('[data-action="lan-apply"]');
  await expect(page.locator(".lan-settings")).toHaveAttribute("data-lan-state", "available");
  await expect(select).toBeEnabled();
  await expect(select).toHaveValue("local");
  await expect(apply).toBeEnabled();
  await expect(page.locator(".lan-hint")).toContainText("中断现有连接");
  await checkLayout(page);

  await page.locator('[data-action="toggle-language"]').click();
  await expect(page.locator(".lan-hint")).toHaveText("Applying a mode may interrupt existing connections.");
  await expect(select.locator("option")).toHaveText(["Auto · verify advertiser", "Local network first", "Tailscale default"]);
  expect(await page.evaluate(() => {
    const element = document.querySelector("select[data-lan-mode]") as HTMLSelectElement;
    const style = getComputedStyle(element);
    const context = document.createElement("canvas").getContext("2d")!;
    context.font = `${style.fontWeight} ${style.fontSize} ${style.fontFamily}`;
    const available = element.clientWidth - parseFloat(style.paddingLeft) - parseFloat(style.paddingRight) - 28;
    return Array.from(element.options).every((option) => context.measureText(option.textContent ?? "").width <= available);
  })).toBe(true);

  await select.selectOption("tailscale");
  await apply.click();
  await expect(page.locator('.notice[role="status"]')).toContainText("LAN routing mode applied");
  await expect(select).toHaveValue("tailscale");
  expect(await page.evaluate(() => window.__kst.commands)).toEqual(["status-json", "lan-tailscale", "status-json"]);
  await checkLayout(page);
  await page.screenshot({ path: info.outputPath("lan-exit-allow-en.png"), fullPage: true });
});
