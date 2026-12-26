import fs from "node:fs";
import path from "node:path";
import { test, expect } from "@playwright/test";

const SHOT_DIR = path.resolve("output/playwright/resolution-screenshots");
fs.mkdirSync(SHOT_DIR, { recursive: true });

const VIEWPORTS = [
  { width: 1920, height: 1080 },
  { width: 1440, height: 900 },
  { width: 1280, height: 800 },
  { width: 1024, height: 768 },
  { width: 768, height: 1024 },
  { width: 390, height: 844 },
];

function makeIsoOffset(minutesFromNow) {
  return new Date(Date.now() + minutesFromNow * 60000).toISOString();
}

async function assertNoHorizontalOverflow(page, label) {
  const overflow = await page.evaluate(() => ({
    scrollWidth: document.documentElement.scrollWidth,
    clientWidth: document.documentElement.clientWidth,
  }));
  expect(
    overflow.scrollWidth,
    `${label}: horizontal overflow ${overflow.scrollWidth} > ${overflow.clientWidth}`,
  ).toBeLessThanOrEqual(overflow.clientWidth + 2);
}

const DEFAULT_POLICY_DISCLOSURE = {
  policy_version: 2,
  approval_status: "pending_business_legal_approval",
  gateway_fee_deduction_enabled: false,
  free_reschedule_limit_per_chain: 1,
  windows: [
    {
      key: "early",
      label: "24+ hours before start",
      consultation_fee_refund_pct: 100,
      platform_fee_refund_pct: 100,
    },
    {
      key: "standard",
      label: "2–24 hours before start",
      consultation_fee_refund_pct: 100,
      platform_fee_refund_pct: 0,
    },
    {
      key: "late",
      label: "Under 2 hours before start",
      consultation_fee_refund_pct: 0,
      platform_fee_refund_pct: 0,
    },
  ],
  missed_consultation: {
    doctor_no_show: { consultation_fee_refund_pct: 100, platform_fee_refund_pct: 100 },
    technical_failure: { consultation_fee_refund_pct: 100, platform_fee_refund_pct: 100 },
  },
};

const POLICY_RULES = {
  patient_cancel_full_refund_min_hours: 24,
  patient_cancel_partial_refund_min_hours: 2,
  patient_cancel_full_consultation_refund_pct: 100,
  patient_cancel_full_platform_refund_pct: 100,
  patient_cancel_partial_consultation_refund_pct: 100,
  patient_cancel_partial_platform_refund_pct: 0,
  patient_cancel_late_consultation_refund_pct: 0,
  patient_cancel_late_platform_refund_pct: 0,
  doctor_no_show_consultation_refund_pct: 100,
  doctor_no_show_platform_refund_pct: 100,
  technical_failure_consultation_refund_pct: 100,
  technical_failure_platform_refund_pct: 100,
  patient_no_show_consultation_refund_pct: 0,
  patient_no_show_platform_refund_pct: 0,
  free_reschedule_limit_per_chain: 1,
  extra_refund_processing_fee_paise: 0,
  manual_review_threshold_paise: 500000,
  resolution_window_hours: 72,
  post_end_reconciliation_grace_minutes: 15,
  gateway_fee_deduction_enabled: false,
  gateway_fee_deduction_pct: 0,
  allow_alternate_doctor_reschedule: true,
};

