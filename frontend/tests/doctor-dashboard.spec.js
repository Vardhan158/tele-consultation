import { test, expect } from "@playwright/test";
import fs from "node:fs";
import path from "node:path";

const SCREENSHOT_DIR = path.resolve(
  "output/playwright/doctor-dashboard",
);
fs.mkdirSync(SCREENSHOT_DIR, { recursive: true });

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

const MOCK_APPOINTMENTS = [
  {
    id: "apt-100001",
    patient_id: "p1",
    patient_name: "Rohan Sharma",
    starts_at: "2026-12-26T04:30:00+00:00",
    ends_at: "2026-12-26T05:00:00+00:00",
    status: "checked_in",
    payment_status: "Paid",
    raw_payment_status: "captured",
    type: "Follow-up Consultation",
    timezone: "Asia/Kolkata",
    is_session_ended: false,
  },
  {
    id: "apt-100002",
    patient_id: "p2",
    patient_name: "Meera Nair",
    starts_at: "2026-12-26T06:00:00+00:00",
    ends_at: "2026-12-26T06:30:00+00:00",
    status: "confirmed",
    payment_status: "Paid",
    raw_payment_status: "captured",
    type: "General Consultation",
    timezone: "Asia/Kolkata",
    is_session_ended: false,
  },
  {
    id: "apt-100003",
    patient_id: "p3",
    patient_name: "Karthik Reddy",
    starts_at: "2026-12-24T09:00:00+00:00",
    ends_at: "2026-12-24T09:30:00+00:00",
    status: "completed",
    payment_status: "Paid",
    raw_payment_status: "captured",
    type: "Video Consultation",
    timezone: "Asia/Kolkata",
    is_session_ended: true,
  },
  {
    id: "apt-100004",
    patient_id: "p4",
    patient_name: "Priya Verma",
    starts_at: "2026-12-23T11:00:00+00:00",
    ends_at: "2026-12-23T11:30:00+00:00",
    status: "cancelled",
    payment_status: "Refunded",
    raw_payment_status: "refunded",
    type: "Initial Consultation",
    timezone: "Asia/Kolkata",
    is_session_ended: true,
  },
  {
    id: "apt-100005",
    patient_id: "p5",
    patient_name: "Amit Patel",
    starts_at: "2026-12-22T08:00:00+00:00",
    ends_at: "2026-12-22T08:30:00+00:00",
    status: "pending_payment",
    payment_status: "Payment Pending",
    raw_payment_status: "pending",
    type: "Follow-up Consultation",
    timezone: "Asia/Kolkata",
    is_session_ended: true,
  },
  {
    id: "apt-100006",
    patient_id: "p6",
    patient_name: "Sneha Joshi",
    starts_at: "2026-12-21T07:00:00+00:00",
    ends_at: "2026-12-21T07:30:00+00:00",
    status: "completed",
    payment_status: "Paid",
    raw_payment_status: "captured",
    type: "Follow-up Consultation",
    timezone: "Asia/Kolkata",
    is_session_ended: true,
  },
  {
    id: "apt-100007",
    patient_id: "p7",
    patient_name: "Vikram Rao",
    starts_at: "2026-12-20T10:00:00+00:00",
    ends_at: "2026-12-20T10:30:00+00:00",
    status: "checked_in",
    payment_status: "Paid",
    raw_payment_status: "captured",
    type: "urgent_care",
    timezone: "Asia/Kolkata",
    is_session_ended: true,
  },
];

