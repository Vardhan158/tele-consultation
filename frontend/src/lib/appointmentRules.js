/**
 * Approved Telemedicine Consultation Slot & Appointment Rules Policy.
 * Approved default consultation duration: 30 minutes (Telemedicine Practice Guidelines & Service Fee Config).
 * Approved join window: 15 minutes prior to scheduled start time.
 */

export const APPROVED_DEFAULT_DURATION_MINUTES = 30;
export const APPROVED_DEFAULT_JOIN_WINDOW_MINUTES = 15;

const settled = new Set([
  "captured",
  "success",
  "not_required",
  "no_payment_required",
  "not_needed",
]);
const joinable = new Set(["confirmed", "checked_in", "in_progress"]);

export function parseAppointmentEnd(appointment) {
  if (!appointment) return 0;
  if (appointment.ends_at) {
    const endTs = Date.parse(appointment.ends_at);
    if (Number.isFinite(endTs) && endTs > 0) return endTs;
  }
  if (appointment.starts_at) {
    const startTs = Date.parse(appointment.starts_at);
    if (Number.isFinite(startTs) && startTs > 0) {
      const duration = parseInt(appointment.duration_minutes || appointment.duration || APPROVED_DEFAULT_DURATION_MINUTES, 10) || APPROVED_DEFAULT_DURATION_MINUTES;
      return startTs + duration * 60000;
    }
  }
  return 0;
}

export function hasActiveSessionEvidence(appointment) {
  if (!appointment) return false;
  if (appointment.has_active_session || appointment.is_session_active || appointment.session_active) return true;
  if (appointment.video_session_status === "active" || appointment.video_status === "in_progress") return true;
  return false;
}

export function appointmentCategory(appointment, now = Date.now()) {
  if (!appointment) return "past";
  const status = String(
    appointment.rawStatus ?? appointment.status ?? "",
  ).toLowerCase();

  if (status === "cancelled") return "cancelled";
  if (
    status === "completed" ||
    status === "ended" ||
    status === "no_show" ||
    status === "expired"
  ) {
    return "past";
  }

  const nowTs = typeof now === "number" ? now : new Date(now).getTime();
  const endTs = parseAppointmentEnd(appointment);

  // Exemption for in_progress requires genuine active session evidence or active time window (Validation 2)
  if (status === "in_progress") {
    if (hasActiveSessionEvidence(appointment)) return "upcoming";
    // If no active session evidence, check if within scheduled end time (+ 30 min grace window)
    if (endTs > 0 && endTs + 30 * 60000 >= nowTs) return "upcoming";
    return "past"; // Stale in_progress without active session evidence is treated as past!
  }

  // Invalid or missing timestamp cannot be a valid upcoming appointment (Validation 3)
  if (endTs <= 0) return "past";

  if (endTs < nowTs) {
    return "past";
  }

  if (["confirmed", "requested", "pending_payment", "checked_in", "scheduled", "rescheduled"].includes(status)) {
    return "upcoming";
  }

  return "past";
}

export function isAppointmentEnded(appointment, now = Date.now()) {
  if (!appointment) return false;
  if (typeof appointment.is_session_ended === "boolean") {
    return appointment.is_session_ended;
  }
  const endTs = parseAppointmentEnd(appointment);
  const nowTs = typeof now === "number" ? now : new Date(now).getTime();
  return endTs > 0 && endTs <= nowTs;
}

export function getAppointmentStatusBadgeClasses(rawStatus, isSessionEnded = false) {
  const key = String(rawStatus || "")
    .trim()
    .toLowerCase()
    .replace(/[\s-]+/g, "_");
  if (key === "completed") {
    return "bg-emerald-50 text-emerald-700 border border-emerald-200";
  }
  if (key === "checked_in") {
    return isSessionEnded
      ? "bg-sky-50 text-sky-900 border border-sky-200"
      : "bg-blue-100 text-blue-800 border border-blue-200";
  }
  if (key === "in_progress") {
    return isSessionEnded
      ? "bg-amber-50 text-amber-900 border border-amber-200"
      : "bg-cyan-100 text-cyan-800 border border-cyan-200";
  }
  if (key === "confirmed" || key === "rescheduled" || key === "scheduled") {
    return isSessionEnded
      ? "bg-amber-50 text-amber-900 border border-amber-200"
      : "bg-indigo-50 text-indigo-800 border border-indigo-200";
  }
  if (key === "requested" || key === "pending_payment" || key === "pending") {
    return "bg-amber-100 text-amber-800 border border-amber-200";
  }
  if (key === "cancelled") {
    return "bg-rose-50 text-rose-700 border border-rose-200";
  }
  if (key === "expired" || key === "no_show") {
    return "bg-slate-100 text-slate-700 border border-slate-200";
  }
  return "bg-slate-100 text-slate-700 border border-slate-200";
}

export function isAppointmentClaimEligibleClient(appointment) {
  if (!appointment) return false;
  const status = String(
    appointment.rawStatus ?? appointment.status ?? "",
  ).trim().toLowerCase();
  const payment = String(
    appointment.rawPaymentStatus ?? appointment.payment_status ?? "",
  ).trim().toLowerCase();
  return (
    status === "completed" &&
    ["captured", "success", "paid"].includes(payment)
  );
}

export function canJoinAppointment(appointment, now = Date.now()) {
  if (!appointment) return false;
  const status = String(
    appointment.rawStatus ?? appointment.status ?? "",
  ).toLowerCase();
  if (
    ["completed", "ended", "cancelled", "expired", "no_show"].includes(status)
  ) {
    return false;
  }
  const payment = String(
    appointment.rawPaymentStatus ?? appointment.payment_status ?? "",
  ).toLowerCase();

  const nowTs = typeof now === "number" ? now : new Date(now).getTime();
  const startTs = Date.parse(appointment.starts_at);
  const endTs = parseAppointmentEnd(appointment);

  if (!Number.isFinite(startTs) || endTs <= 0) return false;

  const minutes = Number.isFinite(appointment.join_window_minutes)
    ? appointment.join_window_minutes
    : APPROVED_DEFAULT_JOIN_WINDOW_MINUTES;

  return (
    joinable.has(status) &&
    settled.has(payment) &&
    nowTs >= startTs - minutes * 60000 &&
    nowTs <= endTs
  );
}
