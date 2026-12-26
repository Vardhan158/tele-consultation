import { test, expect } from "@playwright/test";

function makeIsoOffset(minutesFromNow) {
  return new Date(Date.now() + minutesFromNow * 60000).toISOString();
}

function buildFixtures() {
  return [
    {
      id: "apt-future-confirmed",
      doctor_id: "doc-1",
      doctor: {
        id: "doc-1",
        full_name: "Ananya Hegde",
        specialty: "Cardiology",
        timezone: "Asia/Kolkata",
      },
      starts_at: makeIsoOffset(24 * 60),
      ends_at: makeIsoOffset(24 * 60 + 30),
      status: "confirmed",
      payment_status: "captured",
      payment_reference: "pay_FUT123",
      base_fee_paise: 40000,
      platform_fee_paise: 7500,
      total_payable_paise: 47500,
      currency: "INR",
      type: "video",
      is_session_ended: false,
    },
    {
      id: "apt-past-confirmed",
      doctor_id: "doc-1",
      doctor: {
        id: "doc-1",
        full_name: "Ananya Hegde",
        specialty: "Cardiology",
        timezone: "Asia/Kolkata",
      },
      starts_at: makeIsoOffset(-180),
      ends_at: makeIsoOffset(-150),
      status: "confirmed",
      payment_status: "captured",
      payment_reference: "pay_UNATT1",
      base_fee_paise: 40000,
      platform_fee_paise: 7500,
      total_payable_paise: 47500,
      currency: "INR",
      type: "video",
      is_session_ended: true,
    },
    {
      id: "apt-past-checked-in",
      doctor_id: "doc-1",
      doctor: {
        id: "doc-1",
        full_name: "Rohan Mehta",
        specialty: "Dermatology",
        timezone: "Asia/Kolkata",
      },
      starts_at: makeIsoOffset(-240),
      ends_at: makeIsoOffset(-210),
      status: "checked_in",
      payment_status: "captured",
      payment_reference: "pay_CHK123",
      base_fee_paise: 50000,
      platform_fee_paise: 5000,
      total_payable_paise: 55000,
      currency: "INR",
      type: "video",
      is_session_ended: true,
    },
    {
      id: "apt-active-in-progress",
      doctor_id: "doc-1",
      doctor: {
        id: "doc-1",
        full_name: "Priya Nair",
        specialty: "Pediatrics",
        timezone: "Asia/Kolkata",
      },
      starts_at: makeIsoOffset(-10),
      ends_at: makeIsoOffset(20),
      status: "in_progress",
      payment_status: "captured",
      payment_reference: "pay_LIVE1",
      base_fee_paise: 30000,
      platform_fee_paise: 0,
      total_payable_paise: 30000,
      currency: "INR",
      type: "video",
      has_active_session: true,
      is_session_ended: false,
    },
    {
      id: "apt-completed",
      doctor_id: "doc-1",
      doctor: {
        id: "doc-1",
        full_name: "Vikram Rao",
        specialty: "General Medicine",
        timezone: "Asia/Kolkata",
      },
      starts_at: makeIsoOffset(-24 * 60),
      ends_at: makeIsoOffset(-24 * 60 + 30),
      status: "completed",
      completed_at: makeIsoOffset(-24 * 60 + 28),
      payment_status: "captured",
      payment_reference: "pay_COMP99",
      base_fee_paise: 60000,
      platform_fee_paise: 10000,
      total_payable_paise: 70000,
      currency: "INR",
      type: "video",
      is_session_ended: true,
    },
    {
      id: "apt-cancelled-refunded",
      doctor_id: "doc-1",
      doctor: {
        id: "doc-1",
        full_name: "Sneha Kulkarni",
        specialty: "ENT",
        timezone: "Asia/Kolkata",
      },
      starts_at: makeIsoOffset(48 * 60),
      ends_at: makeIsoOffset(48 * 60 + 30),
      status: "cancelled",
      payment_status: "refunded",
      payment_reference: "pay_REF01",
      base_fee_paise: 35000,
      platform_fee_paise: 5000,
      total_payable_paise: 40000,
      currency: "INR",
      type: "video",
      is_session_ended: false,
    },
  ];
}

