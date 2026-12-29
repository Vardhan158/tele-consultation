import { test, expect } from "@playwright/test";

const MOCK_USER = {
  authenticated: true,
  user_id: "pat-test-1",
  tenant_id: "1",
  role: "patient",
  full_name: "Ananya Rao",
  email: "ananya@example.com",
  avatar_url: null,
};

async function mockPatientAuth(page) {
  await page.route("**/auth/me", async (route) => {
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify(MOCK_USER),
    });
  });
}

async function mockDashboardApis(page, overrides = {}) {
  const handlers = {
    "/patient/profile": { status: 200, body: MOCK_USER },
    "/patient/appointments": { status: 200, body: [] },
    "/patient/documents": { status: 200, body: [] },
    "/patient/clinical-outputs/summaries": { status: 200, body: [] },
    "/patient/clinical-outputs/prescriptions": { status: 200, body: [] },
    "/patient/notifications": { status: 200, body: [] },
    "/patient/follow-up": { status: 200, body: [] },
    "/patient/payments": { status: 200, body: [] },
    ...overrides,
  };

  await page.route("http://localhost:8000/**", async (route) => {
    const url = new URL(route.request().url());
    const path = url.pathname;
    if (path === "/auth/me") {
      return route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify(MOCK_USER),
      });
    }
    if (Object.prototype.hasOwnProperty.call(handlers, path)) {
      const cfg = handlers[path];
      return route.fulfill({
        status: cfg.status ?? 200,
        contentType: "application/json",
        body: JSON.stringify(cfg.body ?? {}),
      });
    }
    return route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify([]),
    });
  });
}

