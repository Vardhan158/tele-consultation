const NOTIFICATION_EVENT_LABELS = {
  SUPPORT_TICKET_CREATED: "Support Ticket Created",
  PAYMENT_SUCCESS: "Payment Successful",
  CLAIM_VERIFICATION_COMPLETED: "Claim Verification Completed",
  APPOINTMENT_CONFIRMED: "Appointment Confirmed",
  APPOINTMENT_RESCHEDULED: "Appointment Rescheduled",
  APPOINTMENT_CANCELLED: "Appointment Cancelled",
  APPOINTMENT_REMINDER: "Appointment Reminder",
  INSURANCE_CLAIM_SUBMITTED: "Insurance Claim Submitted",
  CLAIM_CORRECTION_REQUIRED: "Claim Correction Required",
  CLAIM_SUBMITTED_TO_INSURER: "Claim Submitted to Insurer",
  ADDITIONAL_DOCUMENTS_REQUESTED: "Additional Documents Requested",
  FULL_REIMBURSEMENT_RECORDED: "Full Reimbursement Recorded",
  PARTIAL_REIMBURSEMENT_RECORDED: "Partial Reimbursement Recorded",
  INSURANCE_POLICY_EXPIRING: "Insurance Policy Expiring",
  DOCTOR_REASSIGNED: "Doctor Reassigned",
  CONSULTATION: "Consultation",
  PRESCRIPTION: "Prescription",
  SUMMARY: "Consultation Summary",
  RECORD: "Medical Record",
};

const UPPERCASE_ACRONYMS = new Set(["ABDM", "ID", "IST", "OTP", "PDF", "SLA", "SMS", "TPA"]);

export function formatNotificationEventLabel(rawType) {
  if (!rawType) return "Care Update";
  const normalized = String(rawType)
    .trim()
    .replace(/[\s-]+/g, "_")
    .toUpperCase();
  if (!normalized) return "Care Update";
  if (NOTIFICATION_EVENT_LABELS[normalized]) {
    return NOTIFICATION_EVENT_LABELS[normalized];
  }
  return normalized
    .split("_")
    .filter(Boolean)
    .map((word) =>
      UPPERCASE_ACRONYMS.has(word)
        ? word
        : word.charAt(0) + word.slice(1).toLowerCase(),
    )
    .join(" ");
}

export function formatNotificationTimestamp(dateInput) {
  if (!dateInput) return "";
  const dt = new Date(dateInput);
  if (Number.isNaN(dt.getTime())) return "";
  const datePart = dt.toLocaleDateString("en-US", {
    month: "short",
    day: "numeric",
    year: "numeric",
  });
  const timePart = dt.toLocaleTimeString("en-US", {
    hour: "numeric",
    minute: "2-digit",
  });
  return `${datePart} · ${timePart}`;
}

export function formatFileSize(bytes) {
  const value = Number(bytes);
  if (!Number.isFinite(value) || value <= 0) return "0 KB";
  if (value >= 1024 * 1024) {
    return `${(value / (1024 * 1024)).toFixed(1)} MB`;
  }
  return `${Math.max(1, Math.round(value / 1024))} KB`;
}

function capitalizeSegment(segment) {
  if (!segment) return "";
  return segment.charAt(0).toUpperCase() + segment.slice(1).toLowerCase();
}

function toTitleCaseWord(word) {
  return word.replace(/[A-Za-zÀ-ÖØ-öø-ÿ]+/g, (part) => capitalizeSegment(part));
}

export function formatDoctorName(rawName) {
  if (!rawName) return "";
  const collapsed = String(rawName).trim().replace(/\s+/g, " ");
  if (!collapsed) return "";
  const withoutPrefix = collapsed.replace(/^(dr\.?\s*)+/i, "").trim();
  if (!withoutPrefix) return "";
  const formatted = withoutPrefix
    .split(" ")
    .map(toTitleCaseWord)
    .join(" ");
  return `Dr. ${formatted}`;
}

export function formatLanguageName(rawLanguage) {
  if (!rawLanguage) return "";
  const collapsed = String(rawLanguage).trim().replace(/\s+/g, " ");
  if (!collapsed) return "";
  return collapsed
    .split(" ")
    .map(toTitleCaseWord)
    .join(" ");
}

export function formatLanguageList(languages) {
  const list = Array.isArray(languages)
    ? languages
    : typeof languages === "string"
      ? languages.split(",")
      : [];
  const seen = new Set();
  const result = [];
  for (const item of list) {
    const formatted = formatLanguageName(item);
    if (!formatted) continue;
    const key = formatted.toLowerCase();
    if (!seen.has(key)) {
      seen.add(key);
      result.push(formatted);
    }
  }
  return result;
}