async function installResolutionMocks(page, { user, appointments, state }) {
  await page.route("http://localhost:8000/**", async (route) => {
    const req = route.request();
    const url = new URL(req.url());
    const pathname = url.pathname.replace(/^\/api\/v1/, "");
    const method = req.method();

    const json = (body, status = 200) =>
      route.fulfill({
        status,
        contentType: "application/json",
        body: JSON.stringify(body),
      });

    if (pathname === "/auth/me") {
      return json({
        authenticated: true,
        user_id: user.id,
        tenant_id: "1",
        ...user,
      });
    }
    if (pathname === "/patient/profile" || pathname === "/doctor/profile") {
      return json({
        id: user.id,
        full_name: user.full_name,
        email: user.email,
        role: user.role,
        approval_status: user.approval_status,
        profile_complete: true,
        consents_complete: true,
      });
    }
    if (pathname === "/patient/notifications" || pathname === "/doctor/notifications" || pathname === "/admin/notifications") {
      return json(state.notifications || []);
    }
    if (pathname === "/patient/appointments") {
      return json(state.appointments || appointments);
    }
    if (pathname === "/doctor/appointments") {
      return json(state.appointments || appointments);
    }
    if (pathname === "/doctor/dashboard") {
      return json({
        doctor: { id: "doc-1", full_name: "Ananya Hegde", specialty: "Cardiology" },
        kpis: { today_count: 1, upcoming_count: 1, completed_count: 0, cancelled_count: 0 },
        today_schedule: [],
        upcoming_schedule: [],
        urgent_care_available: false,
      });
    }
    if (pathname === "/patient/family-members") {
      return json([]);
    }
    if (pathname === "/patient/booking-options") {
      return json({
        appointment_types: ["Initial Consultation"],
        visit_formats: ["Video Consultation"],
      });
    }
    if (pathname === "/patient/doctors" || pathname === "/public/doctors") {
      return json([
        {
          id: "doc-1",
          full_name: "Dr. Ananya Hegde",
          specialty: "Cardiology",
          experience_years: 10,
          consultation_fee_paise: 50000,
          platform_fee_paise: 5000,
          fee_paise: 50000,
          currency: "INR",
          rating: 4.8,
          languages: ["English", "Hindi"],
          available_slots: 3,
          active: true,
          approval_status: "approved",
          approved_for_consultation: true,
          services: ["Initial Consultation"],
          appointment_types: ["Initial Consultation"],
        },
      ]);
    }
    if (pathname === "/patient/doctors/doc-1/pricing") {
      return json({
        base_fee_paise: 50000,
        platform_fee_paise: 5000,
        total_payable_paise: 55000,
        currency: "INR",
      });
    }
    if (pathname === "/patient/doctors/doc-1/availability") {
      return json([
        {
          id: "slot-resch-1",
          doctor_id: "doc-1",
          starts_at: makeIsoOffset(48 * 60),
          ends_at: makeIsoOffset(48 * 60 + 30),
          status: "available",
          booked: false,
        },
      ]);
    }
    if (pathname === "/resolution/policy/disclosure") {
      return json(DEFAULT_POLICY_DISCLOSURE);
    }
    if (pathname === "/resolution/policy" && method === "GET") {
      return json(state.policy);
    }
    if (pathname === "/resolution/policy/versions") {
      return json(state.policyVersions);
    }
    if (pathname === "/resolution/policy" && method === "POST") {
      if (user.role !== "platform_admin") {
        return json({ detail: "Only platform administrators may publish policies" }, 403);
      }
      const payload = req.postDataJSON();
      const next = {
        id: `pol-v${state.policy.version + 1}`,
        version: state.policy.version + 1,
        is_active: true,
        approval_status: payload.approval_status || "approved",
        effective_from: new Date().toISOString(),
        change_note: payload.change_note,
        rules: payload.rules,
      };
      state.policyVersions = [
        next,
        ...state.policyVersions.map((v) => ({ ...v, is_active: false })),
      ];
      state.policy = next;
      return json(next, 201);
    }
    if (pathname.startsWith("/resolution/appointments/") && !pathname.includes("/refund-") && !pathname.endsWith("/alternate-doctors") && !pathname.endsWith("/reschedule") && !pathname.endsWith("/report-issue")) {
      const aptId = pathname.split("/").pop();
      const apt = (state.appointments || []).find((a) => a.id === aptId) || state.appointments[0];
      return json({
        appointment_id: apt.id,
        doctor_id: apt.doctor_id,
        status: apt.status,
        resolution_status: apt.resolution_status || "resolution_available",
        resolution_reason: apt.resolution_reason || "Doctor did not join within grace window.",
        payment_transferred_to_appointment_id: apt.payment_transferred_to_appointment_id || null,
        payment_transferred_from_appointment_id: apt.payment_transferred_from_appointment_id || null,
        patient_attendance: { attended: true, joined_at: makeIsoOffset(-120) },
        doctor_attendance: { attended: false, joined_at: null },
        payment: {
          id: "pay-res-1",
          amount_paise: 55000,
          base_fee_paise: 50000,
          platform_fee_paise: 5000,
          currency: "INR",
          refunded_amount_paise: state.refunds.filter((r) => r.status === "Processed").reduce((s, r) => s + r.amount_paise, 0),
          refund_reserved_paise: state.refunds.filter((r) => ["Pending Approval", "Processing"].includes(r.status)).reduce((s, r) => s + r.amount_paise, 0),
        },
        policy_disclosure: DEFAULT_POLICY_DISCLOSURE,
        refunds: state.refunds,
        timeline: [
          { to_status: "confirmed", reason: "Payment captured", created_at: makeIsoOffset(-1440) },
          { to_status: apt.status, reason: "Authoritative reconciliation", created_at: makeIsoOffset(-60) },
        ],
        available_actions: apt.available_actions || ["request_refund", "reschedule_transfer", "report_issue"],
      });
    }
    if (pathname.endsWith("/refund-quote")) {
      return json({
        eligible: true,
        reason_code: "doctor_no_show",
        policy_version: state.policy.version,
        currency: "INR",
        consultation_fee_refund_pct: 100,
        platform_fee_refund_pct: 100,
        consultation_fee_refund_paise: 50000,
        platform_fee_refund_paise: 5000,
        gateway_fee_deduction_paise: 0,
        processing_fee_deduction_paise: 0,
        refundable_amount_paise: 55000,
        requires_manual_review: false,
        explanation: "Doctor did not attend the scheduled consultation.",
      });
    }
    if (pathname.endsWith("/refund-request")) {
      const payload = req.postDataJSON();
      const created = {
        id: "rfd-ui-1",
        payment_id: "pay-res-1",
        amount_paise: 55000,
        currency: "INR",
        status: "Pending Approval",
        reason: payload.reason,
        refund_reason_code: "doctor_no_show",
        policy_version: state.policy.version,
        provider_refund_id: null,
        created_at: new Date().toISOString(),
      };
      state.refunds = [created];
      return json({ refund: created }, 201);
    }
    if (pathname.endsWith("/alternate-doctors")) {
      return json([
        {
          id: "doc-alt-1",
          full_name: "Dr. Rohan Mehta",
          specialty: "Cardiology",
          total_payable_paise: 60000,
          currency: "INR",
        },
      ]);
    }
    if (pathname.endsWith("/reschedule")) {
      const aptId = pathname.split("/").slice(-2)[0];
      const replacementId = "apt-repl-99";
      state.appointments = state.appointments.map((a) =>
        a.id === aptId
          ? {
              ...a,
              status: "rescheduled",
              resolution_status: "resolved",
              payment_transferred_to_appointment_id: replacementId,
              available_actions: [],
            }
          : a,
      );
      state.appointments.push({
        id: replacementId,
        doctor_id: "doc-1",
        doctor: { id: "doc-1", full_name: "Ananya Hegde", specialty: "Cardiology", timezone: "Asia/Kolkata" },
        starts_at: makeIsoOffset(48 * 60),
        ends_at: makeIsoOffset(48 * 60 + 30),
        status: "confirmed",
        payment_status: "transferred",
        payment_transferred_from_appointment_id: aptId,
        base_fee_paise: 50000,
        platform_fee_paise: 5000,
        total_payable_paise: 55000,
        currency: "INR",
        type: "video",
        available_actions: [],
      });
      return json(
        {
          replacement_appointment_id: replacementId,
          payment_transferred_paise: 55000,
        },
        201,
      );
    }
    if (pathname.endsWith("/attendance")) {
      return json({
        appointment_id: "apt-miss-1",
        status: "doctor_no_show",
        patient_attendance: { attended: true, joined_at: makeIsoOffset(-120) },
        doctor_attendance: { attended: false, joined_at: null },
        events: [
          { event_type: "patient_joined", actor_role: "patient", created_at: makeIsoOffset(-120) },
          { event_type: "missed_reconciled", actor_role: "system", created_at: makeIsoOffset(-60) },
        ],
      });
    }
    if (pathname === "/support-dashboard/refunds" || pathname === "/admin/refund-requests") {
      return json({ items: state.adminRefunds || [] });
    }
    if (pathname.endsWith("/decision")) {
      const payload = req.postDataJSON();
      const refundId = pathname.split("/").slice(-2)[0];
      state.adminRefunds = state.adminRefunds.map((r) =>
        r.id === refundId
          ? {
              ...r,
              status: payload.decision === "approve" ? "Processing" : "Rejected",
              decision_reason: payload.reason,
            }
          : r,
      );
      return json({ id: refundId, status: payload.decision === "approve" ? "Processing" : "Rejected" });
    }
    if (pathname.endsWith("/retry")) {
      const refundId = pathname.split("/").slice(-2)[0];
      state.adminRefunds = state.adminRefunds.map((r) =>
        r.id === refundId ? { ...r, status: "Processing" } : r,
      );
      return json({ id: refundId, status: "Processing" });
    }
    if (pathname === "/support/resolutions") {
      return json(state.supportCases || []);
    }
    if (pathname.endsWith("/recommend")) {
      const caseId = pathname.split("/").slice(-2)[0];
      const payload = req.postDataJSON();
      state.supportCases = state.supportCases.map((c) =>
        c.id === caseId ? { ...c, recommendation: payload.recommendation, status: "under_review" } : c,
      );
      return json({ id: caseId, status: "under_review", recommendation: payload.recommendation });
    }
    if (pathname === "/admin/resolution-metrics") {
      return json({
        policy_version: state.policy.version,
        appointment_counts: {
          patient_no_show: 2,
          doctor_no_show: 1,
          technical_failure: 1,
          not_conducted: 1,
        },
        refund_metrics: {
          pending_refund_liability_paise: 55000,
          processed_refund_paise: 110000,
          retained_fees_paise: 15000,
          retained_fee_bucket: "platform_retained_fees",
          failed_refund_count: 1,
        },
        payout_adjustments: { count: 1, total_amount_paise: -45000 },
      });
    }
    if (pathname === "/resolution/reconcile-missed") {
      return json({ checked: 5, updated: 1 });
    }
    if (pathname === "/admin/payments") return json([]);
    if (pathname === "/admin/payments/reconciliation") {
      return json({ total_captured_paise: 165000, total_refunded_paise: 110000, net_revenue_paise: 55000 });
    }
    if (pathname === "/admin/settings") {
      return json({ clinic_name: "Kaizen Care Clinic", timezone: "Asia/Kolkata" });
    }
    if (pathname === "/admin/overview" || pathname === "/admin/dashboard") {
      return json({ total_doctors: 4, pending_approvals: 1, total_appointments: 10 });
    }
    if (pathname.endsWith("/claim-eligibility")) {
      return json({ is_eligible: false, unmet_prerequisites: ["Consultation was not completed."] });
    }
    return json({ items: [], total: 0 });
  });
}