test.describe("Patient Dashboard fixes & responsiveness", () => {
  test("empty state: Follow-Up card hugs content and Recent Activity shows empty state with action", async ({
    page,
  }) => {
    await page.setViewportSize({ width: 1280, height: 800 });
    await mockPatientAuth(page);
    await mockDashboardApis(page);

    await page.goto("/dashboard");
    await expect(
      page.getByRole("heading", { name: /Good (morning|afternoon|evening), Ananya/ }),
    ).toBeVisible();

    const followUpCard = page
      .locator(".care-card")
      .filter({ hasText: "Personalized Follow-Up Routine" });
    const quickActionsCard = page
      .locator(".care-card")
      .filter({ hasText: "Quick Actions" });

    await expect(followUpCard).toBeVisible();
    await expect(quickActionsCard).toBeVisible();

    const followUpBox = await followUpCard.boundingBox();
    const quickActionsBox = await quickActionsCard.boundingBox();
    expect(followUpBox).not.toBeNull();
    expect(quickActionsBox).not.toBeNull();
    // Follow-up card must NOT stretch to match taller Quick Actions card
    expect(followUpBox.height).toBeLessThan(quickActionsBox.height - 80);

    // Recent Activity & Documents empty state with icon, message & action
    const recentCard = page
      .locator(".care-card")
      .filter({ hasText: "Recent Activity & Documents" });
    await expect(recentCard.getByText("No Recent Activity or Documents")).toBeVisible();
    await expect(
      recentCard.getByText(/Uploaded lab reports, diagnostic scans/i),
    ).toBeVisible();
    await recentCard.getByRole("button", { name: /Upload Health Report/i }).click();
    await expect(page).toHaveURL(/\/medical-records$/);
  });

  test("populated state: counts, readable notification labels, dates+timestamps, no stretching, and Quick Actions navigation", async ({
    page,
  }) => {
    await page.setViewportSize({ width: 1280, height: 800 });
    const futureStart = new Date(Date.now() + 2 * 60 * 60 * 1000).toISOString();
    const futureEnd = new Date(Date.now() + 2.5 * 60 * 60 * 1000).toISOString();

    await mockPatientAuth(page);
    await mockDashboardApis(page, {
      "/patient/appointments": {
        status: 200,
        body: [
          {
            id: "apt-1",
            status: "confirmed",
            payment_status: "captured",
            starts_at: futureStart,
            ends_at: futureEnd,
            duration_minutes: 30,
            reason: "Cardiology Review",
            doctor: {
              full_name: "Priya Menon",
              specialty: "Cardiology",
              clinic_name: "Kaizen Heart Clinic",
              timezone: "Asia/Kolkata",
            },
          },
          {
            id: "apt-2",
            status: "completed",
            payment_status: "captured",
            starts_at: "2026-12-01T09:00:00Z",
            ends_at: "2026-12-01T09:30:00Z",
            duration_minutes: 30,
            doctor: { full_name: "Priya Menon", specialty: "Cardiology" },
          },
        ],
      },
      "/patient/documents": {
        status: 200,
        body: [
          {
            id: "11111111-1111-1111-1111-111111111111",
            category: "Lab Report",
            file_name: "CBC_Report_Dec2026.pdf",
            content_type: "application/pdf",
            size_bytes: 45000,
            status: "available",
            uploaded_by: "Ananya Rao",
            uploaded_by_role: "patient",
            created_at: "2026-12-20T06:30:00Z",
            released_at: "2026-12-20T06:30:00Z",
          },
        ],
      },
      "/patient/clinical-outputs/summaries": {
        status: 200,
        body: [
          {
            id: "sum-1",
            appointment_id: "apt-2",
            title: "Hypertension Consultation Summary",
            doctor: { full_name: "Priya Menon" },
            status: "released",
            created_at: "2026-12-01T09:45:00Z",
            released_at: "2026-12-01T09:45:00Z",
          },
        ],
      },
      "/patient/clinical-outputs/prescriptions": {
        status: 200,
        body: [
          {
            id: "rx-1",
            appointment_id: "apt-2",
            medication_name: "Amlodipine 5mg",
            status: "released",
            created_at: "2026-12-01T09:45:00Z",
            released_at: "2026-12-01T09:45:00Z",
          },
        ],
      },
      "/patient/notifications": {
        status: 200,
        body: [
          {
            id: "n-1",
            event_type: "SUPPORT_TICKET_CREATED",
            subject: "Ticket #1042 received",
            body: "Our care support team is reviewing your request.",
            created_at: "2026-12-24T08:15:00Z",
          },
          {
            id: "n-2",
            event_type: "PAYMENT_SUCCESS",
            subject: "Consultation fee verified",
            body: "Your payment of ₹500 was successfully processed.",
            created_at: "2026-12-23T14:20:00Z",
          },
          {
            id: "n-3",
            event_type: "CLAIM_VERIFICATION_COMPLETED",
            subject: "Claim verification finished",
            body: "Your reimbursement claim has been verified.",
            created_at: "2026-12-22T10:05:00Z",
          },
        ],
      },
      "/patient/follow-up": {
        status: 200,
        body: [
          {
            id: "fu-1",
            appointment_id: "apt-2",
            advice: "Monitor blood pressure twice daily for 7 days.",
            status: "pending",
            created_at: "2026-12-01T10:00:00Z",
          },
        ],
      },
      "/patient/payments": {
        status: 200,
        body: [{ id: "pay-1", status: "pending", amount: 500 }],
      },
    });

    await page.goto("/dashboard");
    await expect(page.getByText("Cardiology Review with Dr. Priya Menon")).toBeVisible();

    // Readable notification event labels & date+time timestamps
    const alertsCard = page
      .locator(".care-card")
      .filter({ hasText: "Care Updates & Alerts" });
    await expect(alertsCard.getByText("Support Ticket Created")).toBeVisible();
    await expect(alertsCard.getByText("Payment Successful")).toBeVisible();
    await expect(alertsCard.getByText("Claim Verification Completed")).toBeVisible();
    await expect(alertsCard.getByText(/Dec 24, 2026 ·/)).toBeVisible();
    await expect(alertsCard.getByText(/Dec 23, 2026 ·/)).toBeVisible();
    await expect(alertsCard.getByText(/Dec 22, 2026 ·/)).toBeVisible();
    await expect(alertsCard.getByText("SUPPORT_TICKET_CREATED")).toHaveCount(0);

    // Adjacent bottom cards must not unnecessarily stretch to match each other
    const recentCard = page
      .locator(".care-card")
      .filter({ hasText: "Recent Activity & Documents" });
    const recentBox = await recentCard.boundingBox();
    const alertsBox = await alertsCard.boundingBox();
    expect(Math.abs(recentBox.height - alertsBox.height)).toBeGreaterThan(20);

    // Document preview modal shows uploaded_by and KB size
    await expect(recentCard.getByText(/44 KB/)).toBeVisible();
    await recentCard.getByRole("button", { name: "View", exact: true }).click();
    await expect(page.getByRole("main").getByText("Uploaded By:")).toBeVisible();
    await expect(page.getByRole("main").getByText("Ananya Rao")).toBeVisible();
    await page.getByRole("button", { name: "Close", exact: true }).click();

    // Summary Review navigates to /consultation-summaries
    await recentCard.getByRole("button", { name: "Review" }).click();
    await expect(page).toHaveURL(/\/consultation-summaries$/);

    // Quick Actions navigation verification
    await page.goto("/dashboard");
    await expect(page.getByText("Quick Actions")).toBeVisible();
    await page.getByRole("button", { name: /Find a Specialist/i }).click();
    await expect(page).toHaveURL(/\/find-doctors$/);

    await page.goto("/dashboard");
    await expect(page.getByText("Quick Actions")).toBeVisible();
    await page.getByRole("button", { name: /Prescriptions & Rx/i }).click();
    await expect(page).toHaveURL(/\/prescriptions$/);

    await page.goto("/dashboard");
    await expect(page.getByText("Quick Actions")).toBeVisible();
    await page.getByRole("button", { name: /View Invoices/i }).click();
    await expect(page).toHaveURL(/\/payments$/);

    // Responsive overflow check across desktop, tablet, mobile
    await page.goto("/dashboard");
    await expect(page.getByText("Quick Actions")).toBeVisible();
    for (const vp of [
      { width: 1280, height: 800 },
      { width: 768, height: 1024 },
      { width: 390, height: 844 },
    ]) {
      await page.setViewportSize(vp);
      const hasOverflow = await page.evaluate(
        () => document.documentElement.scrollWidth > document.documentElement.clientWidth + 1,
      );
      expect(hasOverflow, `Horizontal overflow at ${vp.width}x${vp.height}`).toBe(false);
    }
  });

  test("partial error state and full error state with retry recovery", async ({
    page,
  }) => {
    await page.setViewportSize({ width: 1280, height: 800 });
    await mockPatientAuth(page);
    await mockDashboardApis(page, {
      "/patient/documents": { status: 500, body: { detail: "boom" } },
      "/patient/clinical-outputs/summaries": { status: 500, body: { detail: "boom" } },
    });

    await page.goto("/dashboard");
    await expect(page.getByRole("alert")).toContainText("Medical Records");
    await expect(page.getByText("Unable to Load Records & Summaries")).toBeVisible();

    // Full error state
    await page.unroute("http://localhost:8000/**");
    let shouldFail = true;
    await page.route("http://localhost:8000/**", async (route) => {
      const path = new URL(route.request().url()).pathname;
      if (path === "/auth/me") {
        return route.fulfill({
          status: 200,
          contentType: "application/json",
          body: JSON.stringify(MOCK_USER),
        });
      }
      if (shouldFail) {
        return route.fulfill({
          status: 503,
          contentType: "application/json",
          body: JSON.stringify({ detail: "Unavailable" }),
        });
      }
      return route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify(path === "/patient/profile" ? MOCK_USER : []),
      });
    });

    await page.goto("/dashboard");
    await expect(page.getByText("Unable to load your dashboard")).toBeVisible();
    shouldFail = false;
    await page.getByRole("button", { name: "Retry" }).click();
    await expect(
      page.getByRole("heading", { name: /Good (morning|afternoon|evening), Ananya/ }),
    ).toBeVisible();
  });
});
