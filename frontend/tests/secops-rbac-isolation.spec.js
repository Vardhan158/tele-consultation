import { test, expect } from "@playwright/test";

const API_ORIGIN = (process.env.E2E_API_BASE_URL || "http://127.0.0.1:8011").replace(/\/+$/, "");

function mockRoleSession(page, role, extra = {}) {
  const secopsCalls = [];
  const patientCalls = [];
  return {
    secopsCalls,
    patientCalls,
    async attach() {
      await page.route("**/*", async (route) => {
        const url = new URL(route.request().url());
        if (!["8000", "8011"].includes(url.port)) {
          return route.continue();
        }
        const { pathname } = url;
        if (pathname.endsWith("/auth/me")) {
          return route.fulfill({
            status: 200,
            contentType: "application/json",
            body: JSON.stringify({
              authenticated: true,
              user_id: `user-${role}`,
              tenant_id: "1",
              role,
              full_name: `Test ${role}`,
              ...extra,
            }),
          });
        }
        if (pathname.includes("/secops-dashboard/")) {
          secopsCalls.push(pathname);
          if (!["secops", "security_ops", "security_operations"].includes(role)) {
            return route.fulfill({
              status: 403,
              contentType: "application/json",
              body: JSON.stringify({ detail: "Security & Operations Dashboard access required" }),
            });
          }
          if (pathname.endsWith("/health-overview") || pathname.endsWith("/system-health")) {
            return route.fulfill({
              status: 200,
              contentType: "application/json",
              body: JSON.stringify({
                overall_status: "Healthy",
                frontend_availability: "Healthy",
                api_availability: "99.98%",
                api_response_time_ms: 14.5,
                api_error_rate_pct: 0.02,
                database: { status: "Healthy", latency_ms: 3.1, connected: true },
                video_signaling: { status: "Healthy", protocol: "Socket.IO / WebRTC", latency_ms: 12.0 },
                background_tasks: { status: "Healthy", email_queue_status: "Idle" },
                active_consultations: 0,
                active_incidents: 0,
                active_alerts: 0,
              }),
            });
          }
          return route.fulfill({
            status: 200,
            contentType: "application/json",
            body: JSON.stringify({ items: [], events: [], backups: [], recovery_requests: [], providers: [], total: 0 }),
          });
        }
        if (pathname.includes("/patient/")) {
          patientCalls.push(pathname);
        }
        if (pathname.includes("/support-dashboard/access")) {
          return route.fulfill({
            status: 200,
            contentType: "application/json",
            body: JSON.stringify({
              role,
              modules: ["overview", "tickets", "escalations", "accounts", "bookings", "video"],
              capabilities: { can_assign: role === "support_supervisor", can_approve_refunds: false },
            }),
          });
        }
        return route.fulfill({
          status: 200,
          contentType: "application/json",
          body: JSON.stringify({ items: [], total: 0, unread_count: 0 }),
        });
      });
    },
  };
}