function buildMissedAppointments() {
  return [
    {
      id: "apt-miss-1",
      doctor_id: "doc-1",
      doctor: { id: "doc-1", full_name: "Ananya Hegde", specialty: "Cardiology", timezone: "Asia/Kolkata" },
      starts_at: makeIsoOffset(-180),
      ends_at: makeIsoOffset(-150),
      status: "doctor_no_show",
      resolution_status: "resolution_available",
      resolution_reason: "Doctor did not join within 10-minute grace window.",
      payment_status: "captured",
      payment_reference: "pay_MISS1",
      base_fee_paise: 50000,
      platform_fee_paise: 5000,
      total_payable_paise: 55000,
      currency: "INR",
      type: "video",
      available_actions: ["request_refund", "reschedule_transfer", "report_issue"],
    },
    {
      id: "apt-tech-1",
      doctor_id: "doc-1",
      doctor: { id: "doc-1", full_name: "Rohan Mehta", specialty: "Dermatology", timezone: "Asia/Kolkata" },
      starts_at: makeIsoOffset(-240),
      ends_at: makeIsoOffset(-210),
      status: "technical_failure",
      resolution_status: "under_review",
      resolution_reason: "Verified video signaling drop.",
      payment_status: "captured",
      payment_reference: "pay_TECH1",
      base_fee_paise: 50000,
      platform_fee_paise: 5000,
      total_payable_paise: 55000,
      currency: "INR",
      type: "video",
      available_actions: ["request_refund", "reschedule_transfer", "report_issue"],
    },
  ];
}