async function mockPatientApi(page, appointments, { failList = false } = {}) {
  await page.route("http://localhost:8000/**", async (route) => {
    const { pathname } = new URL(route.request().url());
    if (pathname === "/auth/me") {
      return route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          authenticated: true,
          user_id: "pat-1",
          tenant_id: "1",
          role: "patient",
          full_name: "Asha Patient",
        }),
      });
    }
    if (pathname === "/patient/profile") {
      return route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({ full_name: "Asha Patient" }),
      });
    }
    if (pathname === "/patient/notifications") {
      return route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify([]),
      });
    }
    if (pathname === "/patient/appointments") {
      if (failList) {
        return route.fulfill({
          status: 500,
          contentType: "application/json",
          body: JSON.stringify({ detail: "Appointments service unavailable" }),
        });
      }
      return route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify(appointments),
      });
    }
    if (pathname.endsWith("/claim-eligibility")) {
      const aptId = pathname.split("/").slice(-2)[0];
      const apt = appointments.find((a) => a.id === aptId);
      const isCompleted = apt?.status === "completed";
      const isPaid = apt?.payment_status === "captured";
      return route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          appointment_id: aptId,
          display_id: `KC-APT-${aptId.slice(-6).toUpperCase()}`,
          doctor_name: apt?.doctor?.full_name || "Doctor",
          specialty: apt?.doctor?.specialty || "",
          appointment_date: apt?.starts_at || new Date().toISOString(),
          consultation_fee: isCompleted ? "₹600.00" : "₹400.00",
          base_fee_paise: apt?.base_fee_paise ?? null,
          platform_fee_paise: apt?.platform_fee_paise ?? null,
          total_payable_paise: apt?.total_payable_paise ?? null,
          total_paid: apt
            ? `₹${(apt.total_payable_paise / 100).toFixed(2)}`
            : "₹0.00",
          payment_status: apt?.payment_status || "pending",
          razorpay_payment_id: apt?.payment_reference || null,
          payment_verified: isPaid,
          appointment_completed: isCompleted,
          summary_finalized: isCompleted,
          has_prescription: false,
          prescription_decision: isCompleted ? "not_required" : "pending",
          prescription_verified: isCompleted,
          has_active_claim: false,
          is_eligible: isCompleted && isPaid,
          prerequisites: [
            {
              key: "appointment_completed",
              title: "Appointment Completed",
              passed: isCompleted,
              message: isCompleted
                ? "Consultation marked as completed"
                : "Appointment is not completed",
            },
            {
              key: "payment_verified",
              title: "Payment Verified",
              passed: isPaid,
              message: isPaid
                ? "Payment verified"
                : "Payment verification incomplete",
            },
          ],
          unmet_prerequisites: isCompleted
            ? []
            : ["Appointment must be clinically completed before claiming."],
        }),
      });
    }
    if (pathname.startsWith("/patient/insurance/") || pathname.startsWith("/insurance/")) {
      return route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify(pathname.endsWith("policies") || pathname.endsWith("providers") ? [] : {}),
      });
    }
    return route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({ items: [], total: 0 }),
    });
  });
}

