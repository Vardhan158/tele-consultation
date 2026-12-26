import { test, expect } from "@playwright/test";

test.describe("Auth session sync and role-gated Header polling", () => {
  test("secops user never calls patient profile or patient notifications", async ({
    page,
  }) => {
    const patientCalls = [];
    await page.route("http://localhost:8000/**", async (route) => {
      const { pathname } = new URL(route.request().url());
      if (pathname === "/auth/me") {
        return route.fulfill({
          status: 200,
          contentType: "application/json",
          body: JSON.stringify({
            authenticated: true,
            user_id: "secops-1",
            tenant_id: "1",
            role: "secops",
            full_name: "SecOps Analyst",
          }),
        });
      }
      if (pathname.startsWith("/patient/")) {
        patientCalls.push(pathname);
        return route.fulfill({
          status: 403,
          contentType: "application/json",
          body: JSON.stringify({ detail: "Forbidden" }),
        });
      }
      return route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({ items: [], total: 0 }),
      });
    });

    await page.goto("/secops");
    await page.waitForTimeout(500);
    expect(patientCalls).toEqual([]);
  });

  test("admin role routes to clinic admin and never calls patient endpoints", async ({
    page,
  }) => {
    const patientCalls = [];
    await page.route("http://localhost:8000/**", async (route) => {
      const { pathname } = new URL(route.request().url());
      if (pathname === "/auth/me") {
        return route.fulfill({
          status: 200,
          contentType: "application/json",
          body: JSON.stringify({
            authenticated: true,
            user_id: "admin-1",
            tenant_id: "1",
            role: "admin",
            full_name: "Clinic Admin",
          }),
        });
      }
      if (pathname.startsWith("/patient/")) {
        patientCalls.push(pathname);
        return route.fulfill({
          status: 403,
          contentType: "application/json",
          body: JSON.stringify({ detail: "Forbidden" }),
        });
      }
      if (pathname === "/clinic/notifications/unread-count") {
        return route.fulfill({
          status: 200,
          contentType: "application/json",
          body: JSON.stringify({ unread_count: 0 }),
        });
      }
      return route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({ items: [], total: 0 }),
      });
    });

    await page.goto("/dashboard");
    await page.waitForTimeout(500);
    expect(patientCalls).toEqual([]);
  });

  test("401 on authenticated API triggers session re-check and redirects to /login", async ({
    page,
  }) => {
    let sessionExpired = false;
    await page.route("http://localhost:8000/**", async (route) => {
      const { pathname } = new URL(route.request().url());
      if (pathname === "/auth/me") {
        if (!sessionExpired) {
          return route.fulfill({
            status: 200,
            contentType: "application/json",
            body: JSON.stringify({
              authenticated: true,
              user_id: "pat-1",
              tenant_id: "1",
              role: "patient",
              full_name: "Ananya Rao",
            }),
          });
        }
        return route.fulfill({
          status: 401,
          contentType: "application/json",
          body: JSON.stringify({ detail: "Session expired or invalid" }),
        });
      }
      if (pathname === "/patient/profile") {
        return route.fulfill({
          status: 200,
          contentType: "application/json",
          body: JSON.stringify({ full_name: "Ananya Rao" }),
        });
      }
      if (pathname === "/patient/notifications") {
        sessionExpired = true;
        return route.fulfill({
          status: 401,
          contentType: "application/json",
          body: JSON.stringify({ detail: "Session expired or invalid" }),
        });
      }
      return route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify([]),
      });
    });

    await page.goto("/dashboard");
    await expect(page).toHaveURL(/\/login$/);
  });

  test("403 on /patient/appointments re-syncs role when session switched to doctor", async ({
    page,
  }) => {
    let switchedToDoctor = false;
    await page.route("http://localhost:8000/**", async (route) => {
      const { pathname } = new URL(route.request().url());
      if (pathname === "/auth/me") {
        if (!switchedToDoctor) {
          return route.fulfill({
            status: 200,
            contentType: "application/json",
            body: JSON.stringify({
              authenticated: true,
              user_id: "pat-1",
              tenant_id: "1",
              role: "patient",
              full_name: "Ananya Rao",
            }),
          });
        }
        return route.fulfill({
          status: 200,
          contentType: "application/json",
          body: JSON.stringify({
            authenticated: true,
            user_id: "doc-1",
            tenant_id: "1",
            role: "doctor",
            approval_status: "approved",
            full_name: "Dr. Ananya Hegde",
          }),
        });
      }
      if (pathname === "/patient/profile") {
        return route.fulfill({
          status: 200,
          contentType: "application/json",
          body: JSON.stringify({ full_name: "Ananya Rao" }),
        });
      }
      if (pathname === "/patient/appointments") {
        switchedToDoctor = true;
        return route.fulfill({
          status: 403,
          contentType: "application/json",
          body: JSON.stringify({ detail: "Forbidden" }),
        });
      }
      if (pathname === "/doctor/dashboard") {
        return route.fulfill({
          status: 200,
          contentType: "application/json",
          body: JSON.stringify({
            today: 0,
            upcoming: 0,
            completed: 0,
            pending_notes: 0,
            expired_checked_in_count: 0,
            timezone: "Asia/Kolkata",
            doctor_name: "Dr. Ananya Hegde",
            approval_status: "approved",
            urgent_care_duty: false,
            urgent_care_eligible: true,
          }),
        });
      }
      return route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify([]),
      });
    });

    await page.goto("/appointments");
    await expect(page).toHaveURL(/\/doctor\/dashboard$/);
  });
});