export function getPersonInitials(
  rawName,
  { stripDoctorPrefix = false, fallback = "A" } = {},
) {
  if (!rawName) return fallback;
  const collapsed = String(rawName).trim().replace(/\s+/g, " ");
  if (!collapsed) return fallback;
  const cleaned = stripDoctorPrefix
    ? collapsed.replace(/^(dr\.?\s*)+/i, "").trim()
    : collapsed;
  const source = cleaned || collapsed;
  const initials = source
    .split(/\s+/)
    .filter(Boolean)
    .slice(0, 2)
    .map((part) => part[0])
    .join("")
    .toUpperCase();
  return initials || fallback;
}

const APPOINTMENT_STATUS_LABELS = {
  confirmed: "Confirmed",
  checked_in: "Checked In",
  in_progress: "In Progress",
  completed: "Completed",
  pending: "Pending",
  pending_payment: "Pending Payment",
  requested: "Pending",
  rescheduled: "Rescheduled",
  cancelled: "Cancelled",
  expired: "Expired",
  no_show: "No Show",
  patient_no_show: "Patient No-Show",
  doctor_no_show: "Doctor No-Show",
  technical_failure: "Technical Failure",
  not_conducted: "Not Conducted",
  payment_failed: "Payment Failed",
};

const RESOLUTION_STATUS_LABELS = {
  none: "None",
  review_required: "Review Required",
  resolution_available: "Resolution Available",
  reschedule_requested: "Reschedule Requested",
  refund_requested: "Refund Requested",
  under_review: "Under Review",
  resolved: "Resolved",
  rejected: "Rejected",
};

export function formatResolutionStatusLabel(rawStatus) {
  const key = String(rawStatus || "")
    .trim()
    .toLowerCase()
    .replace(/[\s-]+/g, "_");
  if (!key || key === "none") return "";
  return (
    RESOLUTION_STATUS_LABELS[key] ||
    key
      .split("_")
      .filter(Boolean)
      .map((w) => w.charAt(0).toUpperCase() + w.slice(1))
      .join(" ")
  );
}

export function formatAppointmentStatusLabel(
  rawStatus,
  { isSessionEnded = false } = {},
) {
  const key = String(rawStatus || "")
    .trim()
    .toLowerCase()
    .replace(/[\s-]+/g, "_");
  if (!key) return "Unknown";
  if (key === "checked_in" && isSessionEnded) {
    return "Checked In · Ended";
  }
  if (key === "in_progress" && isSessionEnded) {
    return "In Progress · Ended";
  }
  if (
    (key === "confirmed" || key === "rescheduled" || key === "scheduled") &&
    isSessionEnded
  ) {
    return "Unattended · Review Required";
  }
  if (APPOINTMENT_STATUS_LABELS[key]) {
    return APPOINTMENT_STATUS_LABELS[key];
  }
  return key
    .split("_")
    .filter(Boolean)
    .map((word) => word.charAt(0).toUpperCase() + word.slice(1))
    .join(" ");
}

export function formatPaymentStatusLabel(rawStatus) {
  const p = String(rawStatus || "")
    .trim()
    .toLowerCase();
  if (!p) return "Payment Pending";
  if (p === "captured" || p === "success" || p === "paid") return "Paid";
  if (p === "transferred") return "Payment Transferred";
  if (p === "not_required" || p === "no_payment_required" || p === "not_needed")
    return "No Payment Required";
  if (p === "refund_pending_approval") return "Refund Pending Approval";
  if (p === "refund_processing") return "Refund Processing";
  if (p === "refund_failed") return "Refund Failed";
  if (p === "partially_refunded") return "Partially Refunded";
  if (p === "refunded") return "Refunded";
  if (p === "failed" || p === "payment failed" || p === "payment_failed")
    return "Payment Failed";
  if (p === "expired" || p === "payment expired" || p === "payment_expired")
    return "Payment Expired";
  return "Payment Pending";
}

export function formatCurrencyAmount(amountPaise, currency = "INR") {
  if (amountPaise === null || amountPaise === undefined || amountPaise === "") {
    return "";
  }
  const numeric = Number(amountPaise);
  if (!Number.isFinite(numeric)) return "";
  const code = String(currency || "INR").trim().toUpperCase();
  const formatted = (numeric / 100).toLocaleString("en-IN", {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  });
  return code === "INR" ? `₹${formatted}` : `${code} ${formatted}`;
}