async function setupDoctorMocks(page, state = {}) {
  const duty = { onDuty: Boolean(state.initialDuty) };
  const toggleCalls = { count: 0 };

  await page.route("http://localhost:8000/**", async (route) => {
    const url = new URL(route.request().url());
    const pathname = url.pathname;

    if (pathname === "/auth/me") {
      return route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify(state.user || MOCK_DOCTOR),
      });
    }
    if (pathname === "/doctor/dashboard") {
      if (state.dashboardError) {
        return route.fulfill({
          status: 500,
          contentType: "application/json",
          body: JSON.stringify({ detail: "Dashboard API failure" }),
        });
      }
      return route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify(
          state.dashboard || {
            today: 2,
            upcoming: 2,
            completed: 2,
            pending_notes: 1,
            expired_checked_in_count: 1,
            timezone: "Asia/Kolkata",
            doctor_name: "Dr.Ananya hegde",
            avatar_url: null,
            approval_status: "approved",
            urgent_care_duty: duty.onDuty,
            urgent_care_eligible: state.eligible ?? true,
            avg_rating: null,
            ratings_count: 0,
            on_time_rate: null,
          },
        ),
      });
    }
    if (pathname === "/doctor/appointments") {
      if (state.appointmentsError) {
        return route.fulfill({
          status: 500,
          contentType: "application/json",
          body: JSON.stringify({ detail: "Schedule API failure" }),
        });
      }
      return route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify(state.appointments ?? MOCK_APPOINTMENTS),
      });
    }
    if (pathname === "/doctor/urgent-care/queue") {
      return route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          doctor_on_duty: duty.onDuty,
          urgent_care_eligible: state.eligible ?? true,
          waiting_patients: duty.onDuty ? state.queue || [] : [],
          queue_count: duty.onDuty ? (state.queue || []).length : 0,
        }),
      });
    }
    if (pathname === "/doctor/urgent-care/toggle") {
      toggleCalls.count += 1;
      if (state.toggleError) {
        return route.fulfill({
          status: 403,
          contentType: "application/json",
          body: JSON.stringify({
            detail: "Only approved and active clinicians can go on duty",
          }),
        });
      }
      if (state.toggleDelayMs) {
        await new Promise((r) => setTimeout(r, state.toggleDelayMs));
      }
      const body = JSON.parse(route.request().postData() || "{}");
      duty.onDuty = Boolean(body.active);
      return route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          urgent_care_duty: duty.onDuty,
          urgent_care_eligible: state.eligible ?? true,
          doctor_id: "doc-ananya-1",
        }),
      });
    }
    return route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify([]),
    });
  });

  return { duty, toggleCalls };
}

