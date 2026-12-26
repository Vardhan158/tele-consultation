import { test, expect } from "@playwright/test";
import fs from "node:fs";
import path from "node:path";

const SCREENSHOT_DIR = path.resolve("output/playwright/doctor-availability");
fs.mkdirSync(SCREENSHOT_DIR, { recursive: true });

const FIXED_NOW = new Date("2026-12-26T03:30:00Z"); // 2026-12-26 09:00 IST

const MOCK_DOCTOR = {
  authenticated: true,
  user_id: "doc-ananya-1",
  tenant_id: "default",
  role: "doctor",
  full_name: "Dr.Ananya hegde",
  email: "ananya.hegde@kaizen.local",
  approval_status: "approved",
  avatar_url: null,
  specialty: "General Medicine",
};

function buildInitialSlots() {
  const slots = [];
  // 12 available future slots spanning 2 days (so pagination has 2 pages of 10 + 2)
  for (let i = 0; i < 12; i += 1) {
    const dayOffset = i < 6 ? 0 : 1;
    const hourUtc = 4 + (i % 6); // 09:30 IST onward
    const s = new Date(
      Date.UTC(2026, 11, 26 + dayOffset, hourUtc, 30, 0),
    ).toISOString();
    const e = new Date(
      Date.UTC(2026, 11, 26 + dayOffset, hourUtc + 1, 0, 0),
    ).toISOString();
    slots.push({
      id: `av-${i + 1}`,
      doctor_id: "doc-ananya-1",
      starts_at: s,
      ends_at: e,
      duration_minutes: 30,
      status: "available",
      booked: false,
      timezone: "Asia/Kolkata",
    });
  }
  // 2 booked future slots
  slots.push(
    {
      id: "bk-1",
      doctor_id: "doc-ananya-1",
      starts_at: "2026-12-28T04:30:00+00:00",
      ends_at: "2026-12-28T05:00:00+00:00",
      duration_minutes: 30,
      status: "booked",
      booked: true,
      timezone: "Asia/Kolkata",
    },
    {
      id: "bk-2",
      doctor_id: "doc-ananya-1",
      starts_at: "2026-12-28T05:00:00+00:00",
      ends_at: "2026-12-28T05:30:00+00:00",
      duration_minutes: 30,
      status: "booked",
      booked: true,
      timezone: "Asia/Kolkata",
    },
  );
  // 2 expired historical slots
  slots.push(
    {
      id: "ex-1",
      doctor_id: "doc-ananya-1",
      starts_at: "2026-12-24T04:30:00+00:00",
      ends_at: "2026-12-24T05:00:00+00:00",
      duration_minutes: 30,
      status: "expired",
      booked: false,
      timezone: "Asia/Kolkata",
    },
    {
      id: "ex-2",
      doctor_id: "doc-ananya-1",
      starts_at: "2026-12-25T06:00:00+00:00",
      ends_at: "2026-12-25T06:30:00+00:00",
      duration_minutes: 30,
      status: "expired",
      booked: false,
      timezone: "Asia/Kolkata",
    },
  );
  return slots;
}