test.describe("SecOps RBAC, Direct URL Authorization & Role Isolation", () => {
  for (const role of ["support", "support_supervisor"]) {
    test(`${role} direct navigation to /secops and /clinic/secops redirects to /support without secops API calls`, async ({ page }) => {
      const tracker = mockRoleSession(page, role);
      await tracker.attach();

      await page.goto("/secops");
      await expect(page).toHaveURL(/\/support$/);

      await page.goto("/clinic/secops");
      await expect(page).toHaveURL(/\/support$/);

      expect(tracker.secopsCalls).toEqual([]);
    });
  }

  for (const role of ["clinic_admin", "platform_admin"]) {
    test(`${role} cannot access /secops or /clinic/secops and sidebar hides Security & Operations`, async ({ page }) => {
      const tracker = mockRoleSession(page, role);
      await tracker.attach();

      await page.goto("/secops");
      await expect(page).toHaveURL(/\/clinic\/overview$/);

      await page.goto("/clinic/secops");
      await expect(page).toHaveURL(/\/clinic\/overview$/);

      await expect(page.getByRole("button", { name: /Security & Operations/i })).toHaveCount(0);
      expect(tracker.secopsCalls).toEqual([]);
    });
  }

  for (const role of ["secops", "security_ops", "security_operations"]) {
    test(`${role} loads /secops and blocks direct URLs to /clinic/overview, /support, and /dashboard`, async ({ page }) => {
      const tracker = mockRoleSession(page, role);
      await tracker.attach();

      await page.goto("/secops");
      await expect(page).toHaveURL(/\/secops$/);
      await expect(page.getByText(/SecOps Workspace/i).first()).toBeVisible();

      await page.goto("/clinic/overview");
      await expect(page).toHaveURL(/\/secops$/);

      await page.goto("/support");
      await expect(page).toHaveURL(/\/secops$/);

      await page.goto("/dashboard");
      await expect(page).toHaveURL(/\/secops$/);

      expect(tracker.patientCalls).toEqual([]);
    });
  }

  test("platform_support lands on fail-closed /restricted without patient fallback or /login loop", async ({ page }) => {
    const tracker = mockRoleSession(page, "platform_support");
    await tracker.attach();

    await page.goto("/secops");
    await expect(page).toHaveURL(/\/restricted$/);
    await expect(page.getByRole("heading", { name: /Workspace Unavailable/i })).toBeVisible();

    await page.goto("/dashboard");
    await expect(page).toHaveURL(/\/restricted$/);
    expect(tracker.secopsCalls).toEqual([]);
    expect(tracker.patientCalls).toEqual([]);
  });

  test("live backend enforces 403 for support & admin roles on SecOps API while preserving support diagnostics and SecOps aliases", async ({ request, page }) => {
    const healthCheck = await request.get(`${API_ORIGIN}/health`).catch(() => null);
    if (!healthCheck) {
      test.skip(true, "Backend API not running for live HTTP check");
    }
    const secopsAnon = await request.get(`${API_ORIGIN}/api/v1/secops-dashboard/health-overview`);
    expect(secopsAnon.status()).toBe(401);

    const loginSupport = await request.post(`${API_ORIGIN}/api/v1/auth/login`, {
      data: { email: "support@teleconsult.local", password: "SupportPassword123!" },
    });
    if (loginSupport.status() !== 200) {
      test.skip(true, "Seeded E2E role accounts not present in active test database");
    }
    const supportToken = (await loginSupport.json()).token;
    expect((await request.get(`${API_ORIGIN}/api/v1/secops-dashboard/health-overview`, {
      headers: { Authorization: `Bearer ${supportToken}` },
    })).status()).toBe(403);
    expect((await request.get(`${API_ORIGIN}/api/v1/secops/api/v1/secops-dashboard/health-overview`, {
      headers: { Authorization: `Bearer ${supportToken}` },
    })).status()).toBe(403);
    expect((await request.get(`${API_ORIGIN}/api/v1/support-dashboard/service-health`, {
      headers: { Authorization: `Bearer ${supportToken}` },
    })).status()).toBe(200);

    for (const [email, password, expectedSecopsStatus] of [
      ["support-supervisor@teleconsult.local", "SupportSup123!", 403],
      ["clinic-admin@teleconsult.local", "AdminPassword123!", 403],
      ["platform-admin@teleconsult.local", "PlatformPassword123!", 403],
      ["secops@teleconsult.local", "SecOps123!", 200],
      ["security-ops-alias@teleconsult.local", "RoleTest123!", 200],
      ["secops-alias@teleconsult.local", "SecOpsAlias123!", 200],
    ]) {
      const loginRes = await request.post(`${API_ORIGIN}/api/v1/auth/login`, {
        data: { email, password },
      });
      expect(loginRes.status(), `Login failed for ${email}`).toBe(200);
      const { token } = await loginRes.json();
      const res = await request.get(`${API_ORIGIN}/api/v1/secops-dashboard/health-overview`, {
        headers: { Authorization: `Bearer ${token}` },
      });
      expect(res.status(), `Unexpected status for ${email}`).toBe(expectedSecopsStatus);
    }

    // Live browser check: support user logging in and attempting /secops & /clinic/secops redirects to /support
    await page.goto("/login");
    await page.locator('input[name="email"]').fill("support@teleconsult.local");
    await page.locator('input[name="password"]').fill("SupportPassword123!");
    await page.getByRole("button", { name: /sign in securely/i }).click();
    await expect(page).toHaveURL(/\/support$/);
    await page.goto("/secops");
    await expect(page).toHaveURL(/\/support$/);
    await page.goto("/clinic/secops");
    await expect(page).toHaveURL(/\/support$/);
  });
});