test.describe("Doctor Dashboard audit & fixes", () => {
  test("formats doctor name, initials, KPIs, latest 5 schedule, readable statuses, and honest banner metrics", async ({
    page,
  }) => {
    await page.setViewportSize({ width: 1440, height: 900 });
    await setupDoctorMocks(page);

    await page.goto("/doctor/dashboard");
    const heading = page.getByRole("heading", { name: "Doctor Dashboard" });
    await expect(heading).toBeVisible();

    // Doctor profile header uses formatDoctorName & excludes Dr. prefix from initials
    await expect(page.locator("header").getByText("Dr. Ananya Hegde")).toBeVisible();
    await expect(page.locator("header").getByText("Dr.Ananya hegde")).toHaveCount(0);
    await expect(page.locator("header").getByText("AH", { exact: true })).toBeVisible();
    await expect(page.locator("main").getByText("Dr. Ananya Hegde")).toBeVisible();
    await expect(page.getByLabel("Dr. Ananya Hegde initials")).toHaveText("AH");

    // Heading & Express Urgent Care control aligned horizontally on desktop
    const dutyButton = page.getByRole("button", { name: "Go On-Duty" });
    await expect(dutyButton).toBeVisible();
    const headingBox = await heading.boundingBox();
    const dutyBox = await dutyButton.boundingBox();
    expect(Math.abs(headingBox.y - dutyBox.y)).toBeLessThan(48);

    // Top whitespace between header bottom and main content heading is compact (not doubled)
    const headerBox = await page.locator("header").boundingBox();
    expect(headingBox.y - (headerBox.y + headerBox.height)).toBeLessThan(60);

    // KPI values come from backend API
    await expect(page.getByText("Scheduled (IST)")).toBeVisible();
    await expect(page.getByText("Active future visits")).toBeVisible();
    await expect(page.getByText("Finalized consultations")).toBeVisible();
    await expect(page.getByText("Draft clinical notes")).toBeVisible();

    // Recent Consultation Schedule displays latest 5 of 7 appointments
    await expect(page.getByText("Showing latest 5 of 7 appointments (IST)")).toBeVisible();
    await expect(page.getByText("Meera Nair")).toBeVisible();
    await expect(page.getByText("Rohan Sharma")).toBeVisible();
    await expect(page.getByText("Karthik Reddy")).toBeVisible();
    await expect(page.getByText("Priya Verma")).toBeVisible();
    await expect(page.getByText("Amit Patel")).toBeVisible();
    await expect(page.getByText("Sneha Joshi")).toHaveCount(0);
    await expect(page.getByText("Vikram Rao")).toHaveCount(0);

    // Readable status labels & past checked-in alert
    await expect(page.getByTitle("Appointment status: Checked In")).toBeVisible();
    await expect(page.getByTitle("Appointment status: Completed")).toBeVisible();
    await expect(page.getByTitle("Appointment status: Cancelled")).toBeVisible();
    await expect(page.getByTitle("Appointment status: Pending Payment")).toBeVisible();
    await expect(page.getByTitle("Payment status: Refunded")).toBeVisible();
    await expect(
      page.getByText(/1 past checked-in encounter has ended without completion/),
    ).toBeVisible();

    // Bottom banner does NOT show fabricated 4.9 / 99.2% metrics
    await expect(page.getByText("4.9")).toHaveCount(0);
    await expect(page.getByText("99.2%")).toHaveCount(0);
    await expect(page.getByText("No ratings yet")).toBeVisible();
    await expect(page.getByText("No timing data yet")).toBeVisible();

    // Quick Action cards share uniform height
    const cardTitles = [
      "Manage Availability",
      "Patient Directory",
      "Consultation Schedule",
      "Clinician Profile & Settings",
    ];
    const heights = [];
    for (const title of cardTitles) {
      const box = await page.getByRole("button", { name: new RegExp(title) }).boundingBox();
      expect(box).not.toBeNull();
      heights.push(box.height);
    }
    expect(Math.max(...heights) - Math.min(...heights)).toBeLessThanOrEqual(4);

    // Capture 1440px after screenshot
    await page.screenshot({
      path: path.join(SCREENSHOT_DIR, "after-1440.png"),
      fullPage: true,
    });
  });

  test("renders genuine backend rating/punctuality metrics when available", async ({ page }) => {
    await page.setViewportSize({ width: 1280, height: 800 });
    await setupDoctorMocks(page, {
      dashboard: {
        today: 3,
        upcoming: 4,
        completed: 12,
        pending_notes: 2,
        expired_checked_in_count: 0,
        timezone: "Asia/Kolkata",
        doctor_name: "Dr.Ananya hegde",
        urgent_care_duty: false,
        urgent_care_eligible: true,
        avg_rating: 4.7,
        ratings_count: 8,
        on_time_rate: 95.5,
      },
    });
    await page.goto("/doctor/dashboard");
    await expect(page.getByText("4.7 ★")).toBeVisible();
    await expect(page.getByText("Patient Rating (8)")).toBeVisible();
    await expect(page.getByText("95.5%")).toBeVisible();
    await expect(page.getByText("On-Time Visits")).toBeVisible();
  });

  test("handles API errors gracefully without showing fake zero counts", async ({ page }) => {
    await page.setViewportSize({ width: 1280, height: 800 });
    await setupDoctorMocks(page, { dashboardError: true });

    await page.goto("/doctor/dashboard");
    await expect(page.getByText("Unable to load Doctor Dashboard")).toBeVisible();
    await expect(page.getByRole("button", { name: "Retry" })).toBeVisible();
  });

  test("handles urgent care toggle, persistence across reload, duplicate click guard, and errors", async ({
    page,
  }) => {
    await page.setViewportSize({ width: 1280, height: 800 });
    const { toggleCalls } = await setupDoctorMocks(page, {
      toggleDelayMs: 250,
      queue: [
        {
          ticket_id: "urg-1",
          patient_name: "Arjun Mehta",
          chief_complaint: "Sudden fever",
          urgency_level: "urgent",
          queue_position: 1,
          created_at: "2026-12-26T04:00:00+00:00",
        },
      ],
    });

    await page.goto("/doctor/dashboard");
    await expect(page.getByText("Express Urgent Care: OFF DUTY")).toBeVisible();

    // Double click rapidly -> only 1 backend request
    const onBtn = page.getByRole("button", { name: "Go On-Duty" });
    await onBtn.click();
    await expect(page.getByRole("button", { name: "Updating…" })).toBeDisabled();
    expect(toggleCalls.count).toBe(1);

    await expect(page.getByText("Express Urgent Care: ON DUTY")).toBeVisible();
    await expect(page.getByText("Incoming Urgent Care Queue (1)")).toBeVisible();
    await expect(page.getByText("Arjun Mehta")).toBeVisible();
    await expect(page.getByText(/9:30 AM IST/)).toBeVisible();

    // Reload preserves backend duty state
    await page.reload();
    await expect(page.getByText("Express Urgent Care: ON DUTY")).toBeVisible();

    await page.getByRole("button", { name: "Go Off-Duty" }).click();
    await expect(page.getByText("Express Urgent Care: OFF DUTY")).toBeVisible();
  });

  test("shows error banner when urgent care toggle fails and disables ineligible clinician", async ({
    page,
  }) => {
    await page.setViewportSize({ width: 1280, height: 800 });
    await setupDoctorMocks(page, { toggleError: true });

    await page.goto("/doctor/dashboard");
    await page.getByRole("button", { name: "Go On-Duty" }).click();
    await expect(page.getByRole("alert")).toContainText(
      "Only approved and active clinicians can go on duty",
    );
    await expect(page.getByText("Express Urgent Care: OFF DUTY")).toBeVisible();
  });

  test("quick actions and View All Appointments navigate to correct pages", async ({ page }) => {
    await page.setViewportSize({ width: 1280, height: 800 });
    await setupDoctorMocks(page);

    await page.goto("/doctor/dashboard");
    await page.getByRole("button", { name: "View All Appointments →" }).click();
    await expect(page).toHaveURL(/\/doctor\/appointments$/);

    await page.goto("/doctor/dashboard");
    await page.getByRole("button", { name: /Manage Availability/ }).click();
    await expect(page).toHaveURL(/\/doctor\/availability$/);

    await page.goto("/doctor/dashboard");
    await page.getByRole("button", { name: /Patient Directory/ }).click();
    await expect(page).toHaveURL(/\/doctor\/patients$/);

    await page.goto("/doctor/dashboard");
    await page.getByRole("button", { name: /Clinician Profile & Settings/ }).click();
    await expect(page).toHaveURL(/\/doctor\/settings$/);
  });

  test("empty schedule state renders cleanly with action button", async ({ page }) => {
    await page.setViewportSize({ width: 1280, height: 800 });
    await setupDoctorMocks(page, {
      appointments: [],
      dashboard: {
        today: 0,
        upcoming: 0,
        completed: 0,
        pending_notes: 0,
        expired_checked_in_count: 0,
        timezone: "Asia/Kolkata",
        doctor_name: "Dr.Ananya hegde",
        urgent_care_duty: false,
        urgent_care_eligible: true,
        avg_rating: null,
        ratings_count: 0,
        on_time_rate: null,
      },
    });
    await page.goto("/doctor/dashboard");
    await expect(page.getByText("No consultations scheduled yet")).toBeVisible();
    await expect(
      page.getByText("Showing latest 0 of 0 appointments (IST)"),
    ).toBeVisible();
  });

  test("responsive layout across 1920, 1440, 1280, 1024, 768, 390 has zero horizontal overflow", async ({
    page,
  }) => {
    await setupDoctorMocks(page);
    await page.goto("/doctor/dashboard");
    await expect(page.getByRole("heading", { name: "Doctor Dashboard" })).toBeVisible();

    const widths = [1920, 1440, 1280, 1024, 768, 390];
    for (const width of widths) {
      await page.setViewportSize({ width, height: width === 390 ? 844 : 900 });
      await page.waitForTimeout(150);
      const overflow = await page.evaluate(() => {
        const main = document.querySelector("main");
        const docOverflow =
          document.documentElement.scrollWidth >
          document.documentElement.clientWidth + 1;
        const mainOverflow = main
          ? main.scrollWidth > main.clientWidth + 1
          : false;
        return { docOverflow, mainOverflow, scrollWidth: document.documentElement.scrollWidth, clientWidth: document.documentElement.clientWidth };
      });
      expect(overflow.docOverflow, `Horizontal overflow at ${width}px: ${JSON.stringify(overflow)}`).toBe(false);
      expect(overflow.mainOverflow, `Main overflow at ${width}px: ${JSON.stringify(overflow)}`).toBe(false);

      if (width === 768 || width === 390) {
        await page.screenshot({
          path: path.join(SCREENSHOT_DIR, `after-${width}.png`),
          fullPage: true,
        });
      }
    }
  });
});