async function setupAvailabilityMocks(page, options = {}) {
  const slots = options.slots ? [...options.slots] : buildInitialSlots();
  let shouldFailGet = Boolean(options.failGet);
  let createCalls = 0;

  await page.clock.setFixedTime(FIXED_NOW);

  await page.route("http://localhost:8000/**", async (route) => {
    const req = route.request();
    const url = new URL(req.url());
    const pathname = url.pathname;
    const method = req.method();

    if (pathname === "/auth/me") {
      return route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify(MOCK_DOCTOR),
      });
    }

    if (pathname === "/doctor/availability" && method === "GET") {
      if (shouldFailGet) {
        shouldFailGet = false;
        return route.fulfill({
          status: 500,
          contentType: "application/json",
          body: JSON.stringify({ detail: "Temporary availability outage" }),
        });
      }
      const status = url.searchParams.get("status") || "all";
      const pageNum = Math.max(1, Number(url.searchParams.get("page") || 1));
      const pageSize = Math.max(
        1,
        Number(url.searchParams.get("page_size") || 10),
      );
      const includeMeta = url.searchParams.get("include_meta") === "true";

      const counts = {
        all: slots.length,
        available: slots.filter((s) => s.status === "available").length,
        booked: slots.filter((s) => s.status === "booked").length,
        expired: slots.filter((s) => s.status === "expired").length,
        blocked: 0,
      };
      let filtered = slots.filter((s) =>
        status === "all" ? true : s.status === status,
      );
      if (status === "expired") {
        filtered.sort((a, b) => new Date(b.starts_at) - new Date(a.starts_at));
      } else {
        filtered.sort((a, b) => new Date(a.starts_at) - new Date(b.starts_at));
      }

      if (!includeMeta) {
        return route.fulfill({
          status: 200,
          contentType: "application/json",
          body: JSON.stringify(filtered),
        });
      }

      const totalPages = Math.max(1, Math.ceil(filtered.length / pageSize));
      const safePage = Math.min(pageNum, totalPages);
      const start = (safePage - 1) * pageSize;

      return route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          items: filtered.slice(start, start + pageSize),
          total: filtered.length,
          page: safePage,
          page_size: pageSize,
          total_pages: totalPages,
          counts,
          timezone: "Asia/Kolkata",
          allowed_durations: [15, 30, 45, 60],
          default_duration_minutes: 30,
        }),
      });
    }

    if (pathname === "/doctor/availability" && method === "POST") {
      createCalls += 1;
      const body = JSON.parse(req.postData() || "{}");
      const sUtc = new Date(body.starts_at).getTime();
      const eUtc = new Date(body.ends_at).getTime();
      const overlap = slots.some((item) => {
        if (!["available", "booked", "reserved"].includes(item.status)) {
          return false;
        }
        const exS = new Date(item.starts_at).getTime();
        const exE = new Date(item.ends_at).getTime();
        return exS < eUtc && exE > sUtc;
      });
      if (overlap) {
        return route.fulfill({
          status: 409,
          contentType: "application/json",
          body: JSON.stringify({
            detail: "Availability overlaps an existing slot",
          }),
        });
      }
      const created = {
        id: `new-${createCalls}`,
        doctor_id: "doc-ananya-1",
        starts_at: new Date(sUtc).toISOString(),
        ends_at: new Date(eUtc).toISOString(),
        duration_minutes: Math.round((eUtc - sUtc) / 60000),
        status: "available",
        booked: false,
        timezone: "Asia/Kolkata",
      };
      slots.push(created);
      return route.fulfill({
        status: 201,
        contentType: "application/json",
        body: JSON.stringify(created),
      });
    }

    if (pathname.startsWith("/doctor/availability/") && method === "DELETE") {
      const slotId = pathname.split("/").pop();
      const idx = slots.findIndex((s) => s.id === slotId);
      if (idx === -1) {
        return route.fulfill({
          status: 404,
          contentType: "application/json",
          body: JSON.stringify({ detail: "Slot not found" }),
        });
      }
      if (slots[idx].status !== "available") {
        return route.fulfill({
          status: 409,
          contentType: "application/json",
          body: JSON.stringify({ detail: "Cannot delete non-available slot" }),
        });
      }
      slots.splice(idx, 1);
      return route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({ status: "deleted", slot_id: slotId }),
      });
    }

    if (
      pathname === "/doctor/availability/recurring/preview" &&
      method === "POST"
    ) {
      const body = JSON.parse(req.postData() || "{}");
      return route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          dry_run: true,
          timezone: "Asia/Kolkata",
          start_date: body.start_date,
          end_date: body.end_date,
          slot_duration_minutes: body.slot_duration_minutes,
          total_candidates: 4,
          slots_to_create_count: 3,
          conflicting_count: 1,
          skipped_past_count: 0,
          slots_to_create: [
            {
              starts_at: "2026-12-29T03:30:00+00:00",
              ends_at: "2026-12-29T04:00:00+00:00",
              duration_minutes: 30,
            },
            {
              starts_at: "2026-12-29T04:00:00+00:00",
              ends_at: "2026-12-29T04:30:00+00:00",
              duration_minutes: 30,
            },
            {
              starts_at: "2026-12-29T04:30:00+00:00",
              ends_at: "2026-12-29T05:00:00+00:00",
              duration_minutes: 30,
            },
          ],
          conflicting_slots: [
            {
              starts_at: "2026-12-28T04:30:00+00:00",
              ends_at: "2026-12-28T05:00:00+00:00",
              reason: "overlaps_booked_appointment",
            },
          ],
          message:
            "Preview ready: 3 slot(s) will be created, 1 conflicting slot(s) will be skipped.",
        }),
      });
    }

    if (pathname === "/doctor/availability/recurring" && method === "POST") {
      const body = JSON.parse(req.postData() || "{}");
      slots.push(
        {
          id: "rec-1",
          doctor_id: "doc-ananya-1",
          starts_at: "2026-12-29T03:30:00+00:00",
          ends_at: "2026-12-29T04:00:00+00:00",
          duration_minutes: 30,
          status: "available",
          booked: false,
          timezone: "Asia/Kolkata",
        },
        {
          id: "rec-2",
          doctor_id: "doc-ananya-1",
          starts_at: "2026-12-29T04:00:00+00:00",
          ends_at: "2026-12-29T04:30:00+00:00",
          duration_minutes: 30,
          status: "available",
          booked: false,
          timezone: "Asia/Kolkata",
        },
        {
          id: "rec-3",
          doctor_id: "doc-ananya-1",
          starts_at: "2026-12-29T04:30:00+00:00",
          ends_at: "2026-12-29T05:00:00+00:00",
          duration_minutes: 30,
          status: "available",
          booked: false,
          timezone: "Asia/Kolkata",
        },
      );
      return route.fulfill({
        status: 201,
        contentType: "application/json",
        body: JSON.stringify({
          slots_created: 3,
          conflicting_count: 1,
          skipped_count: 1,
          skipped_past_count: 0,
          timezone: "Asia/Kolkata",
          start_date: body.start_date,
          end_date: body.end_date,
          message:
            "Successfully generated 3 recurring consultation slots (1 conflicting slot skipped).",
        }),
      });
    }

    return route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify([]),
    });
  });

  return { slots, getCreateCalls: () => createCalls };
}