test.describe("Patient My Appointments — Lifecycle & Payment Breakdown", () => {
  test("displays accurate statuses, fee breakdowns, and claim eligibility separation", async ({
    page,
  }) => {
    const fixtures = buildFixtures();
    await mockPatientApi(page, fixtures);
    await page.goto("/appointments");

    // Upcoming tab: future confirmed + active in_progress
    await expect(page.getByRole("button", { name: /Upcoming \(2\)/ })).toBeVisible();
    await expect(page.getByText("Dr. Ananya Hegde")).toBeVisible();
    await expect(page.getByText("₹475.00")).toBeVisible();
    await expect(page.getByText(/Consultation: ₹400\.00/)).toBeVisible();
    await expect(page.getByText(/Platform: ₹75\.00/)).toBeVisible();
    await expect(page.getByRole("button", { name: "Reschedule" }).first()).toBeVisible();
    await expect(page.getByRole("button", { name: "Cancel Appointment" }).first()).toBeVisible();
    await expect(page.getByText("In Progress")).toBeVisible();
    await expect(page.getByRole("button", { name: "Join Video Room" })).toBeVisible();

    // Past tab: unattended confirmed, checked-in ended, genuinely completed
    await page.getByRole("button", { name: /Past \(3\)/ }).click();
    await expect(page.getByText("Unattended · Review Required")).toBeVisible();
    await expect(page.getByText("Checked In · Ended")).toBeVisible();
    await expect(page.getByText("Completed", { exact: true })).toBeVisible();
    await expect(page.getByText(/Ref: pay_UNATT1/)).toBeVisible();
    await expect(page.getByText(/Ref: pay_COMP99/)).toBeVisible();

    // Separate buttons: View Details for ineligible (2 cards), View Details & Insurance Claim for completed (1 card)
    await expect(page.getByRole("button", { name: /View Details$/ })).toHaveCount(2);
    await expect(
      page.getByRole("button", { name: /View Details & Insurance Claim/ }),
    ).toHaveCount(1);
    await expect(page.getByRole("button", { name: /Receipt$/ })).toHaveCount(3);

    // Open ineligible unattended appointment details modal: no hardcoded "Paid via Razorpay" or claim button
    await page.getByRole("button", { name: /View Details$/ }).first().click();
    await expect(page.getByRole("heading", { name: "Appointment Details", exact: true })).toBeVisible();
    await expect(page.getByText("Paid via Razorpay")).toHaveCount(0);
    await expect(page.getByRole("button", { name: "Request Insurance Claim" })).toHaveCount(0);
    await expect(
      page.getByText("Appointment must be clinically completed before claiming."),
    ).toBeVisible();
    await page.getByRole("button", { name: "close" }).first().click();

    // Open genuinely completed appointment details modal: shows claim-eligible action
    await page.getByRole("button", { name: /View Details & Insurance Claim/ }).click();
    await expect(
      page.getByRole("heading", { name: "Completed Appointment Details" }),
    ).toBeVisible();
    await expect(page.getByRole("button", { name: "Request Insurance Claim" })).toBeVisible();
    await page.getByRole("button", { name: "close" }).first().click();

    // Cancelled tab: shows refunded status and View Details (never Insurance Claim)
    await page.getByRole("button", { name: /Cancelled \(1\)/ }).click();
    await expect(page.getByText("Dr. Sneha Kulkarni")).toBeVisible();
    await expect(page.getByText("Refunded")).toBeVisible();
    await expect(page.getByRole("button", { name: /View Details$/ })).toHaveCount(1);
    await expect(page.getByRole("button", { name: /Insurance Claim/ })).toHaveCount(0);

    // Refresh persistence check
    await page.reload();
    await page.getByRole("button", { name: /Past \(3\)/ }).click();
    await expect(page.getByText("Unattended · Review Required")).toBeVisible();
  });

  test("surfaces API error state when appointments endpoint fails", async ({ page }) => {
    await mockPatientApi(page, [], { failList: true });
    await page.goto("/appointments");
    await expect(page.getByText(/Appointments service unavailable/i)).toBeVisible();
  });

  test("matches lifecycle status labels on Doctor Appointments screen", async ({ page }) => {
    const doctorAppointments = buildFixtures().map((a) => ({
      id: a.id,
      patient_id: "pat-1",
      patient_name: "Asha Patient",
      starts_at: a.starts_at,
      ends_at: a.ends_at,
      status: a.status,
      payment_status: a.payment_status,
      raw_payment_status: a.payment_status,
      base_fee_paise: a.base_fee_paise,
      platform_fee_paise: a.platform_fee_paise,
      total_payable_paise: a.total_payable_paise,
      is_session_ended: a.is_session_ended,
    }));

    await page.route("http://localhost:8000/**", async (route) => {
      const { pathname } = new URL(route.request().url());
      if (pathname === "/auth/me") {
        return route.fulfill({
          status: 200,
          contentType: "application/json",
          body: JSON.stringify({
            authenticated: true,
            user_id: "doc-1",
            tenant_id: "1",
            role: "doctor",
            full_name: "Dr. Ananya Hegde",
            approval_status: "approved",
            approved_for_consultation: true,
            active: true,
          }),
        });
      }
      if (pathname === "/doctor/appointments") {
        return route.fulfill({
          status: 200,
          contentType: "application/json",
          body: JSON.stringify(doctorAppointments),
        });
      }
      return route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({ items: [], total: 0 }),
      });
    });

    await page.goto("/doctor/appointments");
    await expect(page.getByText("Unattended · Review Required")).toBeVisible();
    await expect(page.getByText("Checked In · Ended")).toBeVisible();
    await expect(page.getByText("Completed", { exact: true }).first()).toBeVisible();
  });
});