test.describe("Resolution Workflow E2E & Responsive Screenshots (CP01–CP06, CP09)", () => {
  test("CP01–CP03: Patient Action Required, Refund Request, Reschedule & Refresh Persistence", async ({ page }) => {
    const state = {
      appointments: buildMissedAppointments(),
      refunds: [],
      policy: { version: 2, is_active: true, approval_status: "pending_business_legal_approval", rules: POLICY_RULES },
      policyVersions: [],
      adminRefunds: [],
      supportCases: [],
    };
    await installResolutionMocks(page, {
      user: { id: "pat-1", role: "patient", full_name: "Meera Nair", email: "meera@example.test" },
      appointments: state.appointments,
      state,
    });

    await page.goto("/appointments");
    const actionReqTab = page.getByRole("button", { name: /Action Required \(2\)/i });
    await expect(actionReqTab).toBeVisible();
    await actionReqTab.click();

    await expect(page.getByText(/Doctor No-Show/i).first()).toBeVisible();
    await expect(page.getByText(/Submit Claim/i)).toHaveCount(0);

    await page.screenshot({ path: path.join(SHOT_DIR, "01-patient-action-required.png"), fullPage: true });
    for (const vp of VIEWPORTS) {
      await page.setViewportSize(vp);
      await assertNoHorizontalOverflow(page, `Action Required ${vp.width}x${vp.height}`);
    }
    await page.setViewportSize({ width: 390, height: 844 });
    await page.screenshot({ path: path.join(SHOT_DIR, "11-mobile-action-required.png"), fullPage: true });
    await page.setViewportSize({ width: 1440, height: 900 });

    // Open Resolution Panel — Summary & Timeline
    await page.getByRole("button", { name: /Resolve \/ Manage/i }).first().click();
    const dialog = page.getByRole("dialog", { name: /Appointment Resolution/i });
    await expect(dialog).toBeVisible();
    await expect(dialog.getByText(/Doctor did not join within 10-minute grace window/i)).toBeVisible();
    await page.screenshot({ path: path.join(SHOT_DIR, "02-resolution-panel-overview.png") });

    // Refund Quote & Request (CP02)
    await dialog.getByRole("button", { name: /Request Refund/i }).click();
    await expect(dialog.getByText(/₹550\.00/)).toBeVisible();
    await expect(dialog.getByText(/Policy Refund Quotation \(v2\)/i)).toBeVisible();
    await page.screenshot({ path: path.join(SHOT_DIR, "03-resolution-refund-quote.png") });
    await dialog.locator("textarea").fill("Doctor did not attend the scheduled call");
    await dialog.getByRole("button", { name: /Confirm & Submit Refund Request/i }).click();
    await expect(dialog.getByText(/Refund request submitted/i)).toBeVisible();
    await expect(dialog.getByRole("link", { name: /Download Acknowledgement/i })).toBeVisible();

    // Reschedule & Transfer (CP03)
    await dialog.getByRole("button", { name: /Reschedule & Transfer/i }).click();
    await expect(dialog.getByText(/will transfer to the replacement slot/i)).toBeVisible();
    await page.screenshot({ path: path.join(SHOT_DIR, "04-resolution-reschedule.png") });
    const slotBtn = dialog.locator("button, input[type='radio']").filter({ hasText: /:/ }).first();
    if (await slotBtn.count()) {
      await slotBtn.click();
    }
    const closeBtn = dialog.getByRole("button", { name: /Close/i });
    await closeBtn.click();

    // Refresh persistence check
    await page.reload();
    await expect(page.getByRole("button", { name: /Action Required \(2\)/i })).toBeVisible();
  });

  test("CP03/Doctor Portal: Attendance timeline modal on missed consultation", async ({ page }) => {
    const state = {
      appointments: buildMissedAppointments(),
      refunds: [],
      policy: { version: 2, is_active: true, approval_status: "approved", rules: POLICY_RULES },
      policyVersions: [],
      adminRefunds: [],
      supportCases: [],
    };
    await installResolutionMocks(page, {
      user: { id: "doc-1", role: "doctor", approval_status: "approved", full_name: "Dr. Ananya Hegde", email: "doc@example.test" },
      appointments: state.appointments,
      state,
    });

    await page.goto("/doctor/appointments");
    const attBtn = page.getByRole("button", { name: /^Attendance$/i }).first();
    await expect(attBtn).toBeVisible();
    await attBtn.click();
    await expect(page.getByText(/Authoritative Attendance Timeline/i)).toBeVisible();
    await page.screenshot({ path: path.join(SHOT_DIR, "05-doctor-attendance-modal.png") });
  });

  test("CP04: PolicyDisclosureBanner and RefundPolicySettingsTab (Platform Admin vs Clinic Admin)", async ({ page }) => {
    const state = {
      appointments: [],
      refunds: [],
      policy: {
        id: "pol-v2",
        version: 2,
        is_active: true,
        approval_status: "pending_business_legal_approval",
        effective_from: new Date().toISOString(),
        change_note: "Baseline pending approval",
        rules: POLICY_RULES,
      },
      policyVersions: [
        {
          id: "pol-v2",
          version: 2,
          is_active: true,
          approval_status: "pending_business_legal_approval",
          effective_from: new Date().toISOString(),
          change_note: "Baseline pending approval",
        },
      ],
      adminRefunds: [],
      supportCases: [],
    };

    // PolicyDisclosureBanner on Find Doctors
    await installResolutionMocks(page, {
      user: { id: "pat-1", role: "patient", full_name: "Meera Nair", email: "meera@example.test" },
      appointments: [],
      state,
    });
    await page.goto("/find-doctors");
    const bookBtn = page.getByRole("button", { name: /\bBook$/i }).first();
    await expect(bookBtn).toBeVisible();
    await bookBtn.click();
    const banner = page.getByTestId("policy-disclosure-banner");
    await expect(banner).toBeVisible();
    await expect(banner).toContainText(/Pending Business Approval/i);
    await expect(banner).toContainText(/None \(₹0\)/i);
    await page.screenshot({ path: path.join(SHOT_DIR, "06-policy-disclosure-banner.png"), fullPage: true });

    // Clinic Admin read-only view + ResolutionMetricsBanner
    await page.unrouteAll();
    await installResolutionMocks(page, {
      user: { id: "ca-1", role: "clinic_admin", full_name: "Clinic Admin", email: "ca@example.test" },
      appointments: [],
      state,
    });
    await page.goto("/clinic/settings");
    await expect(page.getByText(/Only Platform Administrators may publish/i)).toBeVisible();
    await page.screenshot({ path: path.join(SHOT_DIR, "08-refund-policy-settings-clinic-readonly.png"), fullPage: true });

    await page.goto("/clinic/payments");
    const metricsBanner = page.getByTestId("resolution-metrics-banner");
    await expect(metricsBanner).toBeVisible();
    await expect(metricsBanner).toContainText(/Missed Consultation & Refund Liability/i);
    await page.screenshot({ path: path.join(SHOT_DIR, "09-resolution-metrics-banner.png"), fullPage: true });
    for (const vp of VIEWPORTS) {
      await page.setViewportSize(vp);
      await assertNoHorizontalOverflow(page, `Metrics Banner ${vp.width}x${vp.height}`);
    }

    // Platform Admin editable publish v3
    await page.unrouteAll();
    await installResolutionMocks(page, {
      user: { id: "pa-1", role: "platform_admin", full_name: "Platform Admin", email: "pa@example.test" },
      appointments: [],
      state,
    });
    await page.setViewportSize({ width: 1440, height: 900 });
    await page.goto("/clinic/settings");
    await page.getByPlaceholder(/Required change note/i).fill("Legal approved policy v3");
    await page.getByRole("button", { name: /Publish New Immutable Policy Version/i }).click();
    await expect(page.getByText(/v3 \(Active\)/i)).toBeVisible();
    await page.screenshot({ path: path.join(SHOT_DIR, "07-refund-policy-settings-platform-admin.png"), fullPage: true });
  });

  test("CP05–CP06: RefundApprovalDashboard, Safe Retry, and Support Resolution Queue", async ({ page }) => {
    const state = {
      appointments: [],
      refunds: [],
      policy: { version: 2, is_active: true, approval_status: "approved", rules: POLICY_RULES },
      policyVersions: [],
      adminRefunds: [
        {
          id: "rfd-pend-1",
          payment_id: "pay-1",
          patient_id: "pat-1",
          requester_id: "pat-1",
          requester_role: "patient",
          amount_paise: 55000,
          status: "Pending Approval",
          reason: "Doctor no-show refund request",
          refund_reason_code: "doctor_no_show",
          policy_version: 2,
          consultation_fee_deduction_paise: 0,
          platform_fee_deduction_paise: 0,
          gateway_fee_deduction_paise: 0,
          created_at: new Date().toISOString(),
        },
        {
          id: "rfd-fail-1",
          payment_id: "pay-2",
          patient_id: "pat-2",
          requester_id: "pat-2",
          requester_role: "patient",
          amount_paise: 50000,
          status: "Failed",
          reason: "Simulated gateway timeout",
          provider_refund_id: null,
          policy_version: 2,
          created_at: new Date().toISOString(),
        },
      ],
      supportCases: [
        {
          id: "case-1",
          appointment_id: "apt-tech-1",
          issue_type: "technical_failure",
          description: "Audio/video dropped after 2 minutes",
          status: "open",
          appointment_status: "technical_failure",
          payment_status: "captured",
          payment_amount_paise: 55000,
          refund_policy_version: 2,
        },
      ],
    };
    await installResolutionMocks(page, {
      user: { id: "fin-1", role: "finance", full_name: "Finance Approver", email: "fin@example.test" },
      appointments: [],
      state,
    });

    await page.goto("/");
    await expect(page.getByText(/Refund authorization/i)).toBeVisible();
    await expect(page.getByRole("button", { name: /Safe Retry Failed Refund/i })).toBeVisible();
    await expect(page.getByText(/Missed Consultation Resolution Cases \(1\)/i)).toBeVisible();
    await page.screenshot({ path: path.join(SHOT_DIR, "10-refund-approval-dashboard.png"), fullPage: true });

    for (const vp of VIEWPORTS) {
      await page.setViewportSize(vp);
      await assertNoHorizontalOverflow(page, `RefundApprovalDashboard ${vp.width}x${vp.height}`);
    }
    await page.setViewportSize({ width: 390, height: 844 });
    await page.screenshot({ path: path.join(SHOT_DIR, "12-mobile-refund-approval.png"), fullPage: true });

    // Support recommendation
    await page.setViewportSize({ width: 1440, height: 900 });
    await page.getByPlaceholder(/Recommendation note/i).fill("Verified disconnect telemetry");
    await page.getByRole("button", { name: /Rec\. Refund/i }).click();
    await expect(page.getByText(/Recorded recommendation: recommend refund/i)).toBeVisible();

    // Approve pending refund with mandatory reason
    await page.getByPlaceholder(/Record the reason for approval or rejection/i).fill("Approved per doctor no-show policy");
    await page.getByRole("button", { name: /Approve and submit/i }).click();
    await expect(page.getByText(/awaits verified Razorpay webhook confirmation/i)).toBeVisible();
  });
});