test.describe("Doctor Availability — UI Optimization & Functional Suite", () => {
  test("default filter, dynamic counts, date grouping, pagination, and shared name formatting", async ({
    page,
  }) => {
    await setupAvailabilityMocks(page);
    await page.setViewportSize({ width: 1440, height: 900 });
    await page.goto("/doctor/availability");

    await expect(
      page.getByRole("heading", { name: "Consultation Availability" }),
    ).toBeVisible();

    // Shared doctor name & initials formatting in Header
    await expect(page.getByText("Dr. Ananya Hegde")).toBeVisible();
    await expect(page.getByText("AH", { exact: true }).first()).toBeVisible();

    // Dynamic counts across complete dataset
    await expect(page.getByTestId("stat-all")).toHaveText("16");
    await expect(page.getByTestId("stat-available")).toHaveText("12");
    await expect(page.getByTestId("stat-booked")).toHaveText("2");
    await expect(page.getByTestId("stat-expired")).toHaveText("2");

    // Default filter is Available, showing 10 of 12 on Page 1
    await expect(page.getByText("Showing 1–10 of 12 available")).toBeVisible();
    await expect(page.getByTestId("availability-slot-card")).toHaveCount(10);

    // Navigate to Page 2
    await page.getByRole("button", { name: "Next" }).click();
    await expect(page.getByText("Showing 11–12 of 12 available")).toBeVisible();
    await expect(page.getByTestId("availability-slot-card")).toHaveCount(2);

    // Switch to Booked filter -> delete button hidden
    await page.getByRole("button", { name: /^Booked\s+2$/ }).click();
    await expect(page.getByTestId("availability-slot-card")).toHaveCount(2);
    await expect(page.getByRole("button", { name: "Delete slot" })).toHaveCount(
      0,
    );

    // Switch to Expired filter -> sorted newest first, delete button hidden
    await page.getByRole("button", { name: /^Expired\s+2$/ }).click();
    await expect(page.getByTestId("availability-slot-card")).toHaveCount(2);
    await expect(page.getByRole("button", { name: "Delete slot" })).toHaveCount(
      0,
    );
    const firstDateHeading = page.locator("h4").first();
    await expect(firstDateHeading).toContainText("Dec 25, 2026");

    // Switch back to Available and capture AFTER desktop screenshot
    await page.getByRole("button", { name: /^Available\s+12$/ }).click();
    await expect(page.getByText("Showing 1–10 of 12 available")).toBeVisible();
    await page.screenshot({
      path: path.join(SCREENSHOT_DIR, "after-desktop-1440.png"),
      fullPage: true,
    });
  });

  test("single slot validation, duration display, overlap rejection, and creation", async ({
    page,
  }) => {
    const mocks = await setupAvailabilityMocks(page);
    await page.goto("/doctor/availability");
    await expect(page.getByTestId("stat-all")).toHaveText("16");

    const addBtn = page.getByRole("button", { name: "Add Slot" });
    await expect(addBtn).toBeDisabled();

    // Disallowed duration (22 min)
    await page.locator("#single-starts-at").fill("2026-12-30T10:00");
    await page.locator("#single-ends-at").fill("2026-12-30T10:22");
    await expect(page.getByTestId("single-duration-badge")).toHaveText(
      "22 min",
    );
    await expect(page.getByRole("alert")).toContainText(
      "Duration must be one of 15, 30, 45, 60 minutes",
    );
    await expect(addBtn).toBeDisabled();

    // End before start
    await page.locator("#single-ends-at").fill("2026-12-30T09:30");
    await expect(page.getByRole("alert")).toContainText(
      "Slot end time must be after slot start time.",
    );
    await expect(addBtn).toBeDisabled();

    // Past start time
    await page.locator("#single-starts-at").fill("2026-12-25T10:00");
    await page.locator("#single-ends-at").fill("2026-12-25T10:30");
    await expect(page.getByRole("alert")).toContainText(
      "Slot start time cannot be in the past.",
    );
    await expect(addBtn).toBeDisabled();

    // Overlapping existing slot (Dec 26 10:00-10:30 IST = 04:30-05:00 UTC)
    await page.locator("#single-starts-at").fill("2026-12-26T10:00");
    await page.locator("#single-ends-at").fill("2026-12-26T10:30");
    await expect(addBtn).toBeEnabled();
    await addBtn.click();
    await expect(page.getByRole("alert")).toContainText(
      "Availability overlaps an existing slot",
    );

    // Valid future slot creation
    await page.locator("#single-starts-at").fill("2026-12-30T10:00");
    await page.locator("#single-ends-at").fill("2026-12-30T10:30");
    await expect(page.getByTestId("single-duration-badge")).toHaveText(
      "30 min",
    );
    await addBtn.click();
    await expect(page.getByRole("status")).toContainText(
      "Availability slot added (30 min, IST).",
    );
    await expect(page.getByTestId("stat-all")).toHaveText("17");
    expect(mocks.getCreateCalls()).toBe(2);
  });

  test("recurring shift preview, conflict reporting, and confirm creation", async ({
    page,
  }) => {
    await setupAvailabilityMocks(page);
    await page.setViewportSize({ width: 1440, height: 900 });
    await page.goto("/doctor/availability");

    await page
      .getByRole("button", { name: /Recurring Shift Template/i })
      .click();
    await expect(page.locator("#rec-start-date")).toBeVisible();
    await expect(page.locator("#rec-end-date")).toBeVisible();

    await page.getByRole("button", { name: /Preview Generated Slots/i }).click();
    const previewPanel = page.getByTestId("recurring-preview-panel");
    await expect(previewPanel).toBeVisible();
    await expect(previewPanel).toContainText("3 to create");
    await expect(previewPanel).toContainText("1 conflicting (skipped)");
    await expect(previewPanel).toContainText("Booked appointment");

    await page.screenshot({
      path: path.join(SCREENSHOT_DIR, "after-recurring-1440.png"),
      fullPage: true,
    });

    await page
      .getByRole("button", { name: /Confirm & Create 3 Slots/i })
      .click();
    await expect(page.getByTestId("recurring-result-summary")).toContainText(
      "Created: 3",
    );
    await expect(page.getByTestId("recurring-result-summary")).toContainText(
      "Conflicting / Skipped: 1",
    );
    await expect(page.getByTestId("stat-available")).toHaveText("15");
  });

  test("delete available slot and handle API error retry", async ({ page }) => {
    await setupAvailabilityMocks(page, { failGet: true });
    await page.goto("/doctor/availability");

    await expect(
      page.getByText("Unable to load availability slots"),
    ).toBeVisible();
    await page.getByRole("button", { name: "Retry" }).click();
    await expect(page.getByTestId("stat-available")).toHaveText("12");

    await page.getByRole("button", { name: "Delete slot" }).first().click();
    await expect(page.getByRole("status")).toContainText(
      "Availability slot removed.",
    );
    await expect(page.getByTestId("stat-available")).toHaveText("11");
  });

  test("responsive layout across 1920, 1440, 1280, 1024, 768, 390 without overflow", async ({
    page,
  }) => {
    await setupAvailabilityMocks(page);
    await page.goto("/doctor/availability");
    await expect(page.getByTestId("stat-all")).toHaveText("16");

    const widths = [1920, 1440, 1280, 1024, 768, 390];
    for (const width of widths) {
      await page.setViewportSize({ width, height: 900 });
      const overflow = await page.evaluate(
        () =>
          document.documentElement.scrollWidth >
          document.documentElement.clientWidth + 1,
      );
      expect(overflow, `Horizontal overflow at ${width}px`).toBe(false);
    }

    await page.screenshot({
      path: path.join(SCREENSHOT_DIR, "after-mobile-390.png"),
      fullPage: true,
    });
  });
});
